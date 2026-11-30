"""Loopback dashboard and opt-in, viewing-only LAN receiver."""

import argparse
import fcntl
import functools
import hmac
import ipaddress
import json
import os
import secrets
import signal
import socket
import subprocess
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from runtime import BUTTONS, MAX_ROM, PRIVATE_NETWORKS, ROOT, Dashboard, rom_name

ASSETS = Path(__file__).resolve().parent
FILES = {
    "/": ("index.html", "text/html"),
    "/dashboard.js": ("dashboard.js", "text/javascript"),
    "/input.js": ("input.js", "text/javascript"),
    "/watch": ("watch.html", "text/html"),
    "/watch.js": ("watch.js", "text/javascript"),
    "/media.js": ("media.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
}
VIEWER_FILES = {"/watch", "/watch.js", "/media.js", "/style.css"}
DEVICES = {"Keyboard", "Standard gamepad", "SDL gamepad", "Virtual pad"}


class Server(ThreadingHTTPServer):
    request_queue_size = 32
    allow_reuse_address = True

    def __init__(self, address, backend, admin=False):
        self.backend = backend
        self.admin = admin
        self.slots = threading.BoundedSemaphore(32)
        super().__init__(address, Handler)
        host, port = self.server_address
        self.authority = f"{host}:{port}"
        self.url = f"http://{self.authority}"

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(8)
        connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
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
    protocol_version = "HTTP/1.0"

    def log_message(self, *_):
        # Viewer capabilities are never included in access logs.
        pass

    @property
    def app(self):
        return self.server.backend

    def headers_for(self, code, content_type, length=None):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self'; script-src 'self'; "
                         "frame-ancestors 'self'; object-src 'none'; base-uri 'none'")
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.end_headers()

    def send_json(self, code, value):
        body = json.dumps(value).encode()
        self.headers_for(code, "application/json", len(body))
        self.wfile.write(body)

    def valid_host(self):
        origin = self.headers.get("Origin")
        return (self.headers.get("Host") == self.server.authority
                and origin in (None, self.server.url)
                and self.headers.get("Sec-Fetch-Site") in (None, "same-origin", "none"))

    def authorized(self, token):
        supplied = self.headers.get("Authorization", "").encode("latin-1")
        return hmac.compare_digest(supplied, f"Bearer {token}".encode())

    def dispatch(self, action):
        try:
            if not self.valid_host():
                self.send_json(403, {"error": "Unexpected request origin"})
                return
            action(urlsplit(self.path).path)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except TimeoutError:
            self.close_connection = True

    def do_GET(self):
        self.dispatch(self.get)

    def get(self, path):
        if path == "/api/feed":
            self.feed()
        elif not self.server.admin and path == "/":
            self.send_response(303)
            self.send_header("Location", "/watch")
            self.end_headers()
        elif path in FILES and (self.server.admin or path in VIEWER_FILES):
            name, mime = FILES[path]
            body = (ASSETS / name).read_bytes()
            self.headers_for(200, f"{mime}; charset=utf-8", len(body))
            self.wfile.write(body)
        elif self.server.admin and path == "/api/session":
            self.send_json(200, {"token": self.app.admin_token})
        elif self.server.admin and path == "/api/state" and self.authorized(self.app.admin_token):
            self.send_json(200, self.app.state())
        else:
            self.send_json(404, {"error": "Page not found"})

    def feed(self):
        app = self.app
        local = self.server.admin and self.authorized(app.admin_token)
        with app.changed:
            if not local and (not app.streaming or not self.authorized(app.viewer_token)):
                self.send_json(403, {"error": "The sharing stream is off or the viewing link expired"})
                return
            if not local and not self.server.admin and self.server is not app.lan:
                self.send_json(403, {"error": "LAN sharing is off"})
                return
            if not local and app.clients >= 8:
                self.send_json(503, {"error": "Too many stream receivers"})
                return
            generation = app.generation
            last_frame = None
            if not local:
                app.clients += 1
                app.log("LAN viewer connected" if not self.server.admin else "Local viewer connected")
        try:
            self.headers_for(200, "application/octet-stream")
            while not app.closing.is_set():
                with app.changed:
                    if generation != app.generation:
                        break
                    if not local and (not app.streaming or not self.authorized(app.viewer_token)
                                      or (not self.server.admin and self.server is not app.lan)):
                        break
                    latest = app.latest
                    if latest and latest[0] != last_frame:
                        last_frame, packet, _ = latest
                    elif app.changed.wait(1):
                        continue
                    else:
                        packet = bytes(4)  # heartbeat when a game is stopped
                self.wfile.write(packet)
                if not local and len(packet) > 4:
                    with app.changed:
                        app.stream_counts.append((time.monotonic(), len(packet)))
        finally:
            if not local:
                with app.changed:
                    app.clients -= 1
                    app.log("Viewer disconnected")

    def do_POST(self):
        self.dispatch(self.post)

    def read_body(self, maximum):
        raw_length = self.headers.get("Content-Length", "")
        if self.headers.get("Transfer-Encoding") or not raw_length.isascii() or not raw_length.isdecimal():
            raise ValueError("A valid Content-Length is required")
        if len(raw_length) > 10 or int(raw_length) > maximum:
            raise OverflowError("Upload exceeds the 4 MiB + 512 byte limit" if maximum == MAX_ROM
                                else "Request body is too large")
        length = int(raw_length)
        data = self.rfile.read(length)
        if len(data) != length:
            raise ValueError("Incomplete request")
        return data

    def post(self, path):
        if not self.server.admin or not self.authorized(self.app.admin_token):
            self.send_json(403, {"error": "Dashboard session required"})
            return
        try:
            if path in ("/api/library", "/api/cartridge"):
                self.upload(path.rsplit("/", 1)[-1])
            elif path == "/api/action":
                payload = json.loads(self.read_body(4096))
                self.action(payload)
            elif path == "/api/input":
                payload = json.loads(self.read_body(4096))
                self.input(payload)
            else:
                self.send_json(404, {"error": "Page not found"})
                return
        except (ValueError, TypeError, OSError, OverflowError) as exc:
            error = str(exc)
            if path != "/api/input":
                self.app.report(error)
            self.send_json(413 if isinstance(exc, OverflowError) else 400, {"error": error})
        else:
            self.send_json(202, {"accepted": True})

    def upload(self, source):
        name = rom_name(unquote(self.headers.get("X-ROM-Name", ""), errors="strict"))
        if self.headers.get("Content-Type") != "application/octet-stream":
            raise ValueError("Expected a binary ROM upload")
        data = self.read_body(MAX_ROM)
        if not data:
            raise ValueError("ROM is empty")
        label = "Import ROM" if source == "library" else "Insert cartridge"
        self.app.submit(label, functools.partial(self.app.upload, source, name, data))

    def input(self, payload):
        if not isinstance(payload, dict):
            raise ValueError("Invalid controller state")
        mask, devices = payload.get("mask"), payload.get("devices")
        if type(mask) is not int or not 0 <= mask < 1 << len(BUTTONS):
            raise ValueError("Invalid controller mask")
        if not isinstance(devices, list) or any(not isinstance(s, str) or s not in DEVICES for s in devices):
            raise ValueError("Invalid input source")
        if len(devices) > len(DEVICES) or (mask and not devices):
            raise ValueError("Invalid input source count")
        self.app.set_input(mask, tuple(dict.fromkeys(devices)))

    def action(self, payload):
        if not isinstance(payload, dict) or not isinstance(payload.get("action"), str):
            raise ValueError("Invalid dashboard action")
        app = self.app
        action = payload["action"]
        operations = {
            "boot": ("Boot VM", app.boot),
            "shutdown": ("Shut down VM", app.shutdown),
            "restart": ("Restart VM", app.restart),
            "stop": ("Stop game", app.stop),
            "reset": ("Reset game", app.reset),
            "eject": ("Eject cartridge", app.eject),
            "play-cartridge": ("Launch cartridge", functools.partial(app.launch, "cartridge")),
            "stream-start": ("Start sharing", functools.partial(self.stream, True)),
            "stream-stop": ("Stop sharing", functools.partial(self.stream, False)),
            "lan-on": ("Enable LAN access", functools.partial(self.enable_lan, payload)),
            "lan-off": ("Disable LAN access", self.disable_lan),
        }
        if action == "play-library":
            name = rom_name(payload.get("name"))
            app.submit("Launch digital ROM", functools.partial(app.launch, "library", name))
        elif action == "clear-log":
            with app.changed:
                app.events.clear()
                app.error = None
        elif action in operations:
            app.submit(*operations[action])
        else:
            raise ValueError("Unknown dashboard action")

    def stream(self, enabled):
        app = self.app
        if enabled:
            app.require_guest()
        else:
            self.disable_lan()
        with app.changed:
            app.streaming = enabled
            app.stream_counts.clear()
            if not enabled:
                app.viewer_token = secrets.token_urlsafe(24)
            app.log("Sharing stream started" if enabled else "Sharing stream stopped")
            app.changed.notify_all()

    def enable_lan(self, payload):
        raw_address, port = payload.get("address"), payload.get("port")
        try:
            address = ipaddress.IPv4Address(raw_address)
        except (ipaddress.AddressValueError, TypeError) as exc:
            raise ValueError("Enter this host's private IPv4 address") from exc
        if not isinstance(raw_address, str) or not any(address in network for network in PRIVATE_NETWORKS):
            raise ValueError("LAN access requires an RFC 1918 private IPv4 address")
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError("Enter a LAN port between 1024 and 65535")
        app = self.app
        with app.changed:
            if app.lan or not app.streaming:
                raise ValueError("Start the local stream before enabling LAN access, or disable the existing listener")
        lan = Server((str(address), port), app)
        threading.Thread(target=lan.serve_forever, daemon=True).start()
        with app.changed:
            app.lan = lan
            app.log(f"LAN receiver listening at {lan.url}")

    def disable_lan(self):
        app = self.app
        with app.changed:
            lan, app.lan = app.lan, None
            if lan:
                app.log("LAN receiver disabled")
                app.changed.notify_all()
        if lan:
            lan.shutdown()
            lan.server_close()


def port(value):
    number = int(value)
    if not 1024 <= number <= 65535:
        raise argparse.ArgumentTypeError("port must be between 1024 and 65535")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=port, default=8765)
    parser.add_argument("--ssh-port", type=port, default=os.environ.get("SSH_PORT", "2222"))
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    directory = ROOT / ".dev/dashboard"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.exit(1, "A dashboard already owns this worktree. Stop it before relaunching.\n")
        app = Dashboard(directory, args.ssh_port)
        try:
            with Server(("127.0.0.1", args.port), app, admin=True) as server:
                print(f"Retro Console dashboard: {server.url}", flush=True)
                if not args.no_browser:
                    webbrowser.open(server.url)
                exiting = threading.Event()
                signal.signal(signal.SIGTERM, lambda *_: exiting.set())
                server.timeout = .5
                while not exiting.is_set():
                    server.handle_request()
        except KeyboardInterrupt:
            pass
        finally:
            try:
                app.close()
            except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                parser.exit(1, f"VM shutdown could not complete: {exc}\n")


if __name__ == "__main__":
    main()
