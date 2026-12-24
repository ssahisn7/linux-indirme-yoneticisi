import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from mcdm.app import AppContext, receive_instance_request
from mcdm.ui.main_window import MainWindow


class ActivationTests(unittest.TestCase):
    def test_season_notice_has_title_season_and_count_and_respects_setting(self):
        context=Mock()
        context.settings.notifyOnComplete=True
        job=dict(title='Example Anime',season=3,count=25,softsub=False)
        AppContext._on_season_completed(context,job)
        body=context.tray.showMessage.call_args.args[1]
        self.assertIn('Example Anime',body);self.assertIn('3. sezon',body);self.assertIn('25 bölüm',body)
        self.assertNotIn('GB',body)   # size unknown: no empty size text
        context.tray.showMessage.reset_mock()
        AppContext._on_season_completed(context,dict(job,bytes=int(14.3*1024**3)))
        self.assertIn('25 bölüm · 14.3 GB. ',context.tray.showMessage.call_args.args[1])
        context.tray.showMessage.reset_mock()
        context.settings.notifyOnComplete=False
        AppContext._on_season_completed(context,job)
        context.tray.showMessage.assert_not_called()

    def test_season_files_do_not_send_individual_toasts_but_finish_window_updates(self):
        context=Mock()
        context.settings.notifyOnComplete=True
        context.store.get.return_value=Mock(seasonKey='job:1:video')
        context.animecix.finished_season.return_value=None   # not an AnimeciX episode
        AppContext._on_completed(context,'video-id')
        context.tray.showMessage.assert_not_called()
        context.windows.did_complete.assert_called_once_with('video-id')

    def test_animecix_episodes_are_quiet_until_the_season_ends(self):
        context=Mock()
        context.settings.notifyOnComplete=True
        context.store.get.return_value=Mock(seasonKey='')
        context.animecix.finished_season.return_value=False
        AppContext._on_completed(context,'ep-id')
        context.tray.showMessage.assert_not_called()
        context.animecix.finished_season.return_value=('Akkun to Kanojo',1,24,1,0)
        AppContext._on_completed(context,'last-id')
        context.tray.showMessage.assert_called_once()
        self.assertIn('24 bölüm indirildi. 1 bölüm atlandı.', context.tray.showMessage.call_args.args[1])
        context.animecix.finished_season.return_value=('Akkun to Kanojo',1,24,0,int(8.5*1024**3))
        AppContext._on_completed(context,'last-id')
        self.assertIn('24 bölüm indirildi · 8.5 GB.', context.tray.showMessage.call_args.args[1])

    def test_already_buffered_show_is_handled(self):
        socket, show = Mock(), Mock()
        socket.readAll.return_value = b'show'
        receive_instance_request(socket, show)
        show.assert_called_once_with()
        socket.disconnectFromServer.assert_called_once_with()

    def test_split_request_waits_for_complete_message(self):
        socket, show = Mock(), Mock()
        socket.readAll.side_effect = [b'sh', b'ow']
        receive_instance_request(socket, show)
        show.assert_not_called()
        socket.readyRead.connect.call_args.args[0]()
        show.assert_called_once_with()

    def test_background_and_invalid_messages_do_not_show_window(self):
        for message in (b'bg', b'not-a-command'):
            socket, show = Mock(), Mock()
            socket.readAll.return_value = message
            receive_instance_request(socket, show)
            show.assert_not_called()
            socket.disconnectFromServer.assert_called_once_with()

    def test_restore_raises_modal_if_present_otherwise_main_window(self):
        window, modal = Mock(), Mock()
        for target in (None, modal):
            with patch('mcdm.ui.main_window.QApplication.activeModalWidget', return_value=target), \
                    patch('mcdm.ui.main_window.bring_to_front') as show:
                MainWindow.show_window(window)
                show.assert_called_once_with(target or window)
        self.assertEqual(window.showNormal.call_count, 2)
