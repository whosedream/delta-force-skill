import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import desktop_runtime as desktop
from scripts.games import delta_force as game
from scripts.games import wegame_delta_force as launcher


class DesktopRuntimeTests(unittest.TestCase):
    def test_loading_black_frame_waits_without_navigation_or_relaunch(self):
        from scripts.screenshot import ScreenshotNotReadyError
        with patch.object(desktop, "settings", return_value=self.options), \
             patch.object(desktop, "validate_paths", return_value=(Path("launcher.exe"), Path("client.exe"))), \
             patch("scripts.window.get_window_info", return_value={"width": 2560, "height": 1600}), \
             patch.object(desktop, "check_game_size"), \
             patch.object(game, "enter_game_by_tab_prompt", side_effect=[ScreenshotNotReadyError("black"), {"success": True}]), \
             patch.object(game, "click_text_by_ocr") as click, \
             patch.object(desktop.subprocess, "Popen") as start, \
             patch.object(desktop.time, "sleep"):
            self.assertTrue(desktop.ensure_game()["enteredLobby"])
        click.assert_not_called()
        start.assert_not_called()

    def test_obscured_launcher_activates_before_capture(self):
        with patch.object(launcher.win32gui, "IsIconic", return_value=False), \
             patch.object(launcher.win32gui, "GetForegroundWindow", side_effect=[2, 1]), \
             patch.object(launcher.win32gui, "SetForegroundWindow") as focus, \
             patch("scripts.keyboard.press_key") as key, \
             patch.object(launcher.time, "sleep"):
            self.assertTrue(launcher._activate_hwnd(1))
        key.assert_called_once_with("alt", delay_ms=30)
        focus.assert_called_once_with(1)

    def test_failed_activation_does_not_capture_another_app(self):
        with patch.object(launcher, "_activate_hwnd", return_value=False), \
             patch.object(launcher, "capture_screen_rect") as capture:
            with self.assertRaisesRegex(RuntimeError, "前台"):
                launcher._capture_hwnd(1)
        capture.assert_not_called()

    def setUp(self):
        self.options = {**desktop.DEFAULTS, "launcher_path": "launcher.exe", "game_root": "game"}
        windows = patch.object(launcher, "_visible_windows", return_value=[])
        windows.start()
        self.addCleanup(windows.stop)
        activation = patch("scripts.window.activate_window", return_value=True)
        activation.start()
        self.addCleanup(activation.stop)

    def test_install_can_live_in_directory_with_spaces(self):
        with tempfile.TemporaryDirectory(prefix="delta portable ") as folder:
            root = Path(folder)
            exe = root / "official launcher.exe"
            exe.touch()
            client = root / "DeltaForce/Binaries/Win64/DeltaForceClient-Win64-Shipping.exe"
            client.parent.mkdir(parents=True)
            client.touch()
            actual = desktop.validate_paths({**self.options, "launcher_path": str(exe), "game_root": str(root)})
            self.assertEqual(actual, (exe, client))

    def test_rejects_wrong_game_root(self):
        with tempfile.TemporaryDirectory() as folder:
            exe = Path(folder) / "launcher.exe"
            exe.touch()
            with self.assertRaisesRegex(ValueError, "游戏目录"):
                desktop.validate_paths({**self.options, "launcher_path": str(exe), "game_root": folder})

    def test_existing_game_is_not_relaunched(self):
        with patch.object(desktop, "settings", return_value=self.options), \
             patch.object(desktop, "validate_paths", return_value=(Path("launcher.exe"), Path("client.exe"))), \
             patch("scripts.window.get_window_info", return_value={"width": 2560, "height": 1600}), \
             patch.object(game, "enter_game_by_tab_prompt", return_value={"success": True}), \
             patch.object(desktop.subprocess, "Popen") as start:
            self.assertTrue(desktop.ensure_game()["enteredLobby"])
            start.assert_not_called()

    def test_mode_selection_is_followed_by_lobby_verification(self):
        with patch.object(desktop, "settings", return_value=self.options), \
             patch.object(desktop, "validate_paths", return_value=(Path("launcher.exe"), Path("client.exe"))), \
             patch("scripts.window.get_window_info", return_value={"width": 2560, "height": 1600}), \
             patch.object(game, "enter_game_by_tab_prompt", side_effect=[
                 {"success": False, "ocrTexts": ["烽火地带", "前往游玩"]}, {"success": True}]), \
             patch.object(game, "click_text_by_ocr", return_value={"clicked": True}) as click, \
             patch.object(desktop, "check_game_size") as size_check, \
             patch.object(desktop.time, "sleep"):
            self.assertTrue(desktop.ensure_game()["enteredLobby"])
            click.assert_called_once_with("前往游玩", capture_after=False)
            self.assertEqual(size_check.call_count, 2)

    def test_cold_launch_clicks_once_and_waits_for_verified_lobby(self):
        game_window = {"width": 2560, "height": 1600}
        with patch.object(desktop, "settings", return_value=self.options), \
             patch.object(desktop, "validate_paths", return_value=(Path("launcher.exe"), Path("client.exe"))), \
             patch("scripts.window.get_window_info", side_effect=[None, None, None, game_window, game_window]), \
             patch.object(launcher, "_find_visible_window_by_process_name", side_effect=[None, 1]), \
             patch.object(launcher, "_capture_hwnd", return_value=(Mock(size=(1400, 720)), None)), \
             patch("scripts.rapidocr_reader.read_rapidocr_items", return_value={"items": [
                 {"text": "开始游戏", "box": {"x": 1180, "y": 630}}]}), \
             patch.object(launcher, "_click_hwnd_client", return_value=True) as click, \
             patch.object(game, "enter_game_by_tab_prompt", return_value={"success": True}) as enter, \
             patch.object(desktop.subprocess, "Popen") as start, \
             patch.object(desktop.time, "sleep"):
            result = desktop.ensure_game()
        start.assert_called_once_with(["launcher.exe"], cwd=".")
        click.assert_called_once_with(1, 1180, 630)
        enter.assert_called_once()
        self.assertEqual(result, {"success": True, "launched": True, "enteredLobby": True})

    def test_mode_button_disappearing_during_transition_is_reobserved(self):
        with patch.object(desktop, "settings", return_value=self.options), \
             patch.object(desktop, "validate_paths", return_value=(Path("launcher.exe"), Path("client.exe"))), \
             patch("scripts.window.get_window_info", return_value={"width": 2560, "height": 1600}), \
             patch.object(game, "enter_game_by_tab_prompt", side_effect=[
                 {"success": False, "ocrTexts": ["烽火地带", "前往游玩"]},
                 {"success": False, "ocrTexts": ["烽火地带", "前往游玩"]}, {"success": True}]), \
             patch.object(game, "click_text_by_ocr", side_effect=[
                 {"clicked": False, "found": False}, {"clicked": True}]) as click, \
             patch.object(desktop.time, "sleep"):
            self.assertTrue(desktop.ensure_game()["enteredLobby"])
        self.assertEqual(click.call_count, 2)

    def test_resolution_mismatch_stops(self):
        with patch.object(desktop, "settings", return_value=self.options), \
             patch("scripts.window.get_window_info", return_value={"hwnd": 1, "width": 1920, "height": 1080}), \
             patch("win32gui.GetWindowLong", return_value=0):
            with self.assertRaisesRegex(RuntimeError, "客户区"):
                desktop.check_game_size()

    def test_windowed_startup_restores_configured_client_size_with_borders(self):
        import win32con
        options = {**self.options, "width": 1920, "height": 1080}
        with patch.object(desktop, "settings", return_value=options), \
             patch("scripts.window.get_window_info", side_effect=[
                 {"hwnd": 1, "width": 1400, "height": 630},
                 {"hwnd": 1, "width": 1920, "height": 1080}]), \
             patch("win32gui.GetWindowLong", return_value=win32con.WS_CAPTION), \
             patch("win32gui.GetWindowRect", return_value=(692, 260, 2108, 929)), \
             patch("win32api.MonitorFromWindow", return_value=1), \
             patch("win32api.GetMonitorInfo", return_value={"Work": (0, 0, 2800, 1220)}), \
             patch("win32gui.SetWindowPos") as resize, patch.object(desktop.time, "sleep"):
            self.assertEqual(desktop.check_game_size()["width"], 1920)
        resize.assert_called_once_with(1, 0, 432, 50, 1936, 1119,
                                       win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)

    def test_login_prompt_does_not_click_anything(self):
        with patch.object(desktop, "settings", return_value=self.options), \
             patch.object(desktop, "validate_paths", return_value=(Path("launcher.exe"), Path("client.exe"))), \
             patch("scripts.window.get_window_info", return_value=None), \
             patch.object(launcher, "_find_visible_window_by_process_name", return_value=1), \
             patch.object(launcher, "_capture_hwnd", return_value=(Mock(size=(1400, 720)), None)), \
             patch("scripts.rapidocr_reader.read_rapidocr_items", return_value={"items": [{"text": "扫码登录"}]}), \
             patch.object(launcher, "_click_hwnd_client") as click:
            with self.assertRaisesRegex(RuntimeError, "需要登录"):
                desktop.ensure_game()
            click.assert_not_called()

    def test_security_prompt_stops_before_game_input(self):
        with patch.object(desktop, "settings", return_value=self.options), \
             patch.object(desktop, "validate_paths", return_value=(Path("launcher.exe"), Path("client.exe"))), \
             patch("scripts.window.get_window_info", return_value={"width": 2560, "height": 1600}), \
             patch.object(launcher, "_visible_windows", return_value=[{"title": "安全功能提示"}]), \
             patch.object(game, "enter_game_by_tab_prompt") as enter:
            with self.assertRaisesRegex(RuntimeError, "安全功能提示"):
                desktop.ensure_game()
            enter.assert_not_called()


if __name__ == "__main__":
    unittest.main()
