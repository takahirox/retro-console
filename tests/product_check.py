#!/usr/bin/env python3
"""Exercise the production endpoint, QMP keyboard, BlueZ double, uinput and cartridge protocol."""

import argparse
import hashlib
import json
import os
import struct
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path

MAX_ROM = 4 * 1024 * 1024 + 512
FC, SFC, BATTERY, MOTION = ("FC Controller.nes", "SFC Controller.sfc", "FC Battery.nes", "FC Motion.nes")


def check_until(callback, text, timeout=8):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        try:
            if callback():
                return
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(0.1)
    raise AssertionError("Timed out waiting for " + text)


class Product:
    def __init__(self, url, token):
        self.url = url
        self.token = token

    def request(self, path, *, data=None, headers=None, token=None, expect=200):
        selected = self.token if token is None else token
        req = urllib.request.Request(self.url + path, data, {
            "Authorization": "Bearer " + selected, **(headers or {}),
        })
        try:
            with urllib.request.urlopen(req, timeout=12) as response:
                assert response.status == expect, path
                return json.load(response)
        except urllib.error.HTTPError as error:
            with error:
                body = json.load(error)
            assert error.code == expect, (path, error.code, expect, body)
            return body

    def state(self):
        return self.request("/api/state")

    def action(self, action, expect=200, **values):
        return self.request("/api/action", data=json.dumps({"action": action, **values}).encode(), expect=expect)

    def upload(self, name, data, **kwargs):
        return self.request("/api/library", data=data, headers={"X-ROM-Name": urllib.parse.quote(name)}, **kwargs)

    def feed(self, token):
        return urllib.request.urlopen(urllib.request.Request(self.url + "/api/feed", headers={
            "Authorization": "Bearer " + token,
        }), timeout=5)

    def frames(self, token):
        while True:
            with self.feed(token) as stream:
                while True:
                    header = stream.read(4)
                    if not header:
                        break
                    (count,) = struct.unpack(">I", header)
                    if not count:
                        continue
                    payload = stream.read(count)
                    width, height, rate, channels, peak, compressed = struct.unpack_from(">HHIBfI", payload)
                    rgba = zlib.decompress(payload[17:17 + compressed])
                    assert len(rgba) == width * height * 4
                    pcm = payload[17 + compressed:]
                    yield rgba, pcm, rate, channels, peak, count + 4


def vm(*args, data=None):
    # QEMU can reset the initial handshake while its network settles.
    for _ in range(5):
        result = subprocess.run(["scripts/vm", *args], input=data, capture_output=True, timeout=25)
        if result.returncode != 255:
            result.check_returncode()
            return result.stdout
        time.sleep(0.2)
    raise RuntimeError(result.stderr.decode(errors="replace"))


def peripheral(action, data=b"", **params):
    vm("device", data=json.dumps({"action": action, **params}).encode() + b"\n" + data)


def qmp_key(key, duration=80):
    subprocess.run(["scripts/qmp", "key", key, str(duration)], check=True)
    if duration <= 100:
        time.sleep(0.12)


def see(product, name):
    check_until(lambda: product.state()["game"] == name, str(name))


def compare(product, token, color, sound=False):
    deadline = time.monotonic() + 6
    generator = product.frames(token)
    try:
        while time.monotonic() < deadline:
            rgba, pcm, _, _, peak, _ = next(generator)
            if rgba[:4] != bytes((*color, 255)):
                continue
            if not sound or (0.13 < peak < 0.14 and any(pcm)):
                return
    finally:
        generator.close()
    raise AssertionError(f"No frame with RGB {color}; expected sound={sound}")


def library(product, fixtures):
    view = product.state()["viewer"]
    if view:
        product.action("sharing", enabled=False)
    product.request("/api/state", token="wrong", expect=403)
    product.upload("../escape.nes", b"bad", expect=400)
    product.request("/api/library", data=b"", headers={
        "X-ROM-Name": "Oversize.nes", "Content-Length": str(MAX_ROM + 1),
    }, expect=413)
    product.upload("Malformed.nes", b"invalid", expect=400)
    names = product.state()["library"]
    for name in (FC, SFC, BATTERY, MOTION):
        data = (fixtures / name).read_bytes()
        if name not in names:
            product.upload(name, data)
    product.upload(FC, (fixtures / FC).read_bytes(), expect=400)
    assert all(name in product.state()["library"] for name in (FC, SFC, BATTERY, MOTION))
    product.action("sharing", enabled=True)
    token = product.state()["viewer"]
    product.upload("Unauthorized.nes", b"content", token=token, expect=403)
    product.request("/api/state", token=token, expect=403)
    try:
        product.feed("wrong")
    except urllib.error.HTTPError as error:
        assert error.code == 403
        error.close()
    else:
        raise AssertionError("Unauthorized media was served")
    return token


def keyboard(product, token):
    product.action("stop")
    # The list sorts FC Battery, FC Controller, FC Motion, SFC Controller on a test VM.
    for _ in range(6):
        qmp_key("up")
    qmp_key("down")
    qmp_key("ret")
    see(product, FC)
    compare(product, token, (100, 176, 255))
    qmp_key("z", 1400)
    compare(product, token, (92, 228, 48), sound=True)
    compare(product, token, (100, 176, 255))
    qmp_key("f5")
    see(product, FC)
    qmp_key("esc")
    see(product, None)
    qmp_key("down")
    qmp_key("down")
    qmp_key("ret")
    see(product, SFC)
    compare(product, token, (255, 0, 0))
    qmp_key("z", 1200)
    compare(product, token, (0, 255, 0))
    qmp_key("esc")
    see(product, None)
    print("QMP USB keyboard: launcher selected FC and SFC, input changed frames, FC PCM, reset and stop")


def controller(product, token):
    peripheral("remove")
    peripheral("attach")
    peripheral("pair-failure", enabled=True)
    product.action("discover")
    state = product.state()["device"]["bluetooth"]
    assert state["discovering"] and len(state["devices"]) == 1, state
    device = state["devices"][0]["path"]
    assert "Simulated pairing failure" in product.action("pair", expect=400, path=device)["error"]
    assert not product.state()["device"]["bluetooth"]["devices"][0]["paired"]
    peripheral("pair-failure", enabled=False)
    product.action("pair", path=device)
    check_until(lambda: product.state()["controllers"], "SDL gamepad")
    try:
        for name, released, pressed in ((FC, (100, 176, 255), (92, 228, 48)),
                                         (SFC, (255, 0, 0), (0, 255, 0))):
            product.action("launch", name=name)
            compare(product, token, released)
            peripheral("buttons", pressed=["South"])
            compare(product, token, pressed, sound=name == FC)
            peripheral("buttons", pressed=[])
            compare(product, token, released)
            peripheral("buttons", pressed=["South"])
            compare(product, token, pressed)
            peripheral("drop")
            compare(product, token, released)
            check_until(lambda: not product.state()["controllers"], "native input removal")
            check_until(lambda: not product.state()["device"]["bluetooth"]["devices"][0]["connected"],
                        "BlueZ disconnect")
            product.action("reconnect", path=device)
            check_until(lambda: product.state()["controllers"], "native input reconnect")
            compare(product, token, released)
        product.action("disconnect", path=device)
        check_until(lambda: not product.state()["controllers"], "controller disconnect")
    finally:
        peripheral("remove")
    print("BlueZ D-Bus double and uinput: discovery, rejected and successful pairs, FC/SFC press/release, link drop, reconnect")


def cartridge(product, fixtures, token):
    peripheral("eject")
    peripheral("reader-fault", fault="")
    assert "empty" in product.action("cartridge", expect=400)["error"]
    for filename, kind, color in ((FC, "nes", (100, 176, 255)), (SFC, "sfc", (255, 0, 0))):
        peripheral("insert", (fixtures / filename).read_bytes(), kind=kind)
        product.action("cartridge")
        assert product.state()["game"] == f"Cartridge {'FC.nes' if kind == 'nes' else 'SFC.sfc'}"
        compare(product, token, color)
    peripheral("insert", b"unsupported", kind="unknown")
    assert "Unsupported" in product.action("cartridge", expect=400)["error"]
    for fault, message in (("corrupt", "reply CRC"), ("image-crc", "image CRC"),
                           ("timeout", "did not respond"), ("remove-during-read", "removed or replaced")):
        peripheral("insert", (fixtures / FC).read_bytes(), kind="nes")
        peripheral("reader-fault", fault=fault)
        assert message in product.action("cartridge", expect=400)["error"]
        assert product.state()["device"]["reader"]["state"] == "error"
    peripheral("reader-fault", fault="")
    assert "empty" in product.action("cartridge", expect=400)["error"]
    peripheral("insert", (fixtures / FC).read_bytes(), kind="nes")
    product.action("cartridge")
    compare(product, token, (100, 176, 255))
    peripheral("eject")
    print("Cartridge MCU protocol: FC/SFC and recovery, ejection, unsupported, reply/image CRC, timeout, mid-read removal")


def stream(product, token):
    product.action("launch", name=MOTION)
    old = product.state()["metrics"]
    hashes = set()
    sample = product.frames(token)
    start = time.monotonic()
    total = frames = 0
    try:
        while time.monotonic() - start < 4:
            rgba, _, _, _, _, count = next(sample)
            assert len(rgba) == 256 * 240 * 4
            hashes.add(hashlib.sha256(rgba).digest())
            frames += 1
            total += count
    finally:
        sample.close()
    elapsed = time.monotonic() - start
    assert len(hashes) >= 20, len(hashes)
    new = product.state()["metrics"]
    cpu = 100 * (new["busy_ticks"] - old["busy_ticks"]) / (new["total_ticks"] - old["total_ticks"])
    print(f"Motion: {frames/elapsed:.1f} FPS, {total/elapsed/1024:.1f} KiB/s, "
          f"guest CPU {cpu:.1f}%, RAM {new['used_kib']/1024:.0f}/{new['total_kib']/1024:.0f} MiB, "
          f"{len(hashes)} distinct RGBA frames")
    product.action("sharing", enabled=False)
    assert product.state()["game"] == MOTION
    try:
        product.feed(token)
    except urllib.error.HTTPError as error:
        assert error.code == 403
        error.close()
    else:
        raise AssertionError("Disabled stream is available")
    product.action("sharing", enabled=True)
    new_token = product.state()["viewer"]
    assert new_token != token
    with product.feed(new_token) as connection:
        assert connection.read(4)
    product.action("stop")
    see(product, None)
    print("Sharing disable preserved local session, old token rejected, new stream connected")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("token_file", type=Path)
    parser.add_argument("fixtures", type=Path)
    args = parser.parse_args()
    assert os.environ.get("SSH_PORT"), "Set SSH_PORT for the test VM"
    product = Product(args.url, args.token_file.read_text().strip())
    token = library(product, args.fixtures)
    keyboard(product, token)
    controller(product, token)
    cartridge(product, args.fixtures, token)
    stream(product, token)


if __name__ == "__main__":
    main()
