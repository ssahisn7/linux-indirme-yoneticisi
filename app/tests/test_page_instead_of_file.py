import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mcdm.segmented import SegmentedDownloader  # noqa: E402

PAGE = b"\n<!DOCTYPE html>\n<html><title>Downloads</title></html>"
FILE = b"MZ" + bytes(5000)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        browser = "Mozilla" in self.headers.get("User-Agent", "")
        page = self.path in ("/always.exe", "/page.html") or (self.path == "/setup.exe" and browser)
        body = PAGE if page else FILE
        self.send_response(200)
        self.send_header("Content-Type", "text/html" if page or self.path == "/mislabelled.exe" else "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class PageInsteadOfFileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def download(self, name):
        with tempfile.TemporaryDirectory() as folder:
            part, done, result = Path(folder) / "x.part", threading.Event(), []
            dl = SegmentedDownloader(f"http://127.0.0.1:{self.server.server_port}/{name}",
                                     {"user-agent": "Mozilla/5.0"}, str(part), 4)
            dl.on_finish = lambda err: (result.append(err), done.set())
            dl.start()
            self.assertTrue(done.wait(10))
            return result[0], part.read_bytes() if part.exists() else b""

    def test_the_file_is_asked_for_again_without_the_browser_name(self):
        self.assertEqual(self.download("setup.exe"), (None, FILE))

    def test_a_page_is_never_saved_as_a_program(self):
        err, data = self.download("always.exe")
        self.assertIsNotNone(err)
        self.assertEqual(data, b"")

    def test_real_pages_and_mislabelled_files_still_download(self):
        self.assertEqual(self.download("page.html"), (None, PAGE))
        self.assertEqual(self.download("mislabelled.exe"), (None, FILE))


if __name__ == "__main__":
    unittest.main()
