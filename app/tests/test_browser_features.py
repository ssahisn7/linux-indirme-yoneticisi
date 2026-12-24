import json
import unittest
from types import SimpleNamespace

from PySide6.QtCore import QObject

from mcdm.server import ServerController
from mcdm.settings import Settings


class BrowserFeaturesTest(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.server = ServerController.__new__(ServerController)
        QObject.__init__(self.server)
        self.server.settings = SimpleNamespace(serverPort=48213)
        self.server.store = SimpleNamespace(add=self._add)
        self.server.extension_connections = {}
        self.headers = {'host': '127.0.0.1:48213', 'x-mcdm-extension': 'chrome'}

    def _add(self, request):
        self.requests.append(request)
        return SimpleNamespace(id='test-id')

    def request(self, **values):
        body = json.dumps({'url': 'https://example.com/video.mp4', **values}).encode()
        return self.server.handle('POST', '/download', self.headers, body)

    def test_instagram_audio_track_only_with_cdn_pair(self):
        video, audio = 'https://a.fbcdn.net/v.mp4?x=1', 'https://a.fbcdn.net/a.mp4?x=2'
        self.assertEqual(self.request(url=video, audioUrl=audio, kind='video')[0], 200)
        self.assertEqual(self.requests[0].audioUrl, audio)
        self.assertEqual(self.request(audioUrl=audio)[0], 400)
        self.assertEqual(self.request(url=video, audioUrl='https://evil.test/a.mp4')[0], 400)

    def test_site_rule_path_and_languages(self):
        status, response = self.request(subdir='Videos/Example', audioLanguage='tr', subtitleLanguages='tr,en')
        self.assertEqual((status, response['ok']), (200, True))
        self.assertEqual((self.requests[0].subdir, self.requests[0].audioLanguage,
                          self.requests[0].subtitleLanguages), ('Videos/Example', 'tr', 'tr,en'))
        for subdir in ('../outside', 'CON', 'Videos/../outside', 'folder. '):
            self.assertEqual(self.request(subdir=subdir)[0], 400)
        self.assertEqual(self.request(audioLanguage='tr;bad')[0], 400)
        self.assertEqual(len(self.requests), 1)

    def test_preferred_audio_keeps_fallback(self):
        settings = SimpleNamespace(videoContainer='mp4', videoFormat='', videoMaxHeight=1080)
        args = Settings.ytdlp_format_arguments(settings, 'tr')
        self.assertIn('ba[language^=tr]', args[1])
        self.assertIn('/bv*', args[1])
        self.assertIn('/b', args[1])

    def test_download_specific_video_options(self):
        status, response = self.request(kind='video', videoMaxHeight=720, videoContainer='mkv')
        self.assertEqual((status, response['ok']), (200, True))
        self.assertEqual((self.requests[0].videoMaxHeight, self.requests[0].videoContainer), (720, 'mkv'))
        settings = SimpleNamespace(videoContainer='mp4', videoFormat='', videoMaxHeight=1080)
        args = Settings.ytdlp_format_arguments(settings, '', 720, 'mkv')
        self.assertIn('[height<=720]', args[1])
        self.assertIn('mkv', args)
        settings.videoFormat = 'best'
        self.assertIn('[height<=720]', Settings.ytdlp_format_arguments(settings, '', 720, 'mkv')[1])
        self.assertEqual(self.request(videoMaxHeight=True)[0], 400)
        self.assertEqual(self.request(videoContainer='../bad')[0], 400)


if __name__ == '__main__':
    unittest.main()
