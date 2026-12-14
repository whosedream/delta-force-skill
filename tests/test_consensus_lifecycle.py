import copy
import json
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import production
from scripts import desktop_runtime, round_runtime
from scripts.games import delta_force as game
from tests.consensus_fixtures import TEST_UID, VERIFIED_SAFE


class PreLobbyRoundTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(folder)
        self.enterContext(patch.object(production, 'ROOT', root))
        self.enterContext(patch.object(production, 'load_config', return_value={}))
        self.window = self.enterContext(patch('scripts.window.get_window_info', return_value={'hwnd': 1}))
        self.enterContext(patch.object(game, 'PRODUCTION_STATE_PATH', root / 'state.json'))
        self.enterContext(patch.object(game, 'sync_overview_remaining_times', return_value={}))
        self.collect = self.enterContext(patch.object(game, 'collect_completed_stations', return_value={'collected': []}))
        self.enterContext(patch.object(game, 'compute_next_action', return_value={}))
        self.startup = self.enterContext(patch.object(desktop_runtime, 'ensure_game', return_value={'success': True, 'enteredLobby': True}))
        self.safe = self.enterContext(patch.object(game, 'ensure_manufacturing', side_effect=[
            {'safe': False, 'reason': 'pre_lobby_startup'}, copy.deepcopy(VERIFIED_SAFE)]))

    def test_already_open_pre_lobby_delegates_once_then_reverifies_manufacturing(self):
        order = []
        self.safe.side_effect = lambda: (order.append('verify'),
            {'safe': False, 'reason': 'pre_lobby_startup'} if len(order) == 1 else copy.deepcopy(VERIFIED_SAFE))[1]
        self.startup.side_effect = lambda: (order.append('startup'), {'success': True, 'enteredLobby': True})[1]
        result = production.run_round({'selected': []})
        self.assertEqual(order, ['verify', 'startup', 'verify'])
        self.assertEqual(result['startup'], {'success': True, 'enteredLobby': True})
        self.assertEqual(result['cnuid'], TEST_UID)
        self.collect.assert_called_once()

    def test_unknown_or_in_match_never_delegates_to_startup(self):
        self.safe.side_effect = None
        self.safe.return_value = {'safe': False, 'reason': 'unsafe_not_in_lobby'}
        with self.assertRaisesRegex(RuntimeError, 'unsafe_not_in_lobby'):
            production.run_round({'selected': []})
        self.startup.assert_not_called()
        self.collect.assert_not_called()

    def test_unrecognized_after_startup_stops_without_collecting_or_repeating_startup(self):
        self.safe.side_effect = [{'safe': False, 'reason': 'pre_lobby_startup'},
                                 {'safe': False, 'reason': 'unsafe_not_in_lobby'}]
        with self.assertRaisesRegex(RuntimeError, 'unsafe_not_in_lobby'):
            production.run_round({'selected': []})
        self.startup.assert_called_once()
        self.collect.assert_not_called()

    def test_startup_is_not_reentered_for_a_game_just_launched(self):
        self.window.return_value = None
        self.safe.side_effect = None
        self.safe.return_value = {'safe': False, 'reason': 'pre_lobby_startup'}
        with patch.object(desktop_runtime, 'settings', return_value={'auto_start': True}):
            with self.assertRaisesRegex(RuntimeError, 'pre_lobby_startup'):
                production.run_round({'selected': []})
        self.startup.assert_called_once()
        self.collect.assert_not_called()


class RoundInitExpiryTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(folder) / 'round.json'
        self.enterContext(patch.object(round_runtime, 'PATH', self.path))
        self.now = datetime(2026, 12, 10, 18)
        dates = self.enterContext(patch.object(round_runtime, 'datetime', wraps=datetime))
        dates.now.return_value = self.now
        self.old = {'id': 'old-round', 'status': 'incomplete', 'limit': 900000, 'spent': 500000,
                    'purchases': [{'status': 'confirmed', 'amount': 500000}], 'cnuid': TEST_UID,
                    'createdAt': (self.now - timedelta(days=48)).isoformat()}

    def test_expired_clean_round_is_archived_and_replaced_before_account_binding(self):
        for status in ('active', 'incomplete'):
            for purchases in ([], [{'status': 'confirmed', 'amount': 500000}]):
                with self.subTest(status=status, purchases=purchases):
                    old = {**self.old, 'status': status, 'purchases': purchases}
                    self.path.write_text(json.dumps(old), encoding='utf-8')
                    session = round_runtime.RoundSession(1000000)
                    self.assertNotEqual(session.data['id'], old['id'])
                    self.assertEqual(session.data['previousRound'], old)
                    self.assertEqual(session.data['spent'], 0)
                    self.assertEqual(session.data['limit'], 1000000)
                    self.assertEqual(session.data['createdAt'], self.now.isoformat())
                    self.assertEqual(session.data['cnuid'], None)
                    self.assertEqual(session.data['status'], 'active')
                    self.assertEqual(json.loads(self.path.read_text(encoding='utf-8')), session.data)

    def test_six_hour_boundary_keeps_budget_until_strictly_expired(self):
        for age, expired in ((timedelta(hours=5), False), (timedelta(hours=6), False),
                             (timedelta(hours=6, microseconds=1), True)):
            with self.subTest(age=age):
                old = {**self.old, 'createdAt': (self.now - age).isoformat()}
                self.path.write_text(json.dumps(old), encoding='utf-8')
                session = round_runtime.RoundSession(1000000)
                self.assertEqual(session.data['spent'], 0 if expired else 500000)
                self.assertEqual(session.data['id'] != old['id'], expired)
                if not expired:
                    self.assertEqual(session.data['limit'], 900000)

    def test_expiry_never_bypasses_any_unresolved_purchase_or_writes_the_file(self):
        for purchase in ({'status': 'submitting'}, {'status': 'needs_review'}, {'status': 'unknown'}, {}, {'status': None}):
            with self.subTest(purchase=purchase):
                self.path.write_text(json.dumps({**self.old, 'purchases': [purchase]}), encoding='utf-8')
                before = self.path.read_bytes()
                with self.assertRaisesRegex(RuntimeError, '上次补料付款结果待核对，禁止重试'):
                    round_runtime.RoundSession(1000000)
                self.assertEqual(self.path.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
