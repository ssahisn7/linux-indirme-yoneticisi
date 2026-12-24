import unittest
from unittest import mock

from mcdm import i18n
from mcdm.logview import failure_hint, friendly_log

# The mail.ru log from the user's screenshot (2026-11-04), URLs shortened.
RAW = r"""WARNING: [generic] Falling back on generic information extractor
MCFMT|unknown|mp4|avc1.640028|mp4a.40.2|NA|video_1+audio_und_mp4a|None
Seçilen: unknown · MP4 · avc1
[info] video_1 mp4 + audio_und_mp4a m4a audio only
→ stream is not a plain https file (http_dash_segments, http_dash_segments)
→ Çok bağlantılı indirme mümkün değil; doğrudan yt-dlp kullanılıyor…
[generic] Extracting URL: https://cdn61.my.mail.ru/hv/73960559.mp4/stream.mpd
[generic] stream.mpd?slave[]=s:http://10.146.243: Downloading webpage
[redirect] Following redirect to https://cdn61.my.mail.ru/hv/73960559.mp4/stream.mpd
[generic] Extracting URL: https://cdn61.my.mail.ru/hv/73960559.mp4/stream.mpd
[generic] stream.mpd?slave[]=s:http://10.146.243: Downloading webpage
WARNING: [generic] Falling back on generic information extractor
[generic] stream.mpd?slave[]=s:http://10.146.243: Extracting information
[info] stream.mpd?slave[]=s:http://10.146.243: Downloading 1 format(s): video_1+audio_und_mp4a
[dashsegments] Total fragments: 36
[download] Destination: D:\Video\clip [0E56].fvideo_1.mp4
[dashsegments] Total fragments: 13
[download] Destination: D:\Video\clip [0E56].faudio_und_mp4a.m4a
[Merger] Merging formats into "D:\Video\clip [0E56].mp4"
Deleting original file D:\Video\clip [0E56].fvideo_1.mp4 (pass -k to keep)
[VideoRemuxer] Not remuxing media file "D:\Video\clip [0E56].mp4"; already is in target format mp4
D:\Video\clip [0E56].mp4
"""


class FriendlyLogTest(unittest.TestCase):
    def test_mail_ru_log_reads_as_steps(self):
        with mock.patch.object(i18n, "_lang", "tr"):
            text = friendly_log(RAW)
        self.assertNotIn("MCFMT", text)
        self.assertNotIn("[generic]", text)
        self.assertNotIn("stream is not a plain", text)
        self.assertEqual(text.count("Video sayfası okunuyor…"), 2)   # before and after the redirect
        self.assertIn("Seçilen: MP4 · avc1", text)
        self.assertIn("Video indiriliyor… (36 parça)", text)
        self.assertIn("Ses indiriliyor… (13 parça)", text)
        self.assertIn("Video ve ses tek dosyada birleştiriliyor…", text)
        self.assertTrue(text.endswith("Kaydedildi: D:\\Video\\clip [0E56].mp4"), text)

    def test_error_is_kept(self):
        with mock.patch.object(i18n, "_lang", "en"):
            self.assertEqual(friendly_log("ERROR: [generic] Unable to download webpage: HTTP Error 403"),
                             "Error: [generic] Unable to download webpage: HTTP Error 403")

    def test_old_yt_dlp_and_unsolved_youtube_challenge_are_explained(self):
        raw = ("WARNING: Your yt-dlp version (2026.08.19) is older than 90 days!\n"
               "WARNING: [youtube] [jsc] Error solving n challenge request using \"deno\" provider\n"
               "WARNING: [youtube] x: n challenge solving failed: Some formats may be missing.\n"
               "ERROR: [youtube] x: Requested format is not available.\n")
        with mock.patch.object(i18n, "_lang", "tr"):
            text = friendly_log(raw)
            self.assertIn("yt-dlp 3 aydan eski", text)
            self.assertEqual(text.count("YouTube'un koruması çözülemedi"), 1)   # two raw lines, one sentence
            self.assertIn("yt-dlp eski olduğu için", failure_hint(raw))
            self.assertIn("yt-dlp ve deno", failure_hint(raw.split("\n", 1)[1]))   # up-to-date yt-dlp
            self.assertEqual(failure_hint("ERROR: HTTP Error 403"), "")


if __name__ == "__main__":
    unittest.main()
