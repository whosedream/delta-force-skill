from tests.consensus_fixtures import VERIFIED_SAFE, TEST_UID
import unittest
from unittest.mock import Mock, patch

from PIL import Image

import production
from scripts.games import delta_force as game
from scripts import desktop_runtime as desktop
from pathlib import Path


class RoundSpeedTests(unittest.TestCase):
    def test_manufacturing_ocr_excludes_right_buildings_and_preserves_origin(self):
        with patch.multiple(game,
            take_screenshot=Mock(return_value='frame.png'),
            _load_screenshot=Mock(return_value=Image.new('RGB', (1920, 1080))),
            read_rapidocr_items=Mock(return_value={'items': []}),
            _find_station_anchor=Mock(return_value={'x': 583, 'y': 617})):
            game.check_teqinchu_overview()
            self.assertEqual(game.read_rapidocr_items.call_args.args[0].size, (864, 1080))

    def test_collection_click_scales_into_lower_station_item_card(self):
        image = Image.new('RGB', (1920, 1080))
        overview = {'success': True, 'screenshotPath': 'overview.png', 'ocr': {'items': []}}
        with patch.multiple(game,
            _load_production_state=Mock(return_value={'stations': {}}),
            _load_screenshot=Mock(return_value=image),
            check_teqinchu_overview=Mock(return_value=overview),
            check_station_complete=Mock(return_value={'stationButton': {'x': 583, 'y': 617},
                'complete': True, 'screenshotPath': 'overview.png'}),
            _station_due_for_collect=Mock(return_value=(True, None)),
            click_collect_button_if_visible=Mock(return_value={'clicked': False}),
            check_teqinchu_idle_slot=Mock(return_value={'success': True}),
            _record_collected_production=Mock(), click=Mock(return_value=True)), patch.object(game.time, 'sleep'):
            self.assertTrue(game.collect_station_if_complete('armor_bench', ensure_window=False)['collected'])
            game.click.assert_called_once_with(583, 767, game.WINDOW_TITLE, background=False)

    def test_known_promotion_transition_does_not_add_three_second_wait(self):
        with patch.object(desktop, 'settings', return_value={'wait_seconds': 60}), \
             patch.object(desktop, 'validate_paths', return_value=(Path('launcher.exe'), Path('game.exe'))), \
             patch.object(desktop, 'assert_input_allowed'), \
             patch('scripts.window.get_window_info', return_value={'hwnd': 1}), \
             patch('scripts.window.activate_window', return_value=True), \
             patch('scripts.games.wegame_delta_force._visible_windows', return_value=[]), \
             patch.object(desktop, 'check_game_size'), \
             patch.object(game, 'enter_game_by_tab_prompt', side_effect=[
                 {'success': False, 'reason': 'promotion_dismissed'}, {'success': True}]), \
             patch.object(desktop.time, 'sleep') as sleep:
            result = desktop.ensure_game()
        self.assertLessEqual(sum(call.args[0] for call in sleep.call_args_list), .5)
        self.assertIn('windowToLobby', result['timingsSeconds'])

    def test_collection_from_verified_overview_skips_detail_button_probe(self):
        overview = {'success': True, 'screenshotPath': 'overview.png', 'ocr': {'items': []}}
        with patch.multiple(game,
            _load_production_state=Mock(return_value={'stations': {}}),
            check_teqinchu_overview=Mock(return_value=overview),
            check_station_complete=Mock(return_value={'stationButton': {'x': 150, 'y': 200}, 'complete': False}),
            _station_due_for_collect=Mock(return_value=(False, None)),
            click_collect_button_if_visible=Mock(return_value={'clicked': False})):
            result = game.collect_station_if_complete('workbench', ensure_window=False)
            game.click_collect_button_if_visible.assert_not_called()
            game.check_station_complete.assert_called_once_with(
                'workbench', screenshot_path='overview.png', ocr=overview['ocr'])
        self.assertFalse(result['collected'])

    def test_snapshot_idle_check_uses_observed_pixels_without_new_capture_or_ocr(self):
        image = Image.new('RGB', (1920, 1080))
        ocr = {'items': [{'text': '空闲中', 'box': {'x': 150, 'y': 400}}]}
        with patch.object(game, '_load_screenshot', return_value=image), \
             patch.object(game, 'take_screenshot') as capture, \
             patch.object(game, 'read_rapidocr_items') as read, \
             patch.object(game, '_find_station_anchor', return_value={'x': 150, 'y': 200, 'width': 100, 'height': 30}):
            self.assertTrue(game.check_teqinchu_idle_slot('workbench', screenshot_path='same.png', ocr=ocr)['success'])
        capture.assert_not_called()
        read.assert_not_called()

    def test_all_stations_skipped_collection_never_touches_game(self):
        with patch.object(game, 'ensure_game_window_front') as focus, \
             patch.object(game, 'check_game_safe_for_automation') as safe, \
             patch.object(game, 'take_screenshot') as capture:
            result = game.collect_completed_stations(skip_stations=tuple(game.STATIONS))
        self.assertEqual(result['collected'], [])
        self.assertEqual(result['skipped'], list(game.STATIONS))
        focus.assert_not_called()
        safe.assert_not_called()
        capture.assert_not_called()

    def test_unchanged_round_does_not_rescan_final_overview(self):
        before = {'updatedStations': [{'station': s, 'remainingSeconds': 7200} for s in game.STATIONS]}
        with patch('scripts.window.get_window_info', return_value={'hwnd': 1}), \
             patch.object(production, 'load_config', return_value={}), \
             patch.multiple(game,
                check_game_safe_for_automation=Mock(return_value={'safe': True}),
                ensure_manufacturing=Mock(return_value=VERIFIED_SAFE), _save_production_state=Mock(),
                sync_overview_remaining_times=Mock(return_value=before),
                collect_completed_stations=Mock(return_value={'collected': []}),
                compute_next_action=Mock(return_value={})):
            result = production.run_round({'selected': []})
            game.sync_overview_remaining_times.assert_called_once()
            self.assertIs(result['synced'], before)

    def test_changed_round_refreshes_final_overview(self):
        with patch('scripts.window.get_window_info', return_value={'hwnd': 1}), \
             patch.object(production, 'load_config', return_value={}), \
             patch.multiple(game,
                check_game_safe_for_automation=Mock(return_value={'safe': True}),
                ensure_manufacturing=Mock(return_value=VERIFIED_SAFE), _save_production_state=Mock(),
                sync_overview_remaining_times=Mock(return_value={}),
                collect_completed_stations=Mock(return_value={'collected': ['workbench']}),
                compute_next_action=Mock(return_value={})):
            production.run_round({'selected': []})
            self.assertEqual(game.sync_overview_remaining_times.call_count, 2)

    def test_overview_exposes_ocr_for_immediate_same_frame_checks(self):
        ocr = {'items': []}
        with patch.object(game, '_load_screenshot', return_value=Image.new('RGB', (1920, 1080))), \
             patch.object(game, '_find_station_anchor', return_value={'x': 100, 'y': 100}):
            result = game.check_teqinchu_overview(screenshot_path='same.png', ocr=ocr)
        self.assertIs(result['ocr'], ocr)

    def test_collection_card_matches_reuses_overview_ocr_before_crop_fallback(self):
        image = Image.new('RGB', (1920, 1080))
        station = {'x': 239, 'y': 266}
        ocr = {'items': [{'text': '多用途战术增高架', 'box': {'x': 209, 'y': 357}}]}
        with patch.object(game, 'read_rapidocr_items', side_effect=AssertionError('must reuse overview ocr')):
            self.assertTrue(game._collection_card_matches(image, station, '多用途战术增高架', ocr))
        with patch.object(game, 'read_rapidocr_items', return_value={'items': [{'text': '多用途战术增高架'}]}) as read:
            self.assertTrue(game._collection_card_matches(image, station, '多用途战术增高架', {'items': []}))
        read.assert_called_once()

    def test_reward_overlay_collect_reuses_post_click_and_post_space_frames(self):
        image = Image.new('RGB', (1920, 1080))
        ov_before = {
            'success': True, 'cnuid': TEST_UID, 'screenshotPath': 'ov0.png',
            'stationLevels': {'tech_center': 1},
            'ocr': {'items': [{'text': '技术中心', 'box': {'x': 239, 'y': 266}},
                              {'text': '多用途战术增高架', 'box': {'x': 209, 'y': 357}}]},
        }
        ov_after = {
            'success': True, 'cnuid': TEST_UID, 'screenshotPath': 'post_space.png',
            'stationLevels': {'tech_center': 1},
            'ocr': {'items': [{'text': '技术中心', 'box': {'x': 239, 'y': 266}},
                              {'text': '空闲中', 'box': {'x': 280, 'y': 448}}]},
        }
        reward_ocr = {'items': [
            {'text': '获得奖励', 'box': {'x': 958, 'y': 251}},
            {'text': '继续', 'box': {'x': 976, 'y': 1032}},
        ]}
        with game.production_account(TEST_UID), patch.multiple(game,
            _load_production_state=Mock(return_value={'stations': {'tech_center': {
                'itemName': '多用途战术增高架', 'outputQuantity': 1}}}),
            _load_screenshot=Mock(return_value=image),
            check_teqinchu_overview=Mock(return_value=ov_after),
            check_station_complete=Mock(return_value={'stationButton': {'x': 239, 'y': 266},
                'complete': True, 'screenshotPath': 'ov0.png'}),
            _station_due_for_collect=Mock(return_value=(True, {})),
            click=Mock(return_value=True),
            click_collect_button_if_visible=Mock(return_value={
                'clicked': False, 'reason': 'collection_title_not_verified', 'screenshotPath': 'post_click.png'}),
            read_rapidocr_items=Mock(return_value=reward_ocr),
            dismiss_possible_reward_overlay=Mock(return_value={'pressed': True, 'screenshotPath': 'post_space.png'}),
            check_teqinchu_idle_slot=Mock(return_value={'success': True, 'screenshotPath': 'post_space.png'}),
            _record_collected_production=Mock(),
        ), patch.object(game.time, 'sleep'):
            res = game.collect_station_if_complete('tech_center', ensure_window=False, overview=ov_before)
            self.assertTrue(res['collected'])
            self.assertIs(res['postOverview'], ov_after)
            # Only one full OCR on post_click.png (reused for reward detection), never duplicated.
            game.read_rapidocr_items.assert_called_once()
            # Post-space screenshot passed directly to check_teqinchu_overview without extra capture.
            game.check_teqinchu_overview.assert_called_once_with(screenshot_path='post_space.png')
            # Idle check only ran once on post_space.png using ov_after['ocr'] (not on reward overlay).
            game.check_teqinchu_idle_slot.assert_called_once_with(
                station_name='tech_center', screenshot_path='post_space.png', ocr=ov_after['ocr'])
            game._record_collected_production.assert_called_once_with('tech_center', identity_verified=True)

    def test_collect_and_produce_handoff_verified_overview_without_recapture(self):
        ov = {
            'success': True, 'cnuid': TEST_UID, 'screenshotPath': 'ov.png',
            'stationLevels': dict.fromkeys(game.STATIONS, 1),
            'ocr': {'items': [{'text': '技术中心', 'box': {'x': 239, 'y': 266}}]},
        }
        with patch.multiple(game,
            ensure_game_window_front=Mock(side_effect=AssertionError('must reuse verified overview')),
            check_game_safe_for_automation=Mock(side_effect=AssertionError('must reuse verified overview')),
            ensure_manufacturing=Mock(side_effect=AssertionError('first station must reuse handed-off overview')),
            _station_has_active_production=Mock(return_value=(False, None)),
            evaluate_production_item=Mock(return_value={'profitKnown': True, 'expectedProfit': 100}),
            check_station_state=Mock(return_value={'state': 'idle'}),
            click_station_idle_slot=Mock(return_value={'clicked': True}),
            click_item_by_ocr_text=Mock(return_value={'clicked': False, 'reason': 'recipe_not_found'}),
            take_screenshot=Mock(return_value='after.png'),
            _ensure_teqinchu_overview=Mock(return_value=({'success': True, 'screenshotPath': 'end.png'}, [])),
            record_collection=Mock(),
        ), patch.object(game.time, 'sleep'):
            coll = game.collect_completed_stations(skip_stations=tuple(game.STATIONS), overview=ov)
            self.assertIs(coll['postOverview'], ov)
            prod = game.produce_station_items({'workbench': ['missing']}, overview=coll['postOverview'])
            self.assertEqual(prod['skippedReasons']['workbench'], 'recipe_not_found')
            game.click_station_idle_slot.assert_called_once_with('workbench', background=False, overview=ov)
            self.assertEqual(game.click_item_by_ocr_text.call_args.kwargs['recipe_scan']['stationLevel'], 1)

    def test_collection_post_click_reuses_full_ocr_without_narrow_title_crop(self):
        image = Image.new('RGB', (1920, 1080))
        ov_before = {
            'success': True, 'cnuid': TEST_UID, 'screenshotPath': 'ov0.png',
            'stationLevels': {'armor_bench': 1},
            'ocr': {'items': [{'text': '防具台', 'box': {'x': 583, 'y': 617}},
                              {'text': 'GIR野战胸挂', 'box': {'x': 580, 'y': 709}}]},
        }
        ov_after = {
            'success': True, 'cnuid': TEST_UID, 'screenshotPath': 'post_space.png',
            'stationLevels': {'armor_bench': 1},
            'ocr': {'items': [{'text': '防具台', 'box': {'x': 583, 'y': 617}},
                              {'text': '空闲中', 'box': {'x': 633, 'y': 799}}]},
        }
        reward_ocr = {'items': [
            {'text': '获得奖励', 'box': {'x': 958, 'y': 251}},
            {'text': '继续', 'box': {'x': 976, 'y': 1032}},
        ]}
        with game.production_account(TEST_UID), patch.multiple(game,
            _load_production_state=Mock(return_value={'stations': {'armor_bench': {
                'itemName': 'GIR野战胸挂', 'outputQuantity': 1}}}),
            take_screenshot=Mock(return_value='post_click.png'),
            _load_screenshot=Mock(return_value=image),
            check_teqinchu_overview=Mock(return_value=ov_after),
            check_station_complete=Mock(return_value={'stationButton': {'x': 583, 'y': 617},
                'complete': True, 'screenshotPath': 'ov0.png'}),
            _station_due_for_collect=Mock(return_value=(True, {})),
            click=Mock(return_value=True),
            read_rapidocr_items=Mock(return_value=reward_ocr),
            dismiss_possible_reward_overlay=Mock(return_value={'pressed': True, 'screenshotPath': 'post_space.png'}),
            check_teqinchu_idle_slot=Mock(return_value={'success': True, 'screenshotPath': 'post_space.png'}),
            _record_collected_production=Mock(),
        ), patch.object(game.time, 'sleep'):
            res = game.collect_station_if_complete('armor_bench', ensure_window=False, overview=ov_before)
            self.assertTrue(res['collected'])
            # Real click_collect_button_if_visible ran full 1920x1080 OCR ONCE and collect_station reused it.
            game.read_rapidocr_items.assert_called_once()
            self.assertEqual(game.read_rapidocr_items.call_args.args[0].size, (1920, 1080))

    def test_dml_pads_3x_startup_crops_to_warm_overview_shape(self):
        from scripts import rapidocr_reader
        seen_shapes = []
        class FakeOut:
            txts = ['Tab', '开始游戏']
            scores = [0.99, 0.99]
            boxes = [[[10, 10], [50, 10], [50, 30], [10, 30]], [[60, 10], [140, 10], [140, 30], [60, 30]]]
        def fake_engine(arr, use_cls=False):
            seen_shapes.append((arr.shape[1], arr.shape[0]))
            return FakeOut()
        with patch.object(rapidocr_reader, '_get_engine', return_value=fake_engine), \
             patch.object(rapidocr_reader, '_dml_active', True):
            rapidocr_reader.read_rapidocr_items(Image.new('RGB', (864, 291)))
            rapidocr_reader.read_rapidocr_items(Image.new('RGB', (864, 228)))
            rapidocr_reader.read_rapidocr_items(Image.new('RGB', (400, 120)))
        self.assertEqual(seen_shapes, [(864, 1080), (864, 1080), (400, 120)])
        seen_shapes.clear()
        with patch.object(rapidocr_reader, '_get_engine', return_value=fake_engine), \
             patch.object(rapidocr_reader, '_dml_active', False):
            rapidocr_reader.read_rapidocr_items(Image.new('RGB', (864, 291)))
        self.assertEqual(seen_shapes, [(864, 291)])

    def test_safe_check_reuses_lobby_entry_teqinchu_box_without_redundant_ocr(self):
        lobby_entry = {
            'success': True,
            'lobbyOcrItems': [
                {'text': '开始游戏', 'box': {'x': 191, 'y': 55}},
                {'text': '特勤处', 'box': {'x': 838, 'y': 55}},
            ],
            'lobbyImageSize': [1920, 1080],
        }
        ov_after = {'success': True, 'cnuid': TEST_UID, 'screenshotPath': 'ov.png'}
        with patch.multiple(game,
            check_teqinchu_overview=Mock(side_effect=[{'success': False, 'screenshotPath': 'base.png', 'ocr': {}}, ov_after]),
            check_teqinchu_idle_slot=Mock(return_value={'success': False}),
            enter_game_by_tab_prompt=Mock(return_value=lobby_entry),
            detect_text_by_ocr=Mock(side_effect=AssertionError('must reuse lobbyOcrItems')),
            click_text_by_ocr=Mock(side_effect=AssertionError('must click lobbyOcrItems box directly')),
            click=Mock(return_value=True),
        ), patch.object(game.time, 'sleep'):
            res = game.check_game_safe_for_automation()
            game.click.assert_called_once_with(838, 55, game.WINDOW_TITLE)
        self.assertTrue(res['safe'])
