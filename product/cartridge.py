"""Version 1 cartridge framing, shared reader, and SPI and virtual transports."""

import array
import contextlib
import fcntl
import os
import stat
import struct
import time
import zlib
from pathlib import Path

HEADER = struct.Struct(">2sBBBBIH")
META = struct.Struct(">BIII")
CHECK = struct.Struct(">I")
CHUNK = 1024
PACKET = HEADER.size + CHUNK + CHECK.size
MAX_ROM = 4 * 1024 * 1024 + 512
READ_TIMEOUT = 120
INFO, READ = 1, 2
OK, EMPTY, UNSUPPORTED, CHANGED, RANGE, BAD = range(6)
ERRORS = {
    EMPTY: "Cartridge slot is empty", UNSUPPORTED: "Unsupported cartridge format",
    CHANGED: "Cartridge was removed or replaced while reading", RANGE: "Invalid reader range",
    BAD: "Reader rejected the command",
}
NAMES = {1: "Cartridge FC.nes", 2: "Cartridge SFC.sfc"}


def encode(command, status, sequence, payload=b""):
    if len(payload) > CHUNK:
        raise ValueError("Reader payload is too large")
    header = HEADER.pack(b"RC", 1, command, status, 0, sequence, len(payload))
    frame = header + payload
    return (frame + CHECK.pack(zlib.crc32(frame))).ljust(PACKET, b"\0")


def decode(packet):
    if len(packet) != PACKET or packet == bytes(PACKET) or packet == b"\xff" * PACKET:
        raise TimeoutError("Cartridge reader did not respond")
    magic, version, command, status, reserved, sequence, size = HEADER.unpack_from(packet)
    if magic != b"RC" or version != 1 or reserved or size > CHUNK:
        raise ValueError("Invalid cartridge reader header")
    end = HEADER.size + size
    if CHECK.unpack_from(packet, end)[0] != zlib.crc32(packet[:end]):
        raise ValueError("Cartridge reply CRC mismatch")
    if any(packet[end + CHECK.size:]):
        raise ValueError("Invalid cartridge reader padding")
    return command, status, sequence, packet[HEADER.size:end]


class Spi:
    def __init__(self, device):
        self.device = device

    def __enter__(self):
        self.fd = os.open(self.device, os.O_RDWR | os.O_CLOEXEC)
        try:
            # Linux _IOW encoding on AArch64, SPI mode 0, 8 bits, 1 MHz.
            fcntl.ioctl(self.fd, 0x40016B01, b"\0")
            fcntl.ioctl(self.fd, 0x40016B03, b"\x08")
            fcntl.ioctl(self.fd, 0x40046B04, array.array("I", [1_000_000]))
        except OSError:
            os.close(self.fd)
            raise
        return self

    def __exit__(self, *_):
        os.close(self.fd)

    def __call__(self, packet):
        if os.write(self.fd, packet) != PACKET:
            raise OSError("Short SPI request")
        time.sleep(0.002)
        return os.read(self.fd, PACKET)


def media_id(metadata):
    return zlib.crc32(struct.pack(">QQQ", metadata.st_ino, metadata.st_size, metadata.st_mtime_ns))


class Virtual:
    """Simulated MCU. Files belong to the test fixture controller, outside the library."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.rom = None
        self.generation = None
        self.removed_generation = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def inserted(self):
        for suffix, kind in (("nes", 1), ("sfc", 2), ("unknown", 0)):
            path = self.directory / f"inserted.{suffix}"
            with contextlib.suppress(FileNotFoundError):
                metadata = path.stat()
                if stat.S_ISREG(metadata.st_mode):
                    return path, kind, metadata
        return None, None, None

    def __call__(self, packet):
        command, status, sequence, payload = decode(packet)
        fault_path = self.directory / "reader-fault"
        fault = fault_path.read_text().strip() if fault_path.exists() else ""
        if fault == "timeout":
            return bytes(PACKET)

        def reply(status, payload=b""):
            result = encode(command | 0x80, status, sequence, payload)
            return result if fault != "corrupt" else result[:6] + bytes([result[6] ^ 1]) + result[7:]

        path, kind, metadata = self.inserted()
        if status or command not in (INFO, READ):
            return reply(BAD)
        if not path:
            return reply(CHANGED if command == READ else EMPTY)
        generation = media_id(metadata)
        if generation == self.removed_generation:
            return reply(CHANGED if command == READ else EMPTY)
        if command == INFO:
            if payload:
                return reply(BAD)
            if not kind:
                return reply(UNSUPPORTED)
            if not 0 < metadata.st_size <= MAX_ROM:
                return reply(RANGE)
            with path.open("rb") as file:
                self.rom = file.read(MAX_ROM + 1)
                if media_id(os.fstat(file.fileno())) != generation:
                    return reply(CHANGED)
            self.generation = generation
            crc = zlib.crc32(self.rom)
            return reply(OK, META.pack(kind, generation, len(self.rom), crc ^ (fault == "image-crc")))
        if len(payload) != 10:
            return reply(BAD)
        token, offset, count = struct.unpack(">IIH", payload)
        if fault == "remove-during-read" and offset:
            self.removed_generation = generation
            return reply(CHANGED)
        if generation != token or token != self.generation:
            return reply(CHANGED)
        if not 0 < count <= CHUNK or offset + count > len(self.rom):
            return reply(RANGE)
        return reply(OK, self.rom[offset:offset + count])


class Reader:
    def __init__(self, transport):
        self.transport = transport
        self.sequence = 0

    def request(self, command, payload=b""):
        self.sequence = (self.sequence + 1) & 0xffffffff
        packet = encode(command, 0, self.sequence, payload)
        deadline = time.monotonic() + 0.15
        while True:
            try:
                cmd, status, received, value = decode(self.transport(packet))
                break
            except TimeoutError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)
        if cmd != command | 0x80 or received != self.sequence:
            raise ValueError("Mismatched cartridge reply")
        if status:
            raise ValueError(ERRORS.get(status, f"Unknown cartridge reader status {status}"))
        return value

    def read(self, progress):
        deadline = time.monotonic() + READ_TIMEOUT
        meta = self.request(INFO)
        if len(meta) != META.size:
            raise ValueError("Invalid cartridge metadata length")
        kind, generation, length, checksum = META.unpack(meta)
        if kind not in NAMES or not 0 < length <= MAX_ROM:
            raise ValueError("Unsupported cartridge type or length")
        data = bytearray()
        while len(data) < length:
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Cartridge read exceeded {READ_TIMEOUT} seconds")
            length_now = min(CHUNK, length - len(data))
            block = self.request(READ, struct.pack(">IIH", generation, len(data), length_now))
            if len(block) != length_now:
                raise ValueError("Short cartridge data block")
            data.extend(block)
            progress(len(data), length)
        if zlib.crc32(data) != checksum:
            raise ValueError("Cartridge image CRC mismatch")
        return NAMES[kind], bytes(data)
