import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QLocale
from PySide6.QtWidgets import QApplication, QDialog
from mcdm.ui.settings_dialog import SettingsDialog
from mcdm.settings import DEFAULTS


class SpeedSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.settings = SimpleNamespace(speedLimitKB=21, scheduleStartEnabled=False, scheduleStartTime='00:00',
                                        scheduleStopEnabled=False, scheduleStopTime='00:00', afterDone='none',
                                        diskStopGB=20, diskResumeGB=40)
        self.dialog = SettingsDialog.__new__(SettingsDialog)
        QDialog.__init__(self.dialog)
        self.dialog.s = self.settings
        self.dialog.ctx = SimpleNamespace(server=SimpleNamespace(status_text=''), installer=SimpleNamespace(busy=False))
        self.page = self.dialog._schedule()

    def tearDown(self):
        self.page.close()
        self.dialog.close()

    def test_mb_entry_converts_to_kb_and_zero_is_unlimited(self):
        spin = self.dialog.speed_spin
        for mb, kb in ((10,10240),(0.5,512),(0,0),(0.0001,1)):
            spin.setValue(mb)
            self.assertEqual(self.settings.speedLimitKB,kb)
        spin.setValue(10)
        self.assertNotIn('10.0000',spin.text())

    def test_existing_limits_and_external_changes_are_not_rewritten(self):
        self.assertEqual(self.settings.speedLimitKB,21)
        self.assertEqual(round(self.dialog.speed_spin.value()*1024),21)
        for kb in (512,10240,1_000_000,21,0):
            self.settings.speedLimitKB=kb
            with patch.object(self.dialog.speed_spin,'hasFocus',return_value=False):
                self.dialog._tick()
            self.assertEqual(self.settings.speedLimitKB,kb)
            self.assertEqual(round(self.dialog.speed_spin.value()*1024),kb)

    def test_turkish_decimal_separator(self):
        spin=self.dialog.speed_spin
        spin.setLocale(QLocale('tr_TR'))
        spin.lineEdit().setText('0,5' + spin.suffix())
        spin.interpretText()
        self.assertEqual(self.settings.speedLimitKB,512)
        self.assertEqual(spin.textFromValue(10.0),'10')

    def test_folder_typed_without_enter_is_kept_when_the_window_closes(self):
        ctx=SimpleNamespace(settings=SimpleNamespace(**DEFAULTS))
        with patch.object(SettingsDialog,'_tick'), patch.object(SettingsDialog,'_refresh_versions'), \
                patch('mcdm.ui.settings_dialog.browser.installed_browsers',return_value=[]):
            dialog=SettingsDialog(ctx)
        dialog.dir_edit.setText('D:\\')
        dialog.reject()   # Esc or the window's X
        self.assertEqual(ctx.settings.downloadDirectory,'D:\\')

    def test_anime_sites_tab_and_the_sezonlar_button(self):
        from PySide6.QtWidgets import QGroupBox, QLabel, QPushButton
        from mcdm.ui.settings_dialog import SITES_TAB
        from mcdm.ui.season_dialog import SeasonDialog
        ctx=SimpleNamespace(settings=SimpleNamespace(**DEFAULTS))
        with patch.object(SettingsDialog,'_tick'), patch.object(SettingsDialog,'_refresh_versions'), \
                patch('mcdm.ui.settings_dialog.browser.installed_browsers',return_value=[]):
            dialog=SettingsDialog(ctx, tab=SITES_TAB)
        page=dialog.tabs.currentWidget()
        self.assertIn(dialog.tabs.tabText(SITES_TAB),('Anime Sites','Anime Siteleri'))
        self.assertEqual([b.title() for b in page.findChildren(QGroupBox)],['Anizium','AnimeciX','TürkAnime arşivi','Migurdex'])
        self.assertEqual(sum(b.text()=='Siteye git' for b in page.findChildren(QPushButton)),2)
        queue=SimpleNamespace(load_error='',jobs=[],store=SimpleNamespace(items=[],animecix_queue=None),changed=SimpleNamespace(connect=lambda f:None))
        with patch.object(SeasonDialog,'refresh'):
            seasons=SeasonDialog(queue,ctx.settings)
        self.assertEqual(seasons.notice.text(),'')   # the site details moved to the Anime Siteleri tab (user, 2026-11-04)
        self.assertIn('tamamen kapanır',page.findChildren(QGroupBox)[1].findChildren(QLabel)[0].text())
        asked=[]
        seasons.sites_requested.connect(lambda:asked.append(1))
        next(b for b in seasons.findChildren(QPushButton) if b.text()=='Anime siteleri detayları').click()
        self.assertEqual(asked,[1])

    def test_long_tabs_scroll_without_enlarging_settings_window(self):
        from PySide6.QtWidgets import QScrollArea, QGroupBox, QPushButton
        ctx=SimpleNamespace(settings=SimpleNamespace(**DEFAULTS))
        with patch.object(SettingsDialog,'_tick'), patch.object(SettingsDialog,'_refresh_versions'), \
                patch('mcdm.ui.settings_dialog.browser.installed_browsers',return_value=[]):
            dialog=SettingsDialog(ctx)
        try:
            dialog.show()
            self.app.processEvents()
            self.assertLessEqual(dialog.height(),560)
            for tab in range(dialog.tabs.count()):
                dialog.tabs.setCurrentIndex(tab)
                self.app.processEvents()
                self.assertIsInstance(dialog.tabs.widget(tab),QScrollArea)
                self.assertLessEqual(dialog.height(),560)
            area=dialog.tabs.widget(4)
            last=area.widget().findChildren(QGroupBox)[-1]
            area.ensureWidgetVisible(last)
            self.app.processEvents()
            self.assertGreater(area.verticalScrollBar().maximum(),0)
            self.assertGreater(area.verticalScrollBar().value(),0)
            self.assertTrue(any(b.parent() is dialog and b.isVisible() for b in dialog.findChildren(QPushButton)))
            dialog.resize(500,400)
            self.app.processEvents()
            self.assertLessEqual(dialog.height(),400)
        finally:
            dialog._timer.stop()
            dialog.close()
