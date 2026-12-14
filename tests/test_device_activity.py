import argparse
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import psutil
import automation
from scripts import device_activity as activity, desktop_runtime as desktop, click, keyboard


class ActivityTests(unittest.TestCase):
    def setUp(self):
        config = patch.object(automation, 'load_config', return_value={})
        config.start()
        self.addCleanup(config.stop)
        self.enterContext(patch.object(automation, 'prepare_recent_market', return_value={}))

    def test_development_mode_allows_recent_input_but_requires_available_desktop(self):
        monitor = activity.ActivityMonitor(0)
        monitor.observe(0)
        with patch.object(activity, 'session_available', return_value=True):
            monitor.require_idle()
        with patch.object(activity, 'session_available', return_value=False):
            with self.assertRaises(activity.UserActive):
                monitor.require_idle()

    def test_own_input_is_ignored_but_remote_input_delays(self):
        monitor = activity.ActivityMonitor(5)
        monitor.last_activity = 0
        with patch.object(activity.time, 'monotonic', return_value=1000), \
             patch.object(activity, 'session_available', return_value=True):
            monitor.observe(activity.INPUT_TAG)
            monitor.require_idle()
            monitor.observe(0)
            with self.assertRaises(activity.UserActive):
                monitor.require_idle()

    def test_locked_desktop_never_becomes_eligible_by_waiting(self):
        monitor = activity.ActivityMonitor(5)
        monitor.last_activity = 0
        with patch.object(activity, 'session_available', return_value=False):
            with self.assertRaises(activity.UserActive):
                monitor.require_idle()

    def test_listener_failure_is_not_treated_as_idle(self):
        monitor = activity.ActivityMonitor(5)
        monitor.error = OSError('listener failed')
        with self.assertRaisesRegex(OSError, 'listener failed'):
            monitor.require_idle()

    def test_unlock_starts_a_new_idle_period(self):
        monitor = activity.ActivityMonitor(5)
        monitor.last_activity = 0
        with patch.object(activity, 'session_available', side_effect=[False, True, True]), \
             patch.object(activity.time, 'monotonic', return_value=1000) as clock:
            with self.assertRaises(activity.UserActive):
                monitor.require_idle()
            with self.assertRaises(activity.UserActive):
                monitor.require_idle()
            clock.return_value = 1301
            monitor.require_idle()

    def test_active_user_blocks_mouse_keyboard_and_focus(self):
        with patch.object(click, 'assert_input_allowed', side_effect=activity.UserActive('busy')), \
             patch.object(click, '_send_mouse') as send, \
             patch.object(click.win32gui, 'SetForegroundWindow') as focus:
            with self.assertRaises(activity.UserActive):
                click.click_foreground_sendinput(200, 200)
            with self.assertRaises(activity.UserActive):
                click.activate_window(123)
            send.assert_not_called()
            focus.assert_not_called()
        with patch.object(keyboard, 'assert_input_allowed', side_effect=activity.UserActive('busy')), \
             patch.object(keyboard.win32api, 'keybd_event') as key:
            with self.assertRaises(activity.UserActive):
                keyboard.key_down('tab')
            key.assert_not_called()
            # A key already pressed must still be released when the user takes over.
            keyboard.key_up('tab')
            self.assertEqual(key.call_args.args[-1], activity.INPUT_TAG)

    def test_busy_round_is_deferred_without_game_actions(self):
        args = argparse.Namespace(once=True, stop_file=Mock())
        args.stop_file.exists.side_effect = [False, True]
        with patch.object(automation.time, 'monotonic', return_value=100), \
             patch.object(automation, 'assert_input_allowed', side_effect=activity.UserActive('busy')), \
             patch.object(automation, 'run_cycle') as cycle, \
             patch.object(desktop, 'close_game') as close:
            automation.run_schedule(args, automation.DEFAULTS)
        cycle.assert_not_called()
        close.assert_not_called()

    def test_round_interrupted_by_user_does_not_close_their_game(self):
        args = argparse.Namespace(once=True, stop_file=Mock())
        args.stop_file.exists.side_effect = [False, True]
        with patch.object(automation.time, 'monotonic', return_value=100), \
             patch.object(automation, 'assert_input_allowed'), \
             patch.object(automation, 'run_cycle', side_effect=activity.UserActive('takeover')), \
             patch.object(desktop, 'close_game') as close:
            automation.run_schedule(args, automation.DEFAULTS)
        close.assert_not_called()

    def test_completed_round_closes_before_waiting(self):
        args = argparse.Namespace(once=True, stop_file=None)
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(automation, 'ROOT', Path(folder)), \
             patch.object(automation, 'assert_input_allowed'), \
             patch.object(automation, 'run_cycle', return_value={'state': {'producing': []}}), \
             patch.object(desktop, 'close_game', return_value={'closed': True}) as close:
            automation.run_schedule(args, automation.DEFAULTS)
        close.assert_called_once()

    def test_failed_round_closes_game_and_preserves_original_error(self):
        args = argparse.Namespace(once=True, stop_file=None)
        with patch.object(automation, 'assert_input_allowed'), \
             patch.object(automation, 'run_cycle', side_effect=RuntimeError('unreadable quantity')), \
             patch.object(desktop, 'close_game', return_value={'closed': True}) as close:
            with self.assertRaisesRegex(RuntimeError, 'unreadable quantity'):
                automation.run_schedule(args, automation.DEFAULTS)
        close.assert_called_once()


class ExitTests(unittest.TestCase):
    def setUp(self):
        permit = patch("scripts.device_activity.require_permission")
        permit.start()
        self.addCleanup(permit.stop)
        resize = patch.object(desktop, 'check_game_size')
        self.resize = resize.start()
        self.addCleanup(resize.stop)

    def test_unverified_game_is_not_closed(self):
        with patch('scripts.window.get_window_handle', return_value=123), \
             patch('scripts.games.delta_force.ensure_manufacturing', return_value={'safe': False, 'reason': 'unsafe_not_in_lobby'}), \
             patch('win32gui.PostMessage') as post:
            self.assertEqual(desktop.close_game(), {'closed': False, 'reason': 'unsafe_not_in_lobby'})
        post.assert_not_called()

    def test_failed_sale_dialog_is_closed_after_verified_navigation(self):
        with patch('scripts.window.get_window_handle', return_value=123), \
             patch('scripts.games.delta_force.ensure_manufacturing', return_value={'safe': True}) as recover, \
             patch('win32process.GetWindowThreadProcessId', return_value=(1, 7)), \
             patch('psutil.Process'), patch('win32gui.PostMessage') as post:
            self.assertTrue(desktop.close_game()['closed'])
        recover.assert_called_once()
        self.resize.assert_called_once()
        post.assert_called_once()

    def test_normal_exit_waits_for_original_process_without_killing(self):
        for timeout in (False, True):
            process = Mock()
            if timeout:
                process.wait.side_effect = psutil.TimeoutExpired(30)
            with patch('scripts.window.get_window_handle', return_value=123), \
                 patch('scripts.games.delta_force.ensure_manufacturing', return_value={'safe': True}), \
                 patch('win32process.GetWindowThreadProcessId', return_value=(1, 7)), \
                 patch('psutil.Process', return_value=process), \
                 patch('win32gui.PostMessage') as post:
                if timeout:
                    with self.assertRaisesRegex(RuntimeError, '未强制终止'):
                        desktop.close_game()
                else:
                    self.assertTrue(desktop.close_game()['closed'])
            post.assert_called_once()
            process.terminate.assert_not_called()
            process.kill.assert_not_called()


if __name__ == '__main__':
    unittest.main()
