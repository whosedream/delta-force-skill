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


class TakeoverDiagnosticTests(unittest.TestCase):
    def test_mouse_move_records_delta_and_injection_flag_without_key_contents(self):
        triggered = []
        monitor = activity.ActivityMonitor(5, on_external_input=lambda: triggered.append(True))
        # Own mouse move updates baseline position without recording external event.
        monitor.observe_event(activity.INPUT_TAG, (100, 200), kind='mouse', message=0x0200, flags=activity.LLMHF_INJECTED)
        self.assertIsNone(monitor.last_external_event)
        self.assertEqual(triggered, [])

        # External injected 0px mouse move (e.g. game engine cursor warp) records full diagnostics.
        monitor.observe_event(0, (101, 200), kind='mouse', message=0x0200, flags=activity.LLMHF_INJECTED)
        self.assertEqual(len(triggered), 1)
        event = monitor.last_external_event
        self.assertEqual(event['source'], 'mouse_move')
        self.assertTrue(event['injected'])
        self.assertEqual(event['deltaPx'], {'dx': 1, 'dy': 0, 'dist': 1.0})
        self.assertEqual(event['extraHex'], '0x0')
        self.assertEqual(event['point'], [101, 200])

    def test_zero_delta_injected_mouse_move_is_ignored_while_real_and_nonzero_still_takeover(self):
        triggered = []
        ignored = []
        monitor = activity.ActivityMonitor(
            5,
            on_external_input=lambda: triggered.append(True),
            on_ignored_event=lambda detail: ignored.append(detail),
        )
        monitor.last_activity = 50.0
        monitor.observe_event(activity.INPUT_TAG, (1802, 10), kind='mouse', message=0x0200, flags=activity.LLMHF_INJECTED)

        # Synthetic 0-pixel injected WM_MOUSEMOVE heartbeat is ignored and audited.
        monitor.observe_event(0, (1802, 10), kind='mouse', message=0x0200, flags=activity.LLMHF_INJECTED)
        self.assertEqual(triggered, [])
        self.assertEqual(monitor.last_activity, 50.0)
        self.assertEqual(len(ignored), 1)
        self.assertEqual(ignored[0]['ignoredReason'], 'zero_delta_injected_move')

        # Hardware (non-injected) 0px move, non-zero injected move, injected click, and injected key all still trigger.
        monitor.observe_event(0, (1802, 10), kind='mouse', message=0x0200, flags=0)
        monitor.observe_event(0, (1803, 10), kind='mouse', message=0x0200, flags=activity.LLMHF_INJECTED)
        monitor.observe_event(0, (1803, 10), kind='mouse', message=0x0201, flags=activity.LLMHF_INJECTED)
        monitor.observe_event(0, None, kind='keyboard', message=0x0100, flags=activity.LLKHF_INJECTED)
        self.assertEqual(len(triggered), 4)

    def test_keyboard_diagnostics_never_retain_vk_or_scan_codes(self):
        monitor = activity.ActivityMonitor(5)
        monitor.observe_event(0, None, kind='keyboard', message=0x0100, flags=0)
        event = monitor.last_external_event
        self.assertEqual(event['source'], 'keyboard')
        self.assertFalse(event['injected'])
        self.assertIsNone(event['point'])
        for forbidden in ('vk', 'scan', 'key', 'char', 'text', 'title'):
            self.assertNotIn(forbidden, event)

    def test_describe_event_enriches_process_name_and_control_panel_logs_jsonl(self):
        import json
        from types import SimpleNamespace
        from control_panel import ControlPanel

        monitor = activity.ActivityMonitor(5)
        monitor.observe_event(0, (500, 400), kind='mouse', message=0x0201, flags=0)
        with patch.object(activity.win32gui, 'GetForegroundWindow', return_value=11), \
             patch.object(activity.win32gui, 'WindowFromPoint', return_value=22), \
             patch.object(activity, '_process_name_for_hwnd', side_effect=['DeltaForceClient.exe', 'explorer.exe']):
            described = monitor.describe_last_external_event()
        self.assertEqual(described['source'], 'mouse_button')
        self.assertEqual(described['foregroundProcess'], 'DeltaForceClient.exe')
        self.assertEqual(described['targetProcess'], 'explorer.exe')
        formatted = activity.format_takeover_event(described)
        self.assertIn('source=mouse_button', formatted)
        self.assertIn('proc=explorer.exe', formatted)

        with tempfile.TemporaryDirectory() as folder, patch('control_panel.ROOT', Path(folder)):
            panel = SimpleNamespace(
                e2e_test=False,
                verify_at=[1],
                pending_checks=[1],
                permission=Mock(automatic=True),
                monitor=Mock(describe_last_external_event=Mock(return_value=described)),
            )
            ControlPanel.on_external_input(panel)
            panel.permission.pause.assert_called_once()
            self.assertIn('source=mouse_button', panel.permission.pause.call_args.args[0])
            self.assertEqual(panel.pending_checks, [])
            jsonl = Path(folder) / 'logs' / 'control' / 'takeover-events.jsonl'
            rows = [json.loads(line) for line in jsonl.read_text(encoding='utf-8').splitlines()]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['targetProcess'], 'explorer.exe')

    def test_game_window_center_warp_ignored_while_real_inputs_still_takeover(self):
        import json
        import queue
        from types import SimpleNamespace
        from control_panel import ControlPanel, _append_takeover_log

        triggered = []
        ignored = []
        monitor = activity.ActivityMonitor(
            5,
            on_external_input=lambda: triggered.append(True),
            on_ignored_event=lambda detail: ignored.append(detail),
        )
        monitor.last_activity = 100.0
        # Prior assistant click on mode select button (187, 981).
        monitor.observe_event(activity.INPUT_TAG, (187, 981), kind='mouse', message=0x0200, flags=activity.LLMHF_INJECTED)

        with patch.object(activity.win32gui, 'GetForegroundWindow', return_value=77), \
             patch.object(activity.win32gui, 'WindowFromPoint', return_value=77), \
             patch.object(activity.win32gui, 'ClientToScreen', return_value=(0, 0)), \
             patch.object(activity.win32gui, 'GetClientRect', return_value=(0, 0, 1920, 1080)), \
             patch.object(activity, '_process_name_for_hwnd', return_value='DeltaForceClient-Win64-Shipping.exe'):
            # Exact Round 103 Unreal SetCursorPos recenter jump: (187,981) -> (959,540).
            monitor.observe_event(0, (959, 540), kind='mouse', message=0x0200, flags=0)
            self.assertEqual(triggered, [])
            self.assertEqual(monitor.last_activity, 100.0)
            self.assertIsNone(monitor.last_external_event)
            self.assertEqual(len(ignored), 1)
            self.assertEqual(ignored[0]['ignoredReason'], 'game_center_warp')
            self.assertEqual(ignored[0]['point'], [959, 540])
            self.assertEqual(ignored[0]['foregroundProcess'], 'DeltaForceClient-Win64-Shipping.exe')

            # Any immediate human movement away from center STILL triggers takeover immediately.
            monitor.observe_event(0, (964, 540), kind='mouse', message=0x0200, flags=0)
            self.assertEqual(len(triggered), 1)

            # Click, wheel, and keyboard at exact center STILL trigger takeover.
            monitor.observe_event(activity.INPUT_TAG, (187, 981), kind='mouse', message=0x0200, flags=activity.LLMHF_INJECTED)
            monitor.observe_event(0, (959, 540), kind='mouse', message=0x0201, flags=0)
            monitor.observe_event(0, (959, 540), kind='mouse', message=0x020A, flags=0)
            monitor.observe_event(0, None, kind='keyboard', message=0x0100, flags=0)
            self.assertEqual(len(triggered), 4)

            # Small human drift (<20px) into center STILL triggers takeover.
            monitor.observe_event(activity.INPUT_TAG, (950, 540), kind='mouse', message=0x0200, flags=activity.LLMHF_INJECTED)
            monitor.observe_event(0, (959, 540), kind='mouse', message=0x0200, flags=0)
            self.assertEqual(len(triggered), 5)

            # Jump landing >2px away from center STILL triggers takeover.
            monitor.observe_event(activity.INPUT_TAG, (187, 981), kind='mouse', message=0x0200, flags=activity.LLMHF_INJECTED)
            monitor.observe_event(0, (963, 540), kind='mouse', message=0x0200, flags=0)
            self.assertEqual(len(triggered), 6)

        # Jump onto exact center of a NON-game window (e.g. explorer.exe) STILL triggers takeover.
        with patch.object(activity.win32gui, 'GetForegroundWindow', return_value=88), \
             patch.object(activity.win32gui, 'WindowFromPoint', return_value=88), \
             patch.object(activity.win32gui, 'ClientToScreen', return_value=(0, 0)), \
             patch.object(activity.win32gui, 'GetClientRect', return_value=(0, 0, 1920, 1080)), \
             patch.object(activity, '_process_name_for_hwnd', return_value='explorer.exe'):
            monitor.observe_event(activity.INPUT_TAG, (187, 981), kind='mouse', message=0x0200, flags=activity.LLMHF_INJECTED)
            monitor.observe_event(0, (959, 540), kind='mouse', message=0x0200, flags=0)
            self.assertEqual(len(triggered), 7)

        # Control panel queues ignored warp and writes audit entry to takeover-events.jsonl.
        with tempfile.TemporaryDirectory() as folder, patch('control_panel.ROOT', Path(folder)):
            panel = SimpleNamespace(
                e2e_test=False,
                permission=Mock(automatic=True),
                events=queue.Queue(),
            )
            ControlPanel.on_ignored_input(panel, ignored[0])
            kind, payload = panel.events.get_nowait()
            self.assertEqual(kind, 'ignored_takeover')
            _append_takeover_log(payload)
            jsonl = Path(folder) / 'logs' / 'control' / 'takeover-events.jsonl'
            rows = [json.loads(line) for line in jsonl.read_text(encoding='utf-8').splitlines()]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['ignoredReason'], 'game_center_warp')


if __name__ == '__main__':
    unittest.main()
