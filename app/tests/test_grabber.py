"""Site Yakalayıcı: page charset, blocked pages, and links hidden by the type filter."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication

from mcdm import grabber


class CharsetTest(unittest.TestCase):
    def test_header_then_meta_then_utf8(self):
        self.assertEqual(grabber.page_charset('text/html; charset=windows-1254', b''), 'cp1254')
        self.assertEqual(grabber.page_charset('text/html', b'<head><meta charset="utf-8">'), 'utf-8')
        self.assertEqual(grabber.page_charset('text/html', b'<meta http-equiv="Content-Type" content="text/html; charset=ISO-8859-9">'),
                         'iso8859-9')
        self.assertEqual(grabber.page_charset('text/html', b'<html>'), 'utf-8')
        self.assertEqual(grabber.page_charset('text/html; charset=nonsense', b''), 'utf-8')

    def test_turkish_title_without_header_charset(self):
        html = '<html><head><meta charset="utf-8"><title>Türkçe Dublaj</title></head></html>'.encode()
        r = MagicMock(status_code=200, headers={'content-type': 'text/html'}, url='https://example.com/',
                      encoding='ISO-8859-1')
        r.iter_content.return_value = [html]
        with patch.object(grabber.requests, 'get', return_value=r):
            self.assertEqual(grabber.fetch_page('https://example.com/', 'UA')[1], 'Türkçe Dublaj')

    def test_cloudflare_challenge_is_blocked(self):
        r = MagicMock(status_code=403, headers={'cf-mitigated': 'challenge', 'server': 'cloudflare'})
        with patch.object(grabber.requests, 'get', return_value=r), self.assertRaises(grabber.Blocked) as e:
            grabber.fetch_page('https://example.com/', 'UA')
        self.assertTrue(e.exception.challenge)
        self.assertEqual(e.exception.status, 403)


class HiddenLinksTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_info_says_how_many_the_filter_hides(self):
        from mcdm.ui.grabber_dialog import GrabberDialog
        store = SimpleNamespace(settings=SimpleNamespace(captureGroupIDs=['archive']))
        links = [{'url': 'https://example.com/a.gif'}, {'url': 'https://example.com/tr?id=1'}]
        d = GrabberDialog(store, page_url='https://example.com/', title='Sayfa', links=links)
        self.assertEqual(d.table.rowCount(), 0)
        self.assertIn('2', d.info.text())
        from mcdm.i18n import _
        self.assertIn(_('{0} hidden by the filters above').format(2), d.info.text())
        for cb in d.cat_boxes.values():
            cb.setChecked(True)
        self.assertEqual(d.table.rowCount(), 2)
        self.assertNotIn('—', d.info.text())
        d.close()


if __name__ == '__main__':
    unittest.main()
