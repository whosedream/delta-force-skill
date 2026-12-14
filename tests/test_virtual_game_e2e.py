"""End-to-end tests driving unmodified automation/production/navigation flows
against the stateful ``VirtualGameBackend``."""

from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import automation
from scripts import desktop_runtime, device_activity, round_runtime
from scripts.game_backend import use_backend
from scripts.games import delta_force as game
from scripts.price_trends import CHINA
from tests.virtual_game import (
    VirtualGameBackend,
    VirtualInventoryItem,
    VirtualRecipe,
    VirtualStation,
    make_prepared_market,
)


def _sample_recipes():
    return [
        VirtualRecipe(
            station="tech_center",
            item_name="激光指示器",
            output_quantity=1,
            duration_seconds=28800,
            tax_after_unit_price=80000,
            materials=[{"itemName": "电路板", "count": 2, "perPrice": 12000}],
            missing_materials={"电路板": 2},
            fill_cost=24000,
            page=0,
        ),
        VirtualRecipe(
            station="workbench",
            item_name="穿甲弹药箱",
            output_quantity=1,
            duration_seconds=27000,
            tax_after_unit_price=75000,
            materials=[{"itemName": "火药罐", "count": 1, "perPrice": 15000}],
            missing_materials={"火药罐": 1},
            fill_cost=15000,
            page=1,  # Forces scroll from page 0 to page 1
        ),
        VirtualRecipe(
            station="pharmacy_station",
            item_name="高级医疗包",
            output_quantity=1,
            duration_seconds=21600,
            tax_after_unit_price=60000,
            materials=[{"itemName": "绷带卷", "count": 1, "perPrice": 10000}],
            missing_materials={"绷带卷": 1},
            fill_cost=10000,
            page=0,
        ),
        VirtualRecipe(
            station="armor_bench",
            item_name="高级头盔维修组合",
            output_quantity=1,
            duration_seconds=32400,
            tax_after_unit_price=95000,
            materials=[{"itemName": "凯夫拉纤维", "count": 2, "perPrice": 15000}],
            missing_materials={"凯夫拉纤维": 2},
            fill_cost=30000,
            page=0,
        ),
    ]


def _seed_state(state_dir: Path, cnuid: str, *, stations=None, sale_batches=None):
    logs = state_dir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    payload = {
        "accounts": {
            cnuid: {
                "stations": stations or {},
                "saleBatches": sale_batches or {},
            }
        },
        "lastCnuid": cnuid,
        "legacyUnassigned": {"stations": {}, "saleBatches": {}},
    }
    (logs / "production_state.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


class VirtualGameE2ETests(unittest.TestCase):
    def _run_daily(self, vg: VirtualGameBackend, recipes, *, extra_curves=None, state_dir=None, seed_fn=None):
        prepared = make_prepared_market(recipes, extra_curves=extra_curves)
        cfg = {
            "desktop": {
                "launcher_path": "fake_launcher.exe",
                "game_root": "fake_root",
                "auto_start": True,
                "wait_seconds": 120,
                "width": 1920,
                "height": 1080,
            },
            "automation": {**automation.DEFAULTS, "round_purchase_limit": 1000000},
            "price_strategy": {"enabled": True},
        }
        tmp_ctx = tempfile.TemporaryDirectory() if state_dir is None else None
        root = Path(tmp_ctx.name) if tmp_ctx is not None else state_dir
        try:
            if seed_fn is not None:
                seed_fn(root)
            with use_backend(vg, isolate_state_dir=root), \
                 patch.object(automation, "prepare_recent_market", return_value=prepared), \
                 patch("scripts.config.load_config", return_value=cfg), \
                 patch.object(desktop_runtime, "load_config", return_value=cfg), \
                 patch.object(desktop_runtime, "validate_paths", return_value=(Path("fake_launcher.exe"), Path("fake_client.exe"))):
                result = automation.run_daily_cycle({**automation.DEFAULTS, "round_purchase_limit": 1000000})
                ledger = json.loads((root / "logs" / "production_state.json").read_text(encoding="utf-8"))
                return result, ledger
        finally:
            if tmp_ctx is not None:
                tmp_ctx.cleanup()

    def test_01_cold_start_full_four_station_collect_produce_sell_and_exit(self):
        cnuid = "100000000001"
        recipes = _sample_recipes()
        past_due = (datetime.now() - timedelta(hours=1)).isoformat()
        stations = {
            "tech_center": VirtualStation("tech_center", level=1, state="complete", item_name="旧瞄准镜", output_quantity=1, reward_spaces_needed=2),
            "workbench": VirtualStation("workbench", level=1, state="complete", item_name="旧弹药箱", output_quantity=1, reward_spaces_needed=1),
            "pharmacy_station": VirtualStation("pharmacy_station", level=1, state="complete", item_name="旧医疗包", output_quantity=1, reward_spaces_needed=1),
            "armor_bench": VirtualStation("armor_bench", level=1, state="complete", item_name="旧防弹衣", output_quantity=1, reward_spaces_needed=1),
        }
        # Pre-register inventory valuation for collected items so listing succeeds on the eligible one
        inventory = [
            VirtualInventoryItem("旧防弹衣", quantity=0, lowest_unit_price=120000, expected_income_per_unit=105000),
        ]
        vg = VirtualGameBackend(
            cnuid=cnuid,
            initial_screen="launcher_closed",
            stations=stations,
            recipes=recipes + [VirtualRecipe(station="workbench", item_name="普通子弹箱", page=0)],
            inventory=inventory,
            start_on_warfare_mode=True,
            popup_tier=1,
        )

        def seed(root: Path):
            started = (datetime.now() - timedelta(hours=9)).isoformat(timespec="seconds")
            _seed_state(
                root,
                cnuid,
                stations={
                    "tech_center": {"station": "tech_center", "itemName": "旧瞄准镜", "startedAt": started, "outputQuantity": 1, "expectedRevenue": 40000, "fullMaterialCost": 20000, "nextCollectAt": past_due},
                    "workbench": {"station": "workbench", "itemName": "旧弹药箱", "startedAt": started, "outputQuantity": 1, "expectedRevenue": 40000, "fullMaterialCost": 20000, "nextCollectAt": past_due},
                    "pharmacy_station": {"station": "pharmacy_station", "itemName": "旧医疗包", "startedAt": started, "outputQuantity": 1, "expectedRevenue": 40000, "fullMaterialCost": 20000, "nextCollectAt": past_due},
                    "armor_bench": {"station": "armor_bench", "itemName": "旧防弹衣", "startedAt": started, "outputQuantity": 1, "expectedRevenue": 90000, "fullMaterialCost": 50000, "nextCollectAt": past_due},
                },
            )

        extra_curves = {
            "旧防弹衣": {"current": 120000, "median": 115000, "sellFloor": 115000, "sell": True},
            "旧瞄准镜": {"current": 30000, "median": 45000, "sellFloor": 50000, "sell": False},
            "旧弹药箱": {"current": 30000, "median": 45000, "sellFloor": 50000, "sell": False},
            "旧医疗包": {"current": 30000, "median": 45000, "sellFloor": 50000, "sell": False},
        }

        result, ledger = self._run_daily(vg, recipes, extra_curves=extra_curves, seed_fn=seed)
        self.assertEqual(result["status"], "complete")
        self.assertTrue(result["gameExit"]["closed"])
        self.assertEqual(vg.wm_close_count, 1)
        self.assertEqual(set(result["collection"]["collected"]), set(stations.keys()))
        self.assertEqual(result["round"]["spent"], 24000 + 15000 + 10000 + 30000)
        self.assertEqual(vg.total_fill_spent, 79000)
        self.assertEqual(len(vg.listed_sales), 1)
        self.assertEqual(vg.listed_sales[0]["itemName"], "旧防弹衣")
        acct = ledger["accounts"][cnuid]
        self.assertEqual(set(acct["stations"].keys()), set(stations.keys()))
        listed_batches = [b for b in acct["saleBatches"].values() if b["status"] == "listed"]
        self.assertEqual(len(listed_batches), 1)

    def test_02_preparation_guide_dismissed_then_produces_all_four(self):
        recipes = _sample_recipes()
        vg = VirtualGameBackend(
            initial_screen="overview",
            recipes=recipes + [VirtualRecipe(station="workbench", item_name="普通子弹箱", page=0)],
            preparation_guide=True,
        )
        result, _ = self._run_daily(vg, recipes)
        self.assertEqual(result["status"], "complete")
        self.assertIn("preparationGuide", result)
        self.assertFalse(vg.preparation_guide)
        self.assertEqual(vg.total_fill_spent, 79000)

    def test_03_warehouse_full_sells_pending_batch_then_retries_blocked_station(self):
        cnuid = "100000000001"
        recipes = _sample_recipes()
        past_due = (datetime.now() - timedelta(hours=1)).isoformat()
        stations = {
            "tech_center": VirtualStation("tech_center", level=1, state="idle"),
            "workbench": VirtualStation("workbench", level=1, state="idle"),
            "pharmacy_station": VirtualStation("pharmacy_station", level=1, state="idle"),
            "armor_bench": VirtualStation("armor_bench", level=1, state="complete", item_name="待领防弹衣", output_quantity=1, warehouse_full=True),
        }
        inventory = [
            VirtualInventoryItem("已有成品头盔", quantity=1, lowest_unit_price=130000, expected_income_per_unit=115000),
        ]
        vg = VirtualGameBackend(
            cnuid=cnuid,
            initial_screen="overview",
            stations=stations,
            recipes=recipes + [VirtualRecipe(station="workbench", item_name="普通子弹箱", page=0)],
            inventory=inventory,
        )

        def seed(root: Path):
            started = (datetime.now() - timedelta(hours=9)).isoformat(timespec="seconds")
            _seed_state(
                root,
                cnuid,
                stations={
                    "armor_bench": {"station": "armor_bench", "itemName": "待领防弹衣", "startedAt": started, "outputQuantity": 1, "expectedRevenue": 80000, "fullMaterialCost": 40000, "nextCollectAt": past_due},
                },
                sale_batches={
                    "batch_pending_1": {
                        "batchId": "batch_pending_1",
                        "station": "armor_bench",
                        "itemName": "已有成品头盔",
                        "quantity": 1,
                        "remainingQuantity": 1,
                        "expectedRevenue": 100000,
                        "fullMaterialCost": 60000,
                        "collectedAt": datetime.now(CHINA).isoformat(),
                        "status": "pending",
                    }
                },
            )

        extra_curves = {
            "已有成品头盔": {"current": 130000, "median": 120000, "sellFloor": 120000, "sell": True},
        }
        result, ledger = self._run_daily(vg, recipes, extra_curves=extra_curves, seed_fn=seed)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["warehouseFull"], [])
        self.assertEqual(vg.listed_sales[0]["itemName"], "已有成品头盔")
        self.assertIn("armor_bench", result["collectionRetry"]["collected"])
        self.assertEqual(set(ledger["accounts"][cnuid]["stations"].keys()), set(stations.keys()))

    def test_04_price_jump_before_confirm_aborts_with_zero_spend(self):
        recipes = [_sample_recipes()[0]]
        vg = VirtualGameBackend(
            initial_screen="overview",
            recipes=recipes,
            price_jump_before_confirm=5000,
        )
        with self.assertRaisesRegex(ValueError, "补料报价发生变化"):
            self._run_daily(vg, recipes)
        self.assertEqual(vg.total_fill_spent, 0)
        self.assertEqual(vg.wm_close_count, 1)

    def test_05_ambiguous_payment_locks_subsequent_round_without_retry(self):
        recipes = [_sample_recipes()[0]]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vg1 = VirtualGameBackend(initial_screen="overview", recipes=recipes, ambiguous_payment=True)
            with self.assertRaisesRegex(RuntimeError, "付款后未确认材料就绪"):
                self._run_daily(vg1, recipes, state_dir=root)
            active = json.loads((root / "logs" / "active_round.json").read_text(encoding="utf-8"))
            self.assertEqual(active["purchases"][-1]["status"], "submitting")

            # Next round must refuse before starting game input!
            vg2 = VirtualGameBackend(initial_screen="overview", recipes=recipes)
            with self.assertRaisesRegex(RuntimeError, "上次补料付款结果待核对，禁止重试"):
                self._run_daily(vg2, recipes, state_dir=root)
            self.assertEqual(vg2.total_fill_spent, 0)

    def test_06_external_takeover_pauses_and_leaves_game_open(self):
        recipes = _sample_recipes()
        vg = VirtualGameBackend(initial_screen="overview", recipes=recipes, takeover_on_action=3)
        with self.assertRaises(device_activity.UserActive):
            self._run_daily(vg, recipes)
        self.assertEqual(vg.wm_close_count, 0)
        self.assertTrue(vg.window_open)

    def test_07_combat_screen_stops_with_zero_input_and_refuses_wm_close(self):
        recipes = _sample_recipes()
        vg = VirtualGameBackend(initial_screen="combat", recipes=recipes)
        with self.assertRaises(game.UnsafeNavigation):
            self._run_daily(vg, recipes)
        self.assertEqual(vg.wm_close_count, 0)
        self.assertEqual([a for a in vg.actions if a["kind"] in ("click", "press_key", "scroll")], [])

    def test_08_network_disconnect_reconnects_once_and_completes(self):
        recipes = [_sample_recipes()[0]]
        vg = VirtualGameBackend(
            initial_screen="launcher_open",
            recipes=recipes,
            network_disconnect_once=True,
        )
        result, _ = self._run_daily(vg, recipes)
        self.assertEqual(result["status"], "complete")
        self.assertFalse(vg.network_disconnect)
        self.assertEqual(vg.wm_close_count, 1)

    def test_09_240s_transaction_cutoff_halts_new_purchases_and_exits_cleanly(self):
        recipes = _sample_recipes()
        # Advance virtual clock heavily per step so transaction deadline (240s) hits mid-round
        vg = VirtualGameBackend(initial_screen="overview", recipes=recipes, step_cost_seconds=12.0)
        with self.assertRaises(round_runtime.RoundTimeout):
            self._run_daily(vg, recipes)
        self.assertEqual(vg.wm_close_count, 1)

    def test_10_workbench_recipe_not_found_blocks_only_workbench_and_syncs_others(self):
        recipes = _sample_recipes()
        # Omit workbench recipe from the virtual game's unlocked list!
        in_game_recipes = [r for r in recipes if r.station != "workbench"] + [
            VirtualRecipe(station="workbench", item_name="其他未推荐物品", page=0),
        ]
        vg = VirtualGameBackend(initial_screen="overview", recipes=in_game_recipes)
        result, ledger = self._run_daily(vg, recipes)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["blockedStations"], ["workbench"])
        self.assertTrue(result["gameExit"]["closed"])
        acct_stations = set(ledger["accounts"]["100000000001"]["stations"].keys())
        self.assertEqual(acct_stations, {"tech_center", "pharmacy_station", "armor_bench"})

    def test_11_catalog_enriched_multimaterial_workbench_runs_in_standard_four_station_cycle(self):
        from scripts import daily_strategy
        recipes = [
            _sample_recipes()[0],
            VirtualRecipe(
                station="workbench",
                item_name="7.62x39mm PS",
                output_quantity=180,
                duration_seconds=27000,
                tax_after_unit_price=360,
                materials=[
                    {"itemName": "角磨机", "count": 2, "perPrice": 4000},
                    {"itemName": "燃油", "count": 1, "perPrice": 22000},
                ],
                missing_materials={"角磨机": 2, "燃油": 1},
                fill_cost=30000,
                page=0,
            ),
            _sample_recipes()[2],
            _sample_recipes()[3],
        ]
        # Verify real daily_strategy.rank_plan prices the catalogCandidate from KKRB curve
        prepared = make_prepared_market(recipes)
        wb_item = next(i for i in prepared["plan"]["selected"] if i["station"] == "workbench")
        wb_item["catalogCandidate"] = True
        wb_item["feeRate"] = 0.13
        wb_item["objectID"] = "37110300001"
        prepared["curves"]["7.62x39mm PS"]["objectID"] = "37110300001"
        ranked = daily_strategy.rank_plan(prepared["plan"], prepared["curves"])
        prepared["plan"] = {**ranked, "plansByLevel": {"1": ranked, "2": ranked, "3": ranked}}

        vg = VirtualGameBackend(initial_screen="overview", recipes=recipes)
        result, ledger = self._run_daily(vg, recipes)
        self.assertEqual(result["status"], "complete")
        self.assertTrue(result["gameExit"]["closed"])
        self.assertEqual(vg.total_fill_spent, 24000 + 30000 + 10000 + 30000)
        wb_rec = ledger["accounts"]["100000000001"]["stations"]["workbench"]
        self.assertEqual(wb_rec["itemName"], "7.62x39mm PS")
        self.assertEqual(wb_rec["fullMaterialCost"], 30000)
        self.assertEqual(len(wb_rec["costBasis"]["materials"]), 2)


if __name__ == "__main__":
    unittest.main()
