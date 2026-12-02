"""Golden frames and parser error coverage for cartridge protocol v1."""

import struct
import tempfile
import unittest
from pathlib import Path

from cartridge import INFO, OK, PACKET, READ, Reader, Virtual, decode, encode
from platform_control import profile_text


class Protocol(unittest.TestCase):
    def test_info_request_golden(self):
        header = bytes.fromhex("5243010100000000000100001d446858")
        packet = header.ljust(PACKET, b"\0")
        self.assertEqual(encode(INFO, OK, 1), packet)
        self.assertEqual(decode(packet), (INFO, OK, 1, b""))

    def test_read_request_golden_and_corruption(self):
        payload = struct.pack(">IIH", 0x12345678, 0x1000, 0x400)
        packet = bytes.fromhex("52430102000000000002000a12345678000010000400d1223811").ljust(PACKET, b"\0")
        self.assertEqual(encode(READ, OK, 2, payload), packet)
        with self.assertRaisesRegex(ValueError, "CRC"):
            decode(packet[:22] + b"\xff" + packet[23:])

    def test_virtual_round_trip(self):
        data = bytes(range(256)) * 5
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "inserted.sfc").write_bytes(data)
            with Virtual(directory) as transport:
                progress = []
                self.assertEqual(Reader(transport).read(lambda *args: progress.append(args)),
                                 ("Cartridge SFC.sfc", data))
                self.assertEqual(progress, [(1024, 1280), (1280, 1280)])

    def test_ap_profile_injection_rejected(self):
        self.assertIn("mode=ap", profile_text("wlan0", "Retro Console", "VirtualTest-123"))
        with self.assertRaisesRegex(ValueError, "SSID"):
            profile_text("wlan0", "Test\nmode=infrastructure", "VirtualTest-123")


if __name__ == "__main__":
    unittest.main()
