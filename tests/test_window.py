import unittest
from unittest.mock import Mock, patch

from scripts import window


class GameWindowTests(unittest.TestCase):
    def setUp(self):
        permit = patch('scripts.device_activity.require_permission')
        permit.start()
        self.addCleanup(permit.stop)

    def test_focusing_visible_game_does_not_change_window_mode(self):
        with patch.object(window, "get_window_handle", return_value=20), \
             patch.multiple(window.win32gui,
                 GetForegroundWindow=Mock(side_effect=[10, 20]),
                 IsIconic=Mock(return_value=False),
                 GetClientRect=Mock(return_value=(0, 0, 3840, 2160)),
                 ShowWindow=Mock(),
                 BringWindowToTop=Mock(),
                 SetForegroundWindow=Mock(),
             ), patch("scripts.keyboard.press_key") as key:
            self.assertTrue(window.activate_window("三角洲行动"))
            window.win32gui.ShowWindow.assert_not_called()
            key.assert_called_once_with("alt", delay_ms=30)

    def test_foreground_game_needs_no_activation_permission(self):
        with patch.object(window, "get_window_handle", return_value=20), \
             patch.multiple(window.win32gui,
                 GetForegroundWindow=Mock(return_value=20),
                 GetClientRect=Mock(return_value=(0, 0, 3840, 2160)),
                 ShowWindow=Mock(side_effect=PermissionError("access denied")),
                 BringWindowToTop=Mock(side_effect=PermissionError("access denied")),
                 SetForegroundWindow=Mock(side_effect=PermissionError("access denied")),
             ):
            self.assertTrue(window.activate_window("三角洲行动"))
            window.win32gui.ShowWindow.assert_not_called()
            window.win32gui.BringWindowToTop.assert_not_called()
            window.win32gui.SetForegroundWindow.assert_not_called()

    def test_foreground_game_with_empty_client_is_not_ready(self):
        with patch.object(window, "get_window_handle", return_value=20), \
             patch.multiple(window.win32gui,
                 GetForegroundWindow=Mock(return_value=20),
                 GetClientRect=Mock(return_value=(0, 0, 0, 0)),
             ):
            self.assertFalse(window.activate_window("三角洲行动"))

    def test_same_title_launcher_is_skipped_for_real_game(self):
        def enumerate_windows(callback, context):
            for hwnd in (10, 20):
                callback(hwnd, context)

        with patch.multiple(window.win32gui,
            FindWindow=Mock(return_value=10),
            IsWindowVisible=Mock(return_value=True),
            IsIconic=Mock(return_value=False),
            GetWindowText=Mock(return_value="三角洲行动"),
            GetWindowRect=Mock(return_value=(0, 0, 1920, 1080)),
            EnumWindows=Mock(side_effect=enumerate_windows),
        ), patch.object(window.win32process, "GetWindowThreadProcessId", side_effect=lambda hwnd: (1, hwnd)), \
             patch.object(window.psutil, "Process", side_effect=lambda pid: Mock(**{"name.return_value":
                 "delta_force_launcher.exe" if pid == 10 else "DeltaForceClient-Win64-Shipping.exe"})):
            self.assertEqual(window.get_window_handle("三角洲行动"), 20)

    def test_launcher_alone_is_not_a_game_including_capture_aliases(self):
        with patch.multiple(window.win32gui,
            FindWindow=Mock(return_value=10),
            IsWindowVisible=Mock(return_value=True),
            GetWindowText=Mock(return_value="三角洲行动"),
            EnumWindows=Mock(side_effect=lambda callback, context: callback(10, context)),
        ), patch.object(window.win32process, "GetWindowThreadProcessId", return_value=(1, 10)), \
             patch.object(window.psutil, "Process", return_value=Mock(**{"name.return_value": "delta_force_launcher.exe"})):
            for title in ("三角洲行动", "三角洲", "Delta Force", "DeltaForceClient-Win64-Sh"):
                with self.subTest(title=title):
                    self.assertIsNone(window.get_window_handle(title))

    def test_other_app_window_does_not_require_game_process(self):
        with patch.multiple(window.win32gui,
            FindWindow=Mock(return_value=30), IsIconic=Mock(return_value=False),
            GetWindowRect=Mock(return_value=(0, 0, 1000, 800)),
        ), patch.object(window.psutil, "Process") as process:
            self.assertEqual(window.get_window_handle("WeGame"), 30)
            process.assert_not_called()


if __name__ == "__main__":
    unittest.main()
