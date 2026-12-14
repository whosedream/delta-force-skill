import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from scripts import login_schedule as schedule


class LoginScheduleTests(unittest.TestCase):
    def test_explicit_exit_blocks_watchdog_until_logon(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(schedule, 'EXIT_PATH', Path(folder)/'exit.json'):
            self.assertTrue(schedule.should_start())
            schedule.mark_exit()
            self.assertFalse(schedule.should_start())
            self.assertTrue(schedule.should_start(login=True))
            self.assertTrue(schedule.should_start())

    def test_previous_boot_exit_does_not_block_new_session(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(schedule, 'EXIT_PATH', Path(folder)/'exit.json'):
            with patch.object(schedule, 'session_key', return_value='old'):
                schedule.mark_exit()
            with patch.object(schedule, 'session_key', return_value='new'):
                self.assertTrue(schedule.should_start())


if __name__ == '__main__':
    unittest.main()
