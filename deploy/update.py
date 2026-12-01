"""Signed, power-loss recoverable application update for both Linux profiles."""

import contextlib
import fcntl
import hashlib
import http.client
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path("/opt/retro-console")
RELEASES = ROOT / "releases"
CURRENT = ROOT / "current"
TRIAL = ROOT / "trial.json"
KEY = Path("/etc/retro-console/update-public.pem")
STATUS = Path("/run/retro-update-status/status")
MAX_FILE = 32 * 1024 * 1024
FILES = (
    "retro-console", "console.py", "cartridge.py", "devices.py", "web/index.html",
    "web/console.js", "web/console.css", "web/watch.html", "web/watch.js", "web/media.js", "web/style.css",
)
COMPATIBILITY = "retro-console-aarch64-linux-v1"


def sync_dir(path):
    fd = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic(path, data, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        try:
            file.write(data)
            os.fchmod(file.fileno(), mode)
            file.flush()
            os.fsync(file.fileno())
            os.replace(file.name, path)
            sync_dir(path.parent)
        finally:
            Path(file.name).unlink(missing_ok=True)


def activate(name):
    if not re.fullmatch(r"r[0-9]{1,12}", name) or not (RELEASES / name).is_dir():
        raise ValueError("Invalid release target")
    link = ROOT / ".current-next"
    link.unlink(missing_ok=True)
    link.symlink_to(f"releases/{name}")
    link.replace(CURRENT)
    sync_dir(ROOT)


def checked_manifest(data):
    manifest = json.loads(data)
    if not isinstance(manifest, dict) or manifest.get("compatibility") != COMPATIBILITY:
        raise ValueError("Incompatible application update")
    version, sequence, files = (manifest.get(field) for field in ("version", "sequence", "files"))
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Invalid update version")
    if type(sequence) is not int or not 1 <= sequence <= 999999999999:
        raise ValueError("Invalid update sequence")
    if not isinstance(files, dict) or set(files) != set(FILES):
        raise ValueError("Unexpected application payload")
    if any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value) for value in files.values()):
        raise ValueError("Invalid application digests")
    return manifest


def read_bounded(path, maximum):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode) or not 0 < metadata.st_size <= maximum:
            raise ValueError(f"Invalid removable file {path.name}")
        data = file.read(maximum + 1)
        if len(data) != metadata.st_size:
            raise ValueError(f"Removable file {path.name} changed while reading")
        return data


def recover():
    if TRIAL.exists():
        previous = json.loads(TRIAL.read_bytes())["previous"]
        activate(previous)
        TRIAL.unlink()
        sync_dir(ROOT)
        print(f"Recovered last known good release {previous}", flush=True)


def restart():
    subprocess.run(["/usr/bin/systemctl", "restart", "retro-console.service"], check=True, timeout=50)


def healthy(manifest):
    # Type=notify waits for SDL. Confirm the candidate also handles HTTP
    # requests, then check that it is still the same systemd invocation.
    def invocation():
        return subprocess.check_output(
            ["/usr/bin/systemctl", "show", "retro-console.service", "-p", "InvocationID", "--value"],
            text=True, timeout=3,
        ).strip()

    started = invocation()
    time.sleep(2)
    connection = http.client.HTTPConnection("127.0.0.1", 8080, timeout=3)
    try:
        connection.request("GET", "/api/health")
        response = connection.getresponse()
        expected = {key: manifest[key] for key in ("version", "sequence")}
        if response.status != 200 or json.loads(response.read(1024)) != expected:
            return False
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        connection.close()
    return started and started == invocation() and subprocess.run(
        ["/usr/bin/systemctl", "is-active", "--quiet", "retro-console.service"], timeout=3,
    ).returncode == 0


def install(source):
    if TRIAL.exists():
        raise ValueError("Recover the pending application update before installing")
    if not KEY.is_file():
        raise ValueError("Provision an update signing public key first")
    previous = CURRENT.resolve(strict=True).name
    current = json.loads((CURRENT / "release.json").read_bytes())
    with tempfile.TemporaryDirectory(dir=RELEASES, prefix=".staged-") as work:
        stage = Path(work) / "application"
        stage.mkdir()
        manifest_path = Path(work) / "signed.json"
        signature_path = Path(work) / "signature"
        data = read_bounded(source / "release.json", 8192)
        manifest_path.write_bytes(data)
        signature_path.write_bytes(read_bounded(source / "release.sig", 1024))
        verify = subprocess.run(
            ["/usr/bin/openssl", "pkeyutl", "-verify", "-pubin", "-inkey", str(KEY),
             "-rawin", "-in", str(manifest_path), "-sigfile", str(signature_path)],
            capture_output=True, timeout=5,
        )
        if verify.returncode:
            raise ValueError("Invalid update signature")
        manifest = checked_manifest(data)
        if manifest["sequence"] <= current["sequence"]:
            raise ValueError("Update sequence must be newer than the installed release")
        for name, digest in manifest["files"].items():
            contents = read_bounded(source / name, MAX_FILE)
            if hashlib.sha256(contents).hexdigest() != digest:
                raise ValueError(f"Update integrity check failed for {name}")
            path = stage / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(contents)
            path.chmod(0o755 if name == "retro-console" else 0o644)
            with path.open("rb") as file:
                os.fsync(file.fileno())
        (stage / "release.json").write_bytes(data)
        with (stage / "release.json").open("rb") as file:
            os.fsync(file.fileno())
        sync_dir(stage / "web")
        sync_dir(stage)
        name = f"r{manifest['sequence']}"
        destination = RELEASES / name
        if destination.exists():
            # An interrupted or failed earlier attempt at this sequence is inactive.
            shutil.rmtree(destination)
        stage.replace(destination)
        sync_dir(RELEASES)
    atomic(TRIAL, json.dumps({"previous": previous, "candidate": name}).encode())
    try:
        activate(name)
        restart()
        if not healthy(manifest):
            raise RuntimeError("Updated application failed its startup check")
    except (OSError, ValueError, subprocess.SubprocessError, RuntimeError):
        recover()
        restart()
        raise
    TRIAL.unlink()
    sync_dir(ROOT)
    print(f"Activated Retro Console {manifest['version']} (sequence {manifest['sequence']})", flush=True)


@contextlib.contextmanager
def removable():
    device = Path("/dev/disk/by-label/RETROUPDATE")
    if not device.is_block_device():
        raise ValueError("Insert an update volume labeled RETROUPDATE")
    with tempfile.TemporaryDirectory(prefix="retro-update-") as mount:
        subprocess.run(["/usr/bin/mount", "-t", "vfat", "-o", "ro,nodev,nosuid,noexec", str(device), mount],
                       check=True, timeout=8)
        try:
            yield Path(mount)
        finally:
            subprocess.run(["/usr/bin/umount", mount], check=True, timeout=8)


def bundle(application, output, key, version, sequence):
    output.mkdir()
    manifest = {"compatibility": COMPATIBILITY, "version": version, "sequence": int(sequence), "files": {}}
    for name in FILES:
        data = read_bounded(application / name, MAX_FILE)
        target = output / name
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(data)
        manifest["files"][name] = hashlib.sha256(data).hexdigest()
    data = json.dumps(manifest, sort_keys=True).encode()
    checked_manifest(data)
    (output / "release.json").write_bytes(data)
    subprocess.run(["openssl", "pkeyutl", "-sign", "-inkey", str(key), "-rawin",
                    "-in", str(output / "release.json"), "-out", str(output / "release.sig")], check=True)


def main(args):
    if len(args) == 6 and args[0] == "bundle":
        bundle(*(Path(path) for path in args[1:4]), args[4], args[5])
        return
    with (ROOT / ".update.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args == ["recover"]:
            recover()
        elif args == ["removable"]:
            atomic(STATUS, b"Checking update media", 0o644)
            try:
                with removable() as source:
                    install(source)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                atomic(STATUS, f"Update failed: {error}".encode(), 0o644)
                raise
            atomic(STATUS, b"Update installed", 0o644)
        elif len(args) == 2 and args[0] == "install":
            install(Path(args[1]))
        else:
            raise ValueError("Expected recover, removable, install DIR or bundle APP OUT KEY VERSION SEQUENCE")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        sys.exit(1)
