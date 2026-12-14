import copy
import json
import stat
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

import production
from scripts.games import delta_force as game

UID = '63458337429853468975'
OLD = '187437833003928410311'


def text(value, x, y, width=90, height=24):
    return {'text': value, 'box': {'x': x, 'y': y, 'width': width, 'height': height}, 'score': 1}


def overview_items():
    items = [text('CN UID:' + UID + '_202612101237', 370, 14)]
    for index, label in enumerate(game.STATION_LABELS.values()):
        x, y = (230, 583)[index % 2], (260, 617)[index // 2]
        items.extend([text(label, x, y), text(('Lv.1', 'LV.2', 'Lv3', 'Lv.1')[index], x, y + 35)])
    return items


class OverviewBindingTests(unittest.TestCase):
    def test_same_frame_binds_watermark_and_spatial_levels_with_one_crop_ocr(self):
        items = overview_items() + [text('Lv.3', 1000, 300), text('LV.2', 230, 950)]
        with patch.object(game, '_load_screenshot', return_value=Image.new('RGB', (1920, 1080))), \
             patch.object(game, 'read_rapidocr_items', return_value={'items': items}) as ocr:
            result = game.check_teqinchu_overview(screenshot_path='offline.png')
        self.assertTrue(result['success'])
        self.assertEqual(result['cnuid'], UID)
        self.assertEqual(result['stationLevels'], dict(zip(game.STATIONS, (1, 2, 3, 1))))
        ocr.assert_called_once()
        self.assertEqual(ocr.call_args.args[0].size, (864, 1080))

    def test_unreadable_and_conflicting_evidence_stays_unknown(self):
        items = [i for i in overview_items() if i['text'] not in ('LV.2', 'Lv3')]
        items += [text('CN UID:' + OLD, 370, 500), text('Lv.2', 230, 295)]
        with patch.object(game, '_load_screenshot', return_value=Image.new('RGB', (1920, 1080))):
            result = game.check_teqinchu_overview(screenshot_path='offline.png', ocr={'items': items})
        self.assertEqual(result['cnuid'], UID)
        self.assertEqual(result['stationLevels']['tech_center'], None)
        self.assertEqual(result['stationLevels']['workbench'], None)
        self.assertEqual(result['stationLevels']['pharmacy_station'], None)

    def test_sync_returns_identity_even_with_no_countdowns_and_never_invents_records(self):
        read = {'success': False, 'cnuid': UID, 'stationLevels': {s: 1 for s in game.STATIONS},
                'idleStations': [], 'stations': {}}
        with patch.object(game, 'read_teqinchu_overview_remaining_times', return_value=read), \
             patch.object(game, '_save_production_state') as save:
            result = game.sync_overview_remaining_times()
        self.assertEqual(result['cnuid'], UID)
        self.assertEqual(result['stationLevels'], read['stationLevels'])
        save.assert_not_called()


class LedgerMigrationTests(unittest.TestCase):
    def test_migrates_each_record_losslessly_by_its_own_evidence(self):
        original = {'lastCnuid': UID, 'stations': {
            'armor_bench': {'itemName': 'DICH 训练头盔'},
            'workbench': {'cnuid': OLD, 'itemName': 'ammo'}}, 'saleBatches': {
                'one': {'ocrTexts': ['CN UID:' + OLD, 'CN UID：' + OLD], 'status': 'listed'},
                'key': {'nested': {'CN UID:' + OLD: 'evidence in an OCR map key'}},
                'zero': {'status': 'pending'},
                'two': {'nested': ['CN UID:' + OLD, {'text': 'CN UID:' + UID}]}}}
        before = copy.deepcopy(original)
        migrated = game.migrate_production_state(original)
        self.assertEqual(original, before)
        self.assertEqual(migrated['accounts'][OLD]['saleBatches'], {k: before['saleBatches'][k] for k in ('one', 'key')})
        self.assertEqual(migrated['accounts'][OLD]['stations'], {'workbench': before['stations']['workbench']})
        self.assertEqual(migrated['legacyUnassigned']['stations'], {'armor_bench': before['stations']['armor_bench']})
        self.assertEqual(migrated['legacyUnassigned']['saleBatches'], {k: before['saleBatches'][k] for k in ('zero', 'two')})
        self.assertEqual(game.migrate_production_state(migrated), migrated)

    def test_read_only_real_payload_copy_never_attributes_unproven_armor_or_new_account(self):
        with tempfile.TemporaryDirectory() as folder:
            source = {
                'updatedAt': '2026-10-20T21:33:57',
                'stations': {'armor_bench': {
                    'itemName': 'DICH 训练头盔', 'startedAt': '2026-10-20T21:33:57'}},
                'saleBatches': {
                    **{f'owned-{index}': {'ocrTexts': ['CN UID:' + OLD], 'status': 'listed'}
                       for index in range(6)},
                    **{f'unassigned-{index}': {'status': 'pending'} for index in range(14)},
                },
            }
            raw = json.dumps(source, ensure_ascii=False, indent=2).encode('utf-8')
            fixture = Path(folder) / 'production.json'
            fixture.write_bytes(raw)
            fixture.chmod(stat.S_IREAD)
            try:
                with patch.object(game, 'PRODUCTION_STATE_PATH', fixture):
                    loaded = game._load_production_state()
                self.assertEqual(fixture.read_bytes(), raw)
            finally:
                fixture.chmod(stat.S_IWRITE | stat.S_IREAD)
        self.assertEqual(loaded['legacyUnassigned']['stations']['armor_bench'], source['stations']['armor_bench'])
        self.assertEqual(len(loaded['accounts'][OLD]['saleBatches']), 6)
        self.assertEqual(len(loaded['legacyUnassigned']['saleBatches']), 14)
        self.assertFalse(loaded['accounts'].get(UID, {}).get('stations'))
        self.assertFalse(loaded['accounts'].get(UID, {}).get('saleBatches'))

    def test_read_only_v2_payload_preserves_accounts_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as folder:
            source = {
                'updatedAt': '2026-10-20T21:33:57',
                'accounts': {
                    UID: {'stations': {'tech_center': {
                        'itemName': '俄式准直二倍瞄准镜', 'startedAt': '2026-10-20T21:33:57'}},
                        'saleBatches': {}},
                    OLD: {'stations': {}, 'saleBatches': {
                        'owned': {'ocrTexts': ['CN UID:' + OLD], 'status': 'listed'}}},
                },
                'lastCnuid': UID,
                'legacyUnassigned': {'stations': {'armor_bench': {
                    'itemName': 'DICH 训练头盔', 'startedAt': '2026-10-20T21:33:57'}},
                    'saleBatches': {}},
            }
            raw = json.dumps(source, ensure_ascii=False, indent=2).encode('utf-8')
            fixture = Path(folder) / 'production-v2.json'
            fixture.write_bytes(raw)
            fixture.chmod(stat.S_IREAD)
            try:
                with patch.object(game, 'PRODUCTION_STATE_PATH', fixture):
                    loaded = game._load_production_state()
                migrated = game.migrate_production_state(source)
                self.assertEqual(migrated, source)
                self.assertEqual(game.migrate_production_state(migrated), migrated)
                self.assertEqual(game.migrate_production_state(loaded), source)
                self.assertEqual(fixture.read_bytes(), raw)
            finally:
                fixture.chmod(stat.S_IWRITE | stat.S_IREAD)

    def test_account_switch_isolates_writes_and_never_exposes_legacy(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(game, 'PRODUCTION_STATE_PATH', Path(folder) / 'state.json'):
            game.PRODUCTION_STATE_PATH.write_text(json.dumps({'stations': {'armor_bench': {'itemName': 'legacy'}}}), encoding='utf-8')
            with game.production_account(OLD):
                game._record_station_production({'station': 'workbench', 'itemName': 'owned',
                    'startedAt': '2026-12-10T10:00:00', 'outputQuantity': 1, 'expectedRevenue': 100})
                game._record_collected_production('workbench', identity_verified=True)
            with game.production_account(UID):
                self.assertEqual(game._load_production_state()['stations'], {})
                self.assertEqual(game._load_production_state()['saleBatches'], {})
                game._record_collected_production('armor_bench', identity_verified=True)
                self.assertEqual(game._load_production_state()['saleBatches'], {})
            saved = json.loads(game.PRODUCTION_STATE_PATH.read_text(encoding='utf-8'))
        self.assertEqual(saved['lastCnuid'], UID)
        self.assertEqual(len(saved['accounts'][OLD]['saleBatches']), 1)
        self.assertEqual(saved['legacyUnassigned']['stations']['armor_bench']['itemName'], 'legacy')
        self.assertNotIn('stations', saved)
        self.assertNotIn('saleBatches', saved)


class RoundAccountTests(unittest.TestCase):
    def setUp(self):
        from contextlib import ExitStack
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.folder = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.stack.enter_context(patch.object(game, 'PRODUCTION_STATE_PATH', Path(self.folder) / 'state.json'))
        self.stack.enter_context(patch('scripts.window.get_window_info', return_value={'hwnd': 1}))
        self.stack.enter_context(patch.object(production, 'load_config', return_value={}))
        self.safe = {'safe': True, 'overview': {'success': True, 'cnuid': UID,
            'stationLevels': {s: 1 for s in game.STATIONS}, 'screenshotPath': 'frame.png', 'ocr': {}}}
        self.stack.enter_context(patch.object(game, 'check_game_safe_for_automation', return_value=self.safe))
        # New shared recovery entry; create=True permits an initial RED against the old interface.
        self.stack.enter_context(patch.object(game, 'ensure_manufacturing', return_value=self.safe, create=True))
        self.collect = self.stack.enter_context(patch.object(game, 'collect_completed_stations', return_value={'collected': [], 'warehouseFull': []}))
        self.produce = self.stack.enter_context(patch.object(game, 'produce_station_items', return_value={'success': True}))
        self.stack.enter_context(patch.object(game, 'sync_overview_remaining_times', return_value={}))
        self.stack.enter_context(patch.object(game, 'compute_next_action', return_value={}))

    def test_missing_cnuid_stops_before_sync_collect_produce_or_state_write(self):
        self.safe['overview']['cnuid'] = None
        with patch.object(game, 'sync_overview_remaining_times') as sync:
            with self.assertRaisesRegex(RuntimeError, 'cnuid_not_verified'):
                production.run_round({'selected': []})
        sync.assert_not_called()
        self.collect.assert_not_called()
        self.produce.assert_not_called()
        self.assertFalse(game.PRODUCTION_STATE_PATH.exists())

    def preparation_overview(self):
        items = [i for i in overview_items() if i['text'] not in ('制药台', 'Lv3')]
        items.extend([text('战前准备', 104, 407),
                      text('已为您选择了适合的地图，并配置了标准制式装备券，开', 273, 445),
                      text('始行动吧。', 108, 468), text('了解', 131, 642)])
        self.safe['overview']['ocr'] = {'items': items}
        self.safe['overview']['stationLevels']['pharmacy_station'] = None
        self.stack.enter_context(patch.object(game, '_load_screenshot', return_value=Image.new('RGB', (1920, 1080))))
        self.stack.enter_context(patch.object(game.time, 'sleep'))
        self.key = self.stack.enter_context(patch.object(game, 'press_key', return_value=True))
        self.capture = self.stack.enter_context(patch.object(game, 'take_screenshot', return_value='after.png'))
        return items

    def test_preparation_guide_refreshes_levels_and_syncs_from_same_account_after_space(self):
        self.preparation_overview()
        plan = {'selected': [{'station': 'pharmacy_station', 'itemName': 'A', 'economics': {}}]}
        with patch.object(game, 'read_rapidocr_items', return_value={'items': overview_items()}), \
             patch.object(game, 'sync_overview_remaining_times', return_value={}) as sync:
            result = production.run_round(plan)
        self.key.assert_called_once_with('space')
        self.capture.assert_called_once()
        self.assertEqual(sync.call_args_list[0].kwargs['overview']['screenshotPath'], 'after.png')
        self.assertEqual(result['stationLevels']['pharmacy_station'], 3)
        self.assertEqual(self.produce.call_args.args[0], {'pharmacy_station': ['A']})

    def test_preparation_guide_requires_verified_clear_same_account_before_collection(self):
        items = self.preparation_overview()
        for after in (items, [], overview_items()[1:], [text('CN UID:' + OLD, 370, 14), *overview_items()[1:]],
                      overview_items() + [text('确认支付', 400, 400)], overview_items() + items[-3:]):
            self.key.reset_mock()
            with patch.object(game, 'read_rapidocr_items', return_value={'items': after}), \
                 self.assertRaises(RuntimeError):
                production.run_round({'selected': []})
            self.key.assert_called_once_with('space')
            self.collect.assert_not_called()
            self.produce.assert_not_called()

    def test_ordinary_overview_or_ambiguous_guide_never_sends_space(self):
        items = self.preparation_overview()
        for scene in (overview_items(), items[:-1], items[:-1] + [text('了解', 850, 800)]):
            self.safe['overview']['ocr'] = {'items': scene}
            production.run_round({'selected': []})
        for marker in ('确认支付', '退出战局'):
            self.safe['overview']['ocr'] = {'items': items + [text(marker, 400, 400)]}
            with self.assertRaises(game.UnsafeNavigation):
                production.run_round({'selected': []})
        self.key.assert_not_called()
        self.capture.assert_not_called()

    def test_live_level_selects_prepared_lower_recipe_and_unknown_blocks_only_its_station(self):
        low = {'station': 'tech_center', 'itemName': 'low', 'requiredLevel': 1, 'economics': {}}
        high = {**low, 'itemName': 'high', 'requiredLevel': 3}
        unknown = {**low, 'station': 'workbench', 'itemName': 'unknown'}
        self.safe['overview']['stationLevels']['workbench'] = None
        result = production.run_round({'selected': [high, unknown], 'plansByLevel': {
            '1': {'selected': [low, unknown]}, '2': {'selected': [low, unknown]}, '3': {'selected': [high, unknown]}}})
        self.assertEqual(self.produce.call_args.args[0], {'tech_center': ['low']})
        self.assertIn('workbench', result['blockedStations'])
        self.assertEqual(result['stationSkips']['workbench'], 'station_level_not_verified')

    def test_one_full_station_does_not_prevent_first_pass_production_elsewhere(self):
        self.collect.return_value = {'collected': ['tech_center'], 'warehouseFull': ['armor_bench']}
        plan = {'selected': [{'station': s, 'itemName': s, 'economics': {}} for s in game.STATIONS]}
        result = production.run_round(plan)
        self.assertEqual(set(self.produce.call_args.args[0]), set(game.STATIONS) - {'armor_bench'})
        self.assertIn('armor_bench', result['blockedStations'])

    def test_verified_post_reward_level_recovers_obscured_station_without_upgrading_others(self):
        self.safe['overview']['stationLevels']['pharmacy_station'] = None
        self.safe['overview']['stationLevels']['workbench'] = None
        self.collect.return_value = {'collected': ['pharmacy_station'], 'steps': [
            {'station': 'pharmacy_station', 'collected': True, 'idleVerified': True, 'postRewardLevel': 1}]}
        low = {'station': 'pharmacy_station', 'itemName': 'low', 'requiredLevel': 1, 'economics': {}}
        high = {**low, 'itemName': 'high', 'requiredLevel': 3}
        result = production.run_round({'selected': [high, {**low, 'station': 'workbench'}],
                                       'plansByLevel': {'1': {'selected': [low]}, '3': {'selected': [high]}}})
        self.assertEqual(self.produce.call_args.args[0], {'pharmacy_station': ['low']})
        self.assertEqual(result['stationLevels']['pharmacy_station'], 1)
        self.assertIsNone(self.safe['overview']['stationLevels']['pharmacy_station'])
        self.assertEqual(result['blockedStations'], ['workbench'])

    def test_absent_recipe_keeps_round_incomplete_but_syncs_other_stations(self):
        plan = {'selected': [{'station': s, 'itemName': s, 'economics': {}} for s in game.STATIONS]}
        self.produce.return_value = {'success': False, 'finalOverviewReady': True,
            'produced': ['tech_center', 'pharmacy_station', 'armor_bench'],
            'skippedReasons': {'workbench': 'recipe_not_found'}}
        result = production.run_round(plan)
        self.assertEqual(result['blockedStations'], ['workbench'])
        self.assertEqual(result['stationSkips'], {'workbench': 'recipe_not_found'})
        self.assertFalse(result['production']['success'])
        self.assertIn('synced', result)

    def test_missing_recipe_never_masks_incomplete_scan_or_unverified_return(self):
        plan = {'selected': [{'station': 'workbench', 'itemName': 'A', 'economics': {}}]}
        for ready, reasons in [(False, {'workbench': 'recipe_not_found'}),
                               (True, {'workbench': 'recipe_scan_incomplete'}),
                               (True, {'workbench': 'recipe_not_found', 'armor_bench': 'production_start_not_verified'})]:
            self.produce.return_value = {'success': False, 'finalOverviewReady': ready, 'skippedReasons': reasons}
            with self.subTest(reasons=reasons), self.assertRaises(RuntimeError):
                production.run_round(plan)

    def test_retry_produces_only_newly_freed_station_even_with_idle_other_stations(self):
        self.collect.return_value = {'collected': ['armor_bench'], 'warehouseFull': []}
        result = production.run_round({'selected': [{'station': s, 'itemName': s, 'economics': {}} for s in game.STATIONS]},
                                      retry_stations=('armor_bench',), result={})
        self.assertEqual(self.produce.call_args.args[0], {'armor_bench': ['armor_bench']})
        self.assertEqual(result['blockedStations'], [])

    def test_retry_accepts_same_frame_verified_idle_without_claiming_collection(self):
        self.collect.return_value = {'collected': [], 'warehouseFull': []}
        with patch.object(game, 'sync_overview_remaining_times', return_value={'idleStations': ['armor_bench']}):
            result = production.run_round({'selected': [{'station': 'armor_bench', 'itemName': 'helmet', 'economics': {}}]},
                                          retry_stations=('armor_bench',), result={})
        self.assertEqual(self.produce.call_args.args[0], {'armor_bench': ['helmet']})
        self.assertEqual(result['blockedStations'], [])
        self.assertEqual(result['collection']['collected'], [])


class UntrackedCollectionTests(unittest.TestCase):
    def test_untracked_completions_collect_or_report_full_with_zero_sale_batches(self):
        from contextlib import ExitStack
        for station in game.STATIONS:
            for full in (False, True):
                with self.subTest(station=station, full=full), ExitStack() as stack:
                    folder = stack.enter_context(tempfile.TemporaryDirectory())
                    path = Path(folder) / 'state.json'
                    stack.enter_context(patch.object(game, 'PRODUCTION_STATE_PATH', path))
                    stack.enter_context(game.production_account(UID))
                    mocks = {
                        '_load_screenshot': Mock(return_value=Image.new('RGB', (1920, 1080))),
                        'check_teqinchu_overview': Mock(return_value={'success': True, 'screenshotPath': 'frame.png', 'ocr': {}}),
                        'check_station_complete': Mock(return_value={'complete': True, 'screenshotPath': 'frame.png',
                            'stationButton': {'x': 230, 'y': 260}}),
                        'click_collect_button_if_visible': Mock(return_value={'clicked': False,
                            'reason': 'warehouse_full' if full else None, 'screenshotPath': 'notice.png'}),
                        'check_teqinchu_idle_slot': Mock(return_value={'success': True}),
                        'click': Mock(return_value=True)}
                    stack.enter_context(patch.multiple(game, **mocks))
                    stack.enter_context(patch.object(game.time, 'sleep'))
                    result = game.collect_station_if_complete(station, ensure_window=False)
                    self.assertEqual(result['collected'], not full)
                    if full:
                        self.assertEqual(result['reason'], 'warehouse_full')
                    self.assertEqual(game._load_production_state()['saleBatches'], {})

    def test_full_discovered_in_production_pass_does_not_block_other_stations(self):
        with patch.multiple(game,
            ensure_game_window_front=Mock(return_value={'success': True}),
            check_game_safe_for_automation=Mock(return_value={'safe': True}),
            produce_station_item=Mock(side_effect=[{'success': False, 'reason': 'warehouse_full'}, {'success': True}]),
            _ensure_teqinchu_overview=Mock(return_value=({'success': True}, [])),
            take_screenshot=Mock(return_value='final.png')) as mocks, patch.object(game.time, 'sleep'):
            result = game.produce_station_items({'tech_center': 'a', 'workbench': 'b'})
        self.assertEqual(result['produced'], ['workbench'])
        self.assertEqual(result['warehouseFull'], ['tech_center'])


if __name__ == '__main__':
    unittest.main()
