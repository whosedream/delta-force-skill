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
