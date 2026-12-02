"""Guest supervisor, local media encoder and authenticated product HTTP service."""

import argparse
import contextlib
import hmac
import json
import os
import queue
import re
import secrets
import selectors
import signal
import socket
import struct
import subprocess
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from devices import Devices

MAX_ROM = 4 * 1024 * 1024 + 512
FRAME_HEADER = struct.Struct(">HHIBf")
ASSETS = Path(__file__).resolve().parent / "web"
FILES = {
    "/": ("index.html", "text/html"),
    "/console.js": ("console.js", "text/javascript"),
    "/watch": ("watch.html", "text/html"),
    "/watch.js": ("watch.js", "text/javascript"),
    "/media.js": ("media.js", "text/javascript"),
    "/console.css": ("console.css", "text/css"),
    "/style.css": ("style.css", "text/css"),
}


def rom_name(name):
    if (not isinstance(name, str) or len(name.encode()) > 160
            or not re.fullmatch(r"[\w-][\w .()-]*\.(nes|sfc)", name, re.I)):
        raise ValueError("Use a plain .nes or .sfc filename")
    return name


def read_exact(pipe, length):
    data = pipe.read(length)
    if len(data) != length:
        raise EOFError("SDL console exited")
    return data


class Console:
    def __init__(self, args):
        self.changed = threading.Condition()
        self.ready = threading.Event()
        self.closed = threading.Event()
        self.stopping = threading.Event()
        self.writing = threading.Lock()
        self.requesting = threading.Lock()
        self.media_lock = threading.Lock()
        self.media_enabled = False
        self.reply = queue.Queue(maxsize=1)
        self.local_actions = queue.Queue(maxsize=8)
        self.latest = None
        self.sequence = self.generation = self.viewers = 0
        self.metrics = {}
        self.version = None
        release = Path(args.engine).parent / "release.json"
        self.release = json.loads(release.read_text()) if release.is_file() else None
        self.sharing = args.share
        self.admin = args.admin_token or secrets.token_urlsafe(24)
        self.viewer = secrets.token_urlsafe(24)
        self.devices = Devices(args.config, self.cartridge)
        self.engine = subprocess.Popen(
            [args.engine, "--product", str(args.data)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        )
        os.set_blocking(self.engine.stdin.fileno(), False)
        threading.Thread(target=self.receive, daemon=True).start()
        threading.Thread(target=self.device_loop, daemon=True).start()
        threading.Thread(target=self.local_controls, daemon=True).start()

    def send(self, kind, value=b"", timeout=5):
        packet = memoryview(struct.pack(">cI", kind, len(value)) + value)
        deadline = time.monotonic() + timeout
        with self.writing, selectors.DefaultSelector() as selector:
            fd = self.engine.stdin.fileno()
            selector.register(fd, selectors.EVENT_WRITE)
            while packet:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    self.engine.kill()  # A partial frame cannot be retried on this pipe.
                    raise TimeoutError("SDL command timed out")
                try:
                    packet = packet[os.write(fd, packet):]
                except BlockingIOError:
                    continue

    def request(self, kind, value=b""):
        with self.requesting:
            if self.closed.is_set() or self.stopping.is_set():
                raise RuntimeError("SDL console is offline")
            self.send(kind, value)
            try:
                response, data = self.reply.get(timeout=10)
            except queue.Empty as exc:
                self.engine.kill()
                raise TimeoutError("SDL console did not respond") from exc
            if response == b"E":
                raise ValueError(data.decode(errors="replace"))
            return data

    def upload(self, kind, name, data):
        name = rom_name(name).encode()
        self.request(kind, bytes([len(name)]) + name + data)

    def cartridge(self, name, data):
        self.upload(b"C", name, data)

    def receive(self):
        try:
            with self.engine.stdout as pipe:
                while True:
                    length, = struct.unpack(">I", read_exact(pipe, 4))
                    if not 1 <= length <= 2 * 1024 * 1024:
                        raise ValueError("Invalid SDL message length")
                    packet = read_exact(pipe, length)
                    self.message(packet[:1], packet[1:])
        except (EOFError, OSError, ValueError, struct.error) as error:
            if not self.stopping.is_set():
                print(error, flush=True)
        finally:
            self.closed.set()
            self.ready.set()
            with contextlib.suppress(queue.Full):
                self.reply.put_nowait((b"E", b"SDL console exited"))
            with self.changed:
                self.changed.notify_all()

    def message(self, kind, data):
        if kind == b"H":
            self.version = self.release["version"] if self.release else data.decode()
            self.ready.set()
        elif kind in (b"A", b"E", b"T"):
            self.reply.put_nowait((kind, data))
        elif kind == b"D":
            with contextlib.suppress(queue.Full):
                self.local_actions.put_nowait(data.decode())
        elif kind == b"K":
            with self.changed:
                self.generation += 1
                self.latest = None
                self.changed.notify_all()
        elif kind == b"F":
            with self.changed:
                if not self.sharing or not self.viewers:
                    return
                generation = self.generation
            width, height, _, _, _ = FRAME_HEADER.unpack_from(data)
            end = FRAME_HEADER.size + width * height * 4
            pixels = zlib.compress(data[FRAME_HEADER.size:end], 1)
            payload = data[:FRAME_HEADER.size] + struct.pack(">I", len(pixels)) + pixels + data[end:]
            with self.changed:
                if generation == self.generation:
                    self.sequence += 1
                    self.latest = self.sequence, struct.pack(">I", len(payload)) + payload
                    self.changed.notify_all()
        elif kind == b"M":
            busy, total, used, capacity = data.decode().split()
            self.metrics = dict(zip(("busy_ticks", "total_ticks", "used_kib", "total_kib"),
                                    (None if field == "-" else int(field)
                                     for field in (busy, total, used, capacity))))

    def set_sharing(self, enabled):
        with self.changed:
            if self.sharing != enabled:
                self.sharing = enabled
                self.viewer = secrets.token_urlsafe(24)
                self.generation += 1
                self.latest = None
                self.changed.notify_all()
        self.sync_media()

    def sync_media(self):
        with self.media_lock:
            with self.changed:
                enabled = self.sharing and self.viewers > 0
            if enabled != self.media_enabled and not self.closed.is_set() and not self.stopping.is_set():
                self.send(b"J", bytes([enabled]))
                self.media_enabled = enabled

    def local_controls(self):
        while not self.closed.is_set() and not self.stopping.is_set():
            try:
                action = self.local_actions.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                if action == "sharing":
                    self.set_sharing(not self.sharing)
                else:
                    self.devices.action(action, {}, local=True)
            except (OSError, ValueError, RuntimeError) as error:
                self.devices.report(str(error))

    def device_loop(self):
        last = None
        while not self.closed.is_set() and not self.stopping.wait(0.35):
            try:
                settings = self.devices.display()
                with self.changed:
                    access = [f"Manage token {self.admin}"]
                    if self.sharing:
                        access.append(f"Viewing token {self.viewer}")
                    settings = [f"Retro Console {self.version}   Sharing {'on' if self.sharing else 'off'}",
                                *access, *settings]
                status = "\n".join(settings).encode(errors="replace")[:512].decode(errors="ignore")
                if status != last:
                    self.send(b"O", status.encode())
                    last = status
            except (OSError, ValueError, RuntimeError) as error:
                self.devices.report(str(error))

    def stop(self):
        self.stopping.set()
        with self.changed:
            self.changed.notify_all()
        if self.engine.poll() is None:
            try:
                self.send(b"Q")
                self.engine.wait(timeout=8)
            except (OSError, subprocess.TimeoutExpired):
                self.engine.kill()
                self.engine.wait()
        self.engine.stdin.close()
        self.devices.close()

    def state(self):
        status = json.loads(self.request(b"T"))
        device = self.devices.state()
        with self.changed:
            status.update(version=self.version, metrics=self.metrics,
                          sharing=self.sharing, viewer=self.viewer if self.sharing else None,
                          viewers=self.viewers, device=device)
        return status


class Server(ThreadingHTTPServer):
    request_queue_size = 16
    allow_reuse_address = True

    def __init__(self, address, console):
        self.console = console
        self.slots = threading.BoundedSemaphore(16)
        super().__init__(address, Handler)

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(5)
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
        pass

    @property
    def app(self):
        return self.server.console

    def headers_for(self, status, mime, length=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.end_headers()

    def json(self, status, obj):
        body = json.dumps(obj).encode()
        self.headers_for(status, "application/json", len(body))
        self.wfile.write(body)

    def authorized(self, token):
        supplied = self.headers.get("Authorization", "")
        return hmac.compare_digest(supplied.encode("latin-1"), f"Bearer {token}".encode())

    def dispatch(self, action):
        try:
            path = urlsplit(self.path).path
            public_navigation = (
                self.command == "GET" and path in ("/", "/watch")
                and self.headers.get("Sec-Fetch-Mode") == "navigate"
                and self.headers.get("Sec-Fetch-Dest") == "document"
            )
            site = self.headers.get("Sec-Fetch-Site")
            if not public_navigation and site not in (None, "same-origin", "none"):
                self.json(403, {"error": "Cross-origin access is disabled"})
                return
            action(path)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except OverflowError as error:
            self.json(413, {"error": str(error)})
        except (ValueError, TypeError, UnicodeError) as error:
            self.json(400, {"error": str(error)})
        except (OSError, RuntimeError) as error:
            self.json(503, {"error": str(error)})

    def do_GET(self):
        self.dispatch(self.get)

    def get(self, path):
        if path == "/api/health" and self.client_address[0] == "127.0.0.1":
            self.app.request(b"T")
            self.json(200, {"version": self.app.version,
                            "sequence": self.app.release["sequence"] if self.app.release else None})
        elif path in FILES:
            filename, mime = FILES[path]
            body = (ASSETS / filename).read_bytes()
            self.headers_for(200, mime + "; charset=utf-8", len(body))
            self.wfile.write(body)
        elif path == "/api/feed":
            self.feed()
        elif path == "/api/state":
            if self.authorized(self.app.admin):
                self.json(200, self.app.state())
            else:
                self.json(403, {"error": "Management token required"})
        else:
            self.json(404, {"error": "Page not found"})

    def feed(self):
        app = self.app
        with app.changed:
            if not app.sharing or not (self.authorized(app.viewer) or self.authorized(app.admin)):
                self.json(403, {"error": "Sharing is disabled or viewing token is invalid"})
                return
            if app.viewers >= 6:
                self.json(503, {"error": "Too many viewers"})
                return
            app.viewers += 1
            generation = app.generation
        try:
            app.sync_media()
            self.headers_for(200, "application/octet-stream")
            previous = None
            while not app.closed.is_set() and not app.stopping.is_set():
                with app.changed:
                    if not app.sharing or generation != app.generation:
                        break
                    if app.latest and app.latest[0] != previous:
                        previous, packet = app.latest
                    elif app.changed.wait(1):
                        continue
                    else:
                        packet = bytes(4)
                self.wfile.write(packet)
        finally:
            with app.changed:
                app.viewers -= 1
                if not app.viewers:
                    app.latest = None
            app.sync_media()

    def do_POST(self):
        self.dispatch(self.post)

    def body(self, maximum):
        lengths = self.headers.get_all("Content-Length") or []
        if (len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,10}", lengths[0])
                or self.headers.get("Transfer-Encoding")):
            raise ValueError("A single valid Content-Length is required")
        size = int(lengths[0])
        if size > maximum:
            raise OverflowError(f"Request exceeds {maximum} bytes")
        # Enforce an overall deadline even if the sender drips bytes continuously.
        deadline = time.monotonic() + 10
        data = bytearray()
        while len(data) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            self.connection.settimeout(min(5, remaining))
            chunk = self.rfile.read1(min(65536, size - len(data)))
            if not chunk:
                raise ValueError("Incomplete request")
            data.extend(chunk)
        self.connection.settimeout(5)
        return bytes(data)

    def post(self, path):
        if not self.authorized(self.app.admin):
            self.json(403, {"error": "Management token required"})
            return
        if path == "/api/library":
            name = rom_name(unquote(self.headers.get("X-ROM-Name", ""), errors="strict"))
            self.app.upload(b"U", name, self.body(MAX_ROM))
        elif path == "/api/action":
            payload = json.loads(self.body(4096))
            if not isinstance(payload, dict):
                raise ValueError("Expected a JSON object")
            action = payload.get("action")
            if action == "launch":
                self.app.request(b"L", rom_name(payload.get("name")).encode())
            elif action in ("stop", "reset"):
                self.app.request(b"S" if action == "stop" else b"R")
            elif action == "sharing" and isinstance(payload.get("enabled"), bool):
                self.app.set_sharing(payload["enabled"])
            else:
                self.app.devices.action(action, payload)
        else:
            self.json(404, {"error": "Page not found"})
            return
        self.json(200, {"ok": True})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", default="/opt/retro-console/current/retro-console")
    parser.add_argument("--data", type=Path, default=Path("/var/lib/retro-console"))
    parser.add_argument("--config", type=Path, default=Path("/etc/retro-console/platform.json"))
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--share", action="store_true")
    parser.add_argument("--admin-token", default=os.environ.get("RETRO_ADMIN_TOKEN"))
    args = parser.parse_args()
    stopped = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopped.set())
    console = Console(args)
    server = None
    try:
        if not console.ready.wait(15) or console.closed.is_set():
            raise RuntimeError("SDL console did not start")
        try:
            server = Server((args.bind, args.port), console)
        except OSError as error:
            console.devices.report(f"Web service unavailable: {error}")
        if server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            print(f"Retro Console {console.version} listening on {args.bind}:{server.server_port}", flush=True)
        # systemd waits for this notification before health-checking an update.
        if address := os.environ.get("NOTIFY_SOCKET"):
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notify:
                notify.sendto(b"READY=1", "\0" + address[1:] if address.startswith("@") else address)
        while not stopped.wait(0.2) and not console.closed.is_set():
            pass
        return 0 if stopped.is_set() else 1
    finally:
        if server:
            server.shutdown()
            server.server_close()
        console.stop()


if __name__ == "__main__":
    raise SystemExit(main())
