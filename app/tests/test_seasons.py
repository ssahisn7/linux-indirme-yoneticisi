import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from mcdm.models import DownloadItem
from mcdm.seasons import SeasonQueue, episode_url, validate_softsub, estimated_space, SPACE_RESERVE
from mcdm import video
from mcdm.server import ServerController
from types import SimpleNamespace
from PySide6.QtCore import QObject


class Store:
    def __init__(self):
        self.items = []
        self.settings = SimpleNamespace(completedHandoffDirectory="")
    def get(self, id_):
        return next((i for i in self.items if i.id == id_), None)
    def save(self):
        pass
    def add(self, req, **kw):
        item = DownloadItem(req.url, req.fileName, req.directory, kind=req.kind, state="paused", seasonKey=req.seasonKey,
                            requestedSegments=req.segments or 0)
        self.items.append(item)
        return item
    def resume(self, id_):
        self.get(id_).state = "downloading"
    def pause(self, id_):
        item = self.get(id_)
        if item.state != "completed":
            item.state = "paused"
    def remove(self, id_, delete_file=False):
        self.items.remove(self.get(id_))
    def cancel(self, id_):
        self.get(id_).state = "cancelled"
    def can_start_in(self, directory, need=0):
        return True   # disk guard: always room here (tested in test_disk_guard.py)


class SeasonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.paths = patch("mcdm.seasons.paths.data_dir", return_value=self.root)
        self.paths.start()
        self.store = Store()
        self.queue = SeasonQueue(self.store)
        self.queues = [self.queue]
        self.d = dict(url="https://anizium.co/watch/123?season=4&episode=1", title="Test Series", seasons=[4,5], client="client")

    def tearDown(self):
        for q in self.queues:
            q.shutdown()
        self.paths.stop()
        self.temp.cleanup()

    def create(self, auto_softsub=True):
        self.queue.create(self.d, [4,5], str(self.root), 0, "tur", auto_softsub)
        task = self.queue.next("client")
        return dict(**task, client="client", pageUrl=task["url"], episodes=[task["url"]],
            availableHeights=[1080,2160], selectedHeight=2160, media={
            "video":dict(url="https://cdn.example/video.mp4",height=2160), "subtitle":dict(url="https://cdn.example/file.vtt")})

    def test_best_quality_requires_player_list_and_matching_capture(self):
        obj=self.create(False)
        for patch_ in ({'availableHeights':None}, {'selectedHeight':1080}):
            with self.assertRaises(ValueError):
                self.queue.capture({**obj, **patch_})
            self.assertEqual(self.store.items, [])
        obj['media']['video']['height']=1080
        with self.assertRaisesRegex(ValueError,'en yüksek kalite'):
            self.queue.capture(obj)
        self.assertEqual(self.store.items, [])
        obj['media']['video']['height']=2160
        obj['media']['video']['url']='https://cdn.example/1080p.original.mp4'
        with self.assertRaisesRegex(ValueError,'eşleşmedi'):
            self.queue.capture(obj)
        self.assertEqual(self.store.items, [])
        obj['media']['video']['url']='https://cdn.example/2160p.original.mp4'
        self.queue.capture(obj)
        self.assertEqual(len(self.store.items),2)

    def test_quality_repair_removes_old_file_only_after_2160p_and_duration_validation(self):
        obj=self.create(False)
        source,sub=self.completed_sources(obj)
        job=self.queue.jobs[0]; ep=job['episodes'][0]
        old_path=self.root/'Test Series - S04E01 [1080p.original].mp4'
        old_path.write_bytes(b'old video')
        old=DownloadItem('https://cdn.example/1080p.mp4',old_path.name,str(self.root),kind='video',
            state='completed',finalPath=str(old_path),seasonKey=f"{job['id']}:1:superseded1080")
        self.store.items.append(old);ep['replacedVideoId']=old.id
        def data(height,duration=100):
            return {'format':{'duration':str(duration)},'streams':[{'codec_type':'video','height':height}]}
        with patch('mcdm.seasons.probe',return_value=data(1080)):
            self.queue.tick()
        self.assertTrue(old_path.exists());self.assertIsNotNone(self.store.get(old.id))
        job['state']='downloading'
        with patch('mcdm.seasons.probe',side_effect=[data(2160),data(1080,120)]):
            self.queue.tick()
        self.assertTrue(old_path.exists());self.assertIsNotNone(self.store.get(old.id))
        job['state']='downloading'
        with patch('mcdm.seasons.probe',side_effect=[data(2160),data(1080)]):
            self.queue.tick()
        self.assertFalse(old_path.exists());self.assertIsNone(self.store.get(old.id))
        self.assertTrue(source.exists() and sub.exists())
        self.assertEqual(ep['state'],'completed')

    def test_subtitle_matches_full_video_basename_without_redownload(self):
        obj=self.create(False); source,old_sub=self.completed_sources(obj)
        movie=next(i for i in self.store.items if i.kind=='video')
        target=self.root/'Test Series - S04E01 [2160p.original].mp4'
        source.rename(target);movie.finalPath=str(target)
        self.queue.tick()
        subtitle=next(i for i in self.store.items if i.kind=='file')
        self.assertEqual(subtitle.finalPath,str(target.with_suffix('.srt')))
        self.assertEqual(subtitle.fileName,target.with_suffix('.srt').name)
        self.assertTrue(Path(subtitle.finalPath).is_file())
        self.assertFalse(old_sub.exists())
        self.assertEqual(self.queue.jobs[0]['episodes'][0]['sources']['subtitle'],subtitle.finalPath)
        self.assertEqual(len(self.store.items),2)

    def test_subtitle_name_collision_keeps_both_files(self):
        obj=self.create(False); source,old_sub=self.completed_sources(obj)
        movie=next(i for i in self.store.items if i.kind=='video')
        movie.finalPath=str(self.root/'quality.mp4');Path(movie.finalPath).write_bytes(b'video')
        existing=Path(movie.finalPath).with_suffix('.srt');existing.write_bytes(b'keep other subtitle')
        self.queue.tick()
        self.assertEqual(self.queue.jobs[0]['state'],'failed')
        self.assertTrue(old_sub.exists())
        self.assertEqual(existing.read_bytes(),b'keep other subtitle')

    def test_subtitle_rename_recovers_if_metadata_save_was_interrupted(self):
        obj=self.create(False); source,old_sub=self.completed_sources(obj)
        movie=next(i for i in self.store.items if i.kind=='video')
        subtitle=next(i for i in self.store.items if i.kind=='file')
        target=self.root/'quality.mp4';source.rename(target);movie.finalPath=str(target)
        self.store.save=lambda:False
        self.queue.tick()
        self.assertEqual(self.queue.jobs[0]['state'],'failed')
        self.assertTrue(target.with_suffix('.srt').exists())
        self.assertIn('subtitleRename',self.queue.jobs[0]['episodes'][0])
        subtitle.finalPath=str(old_sub)
        self.store.save=lambda:None
        restored=SeasonQueue(self.store);self.queues.append(restored)
        restored.jobs[0]['state']='downloading'
        restored.tick()
        self.assertEqual(restored.jobs[0]['state'],'completed')
        self.assertEqual(subtitle.finalPath,str(target.with_suffix('.srt')))
        self.assertNotIn('subtitleRename',restored.jobs[0]['episodes'][0])

    def test_validation_and_client_binding(self):
        for raw in ("http://anizium.co/watch/1?season=1&episode=1", "https://anizium.co.evil/watch/1?season=1&episode=1",
                    "https://anizium.co/watch/1?season=x&episode=1", "file:///watch/1"):
            with self.assertRaises(ValueError):
                episode_url(raw)
        self.assertEqual(episode_url("https://anizium.co/watch/1?season=0&episode=1"), ("/watch/1", 0, 1))   # specials
        self.create()
        self.assertIsNone(self.queue.next("other-client"))
        with self.assertRaises(ValueError):
            self.queue.create(self.d, [4], str(self.root), 0, "tur")

    def test_episode_zero_opens_the_season(self):
        from mcdm.seasons import episode_numbers, bounded
        base = "https://anizium.co/watch/1?season=2&episode="
        self.assertEqual(episode_url(base + "0")[2], 0)
        listed = episode_numbers([base + n for n in ("0", "2", "3", "1")], "/watch/1", 2)
        self.assertEqual(listed, [0, 1, 2, 3])
        self.assertEqual(bounded(listed, 0, 1), [0, 1, 2, 3])
        self.assertEqual(bounded(listed, 0, 2), [2, 3])
        with self.assertRaises(ValueError):
            episode_numbers([base + "0", base + "2"], "/watch/1", 2)

    def test_season_completion_emits_identified_notification_once_after_last_pair(self):
        obj=self.create(False)
        events=[];self.queue.completed.connect(events.append)
        self.completed_sources(obj)
        job=self.queue.jobs[0]
        self.assertEqual(events,[])
        self.queue.tick()
        self.assertEqual(len(events),1)
        size=self.root.joinpath('source.mp4').stat().st_size+self.root.joinpath('source.srt').stat().st_size
        self.assertEqual(events[0],dict(id=job['id'],title='Test Series',season=4,count=1,bytes=size,softsub=False))
        self.queue.finish_episode(job,job['episodes'][0])
        self.assertEqual(len(events),1)
        restored=SeasonQueue(self.store);self.queues.append(restored)
        restored.completed.connect(events.append)
        restored.finish_episode(restored.jobs[0],restored.jobs[0]['episodes'][0])
        self.assertEqual(len(events),1)

    def test_season_size_survives_files_moving_to_drive_and_records_leaving_the_list(self):
        obj=self.create(False)
        events=[];self.queue.completed.connect(events.append)
        source,sub=self.completed_sources(obj)
        job=self.queue.jobs[0];ep=job['episodes'][0]
        for role,size in (('video',1_500_000_000),('subtitle',40_000)):   # sizes as the store keeps them when finished
            item=self.store.get(ep['ids'][role]);item.totalBytes=item.receivedBytes=size
        self.queue.tick()
        self.assertEqual(events[0]['bytes'],1_500_040_000)
        source.unlink();sub.unlink()        # Drive outbox took the files
        self.store.items.clear()            # and the user cleared the download list
        restored=SeasonQueue(self.store);self.queues.append(restored)
        self.assertEqual(restored.episode_bytes(restored.jobs[0]['episodes'][0]),1_500_040_000)
        self.assertEqual(restored.season_bytes(restored.jobs[0]),1_500_040_000)
        self.assertEqual(restored.jobs[0]['bytes'],1_500_040_000)

    def test_season_size_of_older_jobs_comes_from_download_records_without_files(self):
        obj=self.create(False)
        self.completed_sources(obj)
        job=self.queue.jobs[0];ep=job['episodes'][0]
        for role,size in (('video',1000),('subtitle',10)):
            item=self.store.get(ep['ids'][role]);item.totalBytes=item.receivedBytes=size
            item.finalPath='/nonexistent/'+item.fileName
        ep['state']='completed'   # finished before sizes were stored: no ep['bytes']
        self.assertNotIn('bytes',ep)
        self.assertEqual(self.queue.episode_bytes(ep),1010)

    def test_pause_unblocks_next_season_and_priority_preserves_episode_ids(self):
        obj = self.create(False)
        self.queue.capture(obj)
        first, second = self.queue.jobs
        ids = dict(first['episodes'][0]['ids'])
        self.queue.action(first['id'], 'pause')
        self.assertEqual(self.queue.next('client')['id'], second['id'])
        with self.assertRaisesRegex(ValueError, 'eşleşmedi'):
            self.queue.capture(obj)
        self.queue.action(first['id'], 'prioritize')
        self.assertIs(self.queue.current(), first)
        self.assertEqual(second['state'], 'paused')
        self.assertEqual(first['episodes'][0]['ids'], ids)
        self.assertEqual(len(self.store.items), 2)
        self.assertTrue(all(i.state == 'downloading' for i in self.store.items))
        restored = SeasonQueue(self.store); self.queues.append(restored)
        self.assertEqual(restored.current()['id'], first['id'])
        self.assertEqual(restored.jobs[1]['state'], 'paused')

    def test_resume_waits_for_active_season_then_starts_existing_downloads(self):
        obj = self.create(False); self.queue.capture(obj)
        first, second = self.queue.jobs
        self.queue.action(second['id'], 'prioritize')
        self.assertEqual(first['state'], 'paused')
        self.queue.action(first['id'], 'resume')
        self.assertEqual(first['state'], 'queued')
        self.assertTrue(all(i.state == 'paused' for i in self.store.items))
        self.queue.action(second['id'], 'cancel')
        self.queue.tick()
        self.assertEqual(first['state'], 'downloading')
        self.assertTrue(all(i.state == 'downloading' for i in self.store.items))

    def test_cancel_removes_job_preserves_completed_files_and_allows_readding(self):
        obj = self.create(False); self.queue.capture(obj)
        job = self.queue.jobs[0]
        movie = self.store.get(job['episodes'][0]['ids']['video'])
        movie.state = 'completed'
        source = self.root / 'keep.mp4'; source.write_bytes(b'keep downloaded video')
        movie.finalPath = str(source)
        self.queue.action(job['id'], 'cancel')
        self.assertNotIn(job, self.queue.jobs)
        self.assertEqual(movie.state, 'completed')
        self.assertEqual(source.read_bytes(), b'keep downloaded video')
        self.assertTrue(all(not i.seasonKey for i in self.store.items))
        self.assertEqual(next(i for i in self.store.items if i.kind == 'file').state, 'cancelled')
        self.assertEqual(self.queue.next('client')['season'], 5)
        self.queue.create(self.d, [4], str(self.root), 0, 'tur')
        self.assertEqual(len(self.queue.jobs), 2)
        restored = SeasonQueue(self.store); self.queues.append(restored)
        self.assertNotIn(job['id'], [j['id'] for j in restored.jobs])

    def test_resume_all_does_not_bypass_season_order(self):
        from mcdm.store import DownloadStore
        obj = self.create(False); self.queue.capture(obj)
        first, second = self.queue.jobs
        self.queue.action(second['id'], 'prioritize')
        task = self.queue.next('client')
        self.queue.capture({**obj, **task, 'pageUrl': task['url'], 'episodes': [task['url']]})
        self.store.season_queue = self.queue
        DownloadStore.resume_all(self.store)
        self.assertEqual(first['state'], 'queued')
        self.assertTrue(all(self.store.get(i).state == 'paused' for i in first['episodes'][0]['ids'].values()))
        self.assertTrue(all(self.store.get(i).state == 'downloading' for i in second['episodes'][0]['ids'].values()))

    def test_dialog_cancel_confirmation_and_start_first_controls(self):
        from mcdm.ui.season_dialog import SeasonDialog, QMessageBox, QPushButton
        descriptor = {**self.d, 'season': 4}
        obj = self.create(False); self.queue.capture(obj)
        dialog = SeasonDialog(self.queue, SimpleNamespace(downloadDirectory=str(self.root)), descriptor)
        try:
            texts = [b.text() for b in dialog.action_buttons]
            self.assertIn('Öne al / şimdi başlat', texts)
            self.assertIn('Sezonu iptal et', texts)
            with patch.object(QMessageBox, 'question', return_value=QMessageBox.No):
                dialog.action('cancel')
            self.assertEqual(len(self.queue.jobs), 2)
            with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
                dialog.action('cancel')
            self.assertEqual(len(self.queue.jobs), 1)
            dialog.start_first.setChecked(True)
            button = next(b for b in dialog.findChildren(QPushButton) if b.text() == 'Seçilen sezonları indir')
            with patch.object(self.queue, 'action', wraps=self.queue.action) as action:
                dialog.create(descriptor, button)
            self.assertTrue(any(c.args[1] == 'prioritize' for c in action.call_args_list))
            self.assertEqual(self.queue.current()['season'], 4)
        finally:
            dialog.timer.stop(); dialog.close()

    def fallback(self):
        # A 2160p MP4 fails with HTTP 500; the next stage is the 1080p MP4 for the same episode.
        obj=self.create(False)
        obj['media']['video']['url']='https://cdn.example/2160p.original.mp4'
        self.queue.capture(obj)
        old=next(i for i in self.store.items if i.kind=='video')
        old.state='failed';old.errorMessage='HTTP 500'
        self.queue.tick()
        task=self.queue.next('client')
        self.assertEqual((task['stage'],task['exactHeight']),('direct1080',1080))
        obj.update(stage='direct1080',attempt=task['attempt'],availableHeights=[1080,2160],selectedHeight=1080)
        obj['media']['video']={'url':'https://cdn.example/1080p.original.mp4','height':1080}
        return obj,old

    def test_fallback_1080_reuses_subtitle_and_drops_failed_attempt_after_validation(self):
        from unittest.mock import Mock
        obj,old=self.fallback()
        self.assertEqual(len(self.store.items),2)
        self.queue.capture(obj)
        self.assertEqual(len(self.store.items),3)
        job=self.queue.current(); ep=job['episodes'][0]
        alternate=self.store.get(ep['ids']['video'])
        self.assertNotEqual(alternate.id,old.id)
        self.assertEqual(alternate.requestedSegments,1)
        self.assertIsNotNone(self.store.get(old.id))
        movie=self.root/'alternate.mp4';movie.write_bytes(b'nonempty fixture')
        sub=self.root/'subtitle.srt';sub.write_text('subtitle fixture')
        for i in (alternate,self.store.get(ep['ids']['subtitle'])):
            i.state='completed';i.finalPath=str(movie if i.kind=='video' else sub)
        remove=Mock(wraps=self.store.remove);self.store.remove=remove
        info={'format':{'format_name':'mov,mp4','duration':'1398'},'streams':[{'codec_type':'video','height':1080},{'codec_type':'audio'}]}
        with patch('mcdm.seasons.probe',return_value=info):
            self.queue.tick()
        remove.assert_called_once_with(old.id,delete_file=False)   # a verified copy exists: the failed try and its .part go
        self.assertTrue(ep['alternativeCleaned'])
        self.assertEqual(ep['state'],'completed')

    def test_fallback_rejects_downgrade_then_moves_to_hls_on_real_failure(self):
        obj,old=self.fallback()
        obj['media']['video']['height']=720
        with self.assertRaisesRegex(ValueError,'hedef kalitesi'):
            self.queue.capture(obj)
        self.assertEqual(len(self.store.items),2)
        obj['media']['video']['height']=1080
        self.queue.capture(obj)
        alternate=self.store.get(self.queue.current()['episodes'][0]['ids']['video'])
        alternate.state='failed';alternate.errorMessage='IncompleteRead(1024/2048 bytes read)'
        self.queue.tick()
        self.assertEqual(self.queue.jobs[0]['state'],'awaiting_browser')
        self.assertEqual(self.queue.next('client')['stage'],'hls')
        self.assertIsNotNone(self.store.get(old.id))
        self.assertEqual(len(self.store.items),3)

    def test_fallback_validation_failure_preserves_old_partial(self):
        obj,old=self.fallback();self.queue.capture(obj)
        j=self.queue.current();ep=j['episodes'][0]
        movie=self.root/'alternate.mp4';movie.write_bytes(b'fixture')
        sub=self.root/'subtitle.srt';sub.write_text('fixture')
        for role,id_ in ep['ids'].items():
            i=self.store.get(id_);i.state='completed';i.finalPath=str(movie if role=='video' else sub)
        with patch('mcdm.seasons.probe',return_value={'format':{'format_name':'mpegts'},'streams':[]}):
            self.queue.tick()
        self.assertEqual(j['state'],'failed')
        self.assertIsNotNone(self.store.get(old.id))
        self.assertNotIn('alternativeCleaned',ep)

    def test_long_season_keeps_all_366_episodes_and_uses_one_connection(self):
        obj = self.create(False)
        obj['episodes'] = [obj['url'].replace('episode=1', f'episode={n}') for n in range(1,367)]
        self.queue.capture(obj)
        self.assertEqual([e['number'] for e in self.queue.current()['episodes']], list(range(1,367)))
        self.assertTrue(all(i.requestedSegments == 1 for i in self.store.items))
        self.queue.current()['state'] = 'awaiting_browser'
        self.queue.current()['connectionMode'] = 'current'
        self.store.items.clear()
        self.queue.capture(obj)
        self.assertTrue(all(i.requestedSegments == 0 for i in self.store.items))

    def test_small_season_keeps_global_setting_and_size_check_stops_before_download(self):
        obj = self.create(False)
        obj['media']['video']['size'] = 3 * 1024**3
        with patch('mcdm.seasons.shutil.disk_usage', return_value=SimpleNamespace(free=SPACE_RESERVE+1)):
            with self.assertRaisesRegex(ValueError, 'boş alan'):
                self.queue.capture(obj)
        self.assertEqual(self.store.items, [])
        self.assertEqual(self.queue.jobs[0]['state'], 'failed')
        self.queue.action(obj['id'], 'resume')
        self.queue.capture(obj)
        self.assertTrue(all(i.requestedSegments == 0 for i in self.store.items))

    def test_space_estimate_includes_softsub_and_blocks_insufficient_disk(self):
        size = 1024**3
        self.assertEqual(estimated_space(366,size,True), 2*estimated_space(366,size,False))
        self.assertEqual(estimated_space(366,0,False),0)
        d = {**self.d, 'season':4, 'sampleSize':size, 'episodes':[self.d['url'].replace('episode=1',f'episode={n}') for n in range(1,367)]}
        with patch('mcdm.seasons.shutil.disk_usage', return_value=SimpleNamespace(free=100*size)):
            with self.assertRaisesRegex(ValueError,'Tahmini alan'):
                self.queue.create(d,[4],str(self.root),0,'tur')
        self.assertEqual(self.queue.jobs,[])

    def test_dialog_capacity_reports_unknown_and_softsub_copy(self):
        from mcdm.ui.season_dialog import SeasonDialog
        d = {**self.d, 'season':4, 'sampleSize':1024**3, 'episodes':[self.d['url']]}
        dialog = SeasonDialog(self.queue,SimpleNamespace(downloadDirectory=str(self.root)),d)
        try:
            _, before, free = dialog.update_capacity()
            self.assertGreater(free,0)
            dialog.auto_softsub.setChecked(True)
            self.assertEqual(dialog.update_capacity()[1],before*2)
            self.assertIn('Kaynaklar + softsub',dialog.capacity.text())
            dialog.seasons.item(1).setCheckState(__import__('PySide6.QtCore',fromlist=['Qt']).Qt.Checked)
            self.assertIn('hesaba dahil değil',dialog.capacity.text())
            dialog.descriptor['sampleSize']=0
            dialog.update_capacity()
            self.assertIn('henüz bilinmiyor',dialog.capacity.text())
        finally:
            dialog.timer.stop(); dialog.close()

    def test_long_season_confirmation_can_cancel_or_keep_current_connections(self):
        from mcdm.ui.season_dialog import SeasonDialog, QMessageBox
        from PySide6.QtWidgets import QPushButton
        d={**self.d,'season':4,'sampleSize':1024,'episodes':[self.d['url'].replace('episode=1',f'episode={n}') for n in range(1,367)]}
        dialog=SeasonDialog(self.queue,SimpleNamespace(downloadDirectory=str(self.root)),d)
        try:
            button=next(b for b in dialog.findChildren(QPushButton) if b.text()=='Seçilen sezonları indir')
            with patch.object(QMessageBox,'question',return_value=QMessageBox.No), patch.object(self.queue,'create') as create:
                dialog.create(d,button)
                create.assert_not_called()
            dialog.connections.setCurrentIndex(1)
            with patch.object(QMessageBox,'question',return_value=QMessageBox.Yes), patch.object(self.queue,'create') as create:
                dialog.create(d,button)
                self.assertEqual(create.call_args.kwargs['connection_mode'],'current')
        finally:
            dialog.timer.stop(); dialog.close()

    def test_handoff_idempotence_pause_and_restart(self):
        obj = self.create()
        self.queue.capture(obj)
        self.queue.capture(obj)
        self.assertEqual(len(self.store.items), 2)
        self.assertTrue(all(i.directory.startswith(str(self.root)) for i in self.store.items))
        self.queue.action(obj["id"], "pause")
        self.assertEqual(self.queue.jobs[0]["state"], "paused")
        self.assertEqual(self.queue.next("client")["season"], 5)
        self.queue.action(obj["id"], "prioritize")
        obj["token"] = self.queue.current()["token"]
        # Simulate a crash after downloads.json persisted but before the season handoff was committed.
        j = self.queue.current()
        j["state"] = "awaiting_browser"
        j["episodes"][0]["ids"] = {}
        self.queue.save()
        other = SeasonQueue(self.store); self.queues.append(other)
        other.capture(obj)
        self.assertEqual(len(self.store.items), 2)
        self.assertEqual(len(other.current()["episodes"][0]["ids"]), 2)
        wrong = {**obj, "token":"wrong"}
        with self.assertRaises(ValueError):
            other.capture(wrong)

    def test_real_mux_preserves_streams_and_advances_season(self):
        ffmpeg = video.locate_ffmpeg()
        self.assertTrue(ffmpeg and video.locate_ffprobe())
        source = self.root / "source.mp4"
        subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=12", "-f", "lavfi", "-i",
                        "sine=frequency=440:sample_rate=44100", "-t", "2", "-c:v", "libx264", "-c:a", "aac", str(source)],
                       check=True, capture_output=True, creationflags=video.CREATE_NO_WINDOW)
        sub = source.with_suffix(".srt")
        sub.write_text("1\n00:00:00,100 --> 00:00:01,500\nTürkçe deneme\n", encoding="utf-8-sig")
        obj = self.create()
        self.queue.capture(obj)
        for item in self.store.items:
            item.state = "completed"
            item.finalPath = str(source if item.kind == "video" else sub)
        first = self.queue.jobs[0]
        self.queue.tick()
        deadline = time.monotonic() + 20
        while self.queue.current()["season"] == 4 and self.queue.current()["state"] != "failed" and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.02)
        logs = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in self.root.glob("*.log"))
        self.assertEqual(first["state"], "completed", first["error"] + "\n" + logs)
        output = first["episodes"][0]["output"]
        validate_softsub(source, output, "tur")
        with self.assertRaises(ValueError):
            validate_softsub(source, output, "eng")
        for mapping in ("0:v:0", "0:a:0"):
            def payload(path):
                out = subprocess.check_output([ffmpeg,"-v","error","-i",str(path),"-map",mapping,"-c","copy",
                    "-f","streamhash","-hash","sha256","-"], creationflags=video.CREATE_NO_WINDOW)
                # newer ffmpeg adds "#" header lines (time base differs: MP4 1/12288, MKV 1/1000); compare the data hash only
                return [line for line in out.splitlines() if not line.startswith(b"#")]
            self.assertEqual(payload(source), payload(output))
        self.assertTrue(source.exists() and sub.exists())
        self.assertNotIn(first, self.queue.jobs)
        self.assertEqual(self.queue.next("client")["season"], 5)

    def completed_sources(self, obj, real=False):
        source = self.root/'source.mp4'
        if real:
            subprocess.run([video.locate_ffmpeg(),'-v','error','-f','lavfi','-i','testsrc2=size=160x90:rate=12',
                '-f','lavfi','-i','sine=frequency=440:sample_rate=44100','-t','2','-c:v','libx264','-c:a','aac',str(source)],
                check=True,capture_output=True,creationflags=video.CREATE_NO_WINDOW)
        else:
            source.write_bytes(b'video fixture')
        sub = source.with_suffix('.srt')
        sub.write_text('1\n00:00:00,100 --> 00:00:01,500\nTürkçe\n',encoding='utf-8')
        self.queue.capture(obj)
        for item in self.store.items:
            item.state='completed'
            item.finalPath=str(source if item.kind=='video' else sub)
        return source,sub

    def test_download_only_then_postprocess_without_download_records(self):
        obj=self.create(False)
        source,sub=self.completed_sources(obj,real=True)
        with patch.object(self.queue,'mux') as mux:
            self.queue.tick()
            mux.assert_not_called()
        job=self.queue.jobs[0]
        self.assertEqual(job['state'],'completed')
        self.assertEqual(job['episodes'][0]['output'],'')
        self.assertFalse(job['autoSoftsub'])
        self.assertEqual(job['episodes'][0]['sources']['video'],str(source))
        job['episodes'].append(dict(number=2,state='completed',ids={},output='',sources=dict(video=str(source),subtitle=str(sub))))
        self.queue.jobs[1]['state']='failed'  # An unrelated failed download must not block local softsub.
        self.store.items.clear()
        self.assertEqual(self.queue.action(job['id'],'softsub'),2)
        self.queue.action(job['id'],'pause')
        self.assertEqual(job['state'],'paused')
        other=SeasonQueue(self.store); self.queues.append(other)
        other.action(job['id'],'resume')
        self.assertIsNone(other.next('client'))
        with patch.object(self.store,'add') as add, patch.object(self.store,'resume') as resume:
            deadline=time.monotonic()+20
            restored=other.jobs[0]
            while restored['state'] not in ('completed','failed') and time.monotonic()<deadline:
                other.tick(); self.app.processEvents(); time.sleep(.02)
            self.assertEqual(restored['state'],'completed',restored['error'])
            add.assert_not_called(); resume.assert_not_called()
        for ep in restored['episodes']:
            validate_softsub(source,ep['output'],'tur')
        outputs=[Path(ep['output']) for ep in restored['episodes']]
        stamps=[p.stat().st_mtime_ns for p in outputs]
        self.assertNotIn(restored,other.jobs)
        self.assertNotIn(restored['id'],[j['id'] for j in json.loads(other.file.read_text(encoding='utf-8'))])
        self.assertEqual(stamps,[p.stat().st_mtime_ns for p in outputs])
        self.assertTrue(source.exists() and sub.exists())

    def test_finished_softsub_cleanup_keeps_download_only_and_active_seasons(self):
        obj=self.create(False); self.completed_sources(obj); self.queue.tick()
        download_only=self.queue.jobs[0]
        active=self.queue.jobs[1]
        done=dict(download_only,id='finished-softsub',episodes=[dict(number=1,state='completed',ids={},output=str(self.root/'keep.mkv'))])
        (self.root/'keep.mkv').write_bytes(b'preserve output')
        legacy=[done,download_only,active]
        self.queue.file.write_text(json.dumps(legacy),encoding='utf-8')
        other=SeasonQueue(self.store); self.queues.append(other)
        self.assertEqual([j['id'] for j in other.jobs],[download_only['id'],active['id']])
        self.assertEqual((self.root/'keep.mkv').read_bytes(),b'preserve output')
        other.jobs[0]['episodes'][0]['output']=str(self.root/'keep.mkv')
        with patch('pathlib.Path.replace',side_effect=OSError('disk error')):
            with self.assertRaises(OSError):
                other.save()
        self.assertEqual(len(other.jobs),2)
        other.jobs[0]['episodes'][0]['output']=''

    def test_manual_softsub_preflight_does_not_change_incomplete_or_missing_sources(self):
        obj=self.create(False)
        with self.assertRaisesRegex(ValueError,'bütün indirmeleri'):
            self.queue.action(obj['id'],'softsub')
        source,sub=self.completed_sources(obj)
        self.queue.tick()
        source.unlink()
        with self.assertRaisesRegex(ValueError,'Kaynak dosya'):
            self.queue.action(obj['id'],'softsub')
        self.assertEqual(self.queue.jobs[0]['state'],'completed')
        self.assertNotIn('softsubOnly',self.queue.jobs[0])

    def moved_sources(self):
        obj=self.create(False)
        source,sub=self.completed_sources(obj)
        self.queue.tick()
        target=self.root/'new location'/'Video'; target.mkdir(parents=True)
        source.rename(target/source.name); sub.rename(target/sub.name)
        return self.queue.jobs[0],source,sub,target

    def test_relocate_moved_sources_survives_restart_without_history(self):
        job,source,sub,target=self.moved_sources()
        old_root=job['root']
        self.store.items.clear()
        with patch.object(self.store,'add') as add, patch.object(self.store,'resume') as resume:
            self.assertEqual(self.queue.relocate_sources(job['id'],target.parent),1)
            add.assert_not_called(); resume.assert_not_called()
        other=SeasonQueue(self.store); self.queues.append(other)
        movie,subtitle=other.sources(other.jobs[0]['episodes'][0])
        self.assertEqual(movie.finalPath,str(target/source.name))
        self.assertEqual(subtitle.finalPath,str(target/sub.name))
        self.assertEqual(job['root'],old_root)
        self.assertEqual((target/source.name).read_bytes(),b'video fixture')

    def test_relocate_rejects_ambiguous_missing_empty_and_partial_matches(self):
        job,source,sub,target=self.moved_sources()
        old=dict(job['episodes'][0]['sources'])
        duplicate=target/'duplicate'; duplicate.mkdir()
        shutil.copy2(target/source.name,duplicate/source.name)
        with self.assertRaisesRegex(ValueError,'birden fazla'):
            self.queue.relocate_sources(job['id'],target)
        (duplicate/source.name).unlink()
        (target/sub.name).rename(target/'renamed.srt')
        with self.assertRaisesRegex(ValueError,'bulunamadı'):
            self.queue.relocate_sources(job['id'],target)
        (target/'renamed.srt').rename(target/sub.name)
        (target/sub.name).write_bytes(b'')
        with self.assertRaisesRegex(ValueError,'Boş dosya'):
            self.queue.relocate_sources(job['id'],target)
        (target/sub.name).write_text('1\n00:00:00,100 --> 00:00:01,500\nTest\n',encoding='utf-8')
        job['episodes'].append(dict(number=2,state='completed',ids={},output='',sources=dict(video=str(self.root/'missing.mp4'),subtitle=str(sub))))
        with self.assertRaisesRegex(ValueError,'missing.mp4'):
            self.queue.relocate_sources(job['id'],target)
        self.assertEqual(job['episodes'][0]['sources'],old)

    def test_relocate_save_failure_rolls_back_and_active_job_is_rejected(self):
        job,source,sub,target=self.moved_sources()
        old=dict(job['episodes'][0]['sources']); saved=self.queue.file.read_bytes()
        job['state']='muxing'
        with self.assertRaisesRegex(ValueError,'duraklatın'):
            self.queue.relocate_sources(job['id'],target)
        job['state']='completed'
        with patch.object(self.queue,'save',side_effect=OSError('disk error')):
            with self.assertRaises(OSError):
                self.queue.relocate_sources(job['id'],target)
        self.assertEqual(job['episodes'][0]['sources'],old)
        self.assertEqual(self.queue.file.read_bytes(),saved)

    def test_dialog_relocate_updates_displayed_path(self):
        from mcdm.ui.season_dialog import SeasonDialog
        job,source,sub,target=self.moved_sources()
        dialog=SeasonDialog(self.queue,SimpleNamespace(downloadDirectory=str(self.root)))
        try:
            dialog.show_completed.setChecked(True)
            dialog.table.setCurrentCell(0,0)
            with patch('mcdm.ui.season_dialog.QFileDialog.getExistingDirectory',return_value=str(target.parent)), patch('mcdm.ui.season_dialog.QMessageBox.information'):
                dialog.relocate()
            self.assertEqual(dialog.source_path.text(),str(target))
            self.assertEqual(job['state'],'completed')
        finally:
            dialog.timer.stop(); dialog.close()

    def test_old_job_without_new_setting_keeps_automatic_softsub(self):
        obj=self.create()
        self.completed_sources(obj)
        del self.queue.jobs[0]['autoSoftsub']
        with patch.object(self.queue,'mux') as mux:
            self.queue.tick()
            mux.assert_called_once()

    def test_dialog_default_choice_path_and_multi_selection_survive_refresh(self):
        from mcdm.ui.season_dialog import SeasonDialog
        from PySide6.QtWidgets import QPushButton
        from PySide6.QtCore import QItemSelectionModel
        descriptor={**self.d,'season':4}
        dialog=SeasonDialog(self.queue,SimpleNamespace(downloadDirectory=str(self.root)),descriptor)
        try:
            self.assertFalse(dialog.auto_softsub.isChecked())
            button=next(b for b in dialog.findChildren(QPushButton) if b.text()=='Seçilen sezonları indir')
            dialog.auto_softsub.setChecked(True)
            with patch.object(self.queue,'create') as create:
                dialog.create(descriptor,button)
                self.assertIs(create.call_args.args[-1],True)
            obj=self.create(False); self.completed_sources(obj); self.queue.tick()
            dialog.show_completed.setChecked(True)
            dialog.refresh()
            dialog.table.clearSelection()
            for row in (0,1):
                dialog.table.selectionModel().select(dialog.table.model().index(row,0),QItemSelectionModel.Select|QItemSelectionModel.Rows)
            dialog.table.setCurrentCell(0,0,QItemSelectionModel.NoUpdate)
            dialog.refresh()
            self.assertEqual(len(dialog.table.selectionModel().selectedRows()),2)
            self.assertEqual(dialog.source_path.text(),str(self.root))
            self.assertIn('softsub yapılmadı',dialog.table.item(0,1).text())
            with patch.object(self.queue,'action',return_value=1) as action:
                dialog.action('softsub')
                self.assertEqual(action.call_count,2)
        finally:
            dialog.timer.stop(); dialog.close()

    def test_dialog_hides_completed_and_keeps_stable_selection_when_rows_shift(self):
        from mcdm.ui.season_dialog import SeasonDialog
        from PySide6.QtCore import Qt
        obj=self.create(False); self.completed_sources(obj); self.queue.tick()
        job=self.queue.jobs[1]
        job['episodes']=[dict(number=1,state='downloading',ids={},output=''),dict(number=2,state='waiting',ids={},output='')]
        job['state']='failed'; job['error']='test error'
        dialog=SeasonDialog(self.queue,SimpleNamespace(downloadDirectory=str(self.root)))
        try:
            self.assertFalse(dialog.show_completed.isChecked())
            self.assertEqual(dialog.table.rowCount(),2)
            self.assertIn('S05E01',dialog.table.item(0,0).text())
            self.assertTrue(dialog.table.selectionModel().selectedRows())
            self.assertTrue(dialog.action_buttons[1].isEnabled())
            dialog.show_completed.setChecked(True)
            self.assertEqual(dialog.table.rowCount(),3)
            self.assertEqual(dialog.table.currentRow(),1)
            self.assertEqual(dialog.table.item(1,0).data(Qt.UserRole),job['id'])
            dialog.show_completed.setChecked(False)
            job['episodes'][0]['state']='completed'
            dialog.refresh()
            self.assertEqual(dialog.table.rowCount(),1)
            self.assertIn('S05E02',dialog.table.item(0,0).text())
            job['episodes'][1]['state']='completed'; job['state']='completed'
            dialog.refresh()
            self.assertEqual(dialog.table.rowCount(),0)
            self.assertFalse(dialog.empty.isHidden())
            self.assertTrue(dialog.source_path.isHidden())
            self.assertTrue(dialog.softsub.isHidden())
            self.assertFalse(dialog.action_buttons[1].isEnabled())
            self.assertEqual(len(self.queue.jobs),2)
            self.assertEqual(len(job['episodes']),2)
            dialog.show_completed.setChecked(True)
            self.assertEqual(dialog.table.rowCount(),3)
            self.assertFalse(dialog.softsub.isHidden())
        finally:
            dialog.timer.stop(); dialog.close()

    def test_corrupt_state_is_not_overwritten(self):
        self.queue.shutdown()
        file = self.root / "seasons.json"
        file.write_text("broken", encoding="utf-8")
        other = SeasonQueue(self.store); self.queues.append(other)
        self.assertTrue(other.load_error)
        with self.assertRaises(ValueError):
            other.save()
        other.shutdown()
        self.assertEqual(file.read_text(), "broken")
        self.queue.load_error = "preserve corrupted fixture"

    def test_preview_requires_extension_and_user_confirmation(self):
        server = ServerController.__new__(ServerController); QObject.__init__(server)
        server.settings = SimpleNamespace(serverPort=48213, animeFeatures=True)
        server.store = self.store; server.seasons = self.queue; server.extension_connections = {}
        headers = {"host":"127.0.0.1:48213", "x-mcdm-extension":"chrome"}
        body = json.dumps({**self.d, "client":"11111111-1111-4111-8111-111111111111"}).encode()
        seen = []; self.queue.preview_requested.connect(seen.append)
        self.assertEqual(server.handle("POST","/seasons/preview",headers,body)[0],200)
        self.assertEqual(len(seen),1)
        self.assertEqual(self.queue.jobs,[])  # Opening preview must not start downloads.
        self.assertEqual(server.handle("POST","/seasons/preview",{"host":"127.0.0.1:48213"},body)[0],403)
        self.assertEqual(server.handle("POST","/seasons/capture",headers,b'{"token":"bad"}')[0],400)

    def test_expired_url_retry_reuses_jobs_and_save_failure_stops_handoff(self):
        obj = self.create(); self.queue.capture(obj)
        movie = next(i for i in self.store.items if i.kind == "video")
        movie.state = "failed"
        self.queue.tick()
        self.queue.action(obj["id"],"prioritize")
        self.assertEqual(self.queue.current()["state"],"awaiting_browser")
        obj["media"]["video"]["url"] = "https://cdn.example/new-token.mp4"
        self.queue.capture(obj)
        self.assertEqual(len(self.store.items),2)
        self.assertEqual(movie.url,"https://cdn.example/new-token.mp4")
        self.assertEqual(movie.state,"downloading")
        self.queue.current()["state"]="awaiting_browser"
        self.store.save=lambda:False
        with self.assertRaisesRegex(ValueError,"diske"):
            self.queue.capture(obj)

    def test_deleted_download_retry_recaptures_only_missing_records(self):
        obj = self.create(); self.queue.capture(obj)
        job = self.queue.current()
        previous = dict(number=0, state="completed", ids={}, output="previous.mkv")
        job["episodes"].insert(0, previous)
        subtitle = next(i for i in self.store.items if i.kind == "file")
        subtitle.state = "completed"
        for roles in (("video",), ("video", "subtitle")):
            with self.subTest(deleted=roles):
                ep = job["episodes"][1]
                deleted = {ep["ids"][role] for role in roles}
                self.store.items[:] = [i for i in self.store.items if i.id not in deleted]
                self.queue.tick()
                self.assertEqual(job["state"], "failed")
                self.queue.action(job["id"], "prioritize")
                self.assertEqual(job["state"], "awaiting_browser")
                self.assertEqual(self.queue.next("client")["episode"], 1)
                self.queue.capture(obj)
                self.queue.capture(obj)
                self.assertEqual(len(self.store.items), 2)
                self.assertTrue(all(self.store.get(i) for i in ep["ids"].values()))
                self.assertEqual(previous["state"], "completed")
                self.assertEqual(previous["output"], "previous.mkv")
                if roles == ("video",):
                    self.assertIs(self.store.get(ep["ids"]["subtitle"]), subtitle)
                    self.assertEqual(subtitle.state, "completed")


if __name__ == "__main__":
    unittest.main()
