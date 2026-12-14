from tests.consensus_fixtures import VERIFIED_SAFE, TEST_UID
import copy
import io
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import production
from scripts.games import delta_force as game
from scripts import swat_product_strategy as strategy


class MarketPlanTests(unittest.TestCase):
    def setUp(self):
        self.timestamp = datetime.now(timezone.utc).isoformat()
        self.settings = {
            "source": "shallow",
            "station_levels": {station: 0 for station in production.PLACES},
            "metric": "hour", "max_price_age_minutes": 120,
        }
        self.settings["station_levels"]["workbench"] = 2
        self.items = [
            {"objectID": "locked", "objectName": "未解锁弹药", "level": 3,
             "profit": 10000, "hourProfit": 2000, "timestamp": self.timestamp},
            {"objectID": "hour", "objectName": "5.45x39mm BS", "level": 2,
             "profit": 3000, "hourProfit": 1000, "timestamp": self.timestamp},
            {"objectID": "total", "objectName": "7.62x51mm M62", "level": 1,
             "profit": 4000, "hourProfit": 500, "timestamp": self.timestamp},
        ]

    def response(self, path, params):
        if path.endswith("/v1"):
            return {"groups": {"workbench": copy.deepcopy(self.items)}}
        self.assertEqual(path, "/df/place/profitHistory")
        item = next(row for row in self.items if row["objectID"] == params["objectId"])
        return {"items": [{
            "objectID": item["objectID"], "objectName": item["objectName"],
            "level": item["level"], "perCount": 100,
            "period": item["profit"] / item["hourProfit"],
            "latestData": {"costPrice": 7000, "profit": item["profit"],
                           "hourProfit": item["hourProfit"], "timestamp": self.timestamp},
        }]}

    def test_hourly_rank_filters_locked_and_keeps_full_ammo_name(self):
        with patch.object(production, "api_data", side_effect=self.response) as api:
            plan = production.build_plan(self.settings)
        item = plan["selected"][0]
        self.assertEqual(item["itemName"], "5.45x39mm BS")
        self.assertEqual(item["economics"]["expectedRevenue"], 10000)
        self.assertEqual(item["economics"]["unitExpectedRevenue"], 100)
        self.assertEqual(item["economics"]["durationSeconds"], 10800)
        self.assertEqual(api.call_count, 2)
        self.assertEqual(api.call_args_list[0].args[0], "/df/place/profitRank/v1")

    def test_total_rank_selects_different_item(self):
        self.settings["metric"] = "total"
        with patch.object(production, "api_data", side_effect=self.response):
            plan = production.build_plan(self.settings)
        self.assertEqual(plan["selected"][0]["itemName"], "7.62x51mm M62")

    def test_non_profitable_stations_are_skipped(self):
        for item in self.items:
            item["profit"] = -1
        with patch.object(production, "api_data", side_effect=self.response) as api:
            plan = production.build_plan(self.settings)
        self.assertEqual(plan["selected"], [])
        self.assertEqual(len(plan["skipped"]), 1)
        self.assertEqual(api.call_count, 1)

    def test_expired_quotes_stop_instead_of_falling_back(self):
        self.items[1]["timestamp"] = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
        with patch.object(production, "api_data", side_effect=self.response):
            with self.assertRaisesRegex(ValueError, "过期"):
                production.build_plan(self.settings)

    def test_recipe_mismatch_stops(self):
        response = self.response("/df/place/profitHistory", {"objectId": "hour"})
        response["items"][0]["objectName"] = "另一种弹药"
        with patch.object(production, "api_data", side_effect=[
            {"groups": {"workbench": self.items}}, response,
        ]):
            with self.assertRaisesRegex(ValueError, "不一致"):
                production.build_plan(self.settings)

    def test_missing_key_never_sends_request(self):
        with patch.dict(os.environ, {"DELTA_FORCE_API_KEY": ""}):
            with patch.object(production.request, "urlopen") as send:
                with self.assertRaisesRegex(ValueError, "API_KEY"):
                    production.api_data("/df/place/profitRank/v1", {})
        send.assert_not_called()

    def test_api_rejection_is_not_hidden(self):
        with patch.dict(os.environ, {"DELTA_FORCE_API_KEY": "unit-test-only"}):
            with patch.object(production.request, "urlopen", side_effect=HTTPError(
                production.API_BASE, 401, "Unauthorized", {}, None,
            )):
                with self.assertRaises(HTTPError):
                    production.api_data("/df/place/profitRank/v1", {})

    def test_missing_levels_fail_before_planning(self):
        self.settings["station_levels"]["workbench"] = None
        with patch.object(production, "load_config", return_value={"market_production": self.settings}):
            with self.assertRaisesRegex(ValueError, "workbench"):
                production.read_settings()


class KkrbPlanTests(unittest.TestCase):
    def test_transient_quote_read_retries_then_uses_fresh_result(self):
        transient = {"success": False, "reason": "browser_session_failed", "error": "disconnected", "retryable": True}
        with patch.object(production, "fetch_swat_product_data", side_effect=[transient, self.fetched]) as fetch, \
             patch.object(production.time, "sleep"):
            result = production.build_plan(self.settings)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(result["selected"][0]["itemName"], self.item["itemName"])

    def test_quote_failures_remain_bounded_and_visible(self):
        for retryable, attempts in ((True, 3), (False, 1)):
            failure = {"success": False, "reason": "read_failed", "error": "unavailable", "retryable": retryable}
            with patch.object(production, "fetch_swat_product_data", return_value=failure) as fetch, \
                 patch.object(production.time, "sleep"):
                with self.assertRaisesRegex(RuntimeError, "unavailable"):
                    production.build_plan(self.settings)
            self.assertEqual(fetch.call_count, attempts)

    def setUp(self):
        self.version = datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%d%H%M")
        self.settings = {
            "source": "kkrb", "metric": "hour", "max_price_age_minutes": 120,
            "station_levels": {station: 0 for station in production.PLACES},
        }
        self.settings["station_levels"]["workbench"] = 3
        # Field layout from the live total-profit endpoint, 2026-09-06.
        self.item = {
            "itemName": "5.8x42mm DVC12 +P", "itemID": 42, "place": "workbench",
            "profit": 441026.65, "totalMaterialValue": 280727.75,
            "singlePrice": 6758, "totalMaterialLists": [{"itemName": "火药", "count": 2, "perPrice": 10000}],
            "perCount": 120, "priceCurve": {self.version: 6758},
            "itemForge": [
                {"requiredLevel": 2, "productionTime": 10.5, "hourlyProfit": 441026.65 / 10.5},
                {"requiredLevel": 3, "productionTime": 8, "hourlyProfit": 441026.65 / 8},
            ],
        }
        self.fetched = {"success": True, "version": self.version, "products": [self.item]}

    def test_no_key_plan_uses_max_level_recipe_and_net_revenue(self):
        with patch.dict(os.environ, {"DELTA_FORCE_API_KEY": ""}):
            with patch.object(production, "fetch_swat_product_data", return_value=self.fetched) as fetch:
                plan = production.build_plan(self.settings)
        fetch.assert_called_once_with(metric="hourlyProfit")
        item = plan["selected"][0]
        self.assertEqual(item["itemName"], "5.8x42mm DVC12 +P")
        self.assertEqual(item["requiredLevel"], 3)
        self.assertEqual(item["economics"]["durationSeconds"], 28800)
        self.assertAlmostEqual(item["economics"]["expectedRevenue"], 721754.4)
        self.settings["station_levels"]["workbench"] = 2
        with patch.object(production, "fetch_swat_product_data", return_value=self.fetched):
            lower = production.build_plan(self.settings)["selected"][0]
        self.assertEqual(lower["economics"]["durationSeconds"], 37800)

    def test_old_feed_or_old_item_price_stops(self):
        old = (datetime.now(timezone(timedelta(hours=8))) - timedelta(hours=3)).strftime("%Y%m%d%H%M")
        for stale_field in ("version", "priceCurve"):
            fetched = copy.deepcopy(self.fetched)
            if stale_field == "version":
                fetched["version"] = old
            else:
                fetched["products"][0]["priceCurve"] = {old: 6758}
            with self.subTest(stale_field=stale_field):
                with patch.object(production, "fetch_swat_product_data", return_value=fetched):
                    with self.assertRaisesRegex(ValueError, "过期"):
                        production.build_plan(self.settings)

    def test_alternatives_keep_their_own_prices_and_best_unlocked_recipe(self):
        second = copy.deepcopy(self.item)
        second.update(itemName="5.45x39mm BS", itemID=43, profit=100000, totalMaterialValue=90000)
        for forge in second["itemForge"]:
            forge["hourlyProfit"] = 100000 / forge["productionTime"]
        self.fetched["products"].append(second)
        with patch.object(production, "fetch_swat_product_data", return_value=self.fetched):
            item = production.build_plan(self.settings)["selected"][0]
        self.assertEqual(item["itemName"], self.item["itemName"])
        self.assertEqual(len(item["alternatives"]), 1)
        alternative = item["alternatives"][0]
        self.assertEqual(alternative["requiredLevel"], 3)
        self.assertEqual(alternative["economics"]["expectedRevenue"], 190000)

    def test_exchange_only_recipe_is_not_sent_to_market_purchase_flow(self):
        exchange = copy.deepcopy(self.item)
        exchange.update(itemName=".300 BLK TAC-TX", itemID=43, profit=900000)
        exchange["totalMaterialLists"] = [{"itemName": "高级燃料 (军需处兑换)", "count": 2}]
        for forge in exchange["itemForge"]:
            forge["hourlyProfit"] = 900000 / forge["productionTime"]
        self.fetched["products"].append(exchange)
        with patch.object(production, "fetch_swat_product_data", return_value=self.fetched):
            item = production.build_plan(self.settings)["selected"][0]
        self.assertEqual(item["itemName"], self.item["itemName"])
        self.assertNotIn(".300 BLK TAC-TX", [item["itemName"], *[row["itemName"] for row in item["alternatives"]]])

    def test_negative_profit_skips_and_fetch_failure_stops(self):
        self.item["profit"] = -1
        with patch.object(production, "fetch_swat_product_data", return_value=self.fetched):
            plan = production.build_plan(self.settings)
        self.assertEqual(plan["selected"], [])
        self.assertEqual(len(plan["skipped"]), 1)
        with patch.object(production, "fetch_swat_product_data", return_value={
            "success": False, "reason": "request_failed", "error": "timeout",
        }):
            with self.assertRaisesRegex(RuntimeError, "request_failed.*timeout"):
                production.build_plan(self.settings)

    def test_hourly_response_shape_and_top_level_version(self):
        # The hourly endpoint has flat recipe fields instead of itemForge.
        item = copy.deepcopy(self.item)
        del item["itemForge"]
        item.update(requiredLevel=3, productionTime=8)
        body = json.dumps({"code": 1, "msg": "获取成功", "version": self.version,
                           "data": {"cn": [item]}}).encode()
        opener = Mock()
        opener.open.return_value = io.BytesIO(body)
        with patch.multiple(strategy,
            _open_browser_session=Mock(return_value=opener),
            _fetch_live_built_version=Mock(return_value={"success": True, "builtVersion": None}),
            _snapshot_response=Mock(return_value="test-snapshot.json"),
        ):
            fetched = strategy.fetch_swat_product_data(metric="hourlyProfit")
        self.assertEqual(opener.open.call_args.args[0].full_url, strategy.HOURLY_API_URL)
        self.assertEqual(fetched["version"], self.version)
        self.assertAlmostEqual(fetched["products"][0]["itemForge"][0]["hourlyProfit"], 55128.33125)


class ProductionExecutionTests(unittest.TestCase):
    def test_fresh_idle_station_skips_collection_but_still_produces(self):
        with patch('scripts.window.get_window_info', return_value={'hwnd': 1}), \
             patch.multiple(game,
                check_game_safe_for_automation=Mock(return_value={'safe': True}),
                ensure_manufacturing=Mock(return_value=VERIFIED_SAFE), _save_production_state=Mock(),
                sync_overview_remaining_times=Mock(return_value={'idleStations': ['workbench']}),
                collect_completed_stations=Mock(return_value={'collected': []}),
                produce_station_items=Mock(return_value={'success': True}),
                compute_next_action=Mock(return_value={})):
            production.run_round({'selected': [{'station': 'workbench', 'itemName': 'A', 'economics': {}}]})
            game.collect_completed_stations.assert_called_once_with(skip_stations=('workbench',))
            self.assertEqual(game.produce_station_items.call_args.args[0], {'workbench': ['A']})

    def test_only_fresh_positive_countdowns_skip_collection_and_production(self):
        items = [{"station": station, "itemName": station, "economics": {}} for station in ("tech_center", "workbench")]
        with patch("scripts.window.get_window_info", return_value={"hwnd": 1}), \
             patch.multiple(game,
                check_game_safe_for_automation=Mock(return_value={"safe": True}),
                ensure_manufacturing=Mock(return_value=VERIFIED_SAFE), _save_production_state=Mock(),
                sync_overview_remaining_times=Mock(return_value={"updatedStations": [
                    {"station": "tech_center", "remainingSeconds": 7200},
                    {"station": "workbench", "remainingSeconds": 0}]}),
                collect_completed_stations=Mock(return_value={"collected": []}),
                produce_station_items=Mock(return_value={"success": True}),
                compute_next_action=Mock(return_value={})):
            production.run_round({"selected": items})
            game.collect_completed_stations.assert_called_once_with(skip_stations=("tech_center",))
            self.assertEqual(game.produce_station_items.call_args.args[0], {"workbench": ["workbench"]})

    def setUp(self):
        self.config_patch = patch("scripts.desktop_runtime.load_config", return_value={})
        self.config_patch.start()
        self.addCleanup(self.config_patch.stop)
        self.production_config_patch = patch.object(production, "load_config", return_value={})
        self.production_config_patch.start()
        self.addCleanup(self.production_config_patch.stop)

    def test_round_collects_and_produces_without_trading(self):
        item = {"station": "workbench", "itemName": "5.45x39mm BS", "economics": {"source": "market_api"}}
        with patch("scripts.window.get_window_info", return_value={"hwnd": 1}):
            with patch.multiple(game,
                check_game_safe_for_automation=Mock(return_value={"safe": True}),
                ensure_manufacturing=Mock(return_value=VERIFIED_SAFE), _save_production_state=Mock(),
                collect_completed_stations=Mock(return_value={"collected": ["workbench"]}),
                produce_station_items=Mock(return_value={"success": True}),
                sync_overview_remaining_times=Mock(return_value={"success": True}),
                compute_next_action=Mock(return_value={}),
                sell_market_item=Mock(side_effect=AssertionError("must not sell")),
                buy_market_item=Mock(side_effect=AssertionError("must not trade")),
            ):
                production.run_round({"selected": [item]})
                game.produce_station_items.assert_called_once_with(
                    {"workbench": ["5.45x39mm BS"]}, profit_guard=True,
                    economic_overrides={"5.45x39mm BS": item["economics"]},
                )
                game.sell_market_item.assert_not_called()
                game.buy_market_item.assert_not_called()

    def test_no_game_does_not_touch_input(self):
        with patch("scripts.window.get_window_info", return_value=None):
            with patch.object(game, "collect_completed_stations") as collect:
                with self.assertRaisesRegex(RuntimeError, "未找到"):
                    production.run_round({"selected": []})
        collect.assert_not_called()

    def test_live_market_drop_replaces_historical_prices(self):
        evaluation = {"unitExpectedRevenue": 1000, "expectedRevenue": 100000,
                      "estimatedCost": 50000, "outputQuantity": 100, "durationSeconds": 36000}
        runtime = {"source": "market_api", "unitExpectedRevenue": 100,
                   "expectedRevenue": 10000, "estimatedCost": 8000,
                   "outputQuantity": 100, "durationSeconds": 3600}
        merged = game._merge_runtime_economics(evaluation, runtime)
        self.assertEqual(merged["expectedRevenue"], 10000)
        self.assertEqual(merged["expectedProfit"], 2000)
        self.assertEqual(merged["durationSeconds"], 3600)

    def test_unreadable_material_cost_never_confirms_purchase(self):
        with patch.multiple(game,
            detect_text_by_ocr=Mock(return_value={"found": True}),
            click_text_by_ocr=Mock(return_value={"clicked": True}),
            read_screen_metric=Mock(return_value={"success": False, "reason": "ocr_error"}),
            click_fill_confirm=Mock(), press_key=Mock(),
        ):
            result = game.prepare_materials_if_needed(expected_revenue=10000, profit_guard=True)
            self.assertEqual(result["reason"], "fill_cost_unreadable")
            game.click_fill_confirm.assert_not_called()
            game.press_key.assert_called_once_with("esc")


if __name__ == "__main__":
    unittest.main()
