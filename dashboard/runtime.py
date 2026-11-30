"""Host-side VM ownership, ROM devices, and guest protocol."""

import collections
import concurrent.futures
import contextlib
import datetime
import ipaddress
import os
import queue
import re
import secrets
import selectors
import socket
import stat
import struct
import subprocess
import tempfile
import threading
import time
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VM = ROOT / "scripts/vm"
MAX_ROM = 4 * 1024 * 1024 + 512
GUEST_REQUEST_TIMEOUT = 20
GUEST_HEADER = struct.Struct(">HHIBf")
BUTTONS = ("South", "East", "West", "North", "L", "R", "Select", "Start",
           "Up", "Down", "Left", "Right")
PRIVATE_NETWORKS = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def rom_name(name):
    if not isinstance(name, str) or not re.fullmatch(r"[\w-][\w .()-]*\.(nes|sfc)", name, re.I):
        raise ValueError("Use a plain .nes or .sfc filename (letters, numbers, spaces, ., _, -, parentheses)")
    if len(name.encode()) > 240:
        raise ValueError("ROM filename is too long")
    return name


def core_name(name):
    return "FC / nes-core" if name.lower().endswith(".nes") else "SFC / snes-core"


class Library:
    def __init__(self, directory):
        self.directory = directory
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)

    def names(self):
        result = []
        for path in self.directory.iterdir():
            try:
                rom_name(path.name)
                if stat.S_ISREG(path.lstat().st_mode):
                    result.append(path.name)
            except (ValueError, FileNotFoundError):
                continue
        return sorted(result, key=str.casefold)

    def read(self, name):
        path = self.directory / rom_name(name)
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                raise ValueError("Library ROM is no longer a regular file")
            data = file.read(MAX_ROM + 1)
        if len(data) > MAX_ROM:
            raise ValueError("Library ROM exceeds the size limit")
        return data

    def store(self, name, data):
        target = self.directory / rom_name(name)
        with tempfile.NamedTemporaryFile(dir=self.directory) as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
            # Publish the complete file without replacing an existing library entry.
            try:
                os.link(file.name, target)
            except FileExistsError as exc:
                raise ValueError(f"{name} is already in the library") from exc


def read_exact(pipe, length):
    data = pipe.read(length)
    if len(data) != length:
        raise EOFError("Guest console connection closed")
    return data


class Guest:
    def __init__(self, owner, stderr):
        self.owner = owner
        self.process = subprocess.Popen(
            [VM, "ssh", "cd retro-console && exec target/release/retro-console --dashboard"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr, env=owner.env,
        )
        os.set_blocking(self.process.stdin.fileno(), False)
        self.writes = threading.Lock()
        self.pending = None
        self.ready = threading.Event()
        self.closed = threading.Event()

    def start(self):
        threading.Thread(target=self.receive, daemon=True).start()
        if not self.ready.wait(15) or self.closed.is_set():
            self.close()
            raise RuntimeError("Guest console did not start. Run the documented sync/build steps and retry.")

    def receive(self):
        error = "Guest console disconnected"
        try:
            with self.process.stdout as pipe:
                while True:
                    length, = struct.unpack(">I", read_exact(pipe, 4))
                    if not 1 <= length <= 2 * 1024 * 1024:
                        raise ValueError("Invalid packet length from guest")
                    packet = read_exact(pipe, length)
                    kind, data = packet[:1], packet[1:]
                    if kind == b"H":
                        self.ready.set()
                    elif kind in (b"A", b"E"):
                        with self.owner.changed:
                            if self.closed.is_set():
                                return
                            if self.pending is None:
                                raise ValueError("Unexpected reply from guest")
                            response, complete, deadline = self.pending
                            if time.monotonic() >= deadline:
                                continue
                            self.pending = None
                            if kind == b"A" and complete:
                                complete()
                            response.put(None if kind == b"A" else data.decode(errors="replace"))
                    else:
                        self.owner.guest_message(self, kind, data)
        except (OSError, EOFError, ValueError, struct.error) as exc:
            error = str(exc)
        finally:
            self.disconnect(error)

    def disconnect(self, error):
        with self.owner.changed:
            self.closed.set()
            if self.pending:
                self.pending[0].put(error)
                self.pending = None
            self.ready.set()
            self.owner.guest_lost(self, error)

    def write(self, packet, deadline):
        if not self.writes.acquire(timeout=max(0, deadline - time.monotonic())):
            raise TimeoutError
        try:
            if self.closed.is_set():
                raise RuntimeError("Guest console is disconnected")
            fd = self.process.stdin.fileno()
            remaining = memoryview(packet)
            with selectors.DefaultSelector() as selector:
                selector.register(fd, selectors.EVENT_WRITE)
                while remaining:
                    timeout = deadline - time.monotonic()
                    if timeout <= 0 or not selector.select(timeout):
                        raise TimeoutError
                    try:
                        remaining = remaining[os.write(fd, remaining):]
                    except BlockingIOError:
                        continue
        finally:
            self.writes.release()

    def send_input(self, mask):
        if not self.writes.acquire(blocking=False):
            return False
        try:
            if self.closed.is_set():
                return False
            # A packet this small is written atomically or retried on the next poll.
            os.write(self.process.stdin.fileno(), struct.pack(">cH", b"I", mask))
            return True
        except OSError:
            return False
        finally:
            self.writes.release()

    def request(self, packet, complete=None):
        deadline = time.monotonic() + GUEST_REQUEST_TIMEOUT
        response = queue.Queue()
        with self.owner.changed:
            if self.closed.is_set():
                raise RuntimeError("Guest console is disconnected")
            self.pending = response, complete, deadline
        try:
            self.write(packet, deadline)
            result = response.get(timeout=max(0, deadline - time.monotonic()))
        except (OSError, queue.Empty) as exc:
            error = ("Guest console request timed out" if isinstance(exc, (TimeoutError, queue.Empty))
                     else "Could not write to the guest console")
            # A partial packet leaves this SSH channel unusable.
            self.close(error=error)
            raise RuntimeError(error) from exc
        if result is not None:
            raise ValueError(result)

    def close(self, *, error=None):
        if error:
            self.disconnect(error)
        if self.process.poll() is None:
            if error:
                self.process.kill()
            else:
                self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        with self.writes:
            with contextlib.suppress(OSError):
                self.process.stdin.close()


class Dashboard:
    def __init__(self, directory, ssh_port):
        self.directory = directory
        self.library = Library(directory / "library")
        self.ssh_port = ssh_port
        self.env = {**os.environ, "SSH_PORT": str(ssh_port)}
        self.changed = threading.Condition()
        self.executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        self.closing = threading.Event()
        self.vm = self.guest = None
        self.phase = "Off"
        self.busy = self.error = self.arch = None
        self.game = self.cartridge = None
        self.events = collections.deque(maxlen=150)
        self.cpu = self.cpu_ticks = self.memory = self.metrics_at = None
        self.latest = None
        self.generation = self.sequence = 0
        self.frames = collections.deque(maxlen=180)
        self.peak = 0
        self.streaming = False
        self.viewer_token = secrets.token_urlsafe(24)
        self.lan = None
        self.clients = 0
        self.stream_counts = collections.deque(maxlen=1200)
        self.input_mask = 0
        self.input_devices = ()
        self.input_at = 0
        self.admin_token = secrets.token_urlsafe(32)
        self.log("Dashboard ready")
        threading.Thread(target=self.watch, daemon=True).start()

    def log(self, message, level="info"):
        with self.changed:
            stamp = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
            self.events.append({"time": stamp, "message": message, "level": level})

    def report(self, message):
        with self.changed:
            self.error = message
            self.log(message, "error")

    def state(self):
        with self.changed:
            now = time.monotonic()
            while self.frames and self.frames[0] <= now - 2:
                self.frames.popleft()
            while self.stream_counts and self.stream_counts[0][0] <= now - 2:
                self.stream_counts.popleft()
            return {
                "phase": self.phase, "vm_running": self.vm_alive(), "busy": self.busy,
                "error": self.error, "arch": self.arch, "game": self.game,
                "cartridge": self.cartridge[0] if self.cartridge else None,
                "library": self.library.names(), "cpu": self.cpu, "memory": self.memory,
                "fps": len(self.frames) / 2 if self.latest else None,
                "frame": self.latest[2] if self.latest else None,
                "peak": self.peak if self.latest and self.frames else None,
                "mask": self.input_mask, "devices": self.input_devices, "buttons": BUTTONS,
                "streaming": self.streaming, "clients": self.clients,
                "stream_bps": sum(size for _, size in self.stream_counts) / 2 if self.streaming else None,
                "viewer_token": self.viewer_token, "lan": self.lan.url if self.lan else None,
                "events": list(self.events),
            }

    def vm_alive(self):
        return self.vm is not None and self.vm.poll() is None

    def submit(self, label, task):
        with self.changed:
            if self.busy or self.closing.is_set():
                raise ValueError("Wait for the current operation to finish")
            self.busy = label
            self.error = None
            self.executor.submit(self.perform, label, task)

    def perform(self, label, task):
        try:
            task()
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
            self.report(f"{label}: {exc}")
        finally:
            with self.changed:
                self.busy = None
                self.changed.notify_all()

    def ssh(self, command, timeout=10):
        return subprocess.run([VM, "ssh", command], env=self.env, capture_output=True,
                              timeout=timeout, text=True)

    def boot(self):
        try:
            with self.changed:
                if self.phase == "Running":
                    raise ValueError("The VM and guest console are already running")
                self.phase = "Booting"
                self.log("Booting VM" if not self.vm_alive() else "Reconnecting to guest console")
                if not self.vm_alive():
                    with socket.socket() as port_check:
                        port_check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                        try:
                            port_check.bind(("127.0.0.1", self.ssh_port))
                        except OSError as exc:
                            raise RuntimeError(f"SSH port {self.ssh_port} is in use. Stop the existing VM or choose another port.") from exc
                    with (self.directory / "qemu.log").open("wb") as log:
                        self.vm = subprocess.Popen(
                            [VM, "boot"], env={**self.env, "VM_DISPLAY": "none", "VM_AUDIO": "none"},
                            stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                        )
            deadline = time.monotonic() + 150
            while time.monotonic() < deadline and not self.closing.is_set():
                if not self.vm_alive():
                    with (self.directory / "qemu.log").open("rb") as log:
                        log.seek(max(0, log.seek(0, os.SEEK_END) - 1200))
                        detail = log.read().decode(errors="replace").strip()
                    raise RuntimeError(detail or "QEMU exited before SSH was available")
                try:
                    result = self.ssh("uname -m")
                except subprocess.TimeoutExpired:
                    continue
                if result.returncode == 0:
                    break
                self.closing.wait(1)
            else:
                raise RuntimeError("Waiting for guest SSH ended. See .dev/dashboard/qemu.log.")
            if result.stdout.strip() != "aarch64":
                raise RuntimeError(f"Expected an AArch64 guest, got {result.stdout.strip()!r}")
            with self.changed:
                self.arch = result.stdout.strip()
                self.phase = "Connecting"
            with (self.directory / "guest.log").open("ab") as log:
                guest = Guest(self, log)
            with self.changed:
                self.guest = guest
            guest.start()
            with self.changed:
                if guest.closed.is_set() or not self.vm_alive():
                    raise RuntimeError("Guest console disconnected while starting")
                self.phase = "Running"
                self.log(f"Guest console ready ({self.arch})")
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            with self.changed:
                if self.phase != "Running":
                    self.phase = "Failed"
            raise

    def shutdown(self):
        with self.changed:
            if not self.vm_alive():
                self.phase = "Off"
                return
            self.phase = "Shutting down"
            self.log("Requesting clean guest shutdown")
            vm = self.vm
        try:
            result = self.ssh("sudo -n poweroff")
            if result.returncode not in (0, 255):
                raise RuntimeError(result.stderr.strip() or "Guest rejected shutdown")
            vm.wait(timeout=45)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            with self.changed:
                self.phase = "Failed"
            raise
        with self.changed:
            self.phase = "Off"
            self.arch = None
            self.game = None
            self.reset_media()
            self.log("VM powered off")

    def restart(self):
        self.shutdown()
        self.boot()

    def reset_media(self):
        self.latest = None
        self.frames.clear()
        self.peak = 0
        self.generation += 1
        self.changed.notify_all()

    def guest_lost(self, guest, error):
        if self.guest is not guest:
            return
        self.guest = None
        self.game = None
        self.cpu = self.cpu_ticks = self.memory = self.metrics_at = None
        self.reset_media()
        if self.phase not in ("Off", "Shutting down") and not self.closing.is_set():
            self.phase = "Failed"
            self.report(error)

    def guest_message(self, guest, kind, data):
        if kind == b"F":
            width, height, rate, channels, peak = GUEST_HEADER.unpack_from(data)
            pixel_end = GUEST_HEADER.size + width * height * 4
            if not (0 < width <= 512 and 0 < height <= 512 and 8000 <= rate <= 96000
                    and channels in (1, 2) and len(data) >= pixel_end
                    and (len(data) - pixel_end) % (channels * 2) == 0):
                raise ValueError("Invalid frame from guest")
            pixels = zlib.compress(data[GUEST_HEADER.size:pixel_end], 1)
            payload = data[:GUEST_HEADER.size] + struct.pack(">I", len(pixels)) + pixels + data[pixel_end:]
            packet = struct.pack(">I", len(payload)) + payload
            with self.changed:
                if self.guest is guest and self.game:
                    self.sequence += 1
                    self.latest = (self.sequence, packet, [width, height])
                    self.frames.append(time.monotonic())
                    self.peak = peak
                    self.changed.notify_all()
        else:
            with self.changed:
                if self.guest is not guest:
                    return
                if kind == b"X":
                    self.game = None
                    self.reset_media()
                    self.report(f"Game stopped: {data.decode(errors='replace')}")
                elif kind == b"M":
                    busy, total, used, capacity = [None if value == b"-" else int(value)
                                                   for value in data.split()]
                    previous = self.cpu_ticks
                    self.cpu = None
                    if previous and busy is not None and total > previous[1] and busy >= previous[0]:
                        self.cpu = 100 * (busy - previous[0]) / (total - previous[1])
                    self.cpu_ticks = (busy, total) if busy is not None else None
                    self.memory = [used, capacity] if used is not None else None
                    self.metrics_at = time.monotonic()
                else:
                    raise ValueError("Unknown message from guest")

    def watch(self):
        sent = None
        repeat_at = 0
        while not self.closing.wait(.025):
            with self.changed:
                now = time.monotonic()
                if not self.busy and self.phase == "Running" and not self.vm_alive():
                    self.phase = "Failed"
                    self.arch = None
                    self.report("QEMU exited unexpectedly")
                if self.metrics_at and now - self.metrics_at > 3:
                    self.cpu = self.cpu_ticks = self.memory = self.metrics_at = None
                if self.input_devices and now - self.input_at > 1:
                    self.set_input(0, ())
                guest = self.guest
                mask = self.input_mask
            if (guest and (sent != (guest, mask) or (mask and now >= repeat_at))
                    and guest.send_input(mask)):
                sent = (guest, mask)
                repeat_at = now + .25

    def set_input(self, mask, devices):
        with self.changed:
            for device in sorted(set(devices) - set(self.input_devices)):
                self.log(f"Controller connected: {device}")
            for device in sorted(set(self.input_devices) - set(devices)):
                self.log(f"Controller disconnected: {device}")
            self.input_mask, self.input_devices, self.input_at = mask, devices, time.monotonic()

    def require_guest(self):
        with self.changed:
            if self.phase != "Running" or not self.guest:
                raise ValueError("Boot the VM and wait for the guest console")
            return self.guest

    def transfer(self, kind, name, data, complete=None):
        filename = name.encode()
        packet = struct.pack(">cBI", kind, len(filename), len(data)) + filename + data
        self.require_guest().request(packet, complete)

    def upload(self, source, name, data):
        with self.changed:
            if source == "cartridge" and self.cartridge:
                raise ValueError("Eject the current cartridge before inserting another")
        self.transfer(b"V", name, data)
        if source == "library":
            self.library.store(name, data)
            self.log(f"Imported digital ROM: {name}")
        else:
            with self.changed:
                self.cartridge = (name, data)
                self.log(f"Inserted virtual cartridge: {name}")

    def launch(self, source, name=None, reset=False):
        if source == "cartridge":
            with self.changed:
                if not self.cartridge:
                    raise ValueError("Insert a cartridge first")
                name, data = self.cartridge
        else:
            data = self.library.read(name)

        def complete():
            self.game = {"source": source, "name": name, "core": core_name(name)}
            self.reset_media()
            self.log(f"{'Reset' if reset else 'Started'} {name} ({source})")

        self.transfer(b"P", name, data, complete)

    def stop(self):
        def complete():
            self.log(f"Stopped game: {self.game['name']}" if self.game else "Game stopped")
            self.game = None
            self.reset_media()

        self.require_guest().request(b"S", complete)

    def eject(self):
        with self.changed:
            if not self.cartridge:
                raise ValueError("Cartridge slot is already empty")
            name = self.cartridge[0]
            playing = self.game and self.game["source"] == "cartridge"
        if playing:
            self.stop()
        with self.changed:
            self.cartridge = None
            self.log(f"Ejected virtual cartridge: {name}")

    def reset(self):
        with self.changed:
            game = self.game
        if not game:
            raise ValueError("Start a game before resetting")
        self.launch(game["source"], game["name"], reset=True)

    def close(self):
        self.closing.set()
        self.executor.shutdown(wait=True)
        try:
            self.shutdown()
        finally:
            if self.guest:
                self.guest.close()
