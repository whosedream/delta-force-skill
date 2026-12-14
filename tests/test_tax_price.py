import unittest
from unittest.mock import patch
from PIL import Image
from scripts import rapidocr_reader as reader


class TaxPriceTests(unittest.TestCase):
    def test_tax_price_uses_label_row_instead_of_first_number(self):
        items = [{'text': text, 'score': 1, 'box': {'x': x, 'y': y, 'height': 20}}
                 for text, x, y in [('参考价格', 50, 20), ('480', 250, 20),
                                    ('参考价格税后价', 70, 60), ('416', 250, 60),
                                    ('仓库数量', 50, 100), ('420', 250, 100)]]
        with patch.object(reader, 'read_rapidocr_items', return_value={'items': items}):
            result = reader.read_rapidocr_value(Image.new('RGB', (1920, 1080)), 'delta-force', 'tax_after_price')
        self.assertEqual(result['value'], 416)

    def test_unreadable_tax_label_does_not_accept_reference_price(self):
        with patch.object(reader, 'read_rapidocr_items', return_value={'items': [
                {'text': '480', 'score': 1, 'box': {'x': 250, 'y': 20, 'height': 20}}]}):
            result = reader.read_rapidocr_value(Image.new('RGB', (1920, 1080)), 'delta-force', 'tax_after_price')
        self.assertFalse(result['success'])
