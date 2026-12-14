import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

from PIL import Image

from scripts import round_runtime
from scripts.games import delta_force as game
from tests.consensus_fixtures import VERIFIED_SAFE


def row(text, y=300):
    return {'text': text, 'score': 1, 'box': {'left': 190, 'right': 500, 'x': 345, 'y': y}}


class RecipeScanTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(game, 'take_screenshot', return_value='frame.png'))
        stack.enter_context(patch.object(game, '_load_screenshot', return_value=Image.new('RGB', (1920, 1080))))
        stack.enter_context(patch.object(game.time, 'sleep'))
        self.scroll = stack.enter_context(patch.object(game, 'scroll', return_value=True))
        self.click = stack.enter_context(patch.object(game, 'click', return_value=True))
        self.ocr = stack.enter_context(patch.object(game, 'read_rapidocr_items'))

    def test_recipe_after_old_ninth_page_is_reached_with_overlapping_scrolls(self):
        self.ocr.side_effect = [{'items': [row('配方' + str(i))]} for i in range(12)] + [
            {'items': [row('OLIGHT WARRIOR 3S战术手电')]}]
        result = game.click_item_by_ocr_text('OLIGHT WARRIOR 3S战术手电', recipe_scan={})
        self.assertTrue(result.get('clicked'))
        self.assertEqual(len(result['attempts']), 13)
        self.assertTrue(all(abs(c.kwargs['wheel_delta']) <= 600 for c in self.scroll.call_args_list[1:]))

    def test_page_limit_is_incomplete_without_claiming_absence(self):
        self.ocr.side_effect = [{'items': [row('A')]}, {'items': [row('B')]}]
        result = game.click_item_by_ocr_text('missing', max_scrolls=1, recipe_scan={})
        self.assertEqual(result['reason'], 'recipe_scan_incomplete')
        self.click.assert_not_called()

    def test_bottom_uses_only_recipe_rows_despite_changing_header(self):
        self.ocr.side_effect = [{'items': [row('B'), row('UID-' + str(i), y=14),
            {'text': str(i), 'score': 1, 'box': {'x': 546, 'y': 400}}]} for i in range(2)]
        result = game.click_item_by_ocr_text('missing', recipe_scan={})
        self.assertEqual(result['reason'], 'recipe_not_found')
        self.assertTrue(result['bottomDetected'])
        self.assertEqual(self.ocr.call_count, 2)

    def test_empty_recipe_ocr_never_proves_bottom(self):
        self.ocr.return_value = {'items': []}
        result = game.click_item_by_ocr_text('missing', max_scrolls=1, recipe_scan={})
        self.assertEqual(result['reason'], 'recipe_scan_incomplete')

    def test_fallback_uses_discovered_page_but_rechecks_current_pixels(self):
        cache = {}
        self.ocr.side_effect = [{'items': [row('B')]}, {'items': [row('C')]},
                                {'items': [row('C')]}, {'items': [row('B', y=350)]}]
        first = game.click_item_by_ocr_text('missing', recipe_scan=cache)
        second = game.click_item_by_ocr_text('B', recipe_scan=cache)
        self.assertEqual(first['reason'], 'recipe_not_found')
        self.assertTrue(second['clicked'])
        self.assertEqual(cache['matches']['b']['page'], 0)
        self.click.assert_called_once_with(345, 350, game.WINDOW_TITLE, background=False)
        self.assertEqual(self.ocr.call_count, 4)

    def test_scanning_stops_at_transaction_cutoff_inside_loop(self):
        self.ocr.return_value = {'items': [row('B')]}
        with patch.object(round_runtime, 'require_transaction', side_effect=[None, None,
                round_runtime.RoundTimeout('240 seconds')]):
            with self.assertRaises(round_runtime.RoundTimeout):
                game.click_item_by_ocr_text('missing', recipe_scan={})
        self.click.assert_not_called()


class StationCandidateTests(unittest.TestCase):
    def test_fallback_enters_station_once_and_still_verifies_detail_title(self):
        with patch.multiple(game,
            ensure_game_window_front=Mock(return_value={'success': True}),
            check_game_safe_for_automation=Mock(return_value={'safe': True}),
            _station_has_active_production=Mock(return_value=(False, None)),
            evaluate_production_item=Mock(return_value={'profitKnown': True, 'expectedProfit': 100}),
            ensure_manufacturing=Mock(return_value=VERIFIED_SAFE),
            _ensure_teqinchu_overview=Mock(return_value=({'success': True}, [])),
            check_station_state=Mock(return_value={'state': 'idle'}),
            click_station_idle_slot=Mock(return_value={'clicked': True}),
            click_item_by_ocr_text=Mock(side_effect=[{'clicked': False, 'reason': 'recipe_not_found'},
                                                   {'clicked': True}]),
            take_screenshot=Mock(return_value='frame.png'),
            _load_screenshot=Mock(return_value=Image.new('RGB', (1920, 1080))),
            read_rapidocr_items=Mock(return_value={'items': [{'text': '错误详情名称'}]}),
            prepare_materials_if_needed=Mock(), record_production=Mock(),
        ), patch.object(game.time, 'sleep'):
            result = game.produce_station_items({'tech_center': ['missing', 'B']})
            game.click_station_idle_slot.assert_called_once_with('tech_center', background=False)
            game.prepare_materials_if_needed.assert_not_called()
        self.assertEqual(result['skippedReasons']['tech_center'], 'selected_item_mismatch')
