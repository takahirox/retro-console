"""Product device actions. Privileged operations use a fixed sudo allowlist."""

import json
import subprocess
import threading
import time
from pathlib import Path

from cartridge import Reader, Spi, Virtual

BLUEZ = "org.bluez"
ADAPTER = BLUEZ + ".Adapter1"
DEVICE = BLUEZ + ".Device1"
PROPERTIES = "org.freedesktop.DBus.Properties"
OBJECTS = "org.freedesktop.DBus.ObjectManager"


class Bluetooth:
    def __init__(self, address):
        self.address = address
        self.bus = None
        self.loop = None
        self.bluez_owner = None
        self.pairing = None
        self.last = None
        self.scan_until = 0

    def connect_bus(self):
        import dbus
        import dbus.service
        from dbus.mainloop.glib import DBusGMainLoop
        from gi.repository import GLib

        self.dbus = dbus
        if self.bus is None or not self.bus.get_is_connected():
            if self.loop:
                self.loop.quit()
            mainloop = DBusGMainLoop()
            self.bus = (dbus.bus.BusConnection(self.address, mainloop=mainloop)
                        if self.address else dbus.SystemBus(private=True, mainloop=mainloop))
            self.loop = GLib.MainLoop()
            threading.Thread(target=self.loop.run, daemon=True).start()

            class Rejected(dbus.DBusException):
                _dbus_error_name = "org.bluez.Error.Rejected"

            bluetooth = self

            class Agent(dbus.service.Object):
                @dbus.service.method("org.bluez.Agent1")
                def Release(self):
                    bluetooth.bluez_owner = None

                @dbus.service.method("org.bluez.Agent1")
                def Cancel(self):
                    pass

                @dbus.service.method("org.bluez.Agent1", in_signature="o")
                def RequestAuthorization(self, path):
                    if str(path) != bluetooth.pairing:
                        raise Rejected("Select the controller on the console first")

                @dbus.service.method("org.bluez.Agent1", in_signature="os")
                def AuthorizeService(self, path, uuid):
                    if str(path) not in (bluetooth.pairing, bluetooth.last) or uuid not in (
                        "00001124-0000-1000-8000-00805f9b34fb",
                        "00001812-0000-1000-8000-00805f9b34fb",
                    ):
                        raise Rejected("Only selected HID controllers are supported")

            self.agent = Agent(self.bus, "/retro/console/agent")
        return self.bus

    def iface(self, path, interface):
        bus = self.connect_bus()
        return self.dbus.Interface(bus.get_object(BLUEZ, path, introspect=False), interface)

    def objects(self):
        return self.iface("/", OBJECTS).GetManagedObjects(timeout=2)

    def status(self):
        try:
            objects = self.objects()
            adapters = [(path, value[ADAPTER]) for path, value in objects.items() if ADAPTER in value]
            if self.scan_until and time.monotonic() >= self.scan_until:
                self.scan_until = 0
                if adapters:
                    self.iface(adapters[0][0], ADAPTER).StopDiscovery(timeout=2)
            devices = []
            for path, value in objects.items():
                if DEVICE not in value:
                    continue
                fields = value[DEVICE]
                # HID UUIDs may be unavailable until pairing. Joystick/gamepad CoD
                # and HID LE appearances also identify candidates during discovery.
                uuids = {str(uuid).lower() for uuid in fields.get("UUIDs", [])}
                appearance = int(fields.get("Appearance", 0))
                device_class = int(fields.get("Class", 0))
                if not (uuids & {"00001124-0000-1000-8000-00805f9b34fb",
                                 "00001812-0000-1000-8000-00805f9b34fb"}
                        or appearance in (0x3c3, 0x3c4)
                        or device_class & 0x1f3f in (0x0504, 0x0508)):
                    continue
                devices.append({
                    "path": str(path), "name": str(fields.get("Alias", fields.get("Address", path))),
                    "paired": bool(fields.get("Paired")), "connected": bool(fields.get("Connected")),
                })
            return {"available": bool(adapters), "discovering": any(bool(fields.get("Discovering"))
                    for _, fields in adapters), "devices": sorted(devices, key=lambda dev: dev["path"])}
        except Exception as error:
            return {"available": False, "discovering": False, "devices": [], "error": str(error)}

    def action(self, action, selected=None):
        try:
            self._action(action, selected)
        except Exception as error:
            raise ValueError(f"Bluetooth: {error}") from error

    def _action(self, action, selected):
        if action == "discover":
            objects = self.objects()
            path = next((path for path, value in objects.items() if ADAPTER in value), None)
            if path is None:
                raise ValueError("No BlueZ adapter is available")
            self.iface(path, PROPERTIES).Set(ADAPTER, "Powered", self.dbus.Boolean(True), timeout=5)
            if not self.scan_until:
                self.iface(path, ADAPTER).StartDiscovery(timeout=5)
            self.scan_until = time.monotonic() + 30
            return
        devices = self.status()["devices"]
        path = selected or self.last
        match action:
            case "pair-next":
                device = next((dev for dev in devices if not dev["paired"]), None)
            case "disconnect":
                device = next((dev for dev in devices if dev["path"] == path and dev["connected"]),
                              next((dev for dev in devices if dev["connected"]), None) if not selected else None)
            case "reconnect":
                device = next((dev for dev in devices if dev["path"] == path and dev["paired"]),
                              next((dev for dev in devices if dev["paired"]), None) if not selected else None)
            case "pair":
                device = next((dev for dev in devices if dev["path"] == selected), None)
        if not device:
            raise ValueError("No matching controller")
        path = device["path"]
        proxy = self.iface(path, DEVICE)
        if action == "disconnect":
            proxy.Disconnect(timeout=6)
            return
        if action in ("pair", "pair-next"):
            owner = self.bus.get_name_owner(BLUEZ)
            if owner != self.bluez_owner:
                manager = self.iface("/org/bluez", BLUEZ + ".AgentManager1")
                manager.RegisterAgent("/retro/console/agent", "NoInputNoOutput", timeout=5)
                self.bluez_owner = owner
            self.pairing = path
            try:
                if not device["paired"]:
                    finished = threading.Event()
                    errors = []
                    def pairing_failed(error):
                        errors.append(error)
                        finished.set()
                    proxy.Pair(timeout=20, reply_handler=finished.set, error_handler=pairing_failed)
                    if not finished.wait(21):
                        raise TimeoutError("Bluetooth pairing did not complete")
                    if errors:
                        raise errors[0]
                self.iface(path, PROPERTIES).Set(DEVICE, "Trusted", self.dbus.Boolean(True), timeout=5)
            finally:
                self.pairing = None
        self.last = path
        if not self.iface(path, PROPERTIES).Get(DEVICE, "Connected", timeout=3):
            proxy.Connect(timeout=10)

    def close(self):
        if self.loop:
            self.loop.quit()


class Devices:
    def __init__(self, path, launch):
        self.config = json.loads(path.read_text()) if path.exists() else {}
        self.bluetooth = Bluetooth(self.config.get("bluez_bus"))
        self.launch = launch
        reader = self.config.get("reader", {})
        transport = {"virtual": Virtual, "spi": Spi}.get(reader.get("backend"))
        self.transport = transport(reader["path"]) if transport else None
        self.activities = threading.Lock()
        self.bt = {"available": False, "discovering": False, "devices": []}
        self.ap = {}
        self.ap_activation = None
        self.ap_password = None
        self.reader = {"state": "idle"}
        self.message = None
        self.ap_at = 0

    def report(self, message):
        self.message = message
        print(message, flush=True)

    def state(self):
        return {"bluetooth": self.bt, "network": self.ap, "reader": self.reader, "message": self.message,
                "update": self.update_status(),
                "profile": self.config.get("profile", "development")}

    @staticmethod
    def update_status():
        try:
            return Path("/run/retro-update-status/status").read_text()
        except OSError:
            return ""

    def display(self):
        if self.activities.acquire(blocking=False):
            try:
                self.bt = self.bluetooth.status()
                if self.config.get("ap") and time.monotonic() >= self.ap_at:
                    self.ap_at = time.monotonic() + 3
                    try:
                        state = self.platform("ap-status")
                        # Read the key once per NetworkManager activation.
                        if state["active"] and (self.ap_password is None
                                                or state["activation"] != self.ap_activation):
                            state = self.platform("ap-local-status")
                        self.set_ap_state(state)
                    except ValueError as error:
                        self.set_ap_state({"active": False, "error": str(error)})
            finally:
                self.activities.release()
        bt = "Bluetooth " + ("discovering" if self.bt["discovering"] else
                              "ready" if self.bt["available"] else "unavailable")
        ap = f"Access point {self.ap.get('ssid', '')}: " + (
            f"on ({self.ap.get('address')})" if self.ap.get("active") else "off")
        item = self.reader
        reader = "Cartridge: " + item["state"]
        if item["state"] == "reading":
            reader += f" {item['read']} / {item.get('total', '?')} bytes"
        update = self.update_status()
        # Leave 63 columns for the key in the local settings line.
        password = [f"WPA2 key {self.ap_password}"] if self.ap.get("active") and self.ap_password else []
        pending = ["Saved Wi-Fi settings apply on the next AP start"] if self.ap.get("pending") else []
        return [bt, ap, *password, *pending, reader, *([update] if update else [])] + [
            f"{'Connected' if item['connected'] else 'Paired' if item['paired'] else 'Found'}: {item['name']}"
            for item in self.bt["devices"][:3]
        ] + ([self.message[:140]] if self.message else [])

    def set_ap_state(self, state):
        activation = state.pop("activation", None)
        password = state.pop("password", None)
        if password is not None or not state["active"] or activation != self.ap_activation:
            self.ap_password = password
        self.ap_activation = activation
        self.ap = state

    def platform(self, command, payload=None):
        program = ["/usr/lib/retro-console/platform_control.py", command]
        if command != "ap-status":
            program[:0] = ["/usr/bin/sudo", "-n"]
        result = subprocess.run(
            program,
            input=json.dumps(payload or {}), text=True, capture_output=True, timeout=45,
        )
        if result.returncode:
            raise ValueError(result.stderr.strip()[:240] or f"{command} failed")
        return json.loads(result.stdout)

    def action(self, action, payload, *, local=False):
        if not isinstance(action, str):
            raise ValueError("Missing device action")
        if not self.activities.acquire(timeout=3):
            raise ValueError("A device operation is in progress")
        try:
            self._action(action, payload, local)
        except (OSError, subprocess.TimeoutExpired, ValueError) as error:
            self.report(str(error))
            raise ValueError(str(error)) from error
        finally:
            self.activities.release()

    def _action(self, action, payload, local):
        if action in ("discover", "pair", "pair-next", "disconnect", "reconnect"):
            self.bluetooth.action(action, payload.get("path"))
            self.bt = self.bluetooth.status()
            self.report(f"Bluetooth {action} completed")
        elif action in ("access-point", "ap-start", "ap-stop", "ap-configure"):
            if not self.config.get("ap"):
                raise ValueError("Access point is not configured")
            if action == "access-point":
                if not local:
                    raise ValueError("Use the local launcher to toggle the access point")
                action = "ap-local"
            state = self.platform(action, payload if action == "ap-configure" else None)
            self.ap_at = 0
            self.set_ap_state(state)
            self.report(f"Access point {'active' if self.ap['active'] else 'stopped'}")
        elif action == "cartridge":
            self.read_cartridge()
        elif action in ("shutdown", "reboot", "update") and local:
            self.platform(action)
        else:
            raise ValueError("Unknown or local-only operation")

    def read_cartridge(self):
        if not self.transport:
            raise ValueError("Cartridge reader is not configured")
        self.reader = {"state": "reading", "read": 0}
        try:
            with self.transport as adapter:
                def progress(count, total):
                    self.reader = {"state": "reading", "read": count, "total": total}
                name, data = Reader(adapter).read(progress)
            self.launch(name, data)
            self.reader = {"state": "loaded", "name": name, "read": len(data)}
            self.report(f"Loaded {name} through cartridge protocol")
        except (ValueError, OSError, RuntimeError) as error:
            self.reader = {"state": "error", "error": str(error)}
            raise

    def close(self):
        self.bluetooth.close()
