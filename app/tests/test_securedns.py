import http.server
import json
import socket
import threading
import unittest
import urllib.request
from unittest.mock import patch

from mcdm import securedns
from mcdm.settings import DEFAULTS


class SecureDnsTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, socket, "getaddrinfo", socket.getaddrinfo)
        self.addCleanup(securedns.set_enabled, False)

    def test_off_by_default_and_adds_nothing(self):
        self.assertFalse(DEFAULTS["secureDns"])
        securedns.set_enabled(False)
        self.assertEqual(securedns.proxy_arguments(), [])

    def test_public_name_uses_doh_and_is_cached(self):
        securedns.set_enabled(True)
        with patch.object(securedns, "_query", return_value=(["192.0.2.7"], 60)) as query:
            for _ in range(2):
                found = socket.getaddrinfo("www.youtube.com", 443, type=socket.SOCK_STREAM)
                self.assertEqual({a[4] for a in found}, {("192.0.2.7", 443)})
        query.assert_called_once_with("www.youtube.com", "A")

    def test_local_names_and_addresses_stay_on_system_dns(self):
        securedns.set_enabled(True)
        with patch.object(securedns, "_query") as query, \
                patch.object(securedns, "_system_getaddrinfo", return_value=["system"]) as system:
            for host in ("localhost", "nas", "nas.local", "modem.lan", "127.0.0.1", "::1", "fe80::1%wlo1", None, b"x.com"):
                self.assertEqual(socket.getaddrinfo(host, 80), ["system"])
        query.assert_not_called()
        self.assertEqual(system.call_count, 9)

    def test_unreachable_doh_falls_back_and_is_not_asked_every_time(self):
        securedns.set_enabled(True)
        with patch.object(securedns, "_query", side_effect=OSError("blocked")) as query, \
                patch.object(securedns, "_system_getaddrinfo", return_value=["system"]):
            self.assertEqual(socket.getaddrinfo("a.example.com", 443), ["system"])
            self.assertEqual(socket.getaddrinfo("b.example.com", 443), ["system"])
        self.assertEqual(query.call_count, 1)

    def test_turning_off_restores_system_dns(self):
        securedns.set_enabled(True)
        securedns.set_enabled(False)
        with patch.object(securedns, "_query") as query, \
                patch.object(securedns, "_system_getaddrinfo", return_value=["system"]):
            self.assertEqual(socket.getaddrinfo("www.youtube.com", 443), ["system"])
        query.assert_not_called()

    def test_proxy_serves_http_and_connect_with_secure_names(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps([self.path, self.headers["Host"]]).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_port
        securedns.set_enabled(True)
        with patch.object(securedns, "_query", return_value=(["127.0.0.1"], 60)):
            flag, proxy = securedns.proxy_arguments()
            self.assertEqual(flag, "--proxy")
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy}))
            with opener.open(f"http://video.example.com:{port}/a?b=1", timeout=5) as r:
                self.assertEqual(json.load(r), ["/a?b=1", f"video.example.com:{port}"])
            address = ("127.0.0.1", int(proxy.rsplit(":", 1)[1]))
            with socket.create_connection(address, timeout=5) as s, s.makefile("rb") as f:
                s.sendall(f"CONNECT video.example.com:{port} HTTP/1.1\r\n\r\n".encode())
                self.assertIn(b" 200 ", f.readline())
                self.assertEqual(f.readline(), b"\r\n")
                s.sendall(b"GET /tunnel HTTP/1.0\r\nHost: x\r\n\r\n")
                self.assertIn(b"/tunnel", f.read())
            with socket.create_connection(address, timeout=5) as s:
                s.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                self.assertIn(b" 400 ", s.recv(1000))


if __name__ == "__main__":
    unittest.main()
