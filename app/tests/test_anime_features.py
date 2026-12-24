"""Ayarlar ▸ Genel ▸ Anime özellikleri: off on new installs, kept on for existing ones, enforced by the bridge."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication

from mcdm import settings as settings_module
from mcdm.server import ServerController


class AnimeFeaturesSettingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = patch.object(settings_module.paths, 'data_dir', return_value=Path(self.tmp.name))
        p.start()
        self.addCleanup(p.stop)
        self.file = Path(self.tmp.name) / 'settings.json'

    def test_new_install_starts_off(self):
        self.assertFalse(settings_module.Settings().animeFeatures)

    def test_existing_install_without_the_key_keeps_anime_on(self):
        self.file.write_text(json.dumps({'segmentCount': 4}), encoding='utf-8')
        self.assertTrue(settings_module.Settings().animeFeatures)

    def test_saved_choice_wins(self):
        self.file.write_text(json.dumps({'animeFeatures': False}), encoding='utf-8')
        s = settings_module.Settings()
        self.assertFalse(s.animeFeatures)
        s.animeFeatures = True
        self.assertTrue(settings_module.Settings().animeFeatures)


class AnimeBridgeTest(unittest.TestCase):
    def setUp(self):
        self.server = ServerController.__new__(ServerController)
        QObject.__init__(self.server)
        self.server.settings = SimpleNamespace(serverPort=48213, animeFeatures=False, ytdlpPath='', capture_extensions=[])
        self.server.store = SimpleNamespace(active_count=0)
        self.server.extension_connections = {}
        self.headers = {'host': '127.0.0.1:48213', 'x-mcdm-extension': 'chrome'}

    def test_anime_endpoints_refused_while_off(self):
        for method, path in (('GET', '/seasons/next?client=x'), ('GET', '/anizium/lookup/next?client=x'),
                             ('POST', '/animecix/open'), ('POST', '/turkanime/open'), ('POST', '/seasons/preview')):
            status, body = self.server.handle(method, path, self.headers, b'{}')
            self.assertEqual(status, 403, path)
            self.assertIn('Anime', body['error'])

    def test_ping_tells_the_extension(self):
        self.assertIs(self.server.handle('GET', '/ping', self.headers, b'')[1]['animeFeatures'], False)
        self.server.settings.animeFeatures = True
        self.assertIs(self.server.handle('GET', '/ping', self.headers, b'')[1]['animeFeatures'], True)


class AnimeSettingsTabTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_sites_tab_follows_the_checkbox(self):
        from PySide6.QtWidgets import QCheckBox
        from mcdm.settings import DEFAULTS
        from mcdm.ui.settings_dialog import SITES_TAB, SettingsDialog
        ctx = SimpleNamespace(settings=SimpleNamespace(**DEFAULTS))
        with patch.object(SettingsDialog, '_tick'), patch.object(SettingsDialog, '_refresh_versions'), \
                patch('mcdm.ui.settings_dialog.browser.installed_browsers', return_value=[]):
            dialog = SettingsDialog(ctx)
        self.assertFalse(dialog.tabs.isTabVisible(SITES_TAB))
        box = next(b for b in dialog.findChildren(QCheckBox) if b.text().startswith('Anime özellikleri'))
        box.setChecked(True)
        self.assertTrue(ctx.settings.animeFeatures)
        self.assertTrue(dialog.tabs.isTabVisible(SITES_TAB))
        dialog.close()


if __name__ == '__main__':
    unittest.main()
