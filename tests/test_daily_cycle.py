import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import automation
from PIL import Image
from scripts import auto_trade, round_runtime, desktop_runtime, screenshot
from scripts.operation_control import WorkMode
from tests.consensus_fixtures import TEST_UID, VERIFIED_SAFE


class DailyCycleTests(unittest.TestCase):
    def test_lost_game_window_records_original_process_without_masking_capture_failure(self):
        prepared = {'gameRequired': True, 'plan': {'sourceVersion': 'test', 'skipped': [], 'selected': []},
                    'unavailable': {}}
        with subprocess.Popen([sys.executable, '-c', 'import sys; sys.stdin.readline(); sys.exit(17)'],
                              stdin=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW) as child:
            def lost_capture(**kwargs):
                child.communicate(input=b'\n', timeout=5)
                raise RuntimeError('Unable to capture window')

            with patch.object(automation, 'prepare_recent_market', return_value=prepared), \
                 patch.object(automation, 'assert_input_allowed'), patch.object(automation.time, 'sleep'), \
                 patch.object(automation.production, 'load_config', return_value={'desktop': {}}), \
                 patch('scripts.window.get_window_info', return_value={'hwnd': 123}), \
                 patch('scripts.window.get_window_handle', return_value=None), \
                 patch('win32process.GetWindowThreadProcessId', return_value=(1, child.pid)), \
                 patch('win32gui.PostMessage') as post, patch.object(desktop_runtime, 'assert_input_allowed'), \
                 patch.object(desktop_runtime, 'check_game_size', return_value={'hwnd': 123}), \
                 patch.multiple(automation.game, PRODUCTION_STATE_PATH=Path(self.folder.name) / 'state.json',
                                ensure_manufacturing=Mock(return_value=VERIFIED_SAFE),
                                sync_overview_remaining_times=Mock(side_effect=lost_capture)):
                with self.assertRaisesRegex(RuntimeError, 'Unable to capture window'):
                    automation.run_daily_cycle(automation.DEFAULTS)
                post.assert_not_called()
        record = next((Path(self.folder.name) / 'logs/daily').glob('*.json'))
        result = json.loads(record.read_text(encoding='utf-8'))
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['gameExit']['reason'], 'game_process_exited_before_close')
        self.assertFalse(result['gameExit']['closed'])
        self.assertEqual(result['gameExit']['pid'], child.pid)
        self.assertEqual(result['gameExit']['exitCode'], 17)
        self.assertTrue(datetime.fromisoformat(result['gameExit']['exitedAt']).tzinfo)

    def test_missing_window_of_live_process_cannot_count_as_normal_exit(self):
        with round_runtime.RoundSession(1000000) as session, \
             patch('win32process.GetWindowThreadProcessId', return_value=(1, os.getpid())), \
             patch('scripts.window.get_window_handle', return_value=None), \
             patch.object(desktop_runtime, 'assert_input_allowed'), patch('win32gui.PostMessage') as post:
            session.observe_game(123)
            result = desktop_runtime.close_game()
            self.assertFalse(result['closed'])
            self.assertEqual(result['reason'], 'game_window_missing_process_running')
            self.assertNotIn('exitCode', result)
            post.assert_not_called()

    def test_missing_window_without_query_rights_keeps_exit_unknown(self):
        import pywintypes
        with round_runtime.RoundSession(1000000) as session, \
             patch('win32process.GetWindowThreadProcessId', return_value=(1, 42)), \
             patch('win32api.OpenProcess', side_effect=pywintypes.error(5, 'OpenProcess', 'denied')), \
             patch('scripts.window.get_window_handle', return_value=None), \
             patch.object(desktop_runtime, 'assert_input_allowed'), patch('win32gui.PostMessage') as post:
            session.observe_game(123)
            result = desktop_runtime.close_game()
        self.assertFalse(result['closed'])
        self.assertEqual(result['reason'], 'game_window_missing_process_unknown')
        self.assertIn('OpenProcess', result['processQueryError'])
        self.assertNotIn('exitCode', result)
        post.assert_not_called()

    def test_e2e_keeps_failed_and_resumed_frames_separate_after_cleanup(self):
        root = Path(self.folder.name)
        prepared = {'gameRequired': True, 'plan': {'sourceVersion': 'test', 'skipped': []}, 'unavailable': {}}
        paths = []

        def interrupted(*args):
            paths.append(screenshot.save_screenshot(Image.new('RGB', (4, 4), 'red'), automation.game.WINDOW_TITLE))
            raise WorkMode('暂停')

        with patch.object(automation, 'prepare_recent_market', return_value=prepared), \
             patch.object(automation, 'assert_input_allowed'), patch.object(automation.time, 'sleep'), \
             patch.object(screenshot, 'ROOT_DIR', root), patch.object(screenshot, 'SCREENSHOTS_DIR', root / 'screenshots'), \
             patch.object(automation, 'run_cycle', side_effect=interrupted):
            for _ in range(2):
                with self.assertRaises(WorkMode):
                    automation.run_daily_cycle({**automation.DEFAULTS, 'archive_replay': True})
            ordinary = screenshot.save_screenshot(Image.new('RGB', (4, 4)), automation.game.WINDOW_TITLE)
            screenshot.cleanup_old_screenshots(retention_hours=-1)
        self.assertFalse((root / ordinary).exists())
        self.assertTrue(all((root / p).is_file() for p in paths))
        records = [json.loads(f.read_text(encoding='utf-8')) for f in (root/'logs/daily').glob('*.json')]
        self.assertEqual(len({r['replayDir'] for r in records}), 2)
        self.assertEqual({Path(r['replayDir']) for r in records}, {Path(p).parent for p in paths})

    def test_failed_navigation_does_not_restart_during_exit(self):
        plan = {'sourceVersion': 'test', 'skipped': [], 'selected': [
            {'station': 'workbench', 'itemName': 'B', 'economics': {}}]}
        prepared = {'gameRequired': True, 'plan': plan, 'unavailable': {}}
        failure = {'success': False, 'reason': 'unsafe_not_in_lobby', 'screenshotPath': 'stuck.png'}
        for stage in ('collection', 'production'):
            with self.subTest(stage=stage), patch.object(automation, 'prepare_recent_market', return_value=prepared), \
                 patch.object(automation, 'assert_input_allowed'), patch.object(automation.time, 'sleep'), \
                 patch('scripts.window.get_window_info', return_value={'hwnd': 1}), \
                 patch.object(automation.production, 'load_config', return_value={}), \
                 patch.object(desktop_runtime, 'close_game', return_value={'closed': True}) as close, \
                 patch.multiple(automation.game,
                    ensure_manufacturing=Mock(return_value=VERIFIED_SAFE),
                    PRODUCTION_STATE_PATH=Path(self.folder.name) / 'state.json',
                    sync_overview_remaining_times=Mock(return_value={}),
                    collect_completed_stations=Mock(return_value=failure if stage == 'collection' else {'collected': []}),
                    produce_station_items=Mock(return_value={**failure, 'produced': ['tech_center']})):
                with self.assertRaisesRegex(RuntimeError, 'unsafe_not_in_lobby'):
                    automation.run_daily_cycle(automation.DEFAULTS)
                record = sorted((Path(self.folder.name) / 'logs/daily').glob('*.json'))[-1]
                result = json.loads(record.read_text(encoding='utf-8'))
                self.assertEqual(result['status'], 'failed')
                self.assertEqual(result[stage]['screenshotPath'], 'stuck.png')
                self.assertEqual(result['sales'], [])
                close.assert_not_called()
                self.assertEqual(result['gameExit'], {'closed': False, 'reason': 'unsafe_not_in_lobby'})

    def test_after_listing_exit_requires_verified_return_and_preserves_sale(self):
        curve = {'timestamp': datetime.now(automation.CHINA).isoformat(), 'current': 150, 'sell': True, 'sellFloor': 140}
        prepared = {'gameRequired': True, 'plan': {'sourceVersion': 'test', 'skipped': [], 'selected': []},
                    'unavailable': {}, 'curves': {'成品': curve}}
        quote = {'itemTitle': '成品', 'maxQuantity': 1, 'currentQuantity': 1, 'expectedIncome': 120,
                 'usedSlots': 1, 'maxSlots': 3, 'lowestPrice': 150}
        for safe in (False, True):
            self.state['saleBatches']['batch'] = {'status': 'pending', 'itemName': '成品',
                                                 'quantity': 1, 'expectedRevenue': 100}
            with self.subTest(safe=safe), patch.object(automation, 'prepare_recent_market', return_value=prepared), \
                 patch.object(automation, 'assert_input_allowed'), patch.object(automation.time, 'sleep'), \
                 patch.object(automation.production, 'run_round', return_value={'cnuid': TEST_UID}), \
                 patch.object(automation.game, '_load_production_state', return_value=self.state), \
                 patch.object(automation.game, '_save_production_state'), \
                 patch.object(auto_trade, 'open_sale_dialog', return_value=quote), \
                 patch.object(automation.game, 'sell_market_selected_item', return_value={'success': True}) as sale, \
                 patch.object(automation.game, 'ensure_manufacturing', return_value={'safe': safe}), \
                 patch.object(desktop_runtime, 'close_game', return_value={'closed': True}) as close:
                if safe:
                    result = automation.run_daily_cycle(automation.DEFAULTS)
                    self.assertEqual(result['status'], 'complete')
                    close.assert_called_once()
                else:
                    with self.assertRaisesRegex(RuntimeError, 'unsafe_not_in_lobby'):
                        automation.run_daily_cycle(automation.DEFAULTS)
                    record = next((Path(self.folder.name) / 'logs/daily').glob('*.json'))
                    result = json.loads(record.read_text(encoding='utf-8'))
                    self.assertEqual(result['status'], 'failed')
                    close.assert_not_called()
                sale.assert_called_once()
                self.assertEqual(result['sales'][0]['status'], 'listed')
                self.assertEqual(result['gameExit']['closed'], safe)

    def test_expired_work_deadline_does_not_mask_original_error_or_block_exit(self):
        with patch.object(automation.time,'monotonic',return_value=100) as clock:
            def fail_collection(*args):
                clock.return_value=411
                raise round_runtime.RoundTimeout('collection timed out')
            def close_after_timeout():
                round_runtime.require_time()
                return {'closed':True}
            with patch.object(automation.game,'_load_production_state',return_value=self.state), \
                 patch.object(automation.production,'build_multilevel_plan',return_value={}), \
                 patch.object(automation.daily_strategy,'prepare',return_value={'gameRequired':True,'plan':{'sourceVersion':'test','skipped':[]},'unavailable':{}}), \
                 patch.object(automation,'assert_input_allowed'), patch.object(automation.time,'sleep'), \
                 patch.object(automation,'run_cycle',side_effect=fail_collection), \
                 patch.object(desktop_runtime,'close_game',side_effect=close_after_timeout):
                with self.assertRaisesRegex(round_runtime.RoundTimeout,'collection timed out'):
                    automation.run_daily_cycle(automation.DEFAULTS)
        record=json.loads(next((Path(self.folder.name)/'logs'/'daily').glob('*.json')).read_text(encoding='utf-8'))
        self.assertEqual(record['status'],'failed')
        self.assertTrue(record['gameExit']['closed'])
        self.assertNotIn('exitError',record)
        self.assertEqual(record['gameOperationSeconds'],311)

    def test_unexpected_screen_revenue_drop_never_reuses_higher_old_quote(self):
        with self.assertRaisesRegex(ValueError, '收入'):
            automation.game._merge_runtime_economics(
                {'unitExpectedRevenue': 1000, 'expectedRevenue':1000, 'outputQuantity':1},
                {'unitExpectedRevenue':100})

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        for target, field, value in ((automation, 'ROOT', Path(self.folder.name)),
                                     (round_runtime, 'PATH', Path(self.folder.name)/'round.json')):
            p=patch.object(target, field, value)
            p.start()
            self.addCleanup(p.stop)
        self.enterContext(automation.game.production_account(TEST_UID))
        self.state = {'stations': {}, 'saleBatches': {}}
        settings = patch.object(automation.production, 'read_settings', return_value={})
        settings.start()
        self.addCleanup(settings.stop)

    def test_no_op_never_requests_permission_or_closes_game(self):
        with patch.object(automation.game, '_load_production_state', return_value=self.state), \
             patch.object(automation.production, 'build_multilevel_plan', return_value={}), \
             patch.object(automation.daily_strategy, 'prepare', return_value={'gameRequired': False}), \
             patch.object(automation, 'run_cycle', return_value={'status': 'no_action'}), \
             patch.object(automation, 'assert_input_allowed') as permission, \
             patch.object(desktop_runtime, 'close_game') as close:
            self.assertEqual(automation.run_daily_cycle(automation.DEFAULTS)['status'], 'no_action')
        permission.assert_not_called()
        close.assert_not_called()

    def test_work_mode_during_countdown_never_starts_cycle(self):
        with patch.object(automation.game, '_load_production_state', return_value=self.state), \
             patch.object(automation.production, 'build_multilevel_plan', return_value={}), \
             patch.object(automation.daily_strategy, 'prepare', return_value={'gameRequired': True, 'plan': {'sourceVersion':'test','skipped':[]}, 'unavailable': {}}), \
             patch.object(automation, 'run_cycle') as cycle, \
             patch.object(automation, 'assert_input_allowed', side_effect=[None, WorkMode('工作模式')]), \
             patch.object(desktop_runtime, 'close_game') as close:
            with self.assertRaises(WorkMode):
                automation.run_daily_cycle(automation.DEFAULTS)
        cycle.assert_not_called()
        close.assert_not_called()

    def test_pause_in_cycle_records_incomplete_and_does_not_close(self):
        with patch.object(automation.game, '_load_production_state', return_value=self.state), \
             patch.object(automation.production, 'build_multilevel_plan', return_value={}), \
             patch.object(automation.daily_strategy, 'prepare', return_value={'gameRequired': True, 'plan': {'sourceVersion':'test','skipped':[]}, 'unavailable': {}}), \
             patch.object(automation, 'assert_input_allowed'), patch.object(automation.time, 'sleep'), \
             patch.object(automation, 'run_cycle', side_effect=WorkMode('用户接手')), \
             patch.object(desktop_runtime, 'close_game') as close:
            with self.assertRaises(WorkMode):
                automation.run_daily_cycle(automation.DEFAULTS)
        close.assert_not_called()
        records = list((Path(self.folder.name)/'logs'/'daily').glob('*.json'))
        self.assertEqual(len(records),1)
        self.assertEqual(json.loads(records[0].read_text(encoding='utf-8'))['status'], 'paused')

    def test_cost_is_carried_from_production_to_collection(self):
        game = automation.game
        with patch.object(game, 'PRODUCTION_STATE_PATH', Path(self.folder.name)/'production.json'):
            game._record_station_production({'station': 'workbench', 'itemName': '成品',
                'startedAt': '2026-10-18T01:00:00', 'outputQuantity': 10, 'expectedRevenue':1000,
                'estimatedCost': 100, 'fullMaterialCost': 600, 'purchaseSpend':100, 'costBasis':'valued'})
            game._record_collected_production('workbench',identity_verified=True)
            batch=next(iter(game._load_production_state()['saleBatches'].values()))
            self.assertEqual(batch['fullMaterialCost'],600)
            self.assertEqual(batch['purchaseSpend'],100)


if __name__ == '__main__':
    unittest.main()
