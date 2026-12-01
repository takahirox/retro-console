#!/usr/bin/env python3
"""Observe removable updates and power behavior on a disposable QEMU profile."""

import argparse
import hashlib
import subprocess
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

from product_check import BATTERY, FC, Product, check_until, compare, qmp_key, vm


def qmp(*args):
    return subprocess.run(["scripts/qmp", *args], capture_output=True, check=True, timeout=8).stdout


@contextmanager
def medium(path):
    qmp("attach-update", str(path))
    attached = True

    def detach():
        nonlocal attached
        qmp("detach-update")
        attached = False
        check_until(lambda: b"RETROUPDATE" not in vm("ssh", "lsblk -no LABEL"), "USB removal")

    try:
        check_until(lambda: b"vfat" in vm("ssh", "lsblk -no FSTYPE,LABEL | grep RETROUPDATE || true"), "USB FAT")
        yield detach
    finally:
        if attached:
            detach()


def local_power(key):
    qmp_key("esc")
    qmp_key("f1")
    qmp_key(key)
    qmp_key(key)


def local_update():
    qmp_key("esc")
    qmp_key("f1")
    qmp_key("f8")


def version(product, value):
    check_until(lambda: product.state()["version"] == value, value, 45)


def boot_id():
    try:
        return vm("ssh", "cat /proc/sys/kernel/random/boot_id").strip()
    except RuntimeError:
        return None


def await_reboot(previous):
    check_until(lambda: (current := boot_id()) and current != previous, "guest reboot", 75)


def save_byte(fixtures):
    digest = hashlib.sha256((fixtures / BATTERY).read_bytes()).hexdigest()
    file = f"/var/lib/retro-console/saves/fc-{digest}.sav"
    output = vm("ssh", f"sudo od -An -N1 -t u1 {file} 2>/dev/null || true")
    return int(output) if output.strip() else None


def result(product, fragment):
    check_until(lambda: fragment in product.state()["device"]["update"], fragment, 65)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("token_file", type=Path)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("media", type=Path)
    args = parser.parse_args()
    product = Product(args.url, args.token_file.read_text().strip())
    status = product.state()
    initial_version = status["version"]
    library = status["library"]
    assert BATTERY in library and FC in library
    previous_byte = save_byte(args.fixtures) or 0
    product.action("launch", name=BATTERY)
    check_until(lambda: save_byte(args.fixtures) == (previous_byte + 1) % 256, "first FC save")
    qmp_key("f5")
    check_until(lambda: save_byte(args.fixtures) == (previous_byte + 2) % 256, "save after local reset")
    previous_boot = boot_id()
    local_power("f10")
    await_reboot(previous_boot)
    version(product, initial_version)
    assert product.state()["library"] == library
    product.action("launch", name=BATTERY)
    expected = (previous_byte + 3) % 256
    check_until(lambda: save_byte(args.fixtures) == expected, "save restored after reboot")
    print(f"FC battery counter advanced {previous_byte} -> {expected} across reset and product-initiated reboot")
    product.action("stop")

    markers = "/run/retro-update-status"
    unit = "retro-update-removal-check"
    vm("ssh", f"sudo rm -f {markers}/removal-reading {markers}/removal-resume")
    try:
        with medium(args.media / "valid.img") as detach:
            vm("ssh", f'cd retro-console && sudo systemd-run --unit={unit} '
               '--property=RuntimeDirectory=retro-update-status --property=RuntimeDirectoryPreserve=yes '
               '/usr/bin/python3 "$PWD/tests/update_removal.py"')
            check_until(lambda: vm("ssh", f"if sudo test -f {markers}/removal-reading; then printf reading; fi")
                        == b"reading", "first payload chunk read from USB")
            detach()
            vm("ssh", f"sudo touch {markers}/removal-resume")
            result(product, "Update failed")
            assert "Timed out" not in product.state()["device"]["update"]
        version(product, initial_version)
        assert vm("ssh", "sudo test ! -e /opt/retro-console/trial.json && printf unstaged") == b"unstaged"
        assert save_byte(args.fixtures) == expected and product.state()["library"] == library
    finally:
        vm("ssh", f"sudo systemctl stop {unit}.service && "
           f"sudo rm -f {markers}/removal-reading {markers}/removal-resume")
    print("Detached USB during a signed payload read; the installed version, ROMs and save survived")

    with medium(args.media / "valid.img"):
        local_update()
        version(product, "0.2.0")
        result(product, "Update installed")
    assert save_byte(args.fixtures) == expected
    assert product.state()["library"] == library
    print("Reattached the same USB FAT image, verified Ed25519 and activated version 0.2.0")

    for filename, expected_message in (("bad.img", "Invalid update signature"),
                                       ("incompatible.img", "Incompatible application update"),
                                       ("broken.img", "Update failed")):
        with medium(args.media / filename):
            local_update()
            result(product, expected_message)
            version(product, "0.2.0")
        assert save_byte(args.fixtures) == expected
        assert product.state()["library"] == library
    assert b"Recovered last known good release r1" in vm(
        "ssh", "sudo journalctl -u retro-update --no-pager -o cat | tail -35",
    )
    print("Bad signature and incompatible bundle rejected; signed app that failed startup rolled back")

    with medium(args.media / "broken-http.img"):
        local_update()
        result(product, "Updated application failed its startup check")
        version(product, "0.2.0")
    assert b"Web service unavailable:" in vm(
        "ssh", "sudo journalctl -u retro-console -n 35 --no-pager -o cat",
    )
    assert vm("ssh", "readlink /opt/retro-console/current").strip() == b"releases/r1"
    assert vm("ssh", "sudo test ! -e /opt/retro-console/trial.json && printf recovered") == b"recovered"
    for page in ("/", "/watch"):
        with urllib.request.urlopen(args.url + page, timeout=5) as response:
            assert response.status == 200 and response.read()
    product.action("sharing", enabled=True)
    product.action("launch", name=FC)
    compare(product, product.state()["viewer"], (100, 176, 255))
    product.action("stop")
    assert save_byte(args.fixtures) == expected and product.state()["library"] == library
    print("Signed candidate with an occupied HTTP port rolled back and restored management and viewing endpoints")

    local_update()
    result(product, "Insert an update volume labeled RETROUPDATE")
    previous_boot = boot_id()
    with medium(args.media / "interrupted.img"):
        local_update()
        check_until(lambda: vm("ssh", "readlink /opt/retro-console/current").strip() == b"releases/r3",
                    "durable trial activation")
        vm("ssh", "sudo systemctl kill -s SIGKILL --kill-whom=all retro-update.service")
        assert vm("ssh", "sudo test -s /opt/retro-console/trial.json && printf pending") == b"pending"
    vm("ssh", "sudo systemctl reboot --no-block")
    await_reboot(previous_boot)
    version(product, "0.2.0")
    assert vm("ssh", "sudo test ! -e /opt/retro-console/trial.json && printf recovered") == b"recovered"
    assert save_byte(args.fixtures) == expected and product.state()["library"] == library
    print("Missing USB was rejected; after interruption of a staged activation, reboot recovered r1 and preserved both data stores")

    local_power("f12")
    def off():
        try:
            qmp("status")
        except subprocess.CalledProcessError:
            return True
        return False
    check_until(off, "product-initiated shutdown", 45)
    print("Product requested clean systemd poweroff; QEMU stopped")


if __name__ == "__main__":
    main()
