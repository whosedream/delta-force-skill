from tests.consensus_fixtures import VERIFIED_SAFE, TEST_UID
import copy
import json
import tempfile
import unittest
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

import automation
import production
from scripts import auto_trade, desktop_runtime, round_runtime
from scripts.games import delta_force as game


class RetryClickDeadlineTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.elapsed = 239
        session = SimpleNamespace(started=0, close_deadline=None, elapsed=lambda: self.elapsed, bind_account=Mock())
        self.stack.enter_context(patch.object(round_runtime, 'current', session))
        self.stack.enter_context(patch('scripts.window.get_window_info', return_value={'hwnd': 1}))
        self.stack.enter_context(patch.object(production, 'load_config', return_value={}))
        self.stack.enter_context(patch.object(game.time, 'sleep'))
        self.mocks = {
            '_load_production_state': Mock(return_value={'stations': {'armor_bench': {
                'itemName': 'DICH 训练头盔', 'outputQuantity': 1}}, 'saleBatches': {}}),
            'ensure_game_window_front': Mock(return_value={'success': True}),
            'check_game_safe_for_automation': Mock(return_value={'safe': True}),
            'ensure_manufacturing': Mock(return_value=VERIFIED_SAFE), '_save_production_state': Mock(),
            'sync_overview_remaining_times': Mock(return_value={'idleStations': list(game.STATIONS[:-1])}),
            'check_teqinchu_overview': Mock(return_value={'success': True, 'screenshotPath': 'frame.png',
                                                         'ocr': {'items': []}}),
            'check_station_complete': Mock(return_value={'complete': True, 'screenshotPath': 'frame.png',
                                                         'stationButton': {'x': 583, 'y': 617}}),
            '_station_due_for_collect': Mock(return_value=(True, {})),
            '_collection_card_matches': Mock(return_value=True),
            '_read_collection_title': Mock(return_value={'reason': None, 'names': ['dich训练头盔'],
                                                        'screenshotPath': 'detail.png'}),
            'detect_text_by_ocr': Mock(return_value={'found': True, 'bestMatch': {'x': 1200, 'y': 950}}),
            'find_button': Mock(return_value={'x': 1200, 'y': 950, 'confidence': 1}),
            'take_screenshot': Mock(return_value='frame.png'),
            '_load_screenshot': Mock(return_value=Image.new('RGB', (1920, 1080))),
            'check_teqinchu_idle_slot': Mock(return_value={'success': True}),
            'dismiss_possible_reward_overlay': Mock(return_value={}),
            '_record_collected_production': Mock(), 'record_collection': Mock(),
            'produce_station_items': Mock(return_value={'success': True}),
            'compute_next_action': Mock(return_value={}), 'click': Mock(return_value=True),
        }
        self.stack.enter_context(patch.multiple(game, **self.mocks))

    def run_retry(self):
        return production.run_round({'selected': []}, retry_stations=('armor_bench',))

    def test_retry_card_click_stops_when_card_ocr_crosses_240(self):
        def slow_card_ocr(*args):
            self.elapsed = 241
            return True
        self.mocks['_collection_card_matches'].side_effect = slow_card_ocr
        with self.assertRaises(round_runtime.RoundTimeout):
            self.run_retry()
        self.mocks['click'].assert_not_called()
        self.mocks['_record_collected_production'].assert_not_called()

    def test_retry_detail_click_stops_when_button_ocr_crosses_240(self):
        self.mocks['check_teqinchu_overview'].return_value = {'success': False}
        def slow_button_ocr(*args, **kwargs):
            self.elapsed = 241
            return {'found': True, 'bestMatch': {'x': 1200, 'y': 950}}
        self.mocks['detect_text_by_ocr'].side_effect = slow_button_ocr
        with self.assertRaises(round_runtime.RoundTimeout):
            self.run_retry()
        self.mocks['click'].assert_not_called()

    def test_retry_template_click_stops_when_recognition_crosses_240(self):
        self.mocks['check_teqinchu_overview'].return_value = {'success': False}
        self.mocks['detect_text_by_ocr'].return_value = {'found': False, 'bestMatch': None}
        def slow_template(*args, **kwargs):
            self.elapsed = 241
            return {'x': 1200, 'y': 950, 'confidence': 1}
        self.mocks['find_button'].side_effect = slow_template
        with self.assertRaises(round_runtime.RoundTimeout):
            self.run_retry()
        self.mocks['click'].assert_not_called()

    def test_retry_confirm_is_guarded_again_after_a_timely_card_click(self):
        def slow_button_ocr(*args, **kwargs):
            self.elapsed = 241
            return {'found': True, 'bestMatch': {'x': 1200, 'y': 950}}
        self.mocks['detect_text_by_ocr'].side_effect = slow_button_ocr
        with self.assertRaises(round_runtime.RoundTimeout):
            self.run_retry()
        self.mocks['click'].assert_called_once_with(583, 767, game.WINDOW_TITLE, background=False)

    def test_retry_before_cutoff_still_collects_verified_output(self):
        self.mocks['check_teqinchu_overview'].return_value = {'success': False}
        result = self.run_retry()
        self.assertEqual(result['collected']['collected'], ['armor_bench'])
        self.mocks['click'].assert_called_once_with(1200, 950, game.WINDOW_TITLE, background=False)
        self.mocks['_record_collected_production'].assert_called_once()


class RetryOnceTests(unittest.TestCase):
    def test_unconfirmed_post_sale_retry_cannot_reenter_collection_via_production(self):
        for reason in (None, 'collection_card_name_not_verified', 'not_complete_or_due'):
            with self.subTest(reason=reason), ExitStack() as stack:
                state = {'stations': {}, 'saleBatches': {'batch': {'status': 'pending', 'itemName': '成品'}}}
                plan = {'selected': [{'station': 'armor_bench', 'itemName': '头盔', 'economics': {}}]}
                prepared = {'gameRequired': True, 'plan': plan, 'curves': {'成品': {}}}
                blocked = {'station': 'armor_bench', 'collected': False, 'reason': 'warehouse_full',
                           'screenshotPath': 'full.png'}
                unconfirmed = {'station': 'armor_bench', 'collected': False, 'reason': reason}
                mocks = {
                    '_load_production_state': Mock(return_value=state),
                    'ensure_game_window_front': Mock(return_value={'success': True}),
                    'check_game_safe_for_automation': Mock(return_value={'safe': True}),
            'ensure_manufacturing': Mock(return_value=VERIFIED_SAFE), '_save_production_state': Mock(),
                    'sync_overview_remaining_times': Mock(return_value={'idleStations': list(game.STATIONS[:-1])}),
                    'collect_station_if_complete': Mock(side_effect=[copy.deepcopy(blocked), unconfirmed,
                                                                    copy.deepcopy(blocked)]),
                    '_station_has_active_production': Mock(return_value=(False, None)),
                    'evaluate_production_item': Mock(return_value={'profitKnown': True, 'expectedProfit': 100}),
                    '_ensure_teqinchu_overview': Mock(return_value=({}, [])),
                    'check_station_state': Mock(return_value={'complete': True, 'state': 'complete_yellow'}),
                    'take_screenshot': Mock(return_value='frame.png'), 'record_collection': Mock(),
                    'compute_next_action': Mock(return_value={}),
                }
                stack.enter_context(patch.multiple(game, **mocks))
                stack.enter_context(patch('scripts.window.get_window_info', return_value={'hwnd': 1}))
                stack.enter_context(patch.object(production, 'load_config', return_value={}))
                stack.enter_context(patch.object(game.time, 'sleep'))
                stack.enter_context(patch.object(automation.daily_strategy, 'sale_rule', return_value={'eligible': True}))
                stack.enter_context(patch.object(automation.daily_strategy, 'cached_curve', return_value={}))
                stack.enter_context(patch.object(automation, 'sell_batch', return_value={
                    'status': 'listed', 'result': {'success': True}}))
                stack.enter_context(patch.object(auto_trade, 'return_to_manufacturing'))
                result = automation.run_cycle(prepared)
                self.assertEqual(mocks['collect_station_if_complete'].call_count, 2)
                self.assertEqual(result.get('blockedStations'), ['armor_bench'])
                self.assertEqual(result['reason'], 'collection_retry_unconfirmed')
                self.assertEqual(result['collectionRetry']['collected'], [])
                self.assertNotIn('production', result.get('collectionRetry', {}))

    def test_unconfirmed_retry_keeps_daily_round_incomplete(self):
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            root = Path(folder)
            stack.enter_context(patch.object(automation, 'ROOT', root))
            stack.enter_context(patch.object(round_runtime, 'PATH', root/'round.json'))
            stack.enter_context(patch.object(game, '_load_production_state', return_value={'stations': {}, 'saleBatches': {}}))
            stack.enter_context(patch.object(production, 'read_settings', return_value={}))
            stack.enter_context(patch.object(production, 'build_multilevel_plan', return_value={}))
            stack.enter_context(patch.object(automation.daily_strategy, 'prepare', return_value={
                'gameRequired': True, 'plan': {'sourceVersion': 'test', 'skipped': []}, 'unavailable': {}}))
            stack.enter_context(patch.object(automation, 'assert_input_allowed'))
            stack.enter_context(patch.object(automation.time, 'sleep'))
            stack.enter_context(patch.object(desktop_runtime, 'close_game', return_value={'closed': True}))
            def incomplete(prepared, result):
                result.update(blockedStations=['armor_bench'], warehouseFull=[],
                              reason='collection_retry_unconfirmed')
            stack.enter_context(patch.object(automation, 'run_cycle', side_effect=incomplete))
            result = automation.run_daily_cycle(automation.DEFAULTS)
            saved = json.loads(next((root/'logs/daily').glob('*.json')).read_text(encoding='utf-8'))
        self.assertEqual(result['status'], 'incomplete')
        self.assertEqual(saved['status'], 'incomplete')
        self.assertEqual(saved['blockedStations'], ['armor_bench'])


class IncompleteFallbackTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(game.time, 'sleep'))
        self.mocks = {
            'ensure_game_window_front': Mock(return_value={'success': True}),
            'check_game_safe_for_automation': Mock(return_value={'safe': True}),
            'ensure_manufacturing': Mock(return_value=VERIFIED_SAFE), '_save_production_state': Mock(),
            '_station_has_active_production': Mock(return_value=(False, None)),
            'evaluate_production_item': Mock(return_value={'profitKnown': True, 'expectedProfit': 100,
                'expectedRevenue': 1000, 'unitExpectedRevenue': 1000, 'outputQuantity': 1}),
            '_ensure_teqinchu_overview': Mock(return_value=({'success': True}, [])),
            'check_station_state': Mock(return_value={'state': 'idle'}),
            'click_station_idle_slot': Mock(return_value={'clicked': True}),
            'take_screenshot': Mock(return_value='frame.png'),
            '_load_screenshot': Mock(return_value=Image.new('RGB', (1920, 1080))),
            'read_rapidocr_items': Mock(), 'scroll': Mock(return_value=True), 'click': Mock(return_value=True),
            'read_screen_metric': Mock(return_value={'success': False}),
            'prepare_materials_if_needed': Mock(return_value={'success': True}),
            'click_produce_button': Mock(return_value={'clicked': True}),
            'find_button': Mock(return_value={'x': 1700, 'y': 900}),
            'read_rapidocr_value': Mock(return_value={'success': True, 'value': 3600}),
            '_record_station_production': Mock(), 'record_production': Mock(),
        }
        self.stack.enter_context(patch.multiple(game, **self.mocks))
        self.stack.enter_context(patch.object(game, 'click_item_by_ocr_text',
            new=partial(game.click_item_by_ocr_text, max_scrolls=1)))

    def recipe_row(self, name, y):
        return {'items': [{'text': name, 'score': 1, 'box': {'x': 345, 'y': y}}]}

    def test_incomplete_primary_can_select_cached_candidate_from_fresh_pixels(self):
        self.mocks['read_rapidocr_items'].side_effect = [self.recipe_row('B', 300), self.recipe_row('C', 500),
            self.recipe_row('B', 350), {'items': [{'text': 'B * 1'}]}]
        result = game.produce_station_items({'tech_center': ['A', 'B']})
        self.assertTrue(result['success'])
        self.assertEqual(result['produced'], ['tech_center'])
        self.mocks['click_station_idle_slot'].assert_called_once()
        self.mocks['click'].assert_called_once_with(345, 350, game.WINDOW_TITLE, background=False)
        attempts = next(s['candidateAttempts'] for s in result['steps'] if 'candidateAttempts' in s)
        self.assertEqual(attempts[0]['reason'], 'recipe_scan_incomplete')
        self.assertEqual(attempts[1]['candidateItemName'], 'B')
        self.mocks['_record_station_production'].assert_called_once()
        json.dumps(result)

    def test_incomplete_primary_can_try_remaining_candidate_after_empty_ocr(self):
        self.mocks['read_rapidocr_items'].side_effect = [{'items': []}, self.recipe_row('B', 350),
                                                        {'items': [{'text': 'B * 1'}]}]
        result = game.produce_station_items({'tech_center': ['A', 'B']})
        self.assertTrue(result['success'])
        self.mocks['click_station_idle_slot'].assert_called_once()
        attempts = next(s['candidateAttempts'] for s in result['steps'] if 'candidateAttempts' in s)
        self.assertEqual(attempts[0]['reason'], 'recipe_scan_incomplete')

    def test_cached_fallback_with_wrong_detail_title_still_cannot_buy(self):
        self.mocks['read_rapidocr_items'].side_effect = [self.recipe_row('B', 300), self.recipe_row('C', 500),
            self.recipe_row('B', 350), {'items': [{'text': 'C * 1'}]}]
        result = game.produce_station_items({'tech_center': ['A', 'B']})
        self.assertEqual(result['skippedReasons']['tech_center'], 'selected_item_mismatch')
        self.mocks['prepare_materials_if_needed'].assert_not_called()
        self.mocks['click_produce_button'].assert_not_called()
        attempts = next(s['candidateAttempts'] for s in result['steps'] if 'candidateAttempts' in s)
        self.assertEqual(attempts[0]['reason'], 'recipe_scan_incomplete')
