import unittest
from datetime import datetime, timedelta

from scripts import daily_strategy as strategy
from scripts.price_trends import CHINA


class DailyStrategyTests(unittest.TestCase):
    def test_gross_quote_below_legacy_net_floor_cannot_trigger_sale_visit(self):
        self.batch.pop('fullMaterialCost')
        self.curve.update(current=99, sell=True)
        self.assertFalse(strategy.sale_rule(self.batch, self.curve, self.now)['eligible'])

    def test_held_batch_gross_value_must_exceed_complete_cost(self):
        for price, expected in ((59, False), (60, False), (61, True)):
            self.curve['current'] = price
            self.assertEqual(strategy.sale_rule(self.batch, self.curve, self.now)['eligible'], expected)

    def setUp(self):
        self.now = datetime(2026, 10, 18, 12, tzinfo=CHINA)
        self.batch = {'quantity': 10, 'expectedRevenue': 1000, 'fullMaterialCost': 600,
                      'collectedAt': '2026-10-17T12:00:00', 'itemName': '成品'}
        self.curve = {'current': 110, 'median': 100, 'sellFloor': 120, 'sell': False}

    def test_after_24_hours_uses_full_cost_and_strict_positive_margin(self):
        rule = strategy.sale_rule(self.batch, self.curve, self.now)
        self.assertEqual(rule, {'eligible': True, 'minimumNetUnitPrice': 1, 'fullMaterialCost': 600, 'grossFloor': None,
                                'reason': 'held_24h'})

    def test_before_24_hours_requires_high_price_and_original_floor(self):
        rule = strategy.sale_rule(self.batch, self.curve, self.now - timedelta(seconds=1))
        self.assertFalse(rule['eligible'])
        self.curve.update(current=120, sell=True)
        rule = strategy.sale_rule(self.batch, self.curve, self.now - timedelta(seconds=1))
        self.assertTrue(rule['eligible'])
        self.assertEqual(rule['minimumNetUnitPrice'], 100)
        self.assertEqual(rule['grossFloor'], 120)

    def test_legacy_batch_never_uses_purchase_spend_as_full_cost(self):
        self.batch.pop('fullMaterialCost')
        self.batch['estimatedCost'] = 1
        self.curve.update(current=130, sell=True)
        rule = strategy.sale_rule(self.batch, self.curve, self.now)
        self.assertEqual(rule['minimumNetUnitPrice'], 100)
        self.assertEqual(rule['reason'], 'legacy_cost_missing')

    def test_rank_suppresses_price_spike_and_retains_alternatives(self):
        def item(name, price, revenue, cost, hours):
            return {'station': 'workbench', 'itemName': name, 'marketUnitPrice': price,
                    'economics': {'expectedRevenue': revenue, 'estimatedCost': cost,
                                  'durationSeconds': hours * 3600}, 'materials': []}
        a = item('暴涨', 200, 180, 80, 1)
        b = item('稳定', 100, 90, 40, 1)
        plan = {'selected': [{**a, 'alternatives': [b]}], 'skipped': []}
        curves = {'暴涨': {'median': 100, 'current': 200}, '稳定': {'median': 100, 'current': 100}}
        ranked = strategy.rank_plan(plan, curves)
        self.assertEqual(ranked['selected'][0]['itemName'], '稳定')
        self.assertEqual(ranked['selected'][0]['alternatives'][0]['conservativeHourProfit'], 10)

    def test_partial_inventory_cost_is_not_zero(self):
        materials = [{'itemName': '材料A', 'count': 4, 'perPrice': 100},
                     {'itemName': '材料B', 'count': 2, 'perPrice': 50}]
        self.assertEqual(strategy.full_cost(materials, {'材料A': 2}, 240), 540)
        self.assertEqual(strategy.full_cost(materials, {}, 0), 500)
        with self.assertRaises(ValueError):
            strategy.full_cost(materials, {'材料A': 5}, 240)

    def test_missing_curve_is_reported_not_assumed_profitable(self):
        item = {'station': 'workbench', 'itemName': '成品'}
        result = strategy.rank_plan({'selected': [item], 'skipped': []}, {})
        self.assertEqual(result['selected'], [])
        self.assertEqual(result['skipped'][0]['reason'], 'history_unavailable')

    def test_fill_rows_require_complete_names_quantities_and_matching_sum(self):
        def word(text, x, y):
            return {'text': text, 'box': {'x': x, 'y': y, 'height': 20}}
        words = [word('材料A * 2', 100, 50), word('单价 120', 800, 50),
                 word('总价 240', 800, 80), word('材料B', 100, 150), word('60', 800, 150)]
        materials = [{'itemName': '材料A', 'count': 4, 'perPrice': 100},
                     {'itemName': '材料B', 'count': 1, 'perPrice': 50}]
        self.assertEqual(strategy.parse_fill_rows(words, materials, 300, 1000), {'材料A': 2, '材料B': 1})
        with self.assertRaises(ValueError):
            strategy.parse_fill_rows(words, materials, 301, 1000)
        words[0]['text'] = '材料A * ?'
        with self.assertRaises(ValueError):
            strategy.parse_fill_rows(words, materials, 300, 1000)

    def test_fill_pages_merge_four_material_scroll_and_reject_inconsistent_overlap(self):
        def word(text, x, y):
            return {'text': text, 'box': {'x': x, 'y': y, 'height': 20}}
        materials = [
            {'itemName': '调料套组', 'count': 1, 'perPrice': 6779},
            {'itemName': '防弹陶瓷', 'count': 1, 'perPrice': 36603},
            {'itemName': '角磨机', 'count': 1, 'perPrice': 3901},
            {'itemName': '原木木板', 'count': 1, 'perPrice': 4025},
        ]
        page1 = [
            word('调料套组', 180, 158), word('6,779', 800, 171),
            word('防弹陶瓷', 180, 286), word('36,603', 800, 298),
            word('角磨机', 180, 414), word('3,901', 800, 427),
        ]
        page2 = [
            word('防弹陶瓷', 180, 158), word('36,603', 800, 171),
            word('角磨机', 180, 286), word('3,901', 800, 298),
            word('原木木板', 180, 414), word('4,025', 800, 427),
        ]
        self.assertEqual(
            strategy.parse_fill_pages([page1, page2], materials, 51308, 960),
            {'调料套组': 1, '防弹陶瓷': 1, '角磨机': 1, '原木木板': 1},
        )
        # Overlap with changed price must still fail closed.
        bad_page2 = list(page2)
        bad_page2[1] = word('36,604', 800, 171)
        with self.assertRaises(ValueError):
            strategy.parse_fill_pages([page1, bad_page2], materials, 51309, 960)
        # Incomplete sum still fails closed.
        with self.assertRaises(ValueError):
            strategy.parse_fill_pages([page1], materials, 51308, 960)


if __name__ == '__main__':
    unittest.main()
