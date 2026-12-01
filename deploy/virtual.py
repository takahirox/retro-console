#!/usr/bin/python3
"""QEMU-only BlueZ D-Bus test double with an actual kernel uinput gamepad."""

import contextlib
import json
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path("/run/retro-virtual")
SOCKET = ROOT / "control"
DEVICES = ROOT / "devices"
ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
PROPS = "org.freedesktop.DBus.Properties"
MANAGER = "org.freedesktop.DBus.ObjectManager"
ADAPTER_PATH = "/org/bluez/hci0"
DEVICE_PATH = ADAPTER_PATH + "/dev_02_00_00_00_00_01"
BUTTONS = ("South", "East", "West", "North", "L", "R", "Select", "Start",
           "Up", "Down", "Left", "Right")


def send_cli():
    payload = json.loads(sys.stdin.buffer.readline(4096))
    action = payload.get("action")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(10)
        client.connect(str(SOCKET))
        client.sendall(json.dumps(payload).encode() + b"\n")
        if action == "insert":
            while chunk := sys.stdin.buffer.read(65536):
                client.sendall(chunk)
        client.shutdown(socket.SHUT_WR)
        reply = json.loads(client.makefile("rb").readline(4096))
    print(json.dumps(reply))
    return int("error" in reply)


def run():
    import dbus
    import dbus.service
    from dbus.mainloop.glib import DBusGMainLoop
    from evdev import AbsInfo, UInput, ecodes as E
    from gi.repository import GLib

    class Failed(dbus.DBusException):
        _dbus_error_name = "org.bluez.Error.Failed"

    class Pad:
        def __init__(self):
            self.present = self.pair_failure = self.discovering = self.paired = self.connected = False
            self.powered = self.trusted = False
            self.input = None
            self.buttons = time.monotonic()
            self.keys = dict(zip(BUTTONS[:8], (E.BTN_SOUTH, E.BTN_EAST, E.BTN_WEST, E.BTN_NORTH,
                                               E.BTN_TL, E.BTN_TR, E.BTN_SELECT, E.BTN_START)))
            self.axes = (E.ABS_X, E.ABS_Y, E.ABS_RX, E.ABS_RY)
            self.hats = E.ABS_HAT0X, E.ABS_HAT0Y

        def attach(self):
            if not self.input:
                self.input = UInput({
                    E.EV_KEY: list(self.keys.values()) + [E.BTN_MODE],
                    E.EV_ABS: [(axis, AbsInfo(0, -32768, 32767, 128, 0, 0)) for axis in self.axes]
                    + [(axis, AbsInfo(0, -1, 1, 0, 0, 0)) for axis in self.hats],
                }, name="Xbox 360 Controller", bustype=E.BUS_USB, vendor=0x045e, product=0x028e, version=0x0114)
            self.connected = True
            print("virtual pad connected through uinput", flush=True)

        def detach(self):
            if self.input:
                self.input.close()
                self.input = None
            self.connected = False

        def write(self, pressed):
            if not self.input:
                raise ValueError("Connect the controller in product settings first")
            if not isinstance(pressed, list) or any(item not in BUTTONS for item in pressed):
                raise ValueError("Invalid controller buttons")
            for name, code in self.keys.items():
                self.input.write(E.EV_KEY, code, int(name in pressed))
            for axis, value in zip(self.hats, (int("Right" in pressed) - int("Left" in pressed),
                                               int("Down" in pressed) - int("Up" in pressed))):
                self.input.write(E.EV_ABS, axis, value)
            self.input.syn()
            self.buttons = time.monotonic()

        def properties(self):
            return {"Alias": "QEMU Test Gamepad", "Address": "02:00:00:00:00:01",
                    "UUIDs": dbus.Array(["00001124-0000-1000-8000-00805f9b34fb"], signature="s"),
                    "Paired": self.paired, "Connected": self.connected, "Trusted": self.trusted}

    pad = Pad()
    DBusGMainLoop(set_as_default=True)
    bus = dbus.bus.BusConnection(f"unix:path={ROOT / 'bus'}")
    owner = dbus.service.BusName("org.bluez", bus, do_not_queue=True)

    class ObjectManager(dbus.service.Object):
        @dbus.service.method(MANAGER, out_signature="a{oa{sa{sv}}}")
        def GetManagedObjects(self):
            objects = {ADAPTER_PATH: {ADAPTER: {"Powered": pad.powered, "Discovering": pad.discovering}}}
            if pad.present and (pad.discovering or pad.paired):
                objects[DEVICE_PATH] = {DEVICE: pad.properties()}
            return objects

    class Adapter(dbus.service.Object):
        @dbus.service.method(ADAPTER)
        def StartDiscovery(self):
            pad.discovering = True
            print("virtual BlueZ discovery started", flush=True)

        @dbus.service.method(ADAPTER)
        def StopDiscovery(self):
            pad.discovering = False

        @dbus.service.method(PROPS, in_signature="ssv")
        def Set(self, interface, prop, value):
            if interface != ADAPTER or prop != "Powered":
                raise Failed("Unknown adapter property")
            pad.powered = bool(value)

    class AgentManager(dbus.service.Object):
        @dbus.service.method("org.bluez.AgentManager1", in_signature="os", sender_keyword="sender")
        def RegisterAgent(self, path, capability, sender=None):
            self.agent = sender, path
            if capability != "NoInputNoOutput":
                raise Failed("Unexpected pairing capability")

    class Device(dbus.service.Object):
        @dbus.service.method(DEVICE, sender_keyword="sender")
        def Pair(self, sender=None):
            if not pad.present or pad.pair_failure:
                print("virtual BlueZ pairing rejected", flush=True)
                raise Failed("Simulated pairing failure")
            if agent.agent and agent.agent[0] == sender:
                bus.call_blocking(sender, agent.agent[1], "org.bluez.Agent1",
                                  "RequestAuthorization", "o", (DEVICE_PATH,), timeout=2)
            pad.paired = True
            print("virtual BlueZ pairing succeeded", flush=True)

        @dbus.service.method(DEVICE)
        def Connect(self):
            if not pad.present or not pad.paired:
                raise Failed("Test pad is absent or unpaired")
            pad.attach()

        @dbus.service.method(DEVICE)
        def Disconnect(self):
            pad.detach()
            print("virtual pad disconnected", flush=True)

        @dbus.service.method(PROPS, in_signature="ss", out_signature="v")
        def Get(self, interface, prop):
            if interface != DEVICE or prop not in pad.properties():
                raise Failed("Unknown controller property")
            return pad.properties()[prop]

        @dbus.service.method(PROPS, in_signature="ssv")
        def Set(self, interface, prop, value):
            if interface != DEVICE or prop != "Trusted":
                raise Failed("Unknown controller property")
            pad.trusted = bool(value)

    objects = ObjectManager(owner, "/"), Adapter(owner, ADAPTER_PATH), Device(owner, DEVICE_PATH)
    agent = AgentManager(owner, "/org/bluez")
    agent.agent = None

    def release():
        if pad.input and time.monotonic() - pad.buttons > 2:
            pad.write([])
        return True

    def control(listener, _):
        with listener.accept()[0] as client:
            client.settimeout(4)
            try:
                with client.makefile("rb") as message:
                    payload = json.loads(message.readline(4096))
                    action = payload.get("action")
                    if action == "attach":
                        pad.present = True
                    elif action == "remove":
                        pad.detach()
                        pad.present = pad.paired = pad.trusted = False
                    elif action == "drop":
                        pad.detach()
                    elif action == "pair-failure":
                        pad.pair_failure = bool(payload.get("enabled"))
                    elif action == "buttons":
                        pad.write(payload.get("pressed"))
                    elif action in ("insert", "eject"):
                        kind = payload.get("kind")
                        if action == "insert":
                            if kind not in ("nes", "sfc", "unknown"):
                                raise ValueError("Invalid cartridge type")
                            raw = message.read(4 * 1024 * 1024 + 513)
                            if not raw or len(raw) > 4 * 1024 * 1024 + 512:
                                raise ValueError("Invalid fixture length")
                        for path in DEVICES.glob("inserted.*"):
                            path.unlink()
                        if action == "insert":
                            temporary = DEVICES / "staging"
                            temporary.write_bytes(raw)
                            temporary.chmod(0o644)
                            temporary.replace(DEVICES / f"inserted.{kind}")
                    elif action == "reader-fault":
                        fault = payload.get("fault")
                        if fault not in ("", "corrupt", "image-crc", "timeout", "remove-during-read"):
                            raise ValueError("Invalid cartridge fault")
                        (DEVICES / "reader-fault").write_text(fault)
                    else:
                        raise ValueError("Unknown virtual peripheral operation")
                    reply = {"ok": True}
            except (OSError, ValueError, TypeError) as error:
                reply = {"error": str(error)}
            with contextlib.suppress(OSError):
                client.sendall(json.dumps(reply).encode() + b"\n")
        return True

    GLib.timeout_add(250, release)
    SOCKET.unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(SOCKET))
        SOCKET.chmod(0o600)
        listener.listen(4)
        GLib.io_add_watch(listener.fileno(), GLib.PRIORITY_DEFAULT, GLib.IO_IN, lambda _, event: control(listener, event))
        GLib.MainLoop().run()
    del objects


def main():
    if sys.argv[1:] == ["ctl"]:
        return send_cli()
    DEVICES.mkdir(mode=0o755, exist_ok=True)
    (ROOT / "bus").unlink(missing_ok=True)
    daemon = subprocess.Popen(["/usr/bin/dbus-daemon", "--nofork", "--print-address=1",
                               "--config-file=/usr/lib/retro-console/virtual-bus.conf"],
                              stdout=subprocess.PIPE)
    try:
        if not daemon.stdout.readline():
            raise RuntimeError("Could not start virtual BlueZ D-Bus")
        run()
    finally:
        daemon.terminate()
        daemon.wait()
    return 0


if __name__ == "__main__":
    sys.exit(main())
