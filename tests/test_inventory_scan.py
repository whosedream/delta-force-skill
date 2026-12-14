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


if __name__ == '__main__':
    unittest.main()
