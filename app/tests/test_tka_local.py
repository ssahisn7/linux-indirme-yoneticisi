import io
import tempfile
import unittest
import urllib.error
import urllib.request
import zipfile
from unittest import mock
from pathlib import Path

from mcdm import tka_local


def zipped(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def opener(data):
    """urlopen stand-in: codeload sends no Content-Length."""
    return lambda req, timeout=0: _Ctx(io.BytesIO(data))


class _Ctx:
    def __init__(self, body):
        self.body, self.headers = body, {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        return self.body.read(n)


class ArchiveInstallTests(unittest.TestCase):
    def test_install_unpacks_under_the_repo_folder_and_serves_it(self):
        site = {"TurkAnimeTV__Arsiv-main/search.html": "<title>Arşiv</title>",
                "TurkAnimeTV__Arsiv-main/b/x.js": 'window.__TKA__["x"]=[];'}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "turkanime-arsiv")
            seen = []
            tka_local.install(lambda d, t: seen.append(d), root=root, opener=opener(zipped(site)))
            self.assertTrue(tka_local.installed(root))
            self.assertTrue(Path(root, "b", "x.js").is_file())
            self.assertFalse(any(Path(tmp).glob("*.part")))
            self.assertTrue(seen)
            url = tka_local.serve(root, port=0)   # any free port in the test
            self.addCleanup(tka_local.stop)
            with urllib.request.urlopen(url.replace("search.html", "b/x.js"), timeout=5) as r:
                self.assertEqual(r.read().decode(), 'window.__TKA__["x"]=[];')

    def test_an_archive_started_outside_the_app_is_seen(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "search.html").write_text("x", encoding="utf-8")
            url = tka_local.serve(Path(tmp), port=0)   # stands in for the user's own python -m http.server
            self.addCleanup(tka_local.stop)
            port = int(url.split(":")[2].split("/")[0])
            self.assertTrue(tka_local.running(port))
            tka_local.stop()
            self.assertFalse(tka_local.running(port))

    def test_no_server_of_ours_in_front_of_a_running_archive_or_without_a_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp, "empty")
            empty.mkdir()
            self.assertEqual(tka_local.serve(empty, port=8199), "http://127.0.0.1:8199/search.html")
            self.assertIsNone(tka_local._server)   # nothing installed: nothing to serve (was a 404 page)
            site = Path(tmp, "site")
            site.mkdir()
            Path(site, "search.html").write_text("x", encoding="utf-8")
            with mock.patch.object(tka_local, "running", return_value=True):
                tka_local.serve(site, port=8199)
            self.assertIsNone(tka_local._server)   # the user's own archive already answers there

    def test_a_vanished_copy_falls_back_to_the_next(self):
        """2026-11-17: the original archive's account was deleted and Kur answered 404."""
        site = zipped({"TurkAnimeTV_Arsiv-main/search.html": "<title>Arşiv</title>"})
        asked = []

        def flaky(req, timeout=0):
            asked.append(req.full_url)
            if len(asked) == 1:
                raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
            return _Ctx(io.BytesIO(site))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "turkanime-arsiv")
            tka_local.install(root=root, opener=flaky)
            self.assertTrue(tka_local.installed(root))
        self.assertEqual(asked, list(tka_local.ZIPS))

    def test_own_private_copy_first_with_a_token_and_the_public_ones_when_refused(self):
        site = zipped({"ssahisn7-turkanime-arsiv-bec6e12/search.html": "<title>Arşiv</title>"})
        for refuse, want in ((None, "kendi özel arşivin"), (401, "spiritkiller kopyası")):
            asked = []

            def fake(req, timeout=0):
                asked.append((req.full_url, req.get_header("Authorization")))
                if refuse and req.full_url == tka_local.OWN:
                    raise urllib.error.HTTPError(req.full_url, refuse, "Bad credentials", {}, None)
                return _Ctx(io.BytesIO(site))
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp, "turkanime-arsiv")
                self.assertEqual(tka_local.install(root=root, opener=fake, token=" tok "), want)
                self.assertTrue(tka_local.installed(root))
            self.assertEqual(asked[0], (tka_local.OWN, "Bearer tok"))
            self.assertTrue(all(auth is None for url, auth in asked[1:]))   # the token never goes to other copies
        with tempfile.TemporaryDirectory() as tmp:   # no token: the private copy is not even asked
            asked = []
            tka_local.install(root=Path(tmp, "a"), opener=fake)
            self.assertEqual([u for u, _a in asked], [tka_local.ZIPS[0]])

    def test_a_bad_download_keeps_the_old_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "turkanime-arsiv")
            root.mkdir()
            Path(root, "search.html").write_text("eski", encoding="utf-8")
            for bad in ({"TurkAnimeTV__Arsiv-main/README.md": "no site"},
                        {"TurkAnimeTV__Arsiv-main/../../evil.txt": "x", "TurkAnimeTV__Arsiv-main/search.html": "y"}):
                with self.assertRaises(ValueError):
                    tka_local.install(root=root, opener=opener(zipped(bad)))
                self.assertEqual(Path(root, "search.html").read_text(encoding="utf-8"), "eski")
            self.assertFalse(Path(tmp, "evil.txt").exists())


if __name__ == "__main__":
    unittest.main()
