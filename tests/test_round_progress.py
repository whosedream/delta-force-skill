from tests.consensus_fixtures import VERIFIED_SAFE, TEST_UID
import copy
import json
import queue
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

import automation
import production
from control_panel import ControlPanel
from scripts import auto_trade, desktop_runtime, round_runtime
from scripts.games import delta_force as game


class FrameReuseTests(unittest.TestCase):
    def test_station_entry_reads_one_frame_once_and_captures_after_click(self):
        items = [{'text': text, 'score': 1, 'box': {'x': x, 'y': y, 'width': 90, 'height': 28}}
                 for text, x, y in [('技术中心', 230, 260), ('空闲中', 280, 448)]]
        with patch.object(game, 'take_screenshot', side_effect=['before.png', 'after.png']) as capture, \
             patch.object(game, '_load_screenshot', return_value=Image.new('RGB', (1920, 1080))), \
             patch.object(game, 'read_rapidocr_items', return_value={'items': items}) as ocr, \
             patch.object(game, 'click', return_value=True), patch.object(game.time, 'sleep'):
            result = game.click_station_idle_slot('tech_center')
        self.assertTrue(result['clicked'])
        self.assertEqual(ocr.call_count, 1)
        self.assertEqual(capture.call_count, 2)
        self.assertEqual(result['afterScreenshotPath'], 'after.png')


class PartialProgressTests(unittest.TestCase):
    def test_collection_stops_at_unverified_screen(self):
        with patch.multiple(game,
            ensure_game_window_front=Mock(return_value={'success': True}),
            check_game_safe_for_automation=Mock(return_value={'safe': True}),
            collect_station_if_complete=Mock(return_value={'collected': False, 'reason': 'unsafe_not_in_lobby',
                                                          'screenshotPath': 'unknown.png'}),
            record_collection=Mock(), take_screenshot=Mock(return_value='later.png'),
        ), patch.object(game.time, 'sleep'):
            result = game.collect_completed_stations()
            self.assertFalse(result['success'])
            self.assertEqual(result['screenshotPath'], 'unknown.png')
            self.assertEqual(result['reason'], 'unsafe_not_in_lobby')
            game.collect_station_if_complete.assert_called_once()

    def test_final_return_requires_overview_but_not_an_empty_station(self):
        for safe in (False, True):
            navigation = VERIFIED_SAFE if safe else {
                'safe': False, 'reason': 'unsafe_not_in_lobby', 'screenshotPath': 'stuck.png'}
            with self.subTest(safe=safe), patch.multiple(game,
                ensure_game_window_front=Mock(return_value={'success': True}),
                check_game_safe_for_automation=Mock(return_value={'safe': True}),
                produce_station_item=Mock(return_value={'success': True}),
                ensure_manufacturing=Mock(return_value=copy.deepcopy(navigation)),
                check_teqinchu_idle_slot=Mock(return_value={'success': False, 'idleSlotFound': False}),
                take_screenshot=Mock(return_value='later.png'),
            ), patch.object(game.time, 'sleep'):
                result = game.produce_station_items({'workbench': 'B'})
                self.assertEqual(result['produced'], ['workbench'])
                self.assertEqual(result['success'], safe)
                self.assertEqual(result['finalOverviewReady'], safe)
                if not safe:
                    self.assertEqual(result['reason'], 'unsafe_not_in_lobby')
                    self.assertEqual(result['screenshotPath'], 'stuck.png')

    def test_navigation_failure_takes_priority_over_earlier_full_station(self):
        failure = {'success': False, 'warehouseFull': ['tech_center'],
                   'reason': 'unsafe_not_in_lobby', 'screenshotPath': 'stuck.png'}
        with patch('scripts.window.get_window_info', return_value={'hwnd': 1}), \
             patch.object(production, 'load_config', return_value={}), patch.multiple(game,
                ensure_manufacturing=Mock(return_value=VERIFIED_SAFE),
                _load_production_state=Mock(return_value={'saleBatches': {}}), _save_production_state=Mock(),
                sync_overview_remaining_times=Mock(return_value={}),
                collect_completed_stations=Mock(return_value={'collected': []}),
                produce_station_items=Mock(return_value=failure), compute_next_action=Mock()):
            with self.assertRaisesRegex(RuntimeError, 'unsafe_not_in_lobby'):
                production.run_round({'selected': [{'station': 'workbench', 'itemName': 'B', 'economics': {}}]})

    def test_failed_return_stops_before_next_station_and_preserves_progress(self):
        failed = {'safe': False, 'reason': 'unsafe_not_in_lobby', 'screenshotPath': 'stuck.png'}
        with patch.multiple(game,
            ensure_game_window_front=Mock(return_value={'success': True}),
            check_game_safe_for_automation=Mock(return_value={'safe': True}),
            ensure_manufacturing=Mock(return_value=failed),
            _station_has_active_production=Mock(return_value=(False, None)),
            evaluate_production_item=Mock(return_value={}),
            check_station_state=Mock(return_value={'state': 'not_found'}),
            take_screenshot=Mock(return_value='later.png'),
        ), patch.object(game.time, 'sleep'):
            progress = {'produced': ['tech_center']}
            result = game.produce_station_items({'workbench': 'B', 'pharmacy_station': 'C'}, result=progress)
            self.assertFalse(result['success'])
            self.assertEqual(result['produced'], ['tech_center'])
            self.assertEqual(result['currentStation'], 'workbench')
            self.assertEqual(result['reason'], 'unsafe_not_in_lobby')
            self.assertEqual(result['screenshotPath'], 'stuck.png')
            game.check_station_state.assert_not_called()
            game.ensure_manufacturing.assert_called_once()

    def test_collection_requires_new_overview_before_resuming_production(self):
        failed = {'safe': False, 'reason': 'unsafe_not_in_lobby', 'screenshotPath': 'reward.png'}
        with patch.multiple(game,
            ensure_manufacturing=Mock(side_effect=[VERIFIED_SAFE, failed]),
            _station_has_active_production=Mock(return_value=(False, None)),
            evaluate_production_item=Mock(return_value={}),
            check_teqinchu_idle_slot=Mock(return_value={'success': False}),
            check_station_state=Mock(side_effect=[{'state': 'complete_yellow', 'complete': True},
                                                  {'state': 'not_found'}]),
            collect_station_if_complete=Mock(return_value={'collected': True}),
            click_station_idle_slot=Mock(),
        ):
            result = game.produce_station_item('workbench', 'B', ensure_window=False)
            self.assertEqual(result['reason'], 'unsafe_not_in_lobby')
            self.assertEqual(result['screenshotPath'], 'reward.png')
            game.click_station_idle_slot.assert_not_called()

    def test_collection_keeps_completed_stations_and_full_notice_before_timeout(self):
        progress = {}
        with patch.multiple(game,
            ensure_game_window_front=Mock(return_value={'success': True}),
            check_game_safe_for_automation=Mock(return_value={'safe': True}),
                ensure_manufacturing=Mock(return_value=VERIFIED_SAFE), _save_production_state=Mock(),
            collect_station_if_complete=Mock(side_effect=[
                {'station': 'tech_center', 'collected': True},
                {'station': 'workbench', 'collected': False, 'reason': 'warehouse_full'},
                round_runtime.RoundTimeout('240 seconds')]), record_collection=Mock(),
        ), patch.object(game.time, 'sleep'):
            with self.assertRaises(round_runtime.RoundTimeout):
                game.collect_completed_stations(result=progress)
        self.assertEqual(progress['collected'], ['tech_center'])
        self.assertEqual(progress['warehouseFull'], ['workbench'])
        self.assertEqual([step['station'] for step in progress['steps'] if 'station' in step],
                         ['tech_center', 'workbench'])

    def test_production_keeps_first_station_when_second_times_out(self):
        progress = {}
        with patch.multiple(game,
            ensure_game_window_front=Mock(return_value={'success': True}),
            check_game_safe_for_automation=Mock(return_value={'safe': True}),
                ensure_manufacturing=Mock(return_value=VERIFIED_SAFE), _save_production_state=Mock(),
            produce_station_item=Mock(side_effect=[{'success': True, 'station': 'tech_center'},
                                                   round_runtime.RoundTimeout('240 seconds')]),
        ), patch.object(game.time, 'sleep'):
            with self.assertRaises(round_runtime.RoundTimeout):
                game.produce_station_items({'tech_center': 'A', 'workbench': 'B'}, result=progress)
        self.assertEqual(progress['produced'], ['tech_center'])
        self.assertEqual(progress['currentStation'], 'workbench')
        self.assertFalse(progress['success'])

    def test_manufacturing_keeps_collection_and_interrupted_stage_time(self):
        result = {}
        with patch.object(production.time, 'monotonic', return_value=100) as clock:
            def timeout(*args, **kwargs):
                kwargs['result']['produced'] = ['tech_center']
                clock.return_value = 130
                raise round_runtime.RoundTimeout('240 seconds')
            with patch('scripts.window.get_window_info', return_value={'hwnd': 1}), \
                 patch.object(production, 'load_config', return_value={}), patch.multiple(game,
                    check_game_safe_for_automation=Mock(return_value={'safe': True}),
                ensure_manufacturing=Mock(return_value=VERIFIED_SAFE), _save_production_state=Mock(),
                    sync_overview_remaining_times=Mock(return_value={}),
                    collect_completed_stations=Mock(return_value={'collected': ['tech_center']}),
                    produce_station_items=Mock(side_effect=timeout)):
                with self.assertRaises(round_runtime.RoundTimeout):
                    production.run_round({'selected': [
                        {'station': 'tech_center', 'itemName': 'A', 'economics': {}}]}, result=result)
        self.assertEqual(result['collection']['collected'], ['tech_center'])
        self.assertEqual(result['production']['produced'], ['tech_center'])
        self.assertEqual(result['stageTimings']['production'], 30)

    def test_daily_json_preserves_sales_and_diagnostics_on_retry_timeout(self):
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            root = Path(folder)
            state = {'stations': {}, 'saleBatches': {'batch': {'status': 'pending', 'itemName': '成品'}}}
            blocked = {'cnuid': TEST_UID, 'collected': {'collected': [], 'warehouseFull': ['armor_bench']},
                       'warehouseFull': ['armor_bench'], 'reason': 'warehouse_full', 'state': {}}
            prepared = {'gameRequired': True, 'plan': {'selected': [], 'sourceVersion': 'test', 'skipped': []},
                        'curves': {'成品': {}}, 'unavailable': {}}
            def round_result(*args, **kwargs):
                if kwargs.get('retry_stations'):
                    kwargs['result']['production']['produced'] = ['tech_center']
                    raise round_runtime.RoundTimeout('retry timed out')
                return copy.deepcopy(blocked)
            for target, name, value in [(automation, 'ROOT', root), (round_runtime, 'PATH', root/'round.json')]:
                stack.enter_context(patch.object(target, name, value))
            stack.enter_context(patch.object(game, '_load_production_state', return_value=state))
            stack.enter_context(patch.object(production, 'read_settings', return_value={}))
            stack.enter_context(patch.object(production, 'build_multilevel_plan', return_value={}))
            stack.enter_context(patch.object(automation.daily_strategy, 'prepare', return_value=prepared))
            stack.enter_context(patch.object(automation.daily_strategy, 'sale_rule', return_value={'eligible': True}))
            stack.enter_context(patch.object(automation.daily_strategy, 'cached_curve', return_value={}))
            stack.enter_context(patch.object(production, 'run_round', side_effect=round_result))
            stack.enter_context(patch.object(automation, 'sell_batch', return_value={
                'status': 'listed', 'result': {'success': True}}))
            stack.enter_context(patch.object(auto_trade, 'return_to_manufacturing'))
            stack.enter_context(patch.object(desktop_runtime, 'close_game', return_value={'closed': True}))
            stack.enter_context(patch.object(automation, 'assert_input_allowed'))
            stack.enter_context(patch.object(automation.time, 'sleep'))
            with self.assertRaisesRegex(round_runtime.RoundTimeout, 'retry timed out'):
                automation.run_daily_cycle(automation.DEFAULTS)
            result = json.loads(next((root/'logs/daily').glob('*.json')).read_text(encoding='utf-8'))
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['collection']['warehouseFull'], ['armor_bench'])
        self.assertEqual(result['production']['produced'], ['tech_center'])
        self.assertEqual(result['sales'][0]['status'], 'listed')
        self.assertEqual(result['warehouseFull'], ['armor_bench'])
        self.assertIn('sales', result['stageTimings'])
        self.assertTrue(result['gameExit']['closed'])


class PanelWarehouseTests(unittest.TestCase):
    def test_panel_stage_keeps_warehouse_reason_after_round_failure(self):
        events = queue.Queue()
        events.put(('text', '@STATUS ' + json.dumps({'phase': 'failed', 'elapsedSeconds': 240,
                                                    'spent': 0, 'warehouseFull': ['armor_bench']})))
        panel = SimpleNamespace(events=events, verify_at=None, monitor=Mock(error=None), permission=Mock(automatic=False, reason='停止'),
                                mode_text=Mock(), tray=Mock(), output=Mock(), stage_text=Mock(),
                                purchase_limit=Mock(get=Mock(return_value=1000000)), after=Mock(),
                                poll=Mock(), round_started=None, last_elapsed=0, phase='操作游戏')
        with patch('control_panel.win32gui.PumpWaitingMessages'):
            ControlPanel.poll(panel)
        self.assertIn('仓库空间不足', panel.stage_text.set.call_args.args[0])
        self.assertIn('防具台', panel.stage_text.set.call_args.args[0])
