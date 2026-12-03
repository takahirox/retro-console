"""Exercise the real WebSocket bridge with a disposable Unix RFB endpoint."""

import socket
import tempfile
import unittest
from pathlib import Path

from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect

from display import Bridge

ORIGIN = "http://127.0.0.1:8787"
TOKEN = "test-dashboard-session"


class DisplayBridge(unittest.TestCase):
    def open(self, url, origin=ORIGIN, token=TOKEN):
        protocols = ["binary"]
        if token:
            protocols.append("retro." + token)
        return connect(url, origin=origin, subprotocols=protocols, open_timeout=2, proxy=None)

    def test_wrong_origin_and_credentials_are_rejected(self):
        with Bridge(ORIGIN, TOKEN).start() as url:
            for origin, token in ((None, TOKEN), ("http://127.0.0.1:8080", TOKEN),
                                  (ORIGIN, None), (ORIGIN, "guest-viewer-token")):
                with self.subTest(origin=origin, token=token):
                    with self.assertRaises(InvalidStatus) as error:
                        self.open(url, origin, token)
                    self.assertEqual(error.exception.response.status_code, 403)

    def test_unavailable_endpoint(self):
        with tempfile.TemporaryDirectory(dir=".") as folder:
            with Bridge(ORIGIN, TOKEN, Path(Path(folder).name) / "missing.sock").start() as url:
                with self.open(url) as browser, self.assertRaises(ConnectionClosed) as error:
                    browser.recv(timeout=2)
                self.assertIn("unavailable", error.exception.rcvd.reason)

    def test_shutdown_closes_active_relay(self):
        with tempfile.TemporaryDirectory(dir=".") as folder, socket.socket(socket.AF_UNIX) as vnc:
            filename = Path(Path(folder).name) / "display.sock"
            vnc.bind(str(filename))
            vnc.listen(1)
            vnc.settimeout(3)
            with Bridge(ORIGIN, TOKEN, filename).start() as url:
                browser = self.open(url)
                self.addCleanup(browser.close)
                peer, _ = vnc.accept()
                self.addCleanup(peer.close)
            peer.settimeout(2)
            self.assertEqual(peer.recv(1), b"")
            with self.assertRaises(ConnectionClosed) as error:
                browser.recv(timeout=2)
            self.assertEqual(error.exception.rcvd.code, 1001)

    def test_rfb_round_trip_exclusive_and_reconnect(self):
        with tempfile.TemporaryDirectory(dir=".") as folder, socket.socket(socket.AF_UNIX) as vnc:
            filename = Path(Path(folder).name) / "display.sock"
            vnc.bind(str(filename))
            vnc.listen(2)
            vnc.settimeout(3)
            with Bridge(ORIGIN, TOKEN, filename).start() as url:
                for _ in range(2):
                    with self.open(url) as browser:
                        peer, _ = vnc.accept()
                        self.addCleanup(peer.close)
                        peer.settimeout(2)
                        banner = b"RFB 003.008\n"
                        peer.sendall(banner)
                        self.assertEqual(browser.recv(timeout=2), banner)
                        # An RFB key-down message must arrive unchanged at QEMU.
                        key_down = bytes.fromhex("040100000000007a")
                        browser.send(key_down)
                        self.assertEqual(peer.recv(len(key_down), socket.MSG_WAITALL), key_down)
                        with self.assertRaises(InvalidStatus) as error:
                            self.open(url)
                        self.assertEqual(error.exception.response.status_code, 503)
                    self.assertEqual(peer.recv(1), b"")
                    peer.close()

    def test_text_is_not_sent_to_qemu(self):
        with tempfile.TemporaryDirectory(dir=".") as folder, socket.socket(socket.AF_UNIX) as vnc:
            filename = Path(Path(folder).name) / "display.sock"
            vnc.bind(str(filename))
            vnc.listen(1)
            vnc.settimeout(3)
            with Bridge(ORIGIN, TOKEN, filename).start() as url, self.open(url) as browser:
                peer, _ = vnc.accept()
                with peer:
                    peer.settimeout(3)
                    browser.send("text is not RFB")
                    with self.assertRaises(ConnectionClosed) as error:
                        browser.recv(timeout=2)
                    self.assertEqual(error.exception.rcvd.code, 1003)
                    self.assertEqual(peer.recv(1), b"")


if __name__ == "__main__":
    unittest.main()
