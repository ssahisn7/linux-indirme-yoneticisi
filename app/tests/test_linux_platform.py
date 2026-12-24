"""Linux branches of the platform code. They run on Windows and Linux alike: sys.platform is patched to 'linux',
HOME and the XDG folders point into a temp dir, and the Linux-only system calls (xdg-open, systemctl, killpg,
systemd-inhibit) are mocked. Real Linux runs (desktop, browsers, tools) are not covered here."""
import importlib
import json
import os
import shlex
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import native_host  # noqa: E402
from mcdm import browser, i18n, migrate, nativehost, paths, segmented, store, system, tools, video  # noqa: E402


class LinuxCase(unittest.TestCase):
    """Runs the test as Linux with a throwaway home directory."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name) / "home"
        self.home.mkdir()
        patch.dict(os.environ, {"XDG_DATA_HOME": str(self.home / "data"),
                                "XDG_CONFIG_HOME": str(self.home / "config"),
                                "LANG": "en_US.UTF-8", "LANGUAGE": "", "LC_ALL": "", "LC_MESSAGES": ""}).start()
        patch.object(sys, "platform", "linux").start()
        patch.object(Path, "home", return_value=self.home).start()

    def tearDown(self):
        patch.stopall()
        system._inhibitor = None
        self._tmp.cleanup()


class LinuxPathTests(LinuxCase):
    def test_data_dir_follows_xdg_data_home(self):
        self.assertEqual(paths.data_dir(), self.home / "data" / "linux-download-manager")
        self.assertTrue(paths.bin_dir().is_dir())

    def test_downloads_dir_reads_user_dirs(self):
        conf = self.home / "config"
        conf.mkdir()
        (conf / "user-dirs.dirs").write_text('XDG_DOWNLOAD_DIR="$HOME/Indirilenler"\n', encoding="utf-8")
        self.assertEqual(paths.downloads_dir(), self.home / "Indirilenler")

    def test_downloads_dir_falls_back_to_home_downloads(self):
        self.assertEqual(paths.downloads_dir(), self.home / "Downloads")


class LinuxToolTests(LinuxCase):
    def test_exe_name_has_no_suffix_on_linux(self):
        self.assertEqual(system.exe_name("ffmpeg"), "ffmpeg")

    def test_linux_specs_pick_cpu_build(self):
        with patch("platform.machine", return_value="x86_64"):
            self.assertTrue(tools._spec("ffmpeg")["url"].endswith("ffmpeg-master-latest-linux64-gpl.tar.xz"))
            self.assertEqual(tools._spec("yt-dlp")["sum_name"], "yt-dlp_linux")
            self.assertTrue(tools._spec("deno")["url"].endswith("deno-x86_64-unknown-linux-gnu.zip"))
        with patch("platform.machine", return_value="aarch64"):
            self.assertTrue(tools._spec("ffmpeg")["url"].endswith("ffmpeg-master-latest-linuxarm64-gpl.tar.xz"))
            self.assertEqual(tools._spec("yt-dlp")["sum_name"], "yt-dlp_linux_aarch64")

    def test_unsupported_cpu_is_an_install_error(self):
        with patch("platform.machine", return_value="riscv64"):
            with self.assertRaises(tools.InstallError):
                tools._spec("yt-dlp")

    def test_windows_specs_are_unchanged(self):
        with patch.object(sys, "platform", "win32"):
            self.assertTrue(tools._spec("yt-dlp")["url"].endswith("/yt-dlp.exe"))
            self.assertEqual(tools._spec("ffmpeg")["archive"], "zip")
            self.assertEqual(tools._spec("deno")["sum_name"], None)

    def test_locate_ffmpeg_finds_binary_in_app_bin_dir(self):
        ffmpeg = paths.bin_dir() / "ffmpeg"
        ffmpeg.write_text("", encoding="utf-8")
        self.assertEqual(video.locate_ffmpeg(), str(ffmpeg))

    def test_tool_version_uses_ffmpeg_flag_by_name(self):
        with patch("mcdm.video.subprocess.run", return_value=SimpleNamespace(stdout=b"ffmpeg version 7\n")) as run:
            video.tool_version("/opt/x/ffmpeg")
            self.assertEqual(run.call_args.args[0][1:], ["-version"])
            video.tool_version("/opt/x/yt-dlp")
            self.assertEqual(run.call_args.args[0][1:], ["--version"])


class LinuxNativeHostTests(LinuxCase):
    def test_extension_id_is_32_valid_letters(self):
        ext_id = nativehost.unpacked_extension_id(self.home / "plugin")
        self.assertEqual(len(ext_id), 32)
        self.assertTrue(nativehost.is_valid_chromium_id(ext_id))

    def test_register_writes_manifests_only_for_installed_browsers(self):
        (self.home / ".config" / "chromium").mkdir(parents=True)
        (self.home / ".mozilla").mkdir()
        old_host = self.home / ".config" / "chromium" / "NativeMessagingHosts" / "local.windownloadmanager.json"
        old_host.parent.mkdir(parents=True)
        old_host.write_text("{}", encoding="utf-8")
        settings = SimpleNamespace(chromiumExtensionIDs=[])
        nativehost.register(settings)
        self.assertFalse(old_host.exists())
        chromium = self.home / ".config" / "chromium" / "NativeMessagingHosts" / "local.linuxdownloadmanager.json"
        firefox = self.home / ".mozilla" / "native-messaging-hosts" / "local.linuxdownloadmanager.json"
        self.assertIn("allowed_origins", json.loads(chromium.read_text(encoding="utf-8")))
        self.assertEqual(json.loads(firefox.read_text(encoding="utf-8"))["allowed_extensions"],
                         [nativehost.FIREFOX_ADDON_ID])
        self.assertFalse((self.home / ".config" / "google-chrome").exists())
        launcher = self.home / "data" / "linux-download-manager" / "native-host" / "mcdm-native-host"
        text = launcher.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("#!/bin/sh\n"))
        self.assertIn(shlex.quote(sys.executable), text)
        self.assertIn('"$@"', text)
        self.assertEqual(json.loads(chromium.read_text(encoding="utf-8"))["path"], str(launcher))

    def test_autostart_desktop_entry_round_trip(self):
        nativehost.set_launch_at_login(True, hidden=True)
        entry = self.home / "config" / "autostart" / "linux-download-manager.desktop"
        text = entry.read_text(encoding="utf-8")
        self.assertIn("Name=Linux Download Manager", text)
        self.assertIn('"--background"', text)
        self.assertIn("Exec=", text)
        nativehost.set_launch_at_login(False)
        self.assertFalse(entry.exists())

    def test_desktop_exec_quoting(self):
        self.assertEqual(nativehost._desktop_quote('a "b" $c 100%'), '"a \\"b\\" \\$c 100%%"')

    def test_write_if_changed_is_idempotent_and_keeps_newlines(self):
        path = self.home / "launcher.txt"
        nativehost._write_if_changed(path, "a\r\nb\n")
        nativehost._write_if_changed(path, "a\r\nb\n")   # second call: same text, no error, no rewrite
        self.assertEqual(path.read_bytes(), b"a\r\nb\n")
        nativehost._write_if_changed(path, "a\nb\n")     # newline change alone must still be written
        self.assertEqual(path.read_bytes(), b"a\nb\n")

    def test_native_host_launch_uses_new_session_not_creation_flags(self):
        with patch("native_host.subprocess.Popen") as popen:
            self.assertTrue(native_host.launch_app())
        kwargs = popen.call_args.kwargs
        self.assertIs(kwargs.get("start_new_session"), True)
        self.assertNotIn("creationflags", kwargs)


class LinuxSystemTests(LinuxCase):
    def test_open_and_reveal_use_xdg_open_with_list_arguments(self):
        target = self.home / "Downloads" / "movie.mp4"
        target.parent.mkdir()
        target.write_text("", encoding="utf-8")
        with patch("mcdm.system.subprocess.Popen") as popen:
            system.open_path(target)
            self.assertEqual(popen.call_args.args[0], ["xdg-open", os.path.abspath(str(target))])
            system.reveal_path(target)
            self.assertEqual(popen.call_args.args[0], ["xdg-open", str(target.parent)])

    def test_kill_tree_signals_the_process_group(self):
        with patch("os.killpg", create=True) as killpg, patch("mcdm.system.signal") as sig:
            system.kill_tree(SimpleNamespace(pid=4321))
        killpg.assert_called_once_with(4321, sig.SIGKILL)

    def test_keep_awake_holds_and_releases_systemd_inhibit(self):
        with patch("mcdm.system.subprocess.Popen") as popen:
            system.keep_awake(True)
            self.assertEqual(popen.call_args.args[0][0], "systemd-inhibit")
            system.keep_awake(True)                      # already held: no second lock
            self.assertEqual(popen.call_count, 1)
            system.keep_awake(False)
            popen.return_value.terminate.assert_called_once()

    def test_power_actions_go_through_systemctl(self):
        with patch("mcdm.system.subprocess.Popen") as popen:
            system.power_action("shutdown")
            self.assertEqual(popen.call_args.args[0], ["systemctl", "poweroff"])
            system.power_action("sleep")
            self.assertEqual(popen.call_args.args[0], ["systemctl", "suspend"])

    def test_trash_failure_reports_trash_not_recycle_bin(self):
        missing = str(self.home / "missing.bin")
        self.assertEqual(store.move_to_recycle_bin(missing), i18n._("could not be moved to the Trash"))

    def test_mark_of_the_web_writes_no_stream_on_linux(self):
        target = self.home / "file.bin"
        target.write_bytes(b"x")
        store.apply_mark_of_the_web(str(target), "https://example.com/a")
        self.assertFalse(os.path.exists(str(target) + ":Zone.Identifier"))

    def test_part_files_are_not_hidden_on_linux(self):
        with patch("ctypes.windll", create=True) as windll:
            segmented.hide_file(self.home / ".dm-1.part")
            segmented.unhide_file(self.home / ".dm-1.part")
        windll.kernel32.SetFileAttributesW.assert_not_called()

    def test_language_follows_locale_variables(self):
        with patch.dict(os.environ, {"LANG": "tr_TR.UTF-8"}):
            self.assertEqual(i18n._detect(), "tr")
        with patch.dict(os.environ, {"LANG": "en_US.UTF-8"}):
            self.assertEqual(i18n._detect(), "en")

    def test_migration_moves_old_data_folder_and_drops_old_autostart(self):
        old = self.home / "data" / "win-download-manager"
        old.mkdir(parents=True)
        (old / "downloads.json").write_text("[]", encoding="utf-8")
        autostart = self.home / "config" / "autostart"
        autostart.mkdir(parents=True)
        (autostart / "win-download-manager.desktop").write_text("[Desktop Entry]", encoding="utf-8")
        migrate.run()
        self.assertFalse(old.exists())
        self.assertEqual((self.home / "data" / "linux-download-manager" / "downloads.json").read_text(encoding="utf-8"), "[]")
        self.assertFalse((autostart / "win-download-manager.desktop").exists())

    def test_migration_leaves_both_folders_when_new_one_exists(self):
        old = self.home / "data" / "win-download-manager"
        new = self.home / "data" / "linux-download-manager"
        old.mkdir(parents=True)
        new.mkdir(parents=True)
        migrate.run()
        self.assertTrue(old.is_dir() and new.is_dir())


class LinuxBrowserTests(LinuxCase):
    def setUp(self):
        super().setUp()
        importlib.reload(browser)   # the Linux browser table is built at import time

    def tearDown(self):
        super().tearDown()
        importlib.reload(browser)   # restore the table for the running platform

    def test_linux_browser_table(self):
        self.assertIn("chromium", browser.BROWSERS)
        self.assertNotIn("operagx", browser.BROWSERS)
        self.assertIn("chromium", browser.CHROMIUM_BROWSERS)

    def test_browser_found_on_path(self):
        found = {"google-chrome-stable": "/usr/bin/google-chrome-stable"}
        with patch("shutil.which", side_effect=lambda name: found.get(name)):
            self.assertEqual(browser.browser_exe("chrome"), "/usr/bin/google-chrome-stable")
            self.assertIsNone(browser.browser_exe("edge"))

    def test_open_extensions_page_passes_the_address(self):
        with patch.object(browser, "browser_exe", return_value="/usr/bin/firefox"), \
                patch("mcdm.browser.subprocess.Popen") as popen:
            self.assertTrue(browser.open_extensions_page("firefox"))
        self.assertEqual(popen.call_args.args[0], ["/usr/bin/firefox", "about:debugging#/runtime/this-firefox"])

    def test_prepare_files_creates_plugin_folder_in_downloads(self):
        browser.prepare_files("chrome")
        manifest = self.home / "Downloads" / "Linux Download Manager" / "Browser Plugins" / "Google Chrome" / "manifest.json"
        self.assertTrue(manifest.exists())


if __name__ == "__main__":
    unittest.main()
