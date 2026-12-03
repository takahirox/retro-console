"""Bounded, authenticated transport between noVNC and the private QEMU socket."""

import asyncio
import hmac
import threading
from concurrent.futures import Future
from contextlib import contextmanager, suppress
from http import HTTPStatus

from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

VNC_SOCKET = ".dev/vm/browser/display.sock"
CHUNK = 65536


class Connection(ServerConnection):
    def connection_made(self, transport):
        # Include incomplete upgrades in the limit, before parsing any HTTP.
        self.admitted = len(self.server.handlers) < 8
        if not self.admitted:
            transport.abort()
            return
        super().connection_made(transport)

    def connection_lost(self, error):
        if self.admitted:
            super().connection_lost(error)


class Bridge:
    def __init__(self, origin, token, path=VNC_SOCKET):
        self.origin = origin
        self.token = ("retro." + token).encode()
        self.path = path
        self.active = False

    def authorize(self, connection, request):
        headers = request.headers
        protocols = (",".join(headers.get_all("Sec-WebSocket-Protocol"))).split(",")
        if (request.path != "/display"
                or headers.get_all("Host") != [self.authority]
                or headers.get_all("Origin") != [self.origin]
                or not any(hmac.compare_digest(part.strip().encode(), self.token)
                           for part in protocols)):
            return connection.respond(HTTPStatus.FORBIDDEN, "Dashboard display session required\n")
        if self.active:
            return connection.respond(HTTPStatus.SERVICE_UNAVAILABLE, "Virtual TV already connected\n")

    async def relay(self, websocket):
        if self.active:
            await websocket.close(1013, "Virtual TV already connected")
            return
        self.active = True
        try:
            async with asyncio.timeout(2):
                reader, writer = await asyncio.open_unix_connection(self.path, limit=CHUNK)
            try:
                await self.transfer(websocket, reader, writer)
            finally:
                writer.close()
                writer.transport.abort()
        except (ConnectionClosed, OSError):
            await websocket.close(1011, "QEMU display unavailable")
        finally:
            self.active = False

    async def transfer(self, websocket, reader, writer):
        async def to_qemu():
            async for data in websocket:
                if not isinstance(data, bytes):
                    await websocket.close(1003, "Binary RFB messages required")
                    return
                writer.write(data)
                async with asyncio.timeout(5):
                    await writer.drain()

        async def to_browser():
            while data := await reader.read(CHUNK):
                async with asyncio.timeout(5):
                    await websocket.send(data)

        tasks = [asyncio.create_task(pipe()) for pipe in (to_qemu, to_browser)]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    @contextmanager
    def start(self):
        ready = Future()

        async def run():
            async with serve(
                self.relay, "127.0.0.1", 0, backlog=8, create_connection=Connection,
                process_request=self.authorize, origins=[self.origin],
                subprotocols=["binary"], compression=None, open_timeout=3,
                close_timeout=1, ping_interval=10, ping_timeout=5,
                max_size=CHUNK, max_queue=4,
            ) as server:
                port = server.sockets[0].getsockname()[1]
                self.authority = f"127.0.0.1:{port}"
                stop = asyncio.get_running_loop().create_future()
                ready.set_result((stop.get_loop(), stop))
                await stop

        def serve_in_thread():
            try:
                asyncio.run(run())
            except Exception as error:
                if ready.done():
                    raise
                ready.set_exception(error)

        worker = threading.Thread(target=serve_in_thread, name="display-bridge", daemon=True)
        worker.start()
        loop, stop = ready.result()
        try:
            yield f"ws://{self.authority}/display"
        finally:
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(stop.set_result, None)
            worker.join()
