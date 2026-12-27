import hashlib
import importlib.util
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from mcdm import VERSION, browser, nativehost, updater  # noqa: E402

spec = importlib.util.spec_from_file_location("imzala", ROOT / "firefox" / "imzala.py")
imzala = importlib.util.module_from_spec(spec)
spec.loader.exec_module(imzala)


class FirefoxSigningTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def signed(self, signature=True, **gecko):
        manifest = {"version": VERSION, "browser_specific_settings": {"gecko": {
            "id": browser.FIREFOX_GECKO_ID, "update_url": browser.FIREFOX_UPDATE_URL, **gecko}}}
        path = self.tmp / "a.xpi"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("manifest.json", json.dumps(manifest))
            if signature:
                z.writestr("META-INF/mozilla.rsa", "x")
        return path

    def test_prepared_package_carries_the_update_address(self):
        browser.prepare_firefox(self.tmp / "Firefox")
        manifest = json.loads((self.tmp / "Firefox" / "manifest.json").read_text(encoding="utf-8"))
        gecko = manifest["browser_specific_settings"]["gecko"]
        self.assertEqual(gecko["update_url"], browser.FIREFOX_UPDATE_URL)
        self.assertTrue(gecko["update_url"].startswith("https://"))
        self.assertIn(updater.REPO, gecko["update_url"])
        self.assertIn(updater.REPO, browser.FIREFOX_RELEASES)
        self.assertEqual(manifest["version"], VERSION)
        self.assertEqual(browser.FIREFOX_GECKO_ID, nativehost.FIREFOX_ADDON_ID)

    def test_source_archive_for_reviewers(self):
        browser.prepare_firefox(self.tmp / "Firefox")
        with zipfile.ZipFile(imzala.source_archive(self.tmp / "Firefox", self.tmp)) as z:
            readme = z.read("README-REVIEWERS.md").decode()
            self.assertIn("extension/background.js", z.namelist())
        self.assertIn("9f57947a5bd530d8f00c5b3f2cb2a3492faa7e5d823315342d6a8656d0a6b7b7", readme)

    def test_update_manifest(self):
        xpi = self.signed()
        entry = imzala.update_manifest(xpi, "9.8.7")["addons"][browser.FIREFOX_GECKO_ID]["updates"][0]
        self.assertEqual(entry["version"], "9.8.7")
        self.assertEqual(entry["update_link"], f"{browser.FIREFOX_RELEASES}/download/v9.8.7/{browser.FIREFOX_XPI_NAME}")
        self.assertEqual(entry["update_hash"], "sha256:" + hashlib.sha256(xpi.read_bytes()).hexdigest())

    def test_signed_file_checks(self):
        imzala.check_signed(self.signed())
        for path_args in ({"signature": False}, {"id": "baska@local"}, {"update_url": None}):
            with self.subTest(path_args), self.assertRaises(SystemExit):
                imzala.check_signed(self.signed(**path_args))
        with self.assertRaises(SystemExit):
            imzala.check_signed(self.signed(), "0.0.1")

    def test_key_file_must_be_private_and_complete(self):
        path = self.tmp / "k.env"
        path.write_text("WEB_EXT_API_KEY=user:1:2\nWEB_EXT_API_SECRET=abc\n", encoding="utf-8")
        path.chmod(0o644)
        with self.assertRaises(SystemExit):
            imzala.read_keys(path)
        path.chmod(0o600)
        self.assertEqual(imzala.read_keys(path), {"WEB_EXT_API_KEY": "user:1:2", "WEB_EXT_API_SECRET": "abc"})
        path.write_text("WEB_EXT_API_KEY=user:1:2\n", encoding="utf-8")
        with self.assertRaises(SystemExit):
            imzala.read_keys(path)

    def test_published_update_file_is_for_this_addon(self):
        data = json.loads((ROOT / "firefox" / "updates.json").read_text(encoding="utf-8"))
        self.assertEqual(list(data["addons"]), [browser.FIREFOX_GECKO_ID])


if __name__ == "__main__":
    unittest.main()
