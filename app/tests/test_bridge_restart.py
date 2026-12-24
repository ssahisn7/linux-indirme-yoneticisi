"""Bridge port reuse on restart. Linux may bind a port that a previous run left in TIME_WAIT; Windows keeps the
exclusive bind (SO_REUSEADDR there would let a second app take the port). The socket tests are POSIX-only and use an
ephemeral loopback port, never the bridge's fixed 48213."""
import http.client
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from mcdm import server  # noqa: E402


class _Ok(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


def reuse_on(windows):
    with patch.object(server, "is_windows", return_value=windows):
        return object.__new__(server._Server).allow_reuse_address   # property only, no socket is bound


class ReusePolicyTest(unittest.TestCase):
    def test_windows_keeps_exclusive_bind(self):
        self.assertFalse(reuse_on(True))

    def test_linux_allows_restart_reuse(self):
        self.assertTrue(reuse_on(False))


@unittest.skipUnless(os.name == "posix", "SO_REUSEADDR listener rules are POSIX; Windows keeps the exclusive bind")
class ListenerTest(unittest.TestCase):
    def listen(self, port=0):
        srv = server._Server(("127.0.0.1", port), _Ok)
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
        return srv

    def close(self, srv):
        srv.shutdown()
        srv.server_close()

    def test_restart_on_same_port_after_real_connection(self):
        first = self.listen()
        port = first.server_address[1]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/")
        self.assertEqual(conn.getresponse().status, 200)
        conn.close()
        self.close(first)
        # The server closed the connection first, so its port sits in TIME_WAIT; the restart must still bind.
        second = server._Server(("127.0.0.1", port), _Ok)
        second.server_close()

    def test_second_active_listener_on_same_port_is_refused(self):
        first = self.listen()
        self.addCleanup(self.close, first)
        with self.assertRaises(OSError):
            server._Server(("127.0.0.1", first.server_address[1]), _Ok)


if __name__ == "__main__":
    unittest.main()
