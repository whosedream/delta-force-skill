import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import round_runtime as runtime


class RoundTests(unittest.TestCase):
    def test_timed_out_round_can_close_but_cannot_resume_transactions(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(runtime,'PATH',Path(folder)/'round.json'), \
             patch.object(runtime.time,'monotonic',return_value=100) as clock:
            with runtime.RoundSession(1000000) as r:
                r.start()
                clock.return_value=411
                with self.assertRaises(runtime.RoundTimeout):
                    runtime.require_time()
                r.begin_close()
                runtime.require_time()
                with self.assertRaises(runtime.RoundTimeout):
                    runtime.require_transaction()
                clock.return_value=441
                with self.assertRaisesRegex(runtime.RoundTimeout,'退出'):
                    runtime.require_time()
                r.finish(False)
                self.assertEqual(r.data['status'],'incomplete')
                self.assertEqual(r.data['elapsedSeconds'],341)

    def test_purchase_limit_and_restart_preserve_spend(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(runtime, 'PATH', Path(folder) / 'round.json'):
            r = runtime.RoundSession(1000000)
            r.reserve_purchase('first', 600000)
            r.confirm_purchase()
            restored = runtime.RoundSession(1000000)
            self.assertEqual(restored.data['spent'], 600000)
            with self.assertRaises(runtime.BudgetExceeded):
                restored.reserve_purchase('second', 400001)
            restored.reserve_purchase('second', 400000)
            restored.confirm_purchase()
            self.assertEqual(restored.data['spent'], 1000000)

    def test_unknown_purchase_blocks_restart(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(runtime, 'PATH', Path(folder) / 'round.json'):
            r = runtime.RoundSession(1000000)
            r.reserve_purchase('first', 200)
            with self.assertRaisesRegex(RuntimeError, '待核对'):
                runtime.RoundSession(1000000)

    def test_transaction_cutoff_and_total_deadline(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(runtime, 'PATH', Path(folder) / 'round.json'), \
             patch.object(runtime.time, 'monotonic', return_value=100) as clock:
            with runtime.RoundSession(1000000) as r:
                r.start()
                clock.return_value = 339.9
                runtime.require_transaction()
                clock.return_value = 340
                with self.assertRaises(runtime.RoundTimeout):
                    runtime.require_transaction()
                runtime.require_time()
                clock.return_value = 400
                with self.assertRaises(runtime.RoundTimeout):
                    runtime.require_time()


if __name__ == '__main__':
    unittest.main()
