import unittest
import os
import subprocess
import sys
from unittest.mock import patch
from uuid import uuid4

from scripts import operation_control as control
from scripts import device_activity as activity
from scripts import click


class PermissionTests(unittest.TestCase):
    def setUp(self):
        name = patch.object(control, 'EVENT_NAME', 'Local\\DeltaTest-' + uuid4().hex)
        name.start()
        self.addCleanup(name.stop)

    def test_no_panel_cannot_send_input(self):
        with self.assertRaises(control.WorkMode):
            activity.assert_input_allowed()

    def test_initial_work_mode_enable_pause_and_restart(self):
        with control.RunControl() as permission:
            with self.assertRaises(control.WorkMode):
                control.require_permission()
            permission.enable()
            control.require_permission()
            permission.pause('用户接手')
            with self.assertRaises(control.WorkMode):
                control.require_permission()
        with control.RunControl():
            with self.assertRaises(control.WorkMode):
                control.require_permission()

    def test_owner_exit_revokes_permission(self):
        with control.RunControl() as permission:
            permission.enable()
        with self.assertRaises(control.WorkMode):
            control.require_permission()

    def test_second_panel_cannot_reset_first_panel(self):
        with control.RunControl() as permission:
            permission.enable()
            with self.assertRaises(control.PanelAlreadyRunning):
                control.RunControl()
            control.require_permission()

    def test_monitor_does_not_override_work_mode(self):
        with patch.object(activity, '_monitor') as monitor:
            with self.assertRaises(control.WorkMode):
                activity.assert_input_allowed()
            monitor.require_idle.assert_not_called()

    def test_legacy_zero_idle_cannot_override_work_mode(self):
        with patch.object(activity, '_monitor', activity.ActivityMonitor(0)):
            with self.assertRaises(control.WorkMode):
                activity.assert_input_allowed()

    def test_external_input_latches_work_mode_but_panel_input_does_not(self):
        with control.RunControl() as permission:
            monitor = activity.ActivityMonitor(2, on_external_input=lambda: permission.pause('用户接手'))
            permission.enable()
            monitor.observe(0, own_control=True)
            control.require_permission()
            monitor.observe(activity.INPUT_TAG)
            control.require_permission()
            monitor.observe(0)
            with self.assertRaises(control.WorkMode):
                control.require_permission()
            monitor.last_activity = 0
            with self.assertRaises(control.WorkMode):
                control.require_permission()

    def test_low_level_mouse_is_blocked_but_release_is_allowed(self):
        with patch.object(click.user32, 'SendInput', return_value=1) as send:
            for flags in (click.MOUSEEVENTF_MOVE, click.MOUSEEVENTF_LEFTDOWN):
                with self.assertRaises(control.WorkMode):
                    click._send_mouse(flags)
            with self.assertRaises(control.WorkMode):
                click._send_mouse_wheel(120)
            send.assert_not_called()
            self.assertTrue(click._send_mouse(click.MOUSEEVENTF_LEFTUP))

    def test_old_worker_cannot_reuse_permission_from_new_panel(self):
        with control.RunControl() as first:
            first.enable()
            old_env = dict(os.environ)
        with control.RunControl() as second:
            second.enable()
            setup = f'from scripts import operation_control as control\ncontrol.EVENT_NAME = {control.EVENT_NAME!r}\n'
            subprocess.run([sys.executable, '-c', setup + 'control.require_permission()'], check=True,
                           capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            code = (setup + 'from scripts.operation_control import require_permission, WorkMode\n'
                    'try: require_permission()\n'
                    'except WorkMode: print("blocked")\n'
                    'else: raise AssertionError("stale worker regained permission")')
            result = subprocess.run([sys.executable, '-X', 'utf8', '-c', code], env=old_env,
                                    capture_output=True, text=True, check=True,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.stdout.strip(), 'blocked')


if __name__ == '__main__':
    unittest.main()
