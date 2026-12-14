import json
import queue
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import pywintypes

from control_panel import ControlPanel
from scripts import round_runtime, tray

UID = '63458337429853468975'
OTHER = '187437833003928410311'


class RoundBindingTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'active_round.json'
        self.enterContext(patch.object(round_runtime, 'PATH', self.path))
        self.old = {'id': 'original', 'status': 'incomplete', 'limit': 900000, 'spent': 500000,
                    'purchases': [{'status': 'confirmed', 'amount': 500000}], 'cnuid': UID,
                    'createdAt': datetime.now().isoformat()}

    def save(self):
        self.path.write_text(json.dumps(self.old), encoding='utf-8')

    def test_same_account_recent_recovery_keeps_spent_limit_and_id(self):
        self.save()
        session = round_runtime.RoundSession(1000000)
        session.bind_account(UID)
        self.assertEqual((session.data['id'], session.data['spent'], session.data['limit']), ('original', 500000, 900000))

    def test_expired_or_changed_account_archives_then_resets_budget(self):
        for expired, changed in ((True, False), (False, True)):
            with self.subTest(expired=expired, changed=changed):
                self.old['createdAt'] = (datetime.now() - timedelta(hours=7 if expired else 1)).isoformat()
                self.save()
                session = round_runtime.RoundSession(1000000)
                session.start()
                started = session.started
                session.bind_account(OTHER if changed else UID)
                self.assertNotEqual(session.data['id'], 'original')
                self.assertEqual(session.data['spent'], 0)
                self.assertEqual(session.data['limit'], 1000000)
                self.assertEqual(session.data['previousRound']['id'], 'original')
                self.assertEqual(session.data['previousRound']['spent'], 500000)
                self.assertEqual(session.started, started)

    def test_any_unresolved_purchase_blocks_even_completed_stale_or_other_account(self):
        for status in ('submitting', 'needs_review', 'unknown', None):
            for round_status in ('active', 'incomplete', 'complete'):
                with self.subTest(status=status, round_status=round_status):
                    self.old.update(status=round_status, createdAt=(datetime.now() - timedelta(days=1)).isoformat(),
                                    purchases=[{'status': status}])
                    self.save()
                    raw = self.path.read_bytes()
                    with self.assertRaisesRegex(RuntimeError, '上次补料付款结果待核对，禁止重试'):
                        session = round_runtime.RoundSession(1000000)
                        session.bind_account(OTHER)
                    self.assertEqual(self.path.read_bytes(), raw)

    def test_unresolved_purchase_created_after_session_load_cannot_be_bypassed_by_bind(self):
        self.save()
        session = round_runtime.RoundSession(1000000)
        session.reserve_purchase('new', 1)
        with self.assertRaisesRegex(RuntimeError, '待核对'):
            session.bind_account(OTHER)


class TrayResilienceTests(unittest.TestCase):
    def icon(self):
        icon = tray.TrayIcon.__new__(tray.TrayIcon)
        icon.hwnd, icon.message, icon.icon, icon.tip, icon.atom = 1, 2, 3, 'old', 4
        icon.available = False
        return icon

    def test_add_failure_marks_unavailable_and_successful_readd_restores_it(self):
        icon = self.icon()
        with patch.object(tray.win32gui, 'Shell_NotifyIcon', side_effect=pywintypes.error(5, 'Shell_NotifyIcon', 'denied')):
            with self.assertLogs('scripts.tray', level='WARNING'):
                icon.add()
        self.assertFalse(icon.available)
        with patch.object(tray.win32gui, 'Shell_NotifyIcon'):
            icon.add()
        self.assertTrue(icon.available)

    def test_update_notify_and_close_failures_do_not_crash_or_hide_availability_loss(self):
        for action in ('update', 'notify', 'close'):
            with self.subTest(action=action):
                icon = self.icon()
                icon.available = True
                with patch.object(tray.win32gui, 'Shell_NotifyIcon', side_effect=pywintypes.error(5, 'Shell_NotifyIcon', 'denied')), \
                     patch.object(tray.win32gui, 'DestroyWindow'), patch.object(tray.win32gui, 'UnregisterClass'):
                    with self.assertLogs('scripts.tray', level='WARNING'):
                        getattr(icon, action)(*(() if action == 'close' else ('new',)))
                self.assertFalse(icon.available)


class PanelLifecycleTests(unittest.TestCase):
    def test_close_without_tray_keeps_panel_on_taskbar(self):
        panel = SimpleNamespace(tray=SimpleNamespace(available=False), withdraw=Mock(), iconify=Mock())
        ControlPanel.close(panel)
        panel.withdraw.assert_not_called()
        panel.iconify.assert_called_once()

    def test_minimized_entry_uses_same_tray_guard(self):
        source = (Path(__file__).resolve().parents[1] / 'control_panel.py').read_text(encoding='utf-8')
        self.assertIn('if args.minimized:\n            panel.close()', source)

    def test_e2e_worker_exit_revokes_permission_then_schedules_quit(self):
        events = queue.Queue()
        events.put(('done', 0))
        panel = SimpleNamespace(events=events, e2e_test=True, verify_at=None, monitor=Mock(error=None),
            permission=Mock(automatic=True, reason='test'), mode_text=Mock(), tray=Mock(), output=Mock(), status=Mock(),
            stage_text=Mock(), purchase_limit=Mock(get=Mock(return_value=1000000)), after=Mock(), poll=Mock(),
            quit_assistant=Mock(), round_started=None, last_elapsed=0, phase='test', spent=0)
        with patch('control_panel.win32gui.PumpWaitingMessages'):
            ControlPanel.poll(panel)
        panel.permission.pause.assert_called_once()
        panel.after.assert_any_call(500, panel.quit_assistant)

    def test_e2e_launcher_keeps_only_powershell_hidden(self):
        command = (Path(__file__).resolve().parents[1] / 'start-e2e.cmd').read_text(encoding='utf-8')
        self.assertEqual(command.count('-WindowStyle Hidden'), 1)
        self.assertNotIn('-WindowStyle Hidden', command.split('Start-Process', 1)[1])


if __name__ == '__main__':
    unittest.main()
