import tempfile
import json
import io
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch, Mock

from scripts import price_trends as trends


class TrendTests(unittest.TestCase):
    def test_valid_curve_cache_does_not_require_new_network_session(self):
        path = Path(self.folder.name) / 'curves.json'
        path.write_text(json.dumps({'items': {'A': {'prices': self.prices, 'objectID': '1',
            'fetchedAt': self.now.isoformat()}}}), encoding='utf-8')
        with patch.object(trends, 'CURVE_CACHE_PATH', path), \
             patch.object(trends, '_open_browser_session', side_effect=TimeoutError('offline')) as open_session:
            result = trends.fetch_curves(['A'], trends.DEFAULTS, self.now)
        self.assertEqual(result['A']['current'], 148)
        open_session.assert_not_called()

    def test_recent_download_cannot_hide_stale_quotes_when_refresh_fails(self):
        path = Path(self.folder.name) / 'curves.json'
        now = self.now + timedelta(hours=2)
        path.write_text(json.dumps({'items': {'A': {'prices': self.prices, 'objectID': '1',
            'fetchedAt': now.isoformat()}}}), encoding='utf-8')
        with patch.object(trends, 'CURVE_CACHE_PATH', path), \
             patch.object(trends, '_open_browser_session', side_effect=TimeoutError('offline')) as fetch:
            with self.assertRaisesRegex(TimeoutError, 'offline'):
                trends.fetch_curves(['A'], trends.DEFAULTS, now)
        fetch.assert_called_once()

    def test_recent_download_with_stale_quotes_fetches_current_prices(self):
        path = Path(self.folder.name) / 'curves.json'
        now = self.now + timedelta(hours=2)
        path.write_text(json.dumps({'items': {'A': {'prices': self.prices, 'objectID': '1',
            'fetchedAt': now.isoformat()}}}), encoding='utf-8')
        fresh = {(now - timedelta(hours=48-i)).strftime('%Y%m%d%H%M'): 200+i for i in range(49)}
        opener = Mock()
        opener.open.return_value = io.StringIO(json.dumps({'code': 1, 'data': [
            {'objectName': 'A', 'objectID': '1', 'prices': fresh}]}))
        with patch.object(trends, 'CURVE_CACHE_PATH', path), \
             patch.object(trends, '_open_browser_session', return_value=opener), \
             patch.object(trends, '_fetch_live_built_version', return_value={'success': True}):
            result = trends.fetch_curves(['A'], trends.DEFAULTS, now)
        self.assertEqual(result['A']['current'], 248)
        self.assertEqual(result['A']['timestamp'], now.isoformat())

    def setUp(self):
        self.now = datetime(2026, 9, 10, 1, tzinfo=trends.CHINA)
        self.prices = {(self.now - timedelta(hours=48-i)).strftime("%Y%m%d%H%M"): 100+i for i in range(49)}
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        p = patch.object(trends, "STATE_PATH", Path(self.folder.name)/"state.json")
        p.start(); self.addCleanup(p.stop)
        self.recipe = {"station": "workbench", "itemName": "成品", "materials": [{"itemName": "材料", "count": 3}],
                       "economics": {"durationSeconds": 5*3600}, "alternatives": []}

    def test_quantiles_follow_prices_and_reject_stale_short_or_invalid_history(self):
        band = trends.price_band(self.prices, trends.DEFAULTS, self.now)
        self.assertEqual((band["buyCeiling"], band["sellFloor"], band["buy"], band["sell"]), (112,136,False,True))
        for prices, now in ((self.prices, self.now+timedelta(hours=2)),
                            (dict(list(self.prices.items())[-3:]), self.now),
                            ({**self.prices, self.now.strftime("%Y%m%d%H%M"): 0},self.now)):
            with self.assertRaises(ValueError): trends.price_band(prices,trends.DEFAULTS,now)

    def test_one_day_quantity_and_repeated_checks_do_not_duplicate_stock(self):
        curves = {"成品": {"sell":False}, "材料": {"buy":True,"buyCeiling":100}}
        with patch.object(trends,"fetch_curves",return_value=curves):
            review=trends.prepare({"stations":{}}, {"selected":[self.recipe]},trends.DEFAULTS,self.now)
            self.assertEqual(review["purchases"],[{"itemName":"材料","quantity":15,"maximumUnitPrice":100}])
            reserve=review["reserve"]; reserve["stock"]["材料"]=15; trends.save_state(reserve)
            review=trends.prepare({"stations":{}}, {"selected":[self.recipe]},trends.DEFAULTS,self.now)
            self.assertEqual(review["purchases"],[])
            self.assertEqual(review["idleReady"],["workbench"])

    def test_confirmed_production_consumes_reserve_once(self):
        reserve={"plans":{"workbench":{**self.recipe,"remainingRuns":5,"reservedAt":"2026-09-10T00:00:00"}},
                 "stock":{"材料":15},"consumedProductions":[]}
        state={"stations":{"workbench":{"itemName":"成品","startedAt":"2026-09-10T00:30:00"}}}
        trends.reconcile_production(reserve,state); trends.reconcile_production(reserve,state)
        self.assertEqual(reserve["stock"]["材料"],12)
        self.assertEqual(reserve["plans"]["workbench"]["remainingRuns"],4)

    def test_midrange_prices_and_not_due_do_not_require_game(self):
        curves={"材料":{"buy":False},"成品":{"sell":False,"current":100}}
        state={"stations":{"workbench":{"itemName":"成品","nextCollectAt":"2026-09-10T06:00:00"}},
               "saleBatches":{"batch":{"itemName":"成品","quantity":1,"expectedRevenue":90,"status":"pending"}}}
        with patch.object(trends,"fetch_curves",return_value=curves):
            review=trends.prepare(state,{"selected":[self.recipe]},trends.DEFAULTS,self.now)
        self.assertFalse(review["gameRequired"])

    def test_unconfirmed_purchase_blocks_new_order(self):
        reserve=trends.load_state(); reserve["orders"]=[{"status":"submitting"}];trends.save_state(reserve)
        with patch.object(trends,"fetch_curves") as fetch:
            with self.assertRaisesRegex(RuntimeError,"禁止重复购买"):
                trends.prepare({"stations":{}},{"selected":[]},trends.DEFAULTS,self.now)
        fetch.assert_not_called()

    def test_exchange_material_is_not_treated_as_a_tradable_item(self):
        self.recipe["materials"] = [{"itemName":"高级燃料 (军需处兑换)","count":1}]
        with patch.object(trends,"fetch_curves") as fetch:
            with self.assertRaisesRegex(ValueError,"兑换流程尚未验证"):
                trends.prepare({"stations":{}},{"selected":[self.recipe]},trends.DEFAULTS,self.now)
        fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
