import unittest
from unittest.mock import Mock, patch

from scripts import click


class ClickFocusTests(unittest.TestCase):
    def setUp(self):
        permit = patch('scripts.device_activity.require_permission')
        permit.start()
        self.addCleanup(permit.stop)

    def test_failed_focus_never_scrolls_another_app(self):
        with patch.object(click, 'get_window_handle', return_value=123), \
             patch.object(click, 'activate_window', return_value=False), \
             patch.object(click, '_send_mouse_wheel') as wheel:
            self.assertFalse(click.scroll(100, 200, '三角洲行动'))
        wheel.assert_not_called()

    def test_scroll_reports_move_and_wheel_failures(self):
        for move_ok, wheel_ok in ((False, True), (True, False), (True, True)):
            with self.subTest(move=move_ok, wheel=wheel_ok), \
                 patch.object(click, 'get_window_handle', return_value=123), \
                 patch.object(click, 'activate_window', return_value=True), \
                 patch.object(click, 'wait_for_clickable_rect', return_value=(0, 0, 1920, 1080)), \
                 patch.object(click, '_move_mouse', return_value=move_ok), \
                 patch.object(click, '_send_mouse_wheel', return_value=wheel_ok) as wheel, \
                 patch.object(click.time, 'sleep'):
                self.assertEqual(click.scroll(100, 200, '三角洲行动'), move_ok and wheel_ok)
                self.assertEqual(wheel.call_count, int(move_ok))

    def test_foreground_window_is_not_restored_before_each_click(self):
        with patch.multiple(click.win32gui,
            IsIconic=Mock(return_value=False),
            GetForegroundWindow=Mock(return_value=123),
            ShowWindow=Mock(), SetForegroundWindow=Mock(),
        ), patch.object(click.time, 'sleep'):
            self.assertTrue(click.activate_window(123))
            click.win32gui.ShowWindow.assert_not_called()
            click.win32gui.SetForegroundWindow.assert_not_called()

    def test_failed_focus_never_sends_a_click_to_another_app(self):
        with patch.object(click, 'get_window_handle', return_value=123), \
             patch.object(click, 'activate_window', return_value=False), \
             patch.object(click, 'wait_for_clickable_rect') as rect, \
             patch.object(click, 'click_foreground_sendinput') as send:
            self.assertFalse(click.click(100, 200, '三角洲行动'))
        rect.assert_not_called()
        send.assert_not_called()

    def test_blocked_sendinput_is_reported_as_click_failure(self):
        with patch.object(click, "_send_mouse", return_value=False), \
             patch.object(click.time, "sleep"):
            self.assertFalse(click.click_foreground_sendinput(100, 200))

    def test_mouse_move_must_succeed_before_button_press(self):
        with patch.object(click, "_send_mouse", side_effect=[False, True, True]) as send, \
             patch.object(click.time, "sleep"):
            self.assertFalse(click.click_foreground_sendinput(100, 200))
        send.assert_called_once()


if __name__ == '__main__':
    unittest.main()
