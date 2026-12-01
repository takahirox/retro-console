"""QEMU monitor client for the worktree's local VM socket."""

import json
import os
import socket
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOCKET = os.environ.get("VM_QMP", ".dev/vm/qmp.sock")


class Monitor:
    def __enter__(self):
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.socket.settimeout(4)
        try:
            self.socket.connect(SOCKET)
            self.stream = self.socket.makefile("rwb")
            if "QMP" not in self.read():
                raise ValueError("Unexpected QEMU monitor greeting")
            self.call("qmp_capabilities")
            return self
        except BaseException:
            self.socket.close()
            if hasattr(self, "stream"):
                self.stream.close()
            raise

    def __exit__(self, *_):
        self.stream.close()
        self.socket.close()

    def read(self):
        line = self.stream.readline(131072)
        if not line:
            raise ConnectionError("QEMU monitor closed")
        return json.loads(line)

    def call(self, command, **arguments):
        self.stream.write(json.dumps({"execute": command, "arguments": arguments}).encode() + b"\n")
        self.stream.flush()
        while True:
            reply = self.read()
            if "return" in reply:
                return reply["return"]
            if "error" in reply:
                raise ValueError(reply["error"]["desc"])

    def key(self, key, duration=80):
        self.call("send-key", keys=[{"type": "qcode", "data": key}], **{"hold-time": duration})

    def attach_update(self, path):
        self.call("blockdev-add", driver="raw", **{"node-name": "retro-update", "read-only": True},
                  file={"driver": "file", "filename": str(Path(path).resolve()), "read-only": True})
        try:
            self.call("device_add", driver="usb-storage", id="retro-update-usb", drive="retro-update")
        except ValueError:
            self.call("blockdev-del", **{"node-name": "retro-update"})
            raise

    def detach_update(self):
        self.call("device_del", id="retro-update-usb")
        deadline = time.monotonic() + 4
        while True:
            try:
                self.call("blockdev-del", **{"node-name": "retro-update"})
                return
            except ValueError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)



def main():
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("status", "power", "key", "screen", "attach-update", "detach-update"))
    parser.add_argument("value", nargs="?")
    parser.add_argument("duration", nargs="?", type=int, default=80)
    args = parser.parse_args()
    os.chdir(ROOT)
    try:
        with Monitor() as monitor:
            if args.action == "key":
                monitor.key(args.value, args.duration)
            elif args.action == "screen":
                monitor.call("screendump", filename=str(Path(args.value).resolve()), format="png")
            elif args.action == "status":
                print(json.dumps(monitor.call("query-status")))
            elif args.action == "power":
                monitor.call("system_powerdown")
            elif args.action == "attach-update":
                monitor.attach_update(args.value)
            else:
                monitor.detach_update()
    except (ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
