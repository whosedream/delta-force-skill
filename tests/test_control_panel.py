import queue
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from control_panel import ControlPanel
from scripts.operation_control import RunControl, WorkMode, require_permission


class PanelTests(unittest.TestCase):
    def test_rebooking_records_current_action_instead_of_old_takeover(self):
        panel, _ = self.reservation()
        panel.permission.pause('检测到你接手电脑；需要手动恢复')
        ControlPanel.enable_auto(panel)
        from control_panel import ROOT
        line = (ROOT / 'logs/control/verification-events.txt').read_text(encoding='utf-8').splitlines()[-1]
        self.assertIn('已预约', line)
        self.assertNotIn('接手', line)
        with self.assertRaises(WorkMode):
            require_permission()

    def test_only_failed_verification_cancels_reservations(self):
        panel, start = self.reservation()
        panel.events = queue.Queue()
        panel.mode_text, panel.tray, panel.stage_text = Mock(), Mock(), Mock()
        panel.purchase_limit, panel.after, panel.poll = Mock(), Mock(), Mock()
        panel.round_started, panel.last_elapsed, panel.phase, panel.spent = None, 0, '未运行', 0
        panel.check_reservation = lambda now: ControlPanel.check_reservation(panel, now)
        panel.read_output = lambda *args: ControlPanel.read_output(panel, *args)
        start.return_value.stdout = []
        start.return_value.wait.return_value = 1
        with patch('control_panel.win32gui.PumpWaitingMessages'), \
             patch('control_panel.threading.Thread',
                   side_effect=lambda target, args, daemon: SimpleNamespace(start=lambda: target(*args))):
            panel.run(['automation.py', '--preview-strategy'])
            start.return_value.poll.return_value = 1
            ControlPanel.poll(panel)
            self.assertEqual(panel.pending_checks, panel.verify_at)
            with self.assertRaises(WorkMode):
                require_permission()
            panel.check_reservation(panel.verify_at[0] - timedelta(seconds=25))
            ControlPanel.poll(panel)
        self.assertEqual(start.call_count, 2)
        self.assertFalse(panel.pending_checks)
        panel.quit_assistant.assert_not_called()
        with self.assertRaises(WorkMode):
            require_permission()

    def test_one_shot_panel_releases_after_verified_worker_exit_even_on_takeover(self):
        for code, takeover in ((0, False), (1, False), (1, True)):
            with self.subTest(code=code, takeover=takeover):
                panel, start = self.reservation()
                panel.exit_after_verification = True
                panel.verify_at = panel.verify_at[:1]
                ControlPanel.enable_auto(panel)
                ControlPanel.check_reservation(panel, panel.verify_at[0] - timedelta(seconds=25))
                require_permission()
                if takeover:
                    ControlPanel.on_external_input(panel)
                panel.quit_assistant.assert_not_called()
                start.return_value.poll.return_value = code
                panel.events = queue.Queue()
                panel.events.put(('verification_exit', code))
                panel.mode_text, panel.tray = Mock(), Mock()
                panel.check_reservation, panel.stage_text, panel.after, panel.poll = Mock(), Mock(), Mock(), Mock()
                panel.last_elapsed, panel.phase, panel.spent, panel.purchase_limit = 0, '已结束', 0, Mock()
                with patch('control_panel.win32gui.PumpWaitingMessages'):
                    ControlPanel.poll(panel)
                panel.quit_assistant.assert_called_once()
                with self.assertRaises(WorkMode):
                    require_permission()
                start.assert_called_once()

    def reservation(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch('control_panel.ROOT', Path(folder)))
        self.enterContext(patch('scripts.operation_control.EVENT_NAME', 'Local\\PanelTest-' + Path(folder).name))
        times = [datetime.now() + timedelta(hours=h) for h in (1, 9)]
        panel = SimpleNamespace(verify_at=times, pending_checks=[], e2e_test=False, process=None,
            exit_after_verification=False, quit_assistant=Mock(), workbench_preview=False, workbench_trial=None,
            save=Mock(return_value=True), permission=self.enterContext(RunControl()), monitor=Mock(error=None),
            status=Mock(), output=Mock(), read_output=Mock(), next_text=Mock(), stop_file=None)
        panel.monitor.session_is_available.return_value = True
        panel.run = lambda args: ControlPanel.run(panel, args)
        panel.show_reservation = lambda *a: ControlPanel.show_reservation(panel, *a)
        self.enterContext(patch('control_panel.threading.Thread'))
        start = self.enterContext(patch('control_panel.subprocess.Popen'))
        start.return_value.poll.return_value = None
        ControlPanel.enable_auto(panel)
        return panel, start

    def test_reservation_allows_desktop_use_while_waiting_but_never_grants_game_input(self):
        panel, start = self.reservation()
        with self.assertRaises(WorkMode):
            require_permission()
        ControlPanel.on_external_input(panel)
        ControlPanel.check_reservation(panel, datetime.now())
        start.assert_not_called()
        self.assertEqual(panel.pending_checks, panel.verify_at)
        with self.assertRaises(WorkMode):
            require_permission()

    def test_reserved_round_only_grants_one_window_and_takeover_revokes_it(self):
        panel, start = self.reservation()
        ControlPanel.check_reservation(panel, panel.verify_at[0] - timedelta(seconds=25))
        require_permission()
        command = start.call_args.args[0]
        self.assertEqual(command[command.index('automation.py'):command.index('--stop-file')],
                         ['automation.py', '--run', '--verify-at', panel.verify_at[0].isoformat()])
        self.assertNotIn('--assume-idle', command)
        self.assertIn('--stop-file', command)
        ControlPanel.on_external_input(panel)
        with self.assertRaises(WorkMode):
            require_permission()
        self.assertFalse(panel.pending_checks)
        start.assert_called_once()

    def test_stop_cancels_pending_windows(self):
        panel, start = self.reservation()
        ControlPanel.stop(panel)
        ControlPanel.check_reservation(panel, panel.verify_at[0] - timedelta(seconds=25))
        start.assert_not_called()
        self.assertFalse(panel.pending_checks)

    def test_locked_or_missed_window_never_opens_the_game_on_return(self):
        for locked in (True, False):
            with self.subTest(locked=locked):
                panel, start = self.reservation()
                panel.monitor.session_is_available.return_value = not locked
                when = panel.verify_at[0] + timedelta(seconds=-20 if locked else 60)
                ControlPanel.check_reservation(panel, when)
                panel.monitor.session_is_available.return_value = True
                ControlPanel.check_reservation(panel, when + timedelta(seconds=5))
                start.assert_not_called()
                with self.assertRaises(WorkMode):
                    require_permission()
                self.assertNotIn(panel.verify_at[0], panel.pending_checks)

    def test_external_input_only_ignored_in_explicit_e2e_session(self):
        for test_mode in (False, True):
            panel = SimpleNamespace(e2e_test=test_mode, verify_at=None, permission=Mock(automatic=True))
            ControlPanel.on_external_input(panel)
            self.assertEqual(panel.permission.pause.called, not test_mode)

    def test_background_sleep_allows_desktop_use_while_active_game_takeover_still_pauses(self):
        with tempfile.TemporaryDirectory() as folder:
            panel = SimpleNamespace(
                e2e_test=False,
                verify_at=None,
                game_active=False,
                permission=Mock(automatic=True),
                events=queue.Queue(),
                monitor=Mock(describe_last_external_event=Mock(return_value=None)),
            )
            # While sleeping between rounds, normal PC mouse/keyboard use must not kill auto mode.
            ControlPanel.on_external_input(panel)
            panel.permission.pause.assert_not_called()

            # As soon as worker enters 30s pre-launch countdown or game operation, takeover pauses immediately.
            proc = SimpleNamespace(
                stdout=[
                    '@STATUS {"phase": "30秒后启动游戏；可随时进入工作模式", "countdown": 30, "gameActive": true}\n',
                ],
                wait=Mock(return_value=0),
            )
            # Simulate live read before process exits by inspecting mid-stream state.
            log_path = Path(folder) / 'test.log'
            seen_active = []

            class LiveStdout:
                def __iter__(self):
                    yield '@STATUS {"phase": "30秒后启动游戏；可随时进入工作模式", "countdown": 30, "gameActive": true}\n'
                    seen_active.append(panel.game_active)
                    ControlPanel.on_external_input(panel)
                    yield '@STATUS {"phase": "待机守候", "gameActive": false}\n'
                    seen_active.append(panel.game_active)

            proc.stdout = LiveStdout()
            ControlPanel.read_output(panel, proc, log_path, 'exit')
            self.assertEqual(seen_active, [True, False])
            panel.permission.pause.assert_called_once()
            self.assertFalse(panel.game_active)

    def test_read_dashboard_snapshot_formats_stations_and_pending_sales(self):
        import json
        from control_panel import read_dashboard_snapshot

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            logs = root / 'logs'
            logs.mkdir()
            (logs / 'production_state.json').write_text(json.dumps({
                'lastCnuid': '63458337429853468975',
                'accounts': {
                    '63458337429853468975': {
                        'stations': {
                            'workbench': {'itemName': '7.62x39mm PS', 'nextCollectAt': '2026-12-27T07:30:50'},
                            'tech_center': {'itemName': '多用途战术增高架', 'nextCollectAt': '2026-12-27T02:00:00'},
                        },
                        'saleBatches': {
                            'b1': {'status': 'pending'},
                            'b2': {'status': 'listed'},
                            'b3': {'status': 'needs_review'},
                        },
                    }
                },
            }, ensure_ascii=False), encoding='utf-8')
            snap = read_dashboard_snapshot(root, now=datetime(2026, 12, 27, 3, 30))
            self.assertIn('7.62x39mm PS', snap['stations']['workbench'])
            self.assertIn('07:30', snap['stations']['workbench'])
            self.assertIn('已到期', snap['stations']['tech_center'])
            self.assertIn('空闲', snap['stations']['pharmacy_station'])
            self.assertIn('1 批待售', snap['sales'])
            self.assertIn('1 批结果待核对', snap['sales'])
            self.assertIn('8975', snap['sales'])

    def test_zero_delta_ignored_events_are_suppressed_in_sleep_and_throttled_when_active(self):
        panel = SimpleNamespace(
            e2e_test=False,
            verify_at=None,
            game_active=False,
            permission=Mock(automatic=True),
            events=queue.Queue(),
        )
        zero_ev = {'ignoredReason': 'zero_delta_injected_move'}
        warp_ev = {'ignoredReason': 'game_center_warp'}
        ControlPanel.on_ignored_input(panel, zero_ev)
        self.assertTrue(panel.events.empty())
        panel.game_active = True
        ControlPanel.on_ignored_input(panel, zero_ev)
        ControlPanel.on_ignored_input(panel, zero_ev)
        ControlPanel.on_ignored_input(panel, warp_ev)
        items = []
        while not panel.events.empty():
            items.append(panel.events.get_nowait()[1]['ignoredReason'])
        self.assertEqual(items, ['zero_delta_injected_move', 'game_center_warp'])

    def test_e2e_enable_starts_only_one_round(self):
        panel = SimpleNamespace(e2e_test=True, verify_at=None, save=Mock(return_value=True),
                                permission=Mock(), process=None, monitor=Mock(), run=Mock())
        ControlPanel.enable_auto(panel)
        panel.run.assert_called_once_with(['automation.py', '--run', '--once', '--assume-idle'])

    def test_panel_saves_zero_idle_wait(self):
        values = {'auto_start': True, 'age': '120', 'sale_quantity': '1', 'sale_minimum': '1',
                  'purchase_limit': '1000000', 'interval': '30', 'start_delay': '0', 'idle_minutes': '0',
                  'strategy_enabled': True, 'source': 'kkrb', 'metric': 'hour', 'sale_name': '',
                  'close_after_round': True}
        panel = SimpleNamespace(**{key: Mock(get=Mock(return_value=value)) for key, value in values.items()})
        panel.values = {key: Mock(get=Mock(return_value=value)) for key, value in
                        {'launcher_path': 'launcher.exe', 'game_root': 'game', 'wait_seconds': '600',
                         'width': '1920', 'height': '1080'}.items()}
        panel.levels = {'workbench': Mock(get=Mock(return_value='3'))}
        panel.config_data = {}
        panel.status = Mock()
        with patch('control_panel.validate_paths'), patch('control_panel.save_config') as save, \
             patch('control_panel.messagebox.showerror') as error:
            self.assertTrue(ControlPanel.save(panel))
        error.assert_not_called()
        self.assertEqual(save.call_args.args[0]['automation']['idle_minutes'], 0)
        self.assertTrue(save.call_args.args[0]['automation']['defer_when_active'])

    def test_close_hides_without_enabling_or_stopping(self):
        panel = SimpleNamespace(tray=SimpleNamespace(available=True), withdraw=Mock(), permission=Mock(), stop=Mock())
        ControlPanel.close(panel)
        panel.withdraw.assert_called_once()
        panel.permission.enable.assert_not_called()
        panel.stop.assert_not_called()

    def test_stop_revokes_before_requesting_worker_stop(self):
        order = []
        panel = SimpleNamespace(verify_at=None, permission=Mock(), process=Mock(), stop_file=Mock(), status=Mock())
        panel.process.poll.return_value = None
        panel.permission.pause.side_effect = lambda *a: order.append('pause')
        panel.stop_file.touch.side_effect = lambda: order.append('stop')
        ControlPanel.stop(panel)
        self.assertEqual(order, ['pause', 'stop'])

    def test_enable_starts_worker_only_after_configuration_is_valid(self):
        panel = SimpleNamespace(verify_at=None, save=Mock(return_value=False), permission=Mock(), run=Mock())
        ControlPanel.enable_auto(panel)
        panel.permission.enable.assert_not_called()
        panel.run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
