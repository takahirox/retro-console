"""Expose only the guest's web pages and their APIs on a separate loopback origin."""

import http.client
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGES = {"/", "/watch"}
ASSETS = {"/console.js", "/watch.js", "/media.js", "/console.css", "/style.css"}
GET = PAGES | ASSETS | {"/api/state", "/api/feed"}
POST = {"/api/library": 4 * 1024 * 1024 + 512, "/api/action": 4096}
LINK_SCRIPT = b'<script type="module" src="/dashboard-links.js"></script>'
LIMIT = 1024 * 1024


class Preview(ThreadingHTTPServer):
    request_queue_size = 8

    def __init__(self, product_port, dashboard_origin):
        self.product_port = product_port
        self.dashboard_origin = dashboard_origin
        self.slots = threading.BoundedSemaphore(8)
        self.feeds = threading.BoundedSemaphore(2)
        self.closed = threading.Event()
        super().__init__(("127.0.0.1", 0), Handler)
        self.authority = f"127.0.0.1:{self.server_port}"

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        request.settimeout(5)
        super().process_request(request, address)

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def __enter__(self):
        self.thread = threading.Thread(target=self.serve_forever, name="guest-preview", daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.closed.set()
        self.shutdown()
        self.server_close()
        self.thread.join()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def headers_for(self, status, content_type, policy, length=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", policy)
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.end_headers()

    def __init__(self, *args):
        self.policy = "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'"
        super().__init__(*args)

    def error(self, status, message):
        data = json.dumps({"error": message}).encode()
        self.headers_for(status, "application/json", self.policy, len(data))
        self.wfile.write(data)

    def dispatch(self, routes):
        origin = "http://" + self.server.authority
        iframe = (self.command == "GET" and self.path in PAGES
                  and self.headers.get("Sec-Fetch-Dest") == "iframe"
                  and self.headers.get("Sec-Fetch-Mode") == "navigate")
        if (self.headers.get_all("Host") != [self.server.authority]
                or self.headers.get("Origin") not in (None, origin)
                or (not iframe and self.headers.get("Sec-Fetch-Site") not in (None, "same-origin"))):
            self.error(403, "Use the embedded guest panel")
            return
        if self.path in PAGES and not iframe:
            self.error(403, "Use the embedded guest panel")
            return
        if iframe:
            self.policy = self.policy.replace("frame-ancestors 'none'",
                                             f"frame-ancestors {self.server.dashboard_origin}")
        if self.command == "GET" and self.path == "/dashboard-links.js":
            data = (f'const parentOrigin = "{self.server.dashboard_origin}";\n'
                    + """document.addEventListener("click", event => {
  const link = event.target.closest('a');
  if (!link || link.pathname !== "/watch" || link.origin !== location.origin) return;
  event.preventDefault();
  parent.postMessage({watch: link.hash}, parentOrigin);
});""").encode()
            self.headers_for(200, "text/javascript", self.policy, len(data))
            self.wfile.write(data)
            return
        if self.path not in routes:
            self.error(404, "Unknown guest panel route")
            return

        body = None
        if self.command == "POST":
            lengths = self.headers.get_all("Content-Length") or []
            if (len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit()
                    or len(lengths[0]) > 8 or int(lengths[0]) > POST[self.path]
                    or self.headers.get("Transfer-Encoding")):
                self.error(400, "Invalid request size")
                return
            size = int(lengths[0])
            body = bytearray()
            deadline = time.monotonic() + 10
            while len(body) < size:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                self.connection.settimeout(min(5, remaining))
                chunk = self.rfile.read1(min(65536, size - len(body)))
                if not chunk:
                    self.error(400, "Incomplete request")
                    return
                body.extend(chunk)
            self.connection.settimeout(5)

        feed = self.path == "/api/feed"
        if feed and not self.server.feeds.acquire(blocking=False):
            self.error(503, "Too many embedded viewers")
            return
        upstream = http.client.HTTPConnection("127.0.0.1", self.server.product_port, timeout=4)
        try:
            headers = {name: self.headers[name] for name in ("Authorization", "X-ROM-Name")
                       if name in self.headers}
            try:
                upstream.request(self.command, self.path, body, headers)
                response = upstream.getresponse()
            except (OSError, http.client.HTTPException):
                self.error(503, "Guest service unavailable. Reload the panel when the guest is ready.")
                return
            with response:
                self.forward(response, feed)
        except (OSError, http.client.HTTPException):
            self.close_connection = True
        finally:
            upstream.close()
            if feed:
                self.server.feeds.release()

    def forward(self, response, feed):
        content_type = response.getheader("Content-Type", "application/octet-stream")
        policy = response.getheader("Content-Security-Policy", self.policy)
        if feed and response.status == 200:
            self.headers_for(200, content_type, policy)
            while not self.server.closed.is_set() and (chunk := response.read1(65536)):
                self.wfile.write(chunk)
            return

        data = response.read(LIMIT + 1)
        if len(data) > LIMIT:
            self.error(502, "Guest response too large")
            return
        if self.path in PAGES and response.status == 200 and content_type.startswith("text/html"):
            policy = policy.replace("frame-ancestors 'none'",
                                    f"frame-ancestors {self.server.dashboard_origin}")
            if self.path == "/":
                data = data.replace(b"</head>", LINK_SCRIPT + b"</head>", 1)
        self.headers_for(response.status, content_type, policy, len(data))
        self.wfile.write(data)

    def do_GET(self):
        self.handle_route(GET)

    def do_POST(self):
        self.handle_route(POST)

    def handle_route(self, routes):
        try:
            self.dispatch(routes)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
