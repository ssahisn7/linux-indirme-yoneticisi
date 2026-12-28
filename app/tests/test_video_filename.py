import os
import json
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from mcdm.video import full_video_url, has_audio, is_instagram_cdn, output_template
from mcdm import video


class VideoFilenameTest(unittest.TestCase):
    def test_hls_ts_is_real_mp4_and_temporary_fixup_is_removed(self):
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'episode [item].mp4'
            scratch=path.with_suffix('.temp.mp4')
            subprocess.run([video.locate_ffmpeg(),'-v','error','-f','lavfi','-i','testsrc2=size=160x90:rate=12',
                '-f','lavfi','-i','sine=frequency=440:sample_rate=44100','-t','1','-c:v','libx264','-c:a','aac','-f','mpegts',str(path)],
                capture_output=True,check=True,creationflags=video.CREATE_NO_WINDOW)
            scratch.write_bytes(b'invalid old fixup')
            original=path.read_bytes()
            with patch('mcdm.video.shutil.disk_usage',return_value=SimpleNamespace(free=0)):
                with self.assertRaisesRegex(ValueError,'boş alan'):
                    video.normalise_mp4(str(path))
            self.assertEqual(path.read_bytes(),original)
            self.assertFalse(scratch.exists())
            video.normalise_mp4(str(path))
            data=json.loads(subprocess.check_output([video.locate_ffprobe(),'-v','error','-show_format','-show_streams','-of','json',str(path)],creationflags=video.CREATE_NO_WINDOW))
            self.assertIn('mp4',data['format']['format_name'].split(','))
            self.assertTrue(any(s['codec_type']=='video' and s['height']==90 for s in data['streams']))
            self.assertTrue(any(s['codec_type']=='audio' for s in data['streams']))
            self.assertFalse(scratch.exists())
            self.assertEqual(list(Path(folder).iterdir()),[path])

    def test_meaningless_extension_is_replaced_by_the_real_container(self):
        ts=(b'G'+b'\x00'*187)*3
        cases=[('a [x.2.1].1',b'\x1a\x45\xdf\xa3\x9f\x42\x82\x84webm','a [x.2.1].webm'),
               ('a.1',b'\x1a\x45\xdf\xa3\x9f\x42\x82\x88matroska','a.mkv'),
               ('a.1',b'\x00\x00\x00\x20ftypisom','a.mp4'),('a.php',ts,'a.ts'),
               ('a.1',b'unknown','a.1'),('a.mp4',b'\x1a\x45\xdf\xa3webm','a.mp4')]
        with tempfile.TemporaryDirectory() as folder:
            for name,data,want in cases:
                with self.subTest(want=want):
                    path=os.path.join(folder,name)
                    with open(path,'wb') as f: f.write(data)
                    self.assertEqual(video.name_with_media_extension(path),want)

    def test_failed_job_cleanup_only_removes_its_own_parts(self):
        from pathlib import Path
        from mcdm.store import DownloadStore
        with tempfile.TemporaryDirectory() as folder:
            own=Path(folder)/'.dm-ABC-0.part';other=Path(folder)/'.dm-OTHER-0.part';final=Path(folder)/'episode.mp4'
            for p in (own,other,final): p.write_bytes(b'fixture')
            item=SimpleNamespace(id='ABC',directory=folder)
            store=SimpleNamespace(destination_directory=lambda _:folder)
            with patch('mcdm.store._remove_later',side_effect=lambda p:Path(p).unlink()):
                DownloadStore._remove_parts(store,item)
            self.assertFalse(own.exists())
            self.assertTrue(other.exists() and final.exists())

    def test_invalid_hls_container_is_not_reported_completed(self):
        from unittest.mock import Mock
        job=video.VideoJob.__new__(video.VideoJob)
        job.proc=SimpleNamespace(wait=lambda:0);job._readers=[];job._hls=True;job._killed=False
        job._final_path='episode.mp4';job.url='https://cdn.example/master.m3u8';job.on_finish=Mock()
        with patch('mcdm.video.normalise_mp4',side_effect=ValueError('invalid MP4')):
            job._wait()
        self.assertIsInstance(job.on_finish.call_args.args[0],ValueError)

    def test_hls_uses_requested_single_fragment_connection(self):
        with patch('mcdm.video.subprocess.Popen') as proc, patch('mcdm.video.threading.Thread'), \
                patch('mcdm.video.locate_ffmpeg',return_value=None),patch('mcdm.video.locate_deno',return_value=None):
            video.VideoJob('yt-dlp','https://cdn.example/master.m3u8','.',[],{},None,False,
                           lambda *_:None,lambda *_:None,lambda *_:None,fragment_connections=1)
            args=proc.call_args.args[0]
            self.assertEqual(args[args.index('-N')+1],'1')

    def test_instagram_range_query_is_not_used_as_full_video(self):
        url = "https://instagram.fesb5-1.fna.fbcdn.net/video.mp4?oh=signed&bytestart=5784793&byteend=6093899"
        self.assertEqual(full_video_url(url),
                         "https://instagram.fesb5-1.fna.fbcdn.net/video.mp4?oh=signed")
        self.assertEqual(full_video_url("https://example.com/video.mp4?bytestart=1"),
                         "https://example.com/video.mp4?bytestart=1")
        self.assertTrue(is_instagram_cdn(url))
        self.assertFalse(is_instagram_cdn("https://example.com/video.mp4"))

    def test_instagram_signed_in_404_retries_without_cookies(self):
        err = "ERROR: [Instagram] ABC: Video info extraction failed: HTTP Error 404: Not Found (caused by <HTTPError 404>)"
        self.assertTrue(video.needs_cookieless_retry("https://www.instagram.com/reel/ABC/", err))
        self.assertFalse(video.needs_cookieless_retry("https://example.com/reel/ABC/", err))
        self.assertFalse(video.needs_cookieless_retry("https://www.instagram.com/reel/ABC/", "ERROR: HTTP Error 403"))
        self.assertTrue(video.needs_cookieless_retry("https://youtu.be/x", "ERROR: The page needs to be reloaded."))

    def test_audio_probe_reports_missing_stream_only_when_verified(self):
        with patch("mcdm.video.locate_ffprobe", return_value="ffprobe"), patch(
                "mcdm.video.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=b"")):
            self.assertFalse(has_audio("video.mp4"))
        with patch("mcdm.video.locate_ffprobe", return_value="ffprobe"), patch(
                "mcdm.video.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=b"1\n")):
            self.assertTrue(has_audio("video.mp4"))
        with patch("mcdm.video.locate_ffprobe", return_value=None):
            self.assertIsNone(has_audio("video.mp4"))

    def test_cdn_name_and_custom_name_are_bounded(self):
        template = output_template("videos")
        self.assertEqual(template, os.path.join("videos", "%(title).80B [%(id).32B].%(ext)s"))
        self.assertEqual(output_template("videos", "x" * 120 + "%"),
                         os.path.join("videos", "x" * 80 + " [%(id).32B].%(ext)s"))
        self.assertEqual(output_template("videos", "50% done"),
                         os.path.join("videos", "50%% done [%(id).32B].%(ext)s"))

    def test_a_long_season_title_keeps_its_episode(self):
        title = "As a Reincarnated Aristocrat, I'll Use My Appraisal Skill to Rise in the World"   # 78 characters
        name = output_template("v", f"{title} - S02E07")
        self.assertTrue(name.startswith(os.path.join("v", "As a Reincarnated Aristocrat")))
        self.assertIn(" - S02E07 [%(id).32B]", name)
        self.assertLessEqual(len(os.path.basename(name).split(" [%(id)")[0]), 80)

    def test_each_item_has_a_stable_output_name(self):
        first = output_template("videos", "2160p.original", "ITEM-1")
        second = output_template("videos", "2160p.original", "ITEM-2")
        self.assertEqual(first, os.path.join("videos", "2160p.original [%(id).32B] [ITEM-1].%(ext)s"))
        self.assertNotEqual(first, second)
        self.assertEqual(first, output_template("videos", "2160p.original", "ITEM-1"))


if __name__ == "__main__":
    unittest.main()
