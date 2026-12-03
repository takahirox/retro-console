"""Loopback-only VM and test peripheral dashboard."""

import argparse
import hmac
import json
import os
import secrets
import signal
import socket
import subprocess
import threading
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

from display import Bridge, VNC_SOCKET
from preview import Preview
from qmp import Monitor, ROOT

FILES = {
    "/": ("index.html", "text/html"), "/dashboard.js": ("dashboard.js", "text/javascript"),
    "/input.js": ("input.js", "text/javascript"), "/style.css": ("style.css", "text/css"),
    "/tv.js": ("tv.js", "text/javascript"),
}
NOVNC = ROOT / ".dev/dashboard/noVNC-1.6.0"
VM = ROOT / "scripts/vm"
MAX_ROM = 4 * 1024 * 1024 + 512
BUTTONS = ("South", "East", "West", "North", "L", "R", "Select", "Start",
           "Up", "Down", "Left", "Right")
OPERATIONS = {
    "attach", "remove", "drop", "pair-failure", "reader-fault", "eject", "buttons",
}


class Dashboard:
    def __init__(self, port, update_image):
        self.token = secrets.token_urlsafe(24)
        self.process = None
        self.lock = threading.Lock()
        self.product = f"http://127.0.0.1:{port}"
        self.update_image = update_image
        self.log = ROOT / ".dev/vm/dashboard-vm.log"

    def exec(self, command, *, data=None, timeout=8):
        result = subprocess.run([VM, *command], input=data, capture_output=True, timeout=timeout)
        if result.returncode:
            message = result.stderr or result.stdout
            raise ValueError(message.decode(errors="replace").strip()[-300:] or "Guest operation failed")
        return result.stdout

    def status(self):
        try:
            with Monitor() as monitor:
                result = {"vm": monitor.call("query-status")["status"], "display": False}
                try:
                    vnc = monitor.call("query-vnc")
                    result["display"] = (vnc.get("family") == "unix"
                                         and vnc.get("service") == VNC_SOCKET
                                         and Path(VNC_SOCKET).is_socket())
                except ValueError:
                    pass
                return result
        except (OSError, ValueError):
            with self.lock:
                code = self.process.poll() if self.process else 0
                if code is None:
                    return {"vm": "starting", "display": False}
                result = {"vm": "off", "display": False}
                if code:
                    with self.log.open("rb") as log:
                        log.seek(max(0, self.log.stat().st_size - 400))
                        result["boot_error"] = log.read().decode(errors="replace").strip()
                return result

    def boot(self):
        with self.lock:
            if self.process and self.process.poll() is None:
                return
            try:
                with Monitor():
                    return
            except (OSError, ValueError):
                pass
            if not (self.log.parent / "guest.qcow2").is_file():
                raise ValueError("Run scripts/vm setup first")
            with self.log.open("wb") as output:
                self.process = subprocess.Popen([VM, "boot", "--browser-display"], stdin=subprocess.DEVNULL,
                    stdout=output, stderr=subprocess.STDOUT, start_new_session=True)

    def power(self):
        with Monitor() as monitor:
            monitor.call("system_powerdown")

    def device(self, payload, cartridge=b""):
        data = json.dumps(payload).encode() + b"\n" + cartridge
        return self.exec(["device"], data=data)

    def guest(self, token):
        req = urllib.request.Request(self.product + "/api/state", headers={"Authorization": "Bearer " + token})
        try:
            with urllib.request.urlopen(req, timeout=3) as response:
                result = json.load(response)
                result.pop("viewer", None)
                return result
        except urllib.error.HTTPError as error:
            raise ValueError(f"Guest product returned HTTP {error.code}") from error


class Server(ThreadingHTTPServer):
    request_queue_size = 16

    def __init__(self, address, app):
        self.app = app
        self.slots = threading.BoundedSemaphore(12)
        super().__init__(address, Handler)

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(5)
        return connection, address

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        super().process_request(request, address)

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    @property
    def app(self):
        return self.server.app

    def send_data(self, code, data, mime="application/json"):
        if mime == "application/json":
            data = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         f"default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; "
                         f"frame-src {self.app.preview}; img-src 'self' data:; "
                         f"connect-src 'self' {self.app.display_url}")
        self.end_headers()
        self.wfile.write(data)

    def dispatch(self, method):
        try:
            authority = f"127.0.0.1:{self.server.server_port}"
            if (self.headers.get("Host") != authority
                    or self.headers.get("Origin") not in (None, "http://" + authority)
                    or self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none")):
                self.send_data(403, {"error": "Use the loopback dashboard URL"})
                return
            if self.command == "GET" and self.path in FILES:
                name, mime = FILES[self.path]
                self.send_data(200, (ROOT / "dashboard" / name).read_bytes(), mime)
            elif self.command == "GET" and self.path.startswith("/novnc/"):
                parts = self.path.removeprefix("/novnc/").split("/")
                asset = NOVNC.joinpath(*parts)
                if (parts[0] in ("core", "vendor") and all(
                        part and part not in (".", "..") for part in parts)
                        and asset.suffix == ".js" and asset.is_file()):
                    self.send_data(200, asset.read_bytes(), "text/javascript")
                else:
                    self.send_data(404, {"error": "Unknown noVNC module"})
            elif self.command == "GET" and self.path == "/api/session":
                self.send_data(200, {"token": self.app.token, "preview": self.app.preview,
                                     "display": self.app.display_url})
            elif hmac.compare_digest(self.headers.get("Authorization", "").encode("latin-1"),
                                     ("Bearer " + self.app.token).encode()):
                method()
            else:
                self.send_data(403, {"error": "Dashboard session required"})
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            self.close_connection = True
        except (ValueError, TypeError, OSError, subprocess.TimeoutExpired) as error:
            self.send_data(400, {"error": str(error)})

    def do_GET(self):
        self.dispatch(self.get)

    def get(self):
        if self.path == "/api/state":
            result = self.app.status()
            if token := self.headers.get("X-Product-Token"):
                try:
                    result["product"] = self.app.guest(token)
                except (ValueError, OSError) as error:
                    result["product_error"] = str(error)
            self.send_data(200, result)
        elif self.path == "/api/logs":
            logs = self.app.exec(["ssh", "sudo journalctl -u retro-console -u retro-virtual -n 25 --no-pager -o cat"])
            self.send_data(200, {"logs": logs.decode(errors="replace")[-5000:]})
        else:
            self.send_data(404, {"error": "Unknown dashboard route"})

    def do_POST(self):
        self.dispatch(self.post)

    def body(self, maximum):
        size = int(self.headers.get("Content-Length", "-1"))
        if self.headers.get("Transfer-Encoding") or not 0 <= size <= maximum:
            raise ValueError("Invalid request size")
        data = self.rfile.read(size)
        if len(data) != size:
            raise ValueError("Incomplete request")
        return data

    def post(self):
        if self.path == "/api/cartridge":
            name = unquote(self.headers.get("X-ROM-Name", ""))
            kind = Path(name).suffix.lower().lstrip(".")
            self.app.device({"action": "insert", "kind": kind}, self.body(MAX_ROM))
        elif self.path == "/api/action":
            payload = json.loads(self.body(4096))
            action = payload.get("action") if isinstance(payload, dict) else None
            if action == "boot":
                self.app.boot()
            elif action == "power":
                self.app.power()
            elif action in OPERATIONS:
                self.app.device(payload)
            elif action == "service-restart":
                self.app.exec(["ssh", "sudo systemctl restart retro-console.service"], timeout=45)
            elif action in ("attach-update", "detach-update"):
                with self.app.lock, Monitor() as monitor:
                    if action == "attach-update":
                        if not self.app.update_image.is_file():
                            raise ValueError("Update image missing. Prepare .dev/update.img or set --update-image.")
                        monitor.attach_update(self.app.update_image)
                    else:
                        monitor.detach_update()
            else:
                raise ValueError("Unknown dashboard operation")
        elif self.path == "/api/input":
            mask = json.loads(self.body(4096)).get("mask")
            if type(mask) is not int or not 0 <= mask < 1 << len(BUTTONS):
                raise ValueError("Invalid controller events")
            self.app.device({"action": "buttons", "pressed": [
                name for index, name in enumerate(BUTTONS) if mask & (1 << index)
            ]})
        else:
            self.send_data(404, {"error": "Unknown dashboard route"})
            return
        self.send_data(200, {"ok": True})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--update-image", type=Path, default=Path(".dev/update.img"))
    args = parser.parse_args()
    os.chdir(ROOT)
    product_port = int(os.environ.get("PRODUCT_PORT", "8080"))
    app = Dashboard(product_port, args.update_image)
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    try:
        server = Server(("127.0.0.1", args.port), app)
    except OSError as error:
        parser.exit(1, f"Cannot listen on 127.0.0.1:{args.port}. {error}. Set a free --port.\n")
    with server:
        url = f"http://127.0.0.1:{server.server_port}"
        bridge = Bridge(url, app.token)
        with Preview(product_port, url) as preview, bridge.start() as display_url:
            app.preview = "http://" + preview.authority
            app.display_url = display_url
            print("Retro Console dashboard " + url, flush=True)
            signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
            if not args.no_browser:
                webbrowser.open(url)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
