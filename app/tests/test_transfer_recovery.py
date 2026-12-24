import os
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from mcdm.segmented import SegmentedDownloader, make_segments, retry_after
from mcdm.fastvideo import FastVideoJob
from mcdm.store import DownloadStore
from mcdm.models import DownloadItem, Segment
from mcdm.settings import Settings
from PySide6.QtCore import QCoreApplication


class TransferRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.backoff = patch('mcdm.segmented.RATE_LIMIT_BACKOFF', .01)
        self.backoff.start()
        self.addCleanup(self.backoff.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.payload = bytes(range(256)) * 8192
        self.block_tail = False
        self.truncate = False
        self.ranges = []
        self.ports = []
        self.fail_next_connection = False
        self.blocked_connections = set()
        self.fail_requests = 0
        self.max_range_size = None
        self.wrong_range = False
        self.ignore_ranges = False
        self.cut_single = False
        self.drop_first = set()       # range starts whose first response is cut half way (connection lost)
        fixture = self
        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, *args):
                pass
            def handle(self):
                try:
                    super().handle()
                except ConnectionError:
                    pass  # Closing a streamed response can reset the fixture's keep-alive socket.
            def do_GET(self):
                match = re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers.get("Range", ""))
                if fixture.ignore_ranges:
                    match = None
                a, b = (int(match[1]), int(match[2])) if match else (0, len(fixture.payload)-1)
                fixture.ranges.append((a,b))
                fixture.ports.append(self.client_address[1])
                if fixture.fail_requests or (fixture.max_range_size is not None and b-a+1 > fixture.max_range_size):
                    fixture.fail_requests = max(0,fixture.fail_requests-1)
                    self.send_response(502); self.send_header("Content-Length","0"); self.end_headers(); return
                if fixture.fail_next_connection:
                    fixture.fail_next_connection = False
                    fixture.blocked_connections.add(self.client_address[1])
                if self.client_address[1] in fixture.blocked_connections:
                    self.send_response(503); self.send_header("Content-Length","0"); self.end_headers(); return
                if fixture.block_tail and a >= len(fixture.payload)//2:
                    time.sleep(.1)  # Let the successful range finish before the fixture rejects the tail.
                    self.send_response(503); self.send_header("Content-Length","0"); self.end_headers(); return
                if fixture.truncate and b-a > 1023:
                    b = a+1023
                data = fixture.payload[a:b+1]
                self.send_response(206 if match else 200)
                self.send_header("Content-Length",str(len(data)))
                self.send_header("Content-Range",f"bytes {a+1 if fixture.wrong_range else a}-{b}/{len(fixture.payload)}")
                self.send_header("Accept-Ranges","bytes")
                self.end_headers()
                if a in fixture.drop_first:
                    fixture.drop_first.discard(a)
                    self.wfile.write(data[:len(data)//2])
                    self.close_connection = True
                elif fixture.cut_single and not match:
                    self.wfile.write(data[:len(data)//2])
                    self.close_connection = True
                else:
                    self.wfile.write(data)
        self.server = ThreadingHTTPServer(("127.0.0.1",0),Handler)
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/video.mp4"

    def tearDown(self):
        self.server.shutdown(); self.server.server_close(); self.temp.cleanup()

    def test_pause_does_not_wait_for_blocking_response_close(self):
        release = threading.Event()
        class Response:
            def close(self):
                release.wait(3)
        dl = SegmentedDownloader(self.url,{},str(self.root/'part'),2)
        dl._responses.add(Response())
        start = time.monotonic()
        dl.stop()
        elapsed = time.monotonic()-start
        release.set()
        self.assertLess(elapsed,.5)

    def test_retry_after_and_rate_limit_wait_without_recovery_connections(self):
        from email.utils import formatdate
        self.assertEqual(retry_after('12'),12)
        self.assertEqual(retry_after('bad'),0)
        self.assertAlmostEqual(retry_after(formatdate(time.time()+60,usegmt=True)),60,delta=2)
        from types import SimpleNamespace
        dl=SegmentedDownloader(self.url,{},str(self.root/'part'),1)
        responses=[SimpleNamespace(status_code=s,headers={'Retry-After':'1'},close=lambda:None) for s in (429,503,200)]
        called=[]
        def request(*_):
            called.append(time.monotonic())
            return responses[len(called)-1]
        dl._request=request
        self.assertEqual(dl._get(None).status_code,200)
        self.assertEqual(len(called),3)
        self.assertGreaterEqual(called[1]-called[0],.95)
        self.assertGreaterEqual(called[2]-called[1],.95)
        self.assertEqual(dl._segments,[])

    def test_one_connection_uses_resumable_range(self):
        dl=SegmentedDownloader(self.url,{},str(self.root/'part'),1)
        finished=threading.Event(); errors=[]
        dl.on_finish=lambda error:(errors.append(error),finished.set())
        dl.start(); self.assertTrue(finished.wait(10))
        self.assertEqual(errors,[None])
        self.assertEqual(len(dl._segments),1)
        self.assertTrue(dl._segments[0].done)
        self.assertEqual((self.root/'part').read_bytes(),self.payload)

    def test_single_stream_cut_saves_prefix_and_resumes_only_missing_bytes(self):
        self.ignore_ranges=True; self.cut_single=True
        part=self.root/'part'
        dl=SegmentedDownloader(self.url,{},str(part),1)
        finished=threading.Event(); errors=[]
        dl.on_finish=lambda error:(errors.append(error),finished.set())
        dl.start(); self.assertTrue(finished.wait(10))
        prefix=len(self.payload)//2
        self.assertIsNotNone(errors[0])
        self.assertEqual(part.read_bytes(),self.payload[:prefix])
        self.assertEqual(dl._snapshot()[0].received,prefix)
        self.ignore_ranges=False; self.cut_single=False; self.ranges.clear()
        resumed=SegmentedDownloader(self.url,{},str(part),1,resume_segments=dl._snapshot(),resume_total=len(self.payload))
        finished.clear(); errors.clear()
        resumed.on_finish=lambda error:(errors.append(error),finished.set())
        resumed.start(); self.assertTrue(finished.wait(10))
        self.assertEqual(errors,[None])
        self.assertEqual(self.ranges,[(prefix,len(self.payload)-1)])
        self.assertEqual(part.read_bytes(),self.payload)

    def test_server_ignoring_resume_cannot_overwrite_partial(self):
        self.ignore_ranges=True
        prefix=len(self.payload)//2
        part=self.root/'part'; part.write_bytes(self.payload[:prefix])
        dl=SegmentedDownloader(self.url,{},str(part),1,resume_segments=[Segment(0,len(self.payload)-1,prefix)],resume_total=len(self.payload))
        finished=threading.Event(); errors=[]
        dl.on_finish=lambda error:(errors.append(error),finished.set())
        dl.start(); self.assertTrue(finished.wait(10))
        self.assertIn('HTTP 200',str(errors[0]))
        self.assertEqual(part.read_bytes(),self.payload[:prefix])
        self.assertEqual(len(self.ranges),1)

    def test_legacy_empty_single_stream_state_recovers_existing_prefix(self):
        prefix=len(self.payload)//2
        part=self.root/'.dm-test-job-0.part'; part.write_bytes(self.payload[:prefix])
        job=self.job({'formats':['mp4'],'streams':[{'total':len(self.payload),'segments':[]}]})
        job.segments=1
        job._run()
        self.assertEqual(self.errors,[])
        self.assertEqual(self.ranges,[(prefix,len(self.payload)-1)])
        self.assertEqual((self.root/'video.mp4').read_bytes(),self.payload)

    def test_unmatched_resume_state_preserves_partial_instead_of_restarting(self):
        part=self.root/'.dm-test-job-0.part'; part.write_bytes(b'keep this partial')
        job=self.job({'formats':['different-format'],'streams':[]})
        job._run()
        self.assertTrue(self.errors)
        self.assertEqual(self.fallback,[])
        self.assertEqual(self.ranges,[])
        self.assertEqual(part.read_bytes(),b'keep this partial')

    def test_failed_range_uses_a_new_connection_and_preserves_prefix(self):
        self.fail_next_connection = True
        part = self.root / 'part'
        prefix = len(self.payload)//2
        part.write_bytes(self.payload[:prefix] + bytes(len(self.payload)-prefix))
        dl = SegmentedDownloader(self.url, {}, str(part), 1,
            resume_segments=[Segment(0,len(self.payload)-1,prefix)], resume_total=len(self.payload))
        finished = threading.Event(); errors=[]
        dl.on_finish = lambda error: (errors.append(error), finished.set())
        dl.start(); self.assertTrue(finished.wait(10))
        self.assertEqual(errors, [None])
        self.assertEqual(len(self.ports), 2)
        self.assertNotEqual(self.ports[0], self.ports[1])
        self.assertEqual(self.ranges, [(prefix,len(self.payload)-1)]*2)
        self.assertEqual(part.read_bytes(), self.payload)

    def test_full_disk_write_is_a_disk_error_at_once_and_keeps_the_partial(self):
        import builtins, errno
        prefix = len(self.payload)//2
        part = self.root/'part'; part.write_bytes(self.payload[:prefix] + bytes(len(self.payload)-prefix))
        real_open = builtins.open
        class FullDisk:
            def __init__(self, f): self.f = f
            def __enter__(self): return self
            def __exit__(self, *exc): self.f.close()
            def seek(self, n): self.f.seek(n)
            def write(self, data): raise OSError(errno.ENOSPC, "No space left on device")   # Linux: no winerror
        def full_disk_open(path, mode='r', *args, **kwargs):
            f = real_open(path, mode, *args, **kwargs)
            return FullDisk(f) if mode == 'r+b' else f
        dl = SegmentedDownloader(self.url, {}, str(part), 1,
            resume_segments=[Segment(0,len(self.payload)-1,prefix)], resume_total=len(self.payload))
        finished = threading.Event(); errors=[]
        dl.on_finish = lambda error: (errors.append(error), finished.set())
        with patch('mcdm.segmented.open', full_disk_open, create=True):
            dl.start(); self.assertTrue(finished.wait(5))   # a network error would be retried for much longer
        self.assertEqual(errors[0].errno, errno.ENOSPC)
        self.assertEqual(len(self.ranges), 1)                # no retry, no recovery connection
        self.assertEqual(dl._snapshot()[0].received, prefix)
        self.assertEqual(part.read_bytes()[:prefix], self.payload[:prefix])

    def test_new_part_file_gets_its_blocks_up_front_where_posix_fallocate_exists(self):
        dl = SegmentedDownloader(self.url, {}, str(self.root/'part'), 2)
        with patch.object(os, 'posix_fallocate', create=True) as fallocate:
            dl._open_part(True, 4096)
        self.assertEqual(fallocate.call_args[0][1:], (0, 4096))
        self.assertEqual((self.root/'part').stat().st_size, 0)   # the (mocked) call did it, not truncate

    def test_eight_connections_with_dropped_connections_give_the_exact_file(self):
        import hashlib
        self.payload = os.urandom(4 * 1024 * 1024 + 7)   # not periodic: a misplaced block changes the hash
        starts = [s.start for s in make_segments(len(self.payload), 8)]
        self.drop_first = set(starts[2:7])               # five connections lose the line half way and retry
        part = self.root/'part'
        dl = SegmentedDownloader(self.url, {}, str(part), 8, min_segment_size=1)
        finished = threading.Event(); errors=[]; statuses=[]
        dl.on_finish = lambda error: (errors.append(error), finished.set())
        dl.on_status = statuses.append
        dl.start(); self.assertTrue(finished.wait(30))
        self.assertEqual(errors, [None])
        self.assertEqual(self.drop_first, set())         # every drop really happened
        self.assertEqual(len(dl._segments), 8)
        self.assertEqual(hashlib.sha256(part.read_bytes()).hexdigest(), hashlib.sha256(self.payload).hexdigest())

    def test_paused_downloader_cannot_overwrite_a_resumed_one(self):
        # 25 GB film: the first downloader was paused while Python's truncate() was still writing zeros, and
        # the resumed one's data ahead of those zeros was lost at the start of segments 3-7.
        import hashlib
        self.payload = os.urandom(2 * 1024 * 1024)
        part = self.root/'part'
        first = SegmentedDownloader(self.url, {}, str(part), 8, min_segment_size=1)
        first._stopped = True
        first._run_multi(create=True, total=len(self.payload))
        self.assertFalse(part.exists())                  # a stopped downloader leaves the part file alone
        resumed = SegmentedDownloader(self.url, {}, str(part), 8, min_segment_size=1)
        finished = threading.Event(); errors=[]
        resumed.on_finish = lambda error: (errors.append(error), finished.set())
        resumed.start(); self.assertTrue(finished.wait(30))
        self.assertEqual(errors, [None])
        self.assertEqual(hashlib.sha256(part.read_bytes()).digest(), hashlib.sha256(self.payload).digest())

    @unittest.skipUnless(os.name == 'nt', 'Windows only: truncate() writes zeros there')
    def test_windows_part_file_gets_its_size_without_writing_zeros(self):
        import ctypes
        size = 8 * 1024**3
        dl = SegmentedDownloader(self.url, {}, str(self.root/'part'), 8)
        start = time.monotonic()
        dl._open_part(True, size)
        self.assertLess(time.monotonic() - start, 2)     # writing 8 GB of zeros takes far longer
        self.assertEqual((self.root/'part').stat().st_size, size)
        FILE_ATTRIBUTE_SPARSE_FILE = 0x200
        self.assertTrue(ctypes.windll.kernel32.GetFileAttributesW(str(self.root/'part')) & FILE_ATTRIBUTE_SPARSE_FILE)

    def test_integrity_check_never_reports_a_short_or_gapped_file_as_complete(self):
        n = len(self.payload)
        part = self.root/'part'
        cases = {
            'diskteki dosya': ([Segment(0, n-1, n)], self.payload[:-1]),                        # short file
            'hiçbir parçaya ait değil': ([Segment(0, 99, 100), Segment(200, n-1, n-200)], self.payload),   # gap
            'iki parçaya birden': ([Segment(0, 199, 200), Segment(100, n-1, n-100)], self.payload),         # overlap
        }
        for expected, (segments, data) in cases.items():
            part.write_bytes(data); self.ranges.clear()
            dl = SegmentedDownloader(self.url, {}, str(part), 2, resume_segments=segments, resume_total=n)
            finished = threading.Event(); errors=[]
            dl.on_finish = lambda error: (errors.append(error), finished.set())
            dl.start(); self.assertTrue(finished.wait(10))
            self.assertIsNotNone(errors[0], expected)
            self.assertIn(expected, str(errors[0]))
            self.assertEqual(self.ranges, [])            # nothing missing to fetch, so nothing was requested

    def test_integrity_check_downloads_a_missing_segment_again(self):
        n = len(self.payload)
        part = self.root/'part'; part.write_bytes(self.payload[:n//2] + bytes(n - n//2))
        dl = SegmentedDownloader(self.url, {}, str(part), 2,
            resume_segments=[Segment(0, n//2-1, n//2), Segment(n//2, n-1, 0)], resume_total=n)
        real = dl._run_multi
        calls = []
        def first_pass_skips_the_tail(create, total, again=False):
            calls.append(again)
            if not again:
                return dl._finish_multi(total, again)   # as if the loop ended with segment 2 not done
            return real(create, total, again)
        dl._run_multi = first_pass_skips_the_tail
        finished = threading.Event(); errors=[]; statuses=[]
        dl.on_finish = lambda error: (errors.append(error), finished.set())
        dl.on_status = statuses.append
        dl.start(); self.assertTrue(finished.wait(10))
        self.assertEqual(errors, [None])
        self.assertEqual(calls, [False, True])
        self.assertTrue(any('Bütünlük kontrolü' in s for s in statuses))
        self.assertEqual(part.read_bytes(), self.payload)

    def test_no_room_for_the_part_file_fails_before_any_data_is_requested(self):
        import errno
        dl = SegmentedDownloader(self.url, {}, str(self.root/'part'), 2)
        finished = threading.Event(); errors=[]
        dl.on_finish = lambda error: (errors.append(error), finished.set())
        with patch.object(os, 'posix_fallocate', create=True, side_effect=OSError(errno.ENOSPC, "No space left on device")):
            dl.start(); self.assertTrue(finished.wait(10))
        self.assertEqual(errors[0].errno, errno.ENOSPC)
        self.assertEqual(self.ranges, [(0, 0)])                  # only the size probe

    def test_short_responses_with_progress_do_not_exhaust_retry_budget(self):
        self.payload = bytes(range(256))*32
        self.truncate = True
        dl = SegmentedDownloader(self.url,{},str(self.root/'part'),2,min_segment_size=1)
        finished = threading.Event(); errors=[]; statuses=[]
        dl.on_finish=lambda error:(errors.append(error),finished.set())
        dl.on_status=statuses.append
        with patch('mcdm.segmented.MAX_ATTEMPTS',2):
            dl.start(); self.assertTrue(finished.wait(15))
        self.assertEqual(errors,[None])
        self.assertEqual((self.root/'part').read_bytes(),self.payload)
        self.assertTrue(statuses)

    def run_recovery(self, segments):
        part = self.root/'part'
        data = bytearray(self.payload)
        for s in segments:
            data[s.start+s.received:s.end+1] = bytes(s.length-s.received)
        part.write_bytes(data)
        dl = SegmentedDownloader(self.url,{},str(part),8,resume_segments=segments,resume_total=len(data))
        finished = threading.Event(); errors=[]; statuses=[]
        dl.on_finish=lambda error:(errors.append(error),finished.set())
        dl.on_status=statuses.append
        dl.start(); self.assertTrue(finished.wait(25))
        return dl,errors,statuses,part

    def test_ninth_recovery_connection_owns_only_missing_bytes(self):
        self.payload = bytes(range(256))*32
        segments = make_segments(len(self.payload),8)
        for s in segments:
            s.received = s.length
        segments[5].received = 128
        start, end = segments[5].start+128,segments[5].end
        self.fail_requests = 2
        dl,errors,statuses,part = self.run_recovery(segments)
        self.assertEqual(errors,[None])
        self.assertEqual(len(dl._segments),9)
        self.assertEqual((dl._segments[8].start,dl._segments[8].end),(start,end))
        self.assertTrue(all(s.done for s in dl._segments))
        self.assertEqual(sum(s.length for s in dl._segments),len(self.payload))
        self.assertTrue(any('9. kurtarma' in s for s in statuses),statuses)
        self.assertEqual(self.ranges,[(start,end)]*3)
        self.assertEqual(part.read_bytes(),self.payload)

    def test_large_recovery_failure_then_small_blocks_complete(self):
        self.payload = bytes(range(256))*32
        self.max_range_size = 1024
        with patch('mcdm.segmented.RECOVERY_BLOCK_SIZE',1024):
            dl,errors,statuses,part=self.run_recovery([Segment(0,len(self.payload)-1,4096)])
        self.assertEqual(errors,[None])
        self.assertTrue(any('küçük blok' in s for s in statuses),statuses)
        self.assertTrue(all(b-a+1<=1024 for a,b in self.ranges[4:]),self.ranges)
        self.assertEqual(len(self.ranges),8)
        self.assertEqual(part.read_bytes(),self.payload)

    def test_small_blocks_failure_stops_with_partial_preserved(self):
        self.payload=bytes(range(256))*32
        self.max_range_size=0
        with patch('mcdm.segmented.RECOVERY_BLOCK_SIZE',1024):
            dl,errors,statuses,part=self.run_recovery([Segment(0,len(self.payload)-1,4096)])
        self.assertIsNotNone(errors[0])
        self.assertIn('kullanıcı işlemi bekleniyor',str(errors[0]))
        self.assertEqual(len(self.ranges),6)
        self.assertEqual(dl._received(),4096)
        self.assertEqual(part.read_bytes()[:4096],self.payload[:4096])
        self.assertEqual(part.read_bytes()[4096:],bytes(4096))

    def test_wrong_content_range_does_not_write_data(self):
        self.payload=bytes(range(256))*32
        self.wrong_range=True
        with patch('mcdm.segmented.MAX_ATTEMPTS',1):
            dl,errors,statuses,part=self.run_recovery([Segment(0,len(self.payload)-1,4096)])
        self.assertIn('Content-Range',str(errors[0]))
        self.assertEqual(part.read_bytes()[4096:],bytes(4096))

    def test_existing_plain_partial_is_not_restarted_as_parallel(self):
        app = QCoreApplication.instance() or QCoreApplication([])
        with patch('mcdm.paths.data_dir',return_value=self.root):
            settings=Settings(); settings.downloadDirectory=str(self.root)
            store=DownloadStore(settings,None)
            try:
                item=DownloadItem(self.url,'saved [job].mp4',str(self.root),kind='video',state='paused')
                store.items=[item]
                folder=Path(store.destination_directory(item)); folder.mkdir(parents=True,exist_ok=True)
                part=folder/(item.fileName+'.part'); part.write_bytes(b'keep this progress')
                with patch('mcdm.video.locate_ytdlp',return_value='yt-dlp.exe'), patch('mcdm.video.VideoJob') as plain, patch.object(store,'_start_fast_video') as fast:
                    store._start_video(item)
                    fast.assert_not_called(); plain.assert_called_once()
                self.assertEqual(part.read_bytes(),b'keep this progress')
            finally:
                store._timer.stop(); store._save_timer.stop()

    def job(self, resume=None):
        job=FastVideoJob.__new__(FastVideoJob)
        self.finished=[]; self.errors=[]; self.fallback=[]; self.progress=[]
        job.__dict__.update(output_dir=str(self.root),item_id='test-job',segments=2,resume=resume,
            _stopped=False,_keep_parts=False,_proc=None,_downloaders=[],_lock=threading.Lock(),audio_url='',
            on_line=lambda *_:None,on_stage=lambda *_:None,on_progress=lambda *p:self.progress.append(p),
            on_failure=self.errors.append,on_fallback=self.fallback.append,on_finish=self.finished.append)
        job._resolve=lambda:dict(filename='video.mp4',format_id='mp4',protocol='http',url=self.url,filesize=len(self.payload))
        return job

    def test_503_keeps_completed_ranges_and_resume_only_fetches_missing_tail(self):
        self.block_tail=True
        job=self.job()
        with patch('mcdm.segmented.MAX_ATTEMPTS',1):
            job._run()
        self.assertTrue(self.errors)
        self.assertEqual(self.fallback,[])
        part=self.root/'.dm-test-job-0.part'
        self.assertTrue(part.exists())
        saved=self.progress[-1][3]
        self.assertEqual(saved['streams'][0]['segments'][0][2],len(self.payload)//2)
        self.assertEqual(part.read_bytes()[:len(self.payload)//2],self.payload[:len(self.payload)//2])
        self.block_tail=False; self.ranges.clear()
        resumed=self.job(saved); resumed._run()
        self.assertEqual(self.errors,[])
        self.assertEqual(self.fallback,[])
        self.assertEqual((self.root/'video.mp4').read_bytes(),self.payload)
        self.assertTrue(self.ranges)
        self.assertTrue(all(a >= len(self.payload)//2 for a,b in self.ranges),self.ranges)


if __name__=='__main__':
    unittest.main()
