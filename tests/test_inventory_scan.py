import unittest
from unittest.mock import patch
from PIL import Image
from scripts.games import delta_force as game

from scripts.auto_trade import InventoryScan


class InventoryScanTests(unittest.TestCase):
    def test_recipe_hint_skips_repeated_ocr_but_rechecks_name(self):
        image = Image.new('RGB', (1920, 1080))
        cache = {'matches': {'配方b': {'page': 2, 'x': 240, 'y': 480, 'text': '配方B'}}}
        items = [{'text': '配方B', 'score': 1, 'box': {'x': 250, 'y': 500}}]
        with patch.object(game, 'take_screenshot', return_value='frame.png'), \
             patch.object(game, '_load_screenshot', return_value=image), \
             patch.object(game, 'read_rapidocr_items', return_value={'items': items}) as ocr, \
             patch.object(game, 'scroll', return_value=True) as scroll, \
             patch.object(game, 'click', return_value=True) as click, patch.object(game.time, 'sleep'):
            result = game.click_item_by_ocr_text('配方B', recipe_scan=cache)
        self.assertTrue(result['clicked'])
        self.assertEqual(ocr.call_count, 1)
        self.assertEqual(ocr.call_args.args[0].size, (672, 1080))
        click.assert_called_once_with(250, 500, game.WINDOW_TITLE, background=False)
        self.assertEqual([c.kwargs['wheel_delta'] for c in scroll.call_args_list], [12000, -600, -600])

    def test_reuses_known_page_for_next_batch(self):
        scan = InventoryScan()
        scan.remember(0, (10, 20), [{'text': 'M14射手步枪'}])
        scan.remember(1, (5, 15), [{'text': 'M2肌肉注射剂'}])
        self.assertEqual(scan.locate('M2肌肉注射剂'), 1)
        self.assertEqual(scan.locate('M14射手步枪'), 0)

    def test_absence_only_final_after_complete_scan(self):
        scan = InventoryScan()
        scan.remember(0, (10, 20), [{'text': '无关物品'}])
        self.assertIsNone(scan.locate('QJB201轻机枪'))
        self.assertFalse(scan.complete)
        scan.complete = True
        self.assertIsNone(scan.locate('QJB201轻机枪'))
        scan.invalidate()
        self.assertFalse(scan.complete)
        self.assertEqual(scan.pages, {})

    def test_truncated_names_and_ammo_calibre_are_only_candidates(self):
        scan = InventoryScan()
        scan.remember(2, (20, 40), [{'text': 'GN久战重型…'}, {'text': '.45'}])
        self.assertEqual(scan.locate('GN久战重型夜视头盔'), 2)
        self.assertEqual(scan.locate('.45 ACP FMJ'), 2)

    def test_truncated_suffix_abbreviation_and_metric_ammo_locate_and_reject_noise(self):
        from scripts import auto_trade

        scan = InventoryScan()
        scan.remember(0, (10, 20), [
            {'text': '战斗兴奋剂', 'box': {'x': 35, 'y': 118, 'width': 60}},
            {'text': '多用途增高', 'box': {'x': 547, 'y': 245, 'width': 60}},
            {'text': '4.6×30', 'box': {'x': 155, 'y': 694, 'width': 49}},
            {'text': 'Subsonic,', 'box': {'x': 162, 'y': 706, 'width': 60}},
            {'text': '7.62×39', 'box': {'x': 160, 'y': 182, 'width': 53}},
            {'text': 'PS', 'box': {'x': 145, 'y': 194, 'width': 20}},
            {'text': '战斗兴奋剂 GN 久战重型夜视头盔', 'box': {'x': 413, 'y': 310, 'width': 177}},
            {'text': '60', 'box': {'x': 185, 'y': 356, 'width': 20}},
        ])
        self.assertEqual(scan.locate('OE2战斗兴奋剂'), 0)
        self.assertEqual(scan.locate('多用途战术增高架'), 0)
        self.assertEqual(scan.locate('4.6x30mm Subsonic SX'), 0)
        self.assertEqual(scan.locate('7.62x39mm PS'), 0)
        self.assertEqual(scan.locate('GN 久战重型夜视头盔'), 0)
        self.assertIsNone(scan.locate('全景红点瞄准镜'))
        self.assertIsNone(scan.locate('GIR野战胸挂'))

        # Two-line metric ammo matcher must pair calibre + variant and reject wrong variants.
        inv_items = scan.pages[0]['items']
        self.assertTrue(auto_trade._ammo_two_line_match('4.6x30mm Subsonic SX', inv_items[2], inv_items, 64.9))
        self.assertFalse(auto_trade._ammo_two_line_match('4.6x30mm FMJ SX', inv_items[2], inv_items, 64.9))
        self.assertTrue(auto_trade._ammo_two_line_match('7.62x39mm PS', inv_items[4], inv_items, 64.9))
        self.assertFalse(auto_trade._ammo_two_line_match('7.62x39mm BP', inv_items[4], inv_items, 64.9))
        self.assertTrue(auto_trade._merged_line_may_match('OE2战斗兴奋剂', '战斗兴奋剂 GN 久战重型夜视头盔'))
        self.assertIsNone(auto_trade._caption_match_rank('4.6x30mm Subsonic SX', '60'))

    def test_ambiguous_truncated_tiles_escape_mismatch_and_select_exact_modal_match(self):
        from scripts import auto_trade

        image = Image.new('RGB', (1920, 1080))
        overview = [{'text': '请选择要上架的道具'}, {'text': '上架数量1/9'}]
        # Two tiles both show truncated caption '战斗兴奋剂'; first opens O3 (wrong), second opens OE2 (exact match).
        page_items = [
            {'text': '战斗兴奋剂', 'box': {'x': 35, 'y': 118, 'width': 60}},
            {'text': '战斗兴奋剂', 'box': {'x': 357, 'y': 694, 'width': 65}},
        ]
        wrong_quote = {'itemTitle': 'O3战斗兴奋剂', 'currentQuantity': 1, 'maxQuantity': 1, 'expectedIncome': 12000}
        right_quote = {'itemTitle': 'OE2战斗兴奋剂', 'currentQuantity': 1, 'maxQuantity': 1, 'expectedIncome': 28000}
        with patch.object(auto_trade, 'open_sale_overview', return_value=(image, overview, 'overview.png')), \
             patch.object(auto_trade, 'inventory_scroll_position', return_value=(0, 10)), \
             patch.object(game, 'take_screenshot', return_value='frame.png'), \
             patch.object(game, '_load_screenshot', return_value=image), \
             patch.object(game, 'read_rapidocr_items', return_value={'items': page_items}), \
             patch.object(game, 'scroll', return_value=True), \
             patch.object(game, '_click_client_point', return_value=True) as click, \
             patch.object(game, 'press_key', return_value=True) as key, \
             patch.object(game, 'read_market_sale_detail_state', side_effect=[wrong_quote, right_quote]), \
             patch.object(auto_trade.time, 'sleep'):
            result = auto_trade.open_sale_dialog('OE2战斗兴奋剂', 1)
        self.assertEqual(result['itemTitle'], 'OE2战斗兴奋剂')
        self.assertEqual(click.call_count, 2)
        key.assert_called_once_with('esc')

    def test_truncated_tiles_never_list_when_all_modal_titles_mismatch(self):
        from scripts import auto_trade

        image = Image.new('RGB', (1920, 1080))
        overview = [{'text': '请选择要上架的道具'}, {'text': '上架数量1/9'}]
        page_items = [
            {'text': '多用途增高', 'box': {'x': 547, 'y': 245, 'width': 60}},
        ]
        wrong_quote = {'itemTitle': '其他战术增高架', 'currentQuantity': 1, 'maxQuantity': 1, 'expectedIncome': 5000}
        with patch.object(auto_trade, 'open_sale_overview', return_value=(image, overview, 'overview.png')), \
             patch.object(auto_trade, 'inventory_scroll_position', return_value=(0, 10)), \
             patch.object(game, 'take_screenshot', return_value='frame.png'), \
             patch.object(game, '_load_screenshot', return_value=image), \
             patch.object(game, 'read_rapidocr_items', return_value={'items': page_items}), \
             patch.object(game, 'scroll', return_value=True), \
             patch.object(game, '_click_client_point', return_value=True) as click, \
             patch.object(game, 'press_key', return_value=True) as key, \
             patch.object(game, 'read_market_sale_detail_state', return_value=wrong_quote), \
             patch.object(auto_trade.time, 'sleep'):
            with self.assertRaisesRegex(auto_trade.InventorySelectionError, '完整名称不一致'):
                auto_trade.open_sale_dialog('多用途战术增高架', 1)
        self.assertEqual(click.call_count, 1)
        key.assert_called_once_with('esc')


if __name__ == '__main__':
    unittest.main()
