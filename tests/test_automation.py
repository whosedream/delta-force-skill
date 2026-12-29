from tests.consensus_fixtures import TEST_UID, VERIFIED_SAFE
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from PIL import Image, ImageDraw

import automation
from scripts import auto_trade
from scripts.games import delta_force as game


class BatchTrackingTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "state.json"
        self.patch = patch.object(game, "PRODUCTION_STATE_PATH", self.path)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.enterContext(game.production_account(TEST_UID))
        self.report = {"station": "workbench", "itemName": ".45 ACP Super",
                       "startedAt": "2026-09-08T10:00:00", "outputQuantity": 120,
                       "expectedRevenue": 123456.7, "estimatedCost": 100000}

    def test_verified_collection_moves_one_batch_and_preserves_economics(self):
        game._record_station_production(self.report)
        game._record_collected_production("workbench", identity_verified=True)
        game._record_collected_production("workbench", identity_verified=True)
        state = game._load_production_state()
        self.assertEqual(state["stations"], {})
        self.assertEqual(len(state["saleBatches"]), 1)
        batch = next(iter(state["saleBatches"].values()))
        self.assertEqual((batch["quantity"], batch["expectedRevenue"], batch["status"]),
                         (120, 123456.7, "pending"))

    def test_unknown_identity_or_legacy_record_never_becomes_sale_inventory(self):
        for verified, report in ((False, self.report), (True, {**self.report, "outputQuantity": None})):
            with self.subTest(verified=verified):
                game._record_station_production(report)
                game._record_collected_production("workbench", identity_verified=verified)
                self.assertFalse(game._load_production_state().get("saleBatches"))

    def test_manually_cleared_station_is_not_a_collection(self):
        game._record_station_production(self.report)
        game._clear_station_production("workbench")
        self.assertFalse(game._load_production_state().get("saleBatches"))

    def test_corrupt_state_is_not_silently_reset(self):
        self.path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            game._load_production_state()

    def test_restart_blocks_ambiguous_submission_before_game_or_network(self):
        game._save_production_state({"stations": {}, "saleBatches": {"batch": {"status": "submitting"}}})
        with patch.object(automation.production, "build_plan") as plan, \
             patch.object(game, 'ensure_manufacturing', return_value=VERIFIED_SAFE), \
             patch('scripts.window.get_window_info', return_value={'hwnd': 1}), \
             patch.object(automation.production, 'load_config', return_value={}), \
             patch.object(game, 'collect_completed_stations') as collect:
            with self.assertRaisesRegex(RuntimeError, "人工核对"):
                automation.production.run_round({'selected': []})
        plan.assert_not_called()
        collect.assert_not_called()


class ScheduleTests(unittest.TestCase):
    def test_reservation_notifies_before_wait_and_reports_takeover_before_market(self):
        import io
        from contextlib import redirect_stdout
        from types import SimpleNamespace
        stream = io.StringIO()
        target = datetime.now() + timedelta(seconds=22)
        with redirect_stdout(stream), patch('scripts.device_activity.require_permission',
                side_effect=[None, automation.WorkMode('外部接管')]), \
             patch.object(automation.time, 'sleep') as sleep, \
             patch.object(automation, 'run_daily_cycle') as cycle:
            automation.run_schedule(SimpleNamespace(stop_file=None, once=False),
                                    {**automation.DEFAULTS, 'verify_at': [target]})
        statuses = [json.loads(line.removeprefix('@STATUS ')) for line in stream.getvalue().splitlines()
                    if line.startswith('@STATUS ')]
        self.assertEqual(len(statuses), 2)
        self.assertIn(target.strftime('%H:%M:%S'), statuses[0]['phase'])
        self.assertIn('接管', statuses[0]['phase'])
        self.assertTrue(0 < statuses[0]['countdown'] <= 30)
        self.assertEqual(statuses[1]['phase'], 'paused')
        sleep.assert_called_once()
        cycle.assert_not_called()

    def test_acceptance_waits_for_each_window_and_ends_without_recurring(self):
        from types import SimpleNamespace
        now = datetime(2026, 12, 13, 12, 35)
        windows = [now - timedelta(seconds=30), now + timedelta(seconds=2), now + timedelta(seconds=7)]
        calls = []
        with tempfile.TemporaryDirectory() as folder, patch.object(automation, 'ROOT', Path(folder)), \
             patch.object(automation, 'datetime', wraps=datetime) as dt, \
             patch.object(automation.time, 'monotonic', return_value=0) as clock, \
             patch.object(automation.time, 'sleep') as sleep, \
             patch.object(automation, 'load_config', return_value={'price_strategy': {'enabled': True}}), \
             patch.object(automation, 'assert_input_allowed'), patch.object(automation, 'run_daily_cycle') as cycle:
            dt.now.side_effect = lambda: now + timedelta(seconds=clock.return_value)
            def advance(seconds):
                clock.return_value += seconds
                self.assertLessEqual(clock.return_value, 7)
            sleep.side_effect = advance
            def check(options):
                calls.append((clock.return_value, options.get('archive_replay')))
                return {'state': {'producing': []}}
            cycle.side_effect = check
            automation.run_schedule(SimpleNamespace(stop_file=None, once=False),
                                    {**automation.DEFAULTS, 'verify_at': windows})
        self.assertEqual(calls, [(2, True), (7, True)])

    def test_acceptance_stops_on_work_mode_before_first_window(self):
        from types import SimpleNamespace
        with patch('scripts.device_activity.require_permission', side_effect=automation.WorkMode('暂停')), \
             patch.object(automation, 'assert_input_allowed', side_effect=automation.WorkMode('暂停')) as action, \
             patch.object(automation, 'run_daily_cycle') as cycle:
            automation.run_schedule(SimpleNamespace(stop_file=None, once=False), {
                **automation.DEFAULTS, 'verify_at': [datetime.now() + timedelta(hours=2)]})
        action.assert_not_called()
        cycle.assert_not_called()

    def test_work_mode_cancels_scheduled_wait_before_the_next_tick(self):
        from unittest.mock import Mock
        from scripts import device_activity
        stop=Mock()
        stop.exists.side_effect=[False,True]
        args=type('Args',(),{'stop_file':stop,'once':False})()
        with patch.object(automation.time,'monotonic',return_value=100), \
             patch.object(automation.time,'sleep') as sleep, \
             patch.object(device_activity,'require_permission',side_effect=automation.WorkMode('工作模式')), \
             patch.object(automation,'run_cycle') as cycle:
            automation.run_schedule(args,{**automation.DEFAULTS,'start_delay_minutes':10})
        sleep.assert_not_called()
        cycle.assert_not_called()

    def test_zero_idle_wait_is_allowed_without_disabling_device_protection(self):
        with patch.object(automation, 'load_config', return_value={'automation': {'idle_minutes': 0}}):
            options = automation.settings()
        self.assertEqual(options['idle_minutes'], 0)
        self.assertTrue(options['defer_when_active'])

    def test_negative_idle_wait_is_rejected(self):
        with patch.object(automation, 'load_config', return_value={'automation': {'idle_minutes': -1}}):
            with self.assertRaises(ValueError):
                automation.settings()

    def setUp(self):
        permit = patch('scripts.device_activity.require_permission')
        permit.start()
        self.addCleanup(permit.stop)
        config = patch.object(automation, 'load_config', return_value={})
        config.start()
        self.addCleanup(config.stop)
        self.enterContext(patch.object(automation, 'prepare_recent_market', return_value={}))

    def test_cycle_failure_does_not_stop_recurring_schedule(self):
        with tempfile.TemporaryDirectory() as folder:
            stop = Path(folder) / "stop"

            def stop_during_retry(_seconds):
                stop.touch()

            args = type("Args", (), {"stop_file": stop, "once": False})()
            options = {"start_delay_minutes": 0, "close_game_after_round": True,
                       "interval_minutes": 30}
            with patch.object(automation, "run_cycle", side_effect=RuntimeError("broken")) as cycle, \
                 patch("scripts.desktop_runtime.close_game", return_value={"closed": True}), \
                 patch.object(automation.time, "sleep", side_effect=stop_during_retry), \
                 patch.object(automation.traceback, "print_exc"):
                automation.run_schedule(args, options)
            cycle.assert_called_once()

    def test_no_action_daily_cycle_prints_human_summary_without_idle_wait(self):
        import io
        from contextlib import redirect_stdout
        from scripts.device_activity import UserActive

        stream = io.StringIO()
        state = {
            'producing': [
                {'station': 'workbench', 'nextCollectAt': '2026-12-27T07:30:50'},
                {'station': 'tech_center', 'nextCollectAt': '2026-12-27T09:00:28'},
            ]
        }
        with tempfile.TemporaryDirectory() as folder, redirect_stdout(stream), \
             patch.object(automation, 'ROOT', Path(folder)), \
             patch.object(automation, 'load_config', return_value={'price_strategy': {'enabled': True}}), \
             patch.object(automation, 'assert_input_allowed', side_effect=UserActive('busy')), \
             patch.object(automation, 'prepare_recent_market', return_value={'gameRequired': False, 'plan': {'selected': []}}), \
             patch.object(game, 'compute_next_action', return_value=state), \
             patch.object(game, '_load_production_state', return_value={'saleBatches': {}}):
            args = type('Args', (), {'stop_file': None, 'once': True})()
            automation.run_schedule(args, automation.DEFAULTS)
        output = stream.getvalue()
        self.assertIn('巡检完成：2 台生产中（最早 07:30 工作台到期），待售 0 批，本轮无需启动游戏。', output)
        self.assertIn('"gameActive": false', output)

    def test_round_timeout_in_recurring_schedule_logs_calm_summary_without_traceback(self):
        import io
        from contextlib import redirect_stdout
        from scripts.round_runtime import RoundTimeout

        stream = io.StringIO()
        with tempfile.TemporaryDirectory() as folder, redirect_stdout(stream):
            stop = Path(folder) / 'stop'

            def stop_after_sleep(_seconds):
                stop.touch()

            args = type('Args', (), {'stop_file': stop, 'once': False})()
            with patch.object(automation, 'load_config', return_value={'price_strategy': {'enabled': True}}), \
                 patch.object(automation, 'run_daily_cycle', side_effect=RoundTimeout('本轮已到240秒，不再发起新交易，准备退出')), \
                 patch.object(automation.time, 'sleep', side_effect=stop_after_sleep), \
                 patch.object(automation.traceback, 'print_exc') as tb:
                automation.run_schedule(args, automation.DEFAULTS)
        tb.assert_not_called()
        self.assertIn('240 秒安全上限', stream.getvalue())

    def test_completion_preempts_thirty_minute_price_check(self):
        now = datetime(2026, 9, 8, 10)
        state = {"producing": [{"nextCollectAt": (now + timedelta(minutes=5)).isoformat()}]}
        self.assertEqual(automation.next_delay(state, 30, now), 420)
        state["producing"][0]["nextCollectAt"] = (now + timedelta(hours=6)).isoformat()
        self.assertEqual(automation.next_delay(state, 30, now), 1800)
        self.assertEqual(automation.next_delay({"producing": []}, 30, now), 1800)
        self.assertEqual(automation.next_delay({"producing": []}, 30, now, 300), 1500)
        self.assertEqual(automation.next_delay({"producing": []}, 30, now, 1900), 1700)

    def test_invalid_schedule_is_rejected(self):
        for values in ({"interval_minutes": 0}, {"start_delay_minutes": -1}, {"interval_minutes": "30"}):
            with patch.object(automation, "load_config", return_value={"automation": values}):
                with self.assertRaises(ValueError):
                    automation.settings()


class ScheduledSaleTests(unittest.TestCase):
    def test_aged_batch_profit_is_checked_on_total_not_rounded_unit_price(self):
        state = game._load_production_state()
        state['saleBatches']['batch'].update(quantity=10, fullMaterialCost=605)
        game._save_production_state(state)
        self.quote.update(currentQuantity=10, maxQuantity=10, expectedIncome=606)
        rule = {'minimumNetUnitPrice': 1, 'grossFloor': None, 'reason': 'held_24h', 'fullMaterialCost': 605}
        with patch.object(game, 'sell_market_selected_item', return_value={'success': True}):
            self.assertEqual(automation.sell_batch('batch', rule=rule)['status'], 'listed')
        state['saleBatches']['batch']['status'] = 'pending'
        game._save_production_state(state)
        self.quote['expectedIncome'] = 605
        with patch.object(game, 'sell_market_selected_item') as sell:
            self.assertEqual(automation.sell_batch('batch', rule=rule)['status'], 'waiting_price')
            sell.assert_not_called()

    def test_recent_rule_checks_gross_floor_separately(self):
        self.quote['lowestPrice'] = 99
        with patch.object(game, 'sell_market_selected_item') as sell:
            result = automation.sell_batch('batch', rule={'minimumNetUnitPrice': 1, 'grossFloor': 100})
            self.assertEqual(result['status'], 'waiting_price')
            sell.assert_not_called()
            self.close_mock.assert_called_once_with()

    def test_aged_batch_can_sell_below_original_estimate(self):
        self.quote['expectedIncome'] = 40000
        with patch.object(game, 'sell_market_selected_item', return_value={'success': True}):
            result = automation.sell_batch('batch', rule={'minimumNetUnitPrice': 39000, 'grossFloor': None})
        self.assertEqual(result['status'], 'listed')

    def test_no_op_prepared_round_never_starts_game(self):
        with patch.object(automation.production, 'run_round') as run:
            result = automation.run_cycle(prepared={'gameRequired': False, 'plan': {'selected': []}})
        run.assert_not_called()
        self.assertEqual(result['status'], 'no_action')

    def test_cycle_continues_across_stacks_but_stops_at_price_or_batch_limit(self):
        for outcomes in (["partially_listed", "partially_listed", "listed"],
                         ["partially_listed", "waiting_price"]):
            with patch.object(automation.production, "build_plan", return_value={'selected': []}), \
                 patch.object(automation.production, "read_settings", return_value={}), \
                 patch.object(automation.production, "run_round", return_value={"cnuid": TEST_UID}), \
                 patch.object(automation, "sell_batch", side_effect=[{"status": s} for s in outcomes]) as sell, \
                 patch.object(auto_trade, "return_to_manufacturing"):
                result = automation.run_cycle(self.prepared)
            self.assertEqual(sell.call_count, len(outcomes))
            self.assertEqual([s["status"] for s in result["sales"]], outcomes)

    def test_missing_inventory_batch_does_not_block_later_batches(self):
        game._save_production_state({"stations": {}, "saleBatches": {
            "missing": {"status": "pending", "itemName": "missing", "quantity": 1, "expectedRevenue": 100},
            "later": {"status": "pending", "itemName": "later", "quantity": 1, "expectedRevenue": 100}}})
        with patch.object(automation.production, "build_plan", return_value={'selected': []}), \
             patch.object(automation.production, "read_settings", return_value={}), \
             patch.object(automation.production, "run_round", return_value={"cnuid": TEST_UID}), \
             patch.object(automation, "sell_batch", side_effect=[
                 auto_trade.InventorySelectionError("not found"), {"status": "waiting_price"}]) as sell, \
             patch.object(auto_trade, "return_to_manufacturing"):
            result = automation.run_cycle(self.prepared)
        self.assertEqual(sell.call_count, 2)
        self.assertEqual([sale["status"] for sale in result["sales"]],
                         ["inventory_not_found", "waiting_price"])

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "state.json"
        self.patch = patch.object(game, "PRODUCTION_STATE_PATH", self.path)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.enterContext(game.production_account(TEST_UID))
        game._save_production_state({"stations": {}, "saleBatches": {"batch": {
            "itemName": "M2肌肉注射剂", "quantity": 1, "expectedRevenue": 41847, "status": "pending"}}})
        self.prepared = {'gameRequired': True, 'plan': {'selected': []}, 'curves': {}}
        self.enterContext(patch.object(automation.daily_strategy, 'cached_curve', return_value={'sell': True, 'current': 1000000, 'sellFloor': 1}))
        self.enterContext(patch.object(game, 'compute_next_action', return_value={}))
        self.quote = {"itemTitle": "M2肌肉注射剂", "currentQuantity": 1, "maxQuantity": 6,
                      "expectedIncome": 41847, "usedSlots": 1, "maxSlots": 13, "screenshotPath": "test.png"}
        self.open_patch = patch.object(auto_trade, "open_sale_dialog", return_value=self.quote)
        self.open_patch.start()
        self.addCleanup(self.open_patch.stop)
        self.close_patch = patch.object(auto_trade, "close_sale_dialog")
        self.close_mock = self.close_patch.start()
        self.addCleanup(self.close_patch.stop)

    def test_low_price_waits_without_submission(self):
        self.quote["expectedIncome"] = 41846
        with patch.object(game, "sell_market_selected_item") as sell:
            self.assertEqual(automation.sell_batch("batch")["status"], "waiting_price")
        sell.assert_not_called()
        self.close_mock.assert_called_once_with()
        self.assertEqual(game._load_production_state()["saleBatches"]["batch"]["status"], "pending")

    def test_full_slots_wait_without_submission(self):
        self.quote["maxSlots"] = 0
        with patch.object(game, "sell_market_selected_item") as sell:
            self.assertEqual(automation.sell_batch("batch")["status"], "waiting_slots")
        sell.assert_not_called()
        self.close_mock.assert_called_once_with()

    def test_identity_and_quantity_mismatch_never_submit(self):
        for field, value in (("itemTitle", "M2"), ("currentQuantity", 6)):
            original = self.quote[field]
            self.quote[field] = value
            with patch.object(game, "sell_market_selected_item") as sell:
                with self.assertRaises(ValueError):
                    automation.sell_batch("batch")
                sell.assert_not_called()
            self.quote[field] = original

    def test_write_ahead_state_survives_crash_and_blocks_retry(self):
        def fail(*args, **kwargs):
            self.assertEqual(game._load_production_state()["saleBatches"]["batch"]["status"], "submitting")
            raise OSError("interrupted")
        with patch.object(game, "sell_market_selected_item", side_effect=fail):
            with self.assertRaises(OSError):
                automation.sell_batch("batch")
        with patch.object(game, "sell_market_selected_item") as sell:
            with self.assertRaisesRegex(RuntimeError, "禁止自动重试"):
                automation.sell_batch("batch")
            sell.assert_not_called()

    def test_confirmed_listing_is_never_submitted_twice(self):
        with patch.object(game, "sell_market_selected_item", return_value={"success": True}) as sell:
            self.assertEqual(automation.sell_batch("batch")["status"], "listed")
            sell.assert_called_once_with("M2肌肉注射剂", expected_quote=self.quote, button_text="上架")
            with self.assertRaises(RuntimeError):
                automation.sell_batch("batch")
            self.assertEqual(sell.call_count, 1)

    def test_ambiguous_outcome_requires_review(self):
        with patch.object(game, "sell_market_selected_item", return_value={"success": False, "reason": "unconfirmed"}):
            with self.assertRaises(RuntimeError):
                automation.sell_batch("batch")
        self.assertEqual(game._load_production_state()["saleBatches"]["batch"]["status"], "needs_review")

    def test_ammo_stack_is_split_without_exceeding_original_batch(self):
        state = game._load_production_state()
        state["saleBatches"]["batch"].update(quantity=120, expectedRevenue=12000)
        game._save_production_state(state)
        self.quote.update(currentQuantity=60, maxQuantity=60, expectedIncome=6000)
        with patch.object(game, "sell_market_selected_item", return_value={"success": True}) as sell:
            self.assertEqual(automation.sell_batch("batch")["remainingQuantity"], 60)
            self.assertEqual(automation.sell_batch("batch")["status"], "listed")
            with self.assertRaises(RuntimeError):
                automation.sell_batch("batch")
            self.assertEqual(sell.call_count, 2)

    def test_merged_old_inventory_only_fills_remaining_manufactured_allowance(self):
        state = game._load_production_state()
        state["saleBatches"]["batch"].update(quantity=120, expectedRevenue=12000)
        game._save_production_state(state)
        quotes = [{**self.quote, "currentQuantity": qty, "maxQuantity": stack, "expectedIncome": qty * 100}
                  for qty, stack in ((60, 60), (57, 57), (3, 60))]
        with patch.object(auto_trade, "open_sale_dialog", side_effect=quotes) as open_dialog, \
             patch.object(game, "sell_market_selected_item", return_value={"success": True}) as sell:
            for remaining in (60, 3, 0):
                self.assertEqual(automation.sell_batch("batch")["remainingQuantity"], remaining)
        self.assertEqual([call.args[1] for call in open_dialog.call_args_list], [120, 60, 3])
        self.assertEqual(sum(call.kwargs["expected_quote"]["currentQuantity"] for call in sell.call_args_list), 120)
        self.assertEqual(game._load_production_state()["saleBatches"]["batch"]["status"], "listed")

    def test_quote_change_waits_without_marking_inventory_as_listed(self):
        with patch.object(game, "sell_market_selected_item", return_value={"success": False, "reason": "sale_quote_changed"}):
            self.assertEqual(automation.sell_batch("batch")["status"], "waiting_quote")
        self.close_mock.assert_called_once_with()
        self.assertEqual(game._load_production_state()["saleBatches"]["batch"]["status"], "pending")

    def test_listed_and_preview_do_not_dismiss_dialog(self):
        self.assertEqual(automation.sell_batch("batch", preview=True)["status"], "preview")
        self.close_mock.assert_not_called()
        with patch.object(game, "sell_market_selected_item", return_value={"success": True}):
            self.assertEqual(automation.sell_batch("batch")["status"], "listed")
        self.close_mock.assert_not_called()


class CollectionAndNavigationTests(unittest.TestCase):
    def test_listing_income_loading_rechecks_whole_quote_without_clicking_again(self):
        image = Image.new('RGB', (1920, 1080))
        name = '高级头盔维修组合'
        items = [{'text': name, 'box': {'x': 30, 'y': 100, 'width': 35}}]
        overview = [{'text': '请选择要上架的道具'}, {'text': '上架数量2/15'}]
        blank = {'itemTitle': name, 'currentQuantity': 1, 'maxQuantity': 2,
                 'expectedIncome': None, 'lowestPrice': 404630, 'screenshotPath': 'loading.png'}
        ready = {**blank, 'expectedIncome': 351259, 'lowestPrice': 404631, 'screenshotPath': 'ready.png'}
        for last, calls in ((ready, 2), (blank, 3)):
            with self.subTest(ready=last is ready), \
                 patch.object(auto_trade, 'open_sale_overview', return_value=(image, overview, 'overview.png')), \
                 patch.object(auto_trade, 'inventory_scroll_position', return_value=(0, 10)), \
                 patch.object(game, 'take_screenshot', return_value='frame.png'), \
                 patch.object(game, '_load_screenshot', return_value=image), \
                 patch.object(game, 'read_rapidocr_items', return_value={'items': items}), \
                 patch.object(game, 'scroll', return_value=True), \
                 patch.object(game, '_click_client_point', return_value=True) as click, \
                 patch.object(game, 'read_market_sale_detail_state', side_effect=[blank, last, last]) as read, \
                 patch.object(auto_trade.time, 'sleep'):
                self.assertEqual(auto_trade.open_sale_dialog(name, 1), last)
                self.assertEqual(read.call_count, calls)
                self.assertEqual(click.call_count, 1)

    def test_small_fmj_label_is_enlarged_before_matching_and_checks_full_name(self):
        image = Image.new('RGB', (1920, 1080))
        calibre = {'text': '45', 'box': {'x': 19, 'y': 502, 'width': 18,
                   'left': 10, 'right': 28, 'top': 496, 'bottom': 508}}
        enlarged = {'text': 'FMJA', 'box': {'x': 90, 'y': 111}}
        overview = [{'text': '请选择要上架的道具'}, {'text': '上架数量3/15'}]
        for title in ('.45 ACP FMJ', '.45 ACP Super'):
            quote = {'itemTitle': title, 'currentQuantity': 180, 'maxQuantity': 360}
            with self.subTest(title=title), \
                 patch.object(auto_trade, 'open_sale_overview', return_value=(image, overview, 'overview.png')), \
                 patch.object(auto_trade, 'inventory_scroll_position', return_value=(0, 10)), \
                 patch.object(game, 'take_screenshot', return_value='frame.png'), \
                 patch.object(game, '_load_screenshot', return_value=image), \
                 patch.object(game, 'read_rapidocr_items', side_effect=[
                     {'items': [calibre]}, {'items': [{'text': enlarged['text'], 'box': dict(enlarged['box'])}]}]) as read, \
                 patch.object(game, 'scroll', return_value=True), \
                 patch.object(game, '_click_client_point', return_value=True) as click, \
                 patch.object(game, 'press_key'), \
                 patch.object(game, 'read_market_sale_detail_state', return_value=quote), \
                 patch.object(auto_trade.time, 'sleep'):
                if title == '.45 ACP FMJ':
                    self.assertEqual(auto_trade.open_sale_dialog('.45 ACP FMJ', 180), quote)
                else:
                    with self.assertRaises(auto_trade.InventorySelectionError):
                        auto_trade.open_sale_dialog('.45 ACP FMJ', 180)
                self.assertEqual(click.call_args.args[0], (1253, 689))
                self.assertEqual(read.call_count, 2)

    def test_fmj_two_line_caption_recovers_after_empty_capture(self):
        image = Image.new('RGB', (1920, 1080))
        items = [{'text': text, 'box': {'x': 30, 'y': y, 'width': 35}}
                 for text, y in (('.45', 100), ('FMJ', 120))]
        overview = [{'text': '请选择要上架的道具'}, {'text': '上架数量2/15'}]
        quote = {'itemTitle': '.45 ACP FMJ', 'currentQuantity': 180, 'maxQuantity': 180}
        with patch.object(auto_trade, 'open_sale_overview', return_value=(image, overview, 'overview.png')), \
             patch.object(auto_trade, 'inventory_scroll_position', return_value=(0, 10)) as position, \
             patch.object(game, 'take_screenshot', return_value='frame.png'), \
             patch.object(game, '_load_screenshot', return_value=image), \
             patch.object(game, 'read_rapidocr_items', side_effect=[{'items': []}, {'items': items}]), \
             patch.object(game, 'scroll', return_value=True) as scroll, \
             patch.object(game, '_click_client_point', return_value=True), \
             patch.object(game, 'read_market_sale_detail_state', return_value=quote), \
             patch.object(auto_trade.time, 'sleep'):
            self.assertEqual(auto_trade.open_sale_dialog('.45 ACP FMJ', 180), quote)
        position.assert_called_once()
        scroll.assert_called_once()

    def test_persistent_empty_inventory_is_reported_without_scrolling_past_it(self):
        image = Image.new('RGB', (1920, 1080))
        overview = [{'text': '请选择要上架的道具'}, {'text': '上架数量2/15'}]
        with patch.object(auto_trade, 'open_sale_overview', return_value=(image, overview, 'overview.png')), \
             patch.object(auto_trade, 'inventory_scroll_position') as position, \
             patch.object(game, 'take_screenshot', return_value='frame.png'), \
             patch.object(game, '_load_screenshot', return_value=image), \
             patch.object(game, 'read_rapidocr_items', return_value={'items': []}) as read, \
             patch.object(game, 'scroll', return_value=True) as scroll, \
             patch.object(auto_trade.time, 'sleep'):
            with self.assertRaisesRegex(auto_trade.InventorySelectionError, '连续三次'):
                auto_trade.open_sale_dialog('.45 ACP FMJ', 180)
        self.assertEqual(read.call_count, 3)
        position.assert_not_called()
        scroll.assert_called_once()

    def test_quantity_slider_uses_centered_dialog_in_both_aspect_ratios(self):
        for size, expected_y in (((1920, 1080), 557), ((2560, 1600), 823)):
            image = Image.new('RGB', size)
            quote = {'itemTitle': '.45 ACP FMJ', 'currentQuantity': 60, 'maxQuantity': 237,
                     'screenshotPath': 'frame.png'}
            final_quote = {**quote, 'currentQuantity': 180}
            with self.subTest(size=size), \
                 patch.object(game, '_load_screenshot', return_value=image), \
                 patch.object(game, '_click_client_point', return_value=True) as click, \
                 patch.object(game, 'read_market_sale_detail_state', return_value=final_quote), \
                 patch.object(auto_trade.time, 'sleep'):
                self.assertEqual(auto_trade.set_sale_quantity(quote, '.45 ACP FMJ', 180), final_quote)
            self.assertEqual(click.call_args.args[0][1], expected_y)

    def test_quantity_slider_nudges_large_stack_beyond_two_units(self):
        image = Image.new('RGB', (1920, 1080))
        quote = {'itemTitle': '7.62x39mm PS', 'currentQuantity': 60, 'maxQuantity': 1020,
                 'screenshotPath': 'frame.png'}
        after_slider = {**quote, 'currentQuantity': 177}
        final_quote = {**quote, 'currentQuantity': 180}
        with patch.object(game, '_load_screenshot', return_value=image), \
             patch.object(game, '_click_client_point', return_value=True) as click, \
             patch.object(game, 'read_market_sale_detail_state', side_effect=[after_slider, final_quote]), \
             patch.object(auto_trade.time, 'sleep'):
            self.assertEqual(auto_trade.set_sale_quantity(quote, '7.62x39mm PS', 180), final_quote)
        # 1 initial slider click + 3 '+' clicks (177 -> 180).
        self.assertEqual(click.call_count, 4)
        self.assertEqual([c.args[0][0] for c in click.call_args_list[1:]], [int(1920 * 0.777)] * 3)

    def test_quantity_slider_recenters_then_fails_closed_if_still_far(self):
        image = Image.new('RGB', (1920, 1080))
        quote = {'itemTitle': '7.62x39mm PS', 'currentQuantity': 60, 'maxQuantity': 3000,
                 'screenshotPath': 'frame.png'}
        # First slider misses by +25 (>15), recenter lands at 184 (-4 -> 4 '-' clicks -> 180).
        with patch.object(game, '_load_screenshot', return_value=image), \
             patch.object(game, '_click_client_point', return_value=True) as click, \
             patch.object(game, 'read_market_sale_detail_state', side_effect=[
                 {**quote, 'currentQuantity': 155},
                 {**quote, 'currentQuantity': 184},
                 {**quote, 'currentQuantity': 180},
             ]), \
             patch.object(auto_trade.time, 'sleep'):
            result = auto_trade.set_sale_quantity(quote, '7.62x39mm PS', 180)
        self.assertEqual(result['currentQuantity'], 180)
        # 1 slider + 1 recenter slider + 4 '-' clicks.
        self.assertEqual(click.call_count, 6)
        self.assertEqual([c.args[0][0] for c in click.call_args_list[2:]], [int(1920 * 0.588)] * 4)

        # Stuck far away even after recenter fails closed.
        with patch.object(game, '_load_screenshot', return_value=image), \
             patch.object(game, '_click_client_point', return_value=True), \
             patch.object(game, 'read_market_sale_detail_state', side_effect=[
                 {**quote, 'currentQuantity': 100},
                 {**quote, 'currentQuantity': 100},
             ]), \
             patch.object(auto_trade.time, 'sleep'):
            with self.assertRaisesRegex(RuntimeError, '准确上架数量'):
                auto_trade.set_sale_quantity(quote, '7.62x39mm PS', 180)

    def test_caliber_prefix_fragment_never_matches_ammo_and_bound_click_never_presses_esc(self):
        # Truncated caliber fragments from 3x grid column splits (e.g. MK47 '7.62x39m') must not match '7.62x39mm PS'.
        for frag in ('7.62x39', '7.62x39m', '7.62x39mm', '7.62x3'):
            self.assertIsNone(auto_trade._caption_match_rank('7.62x39mm PS', frag), frag)
        self.assertIsNotNone(auto_trade._caption_match_rank('7.62x39mm PS', '7.62x39mm PS'))

        # Clicking a bound item that fails to open the modal (modalOpen=False) must NOT press Esc,
        # and must continue to open the next sellable tile on the same page.
        image = Image.new('RGB', (1920, 1080))
        overview = [{'text': '请选择要上架的道具'}, {'text': '上架数量0/9'}]
        page_items = [
            {'text': 'GN 久战重型夜视头盔', 'box': {'x': 100, 'y': 100, 'width': 80}},
            {'text': 'GN 久战重型夜视头盔', 'box': {'x': 100, 'y': 260, 'width': 80}},
        ]
        bound_quote = {'modalOpen': False, 'itemTitle': '35.0/35.0', 'lowestPrice': None, 'maxQuantity': None}
        sellable_quote = {
            'modalOpen': True, 'itemTitle': 'GN 久战重型夜视头盔',
            'currentQuantity': 1, 'maxQuantity': 1, 'expectedIncome': 250000,
            'screenshotPath': 'frame.png',
        }
        with patch.object(auto_trade, 'open_sale_overview', return_value=(image, overview, 'overview.png')), \
             patch.object(auto_trade, 'inventory_scroll_position', return_value=(0, 10)), \
             patch.object(game, 'take_screenshot', return_value='frame.png'), \
             patch.object(game, '_load_screenshot', return_value=image), \
             patch.object(game, 'read_rapidocr_items', return_value={'items': page_items}), \
             patch.object(game, 'scroll', return_value=True), \
             patch.object(game, '_click_client_point', return_value=True) as click, \
             patch.object(game, 'press_key') as press_key, \
             patch.object(game, 'read_market_sale_detail_state', side_effect=[bound_quote, sellable_quote]), \
             patch.object(auto_trade.time, 'sleep'):
            result = auto_trade.open_sale_dialog('GN 久战重型夜视头盔', 1)
        self.assertEqual(result, sellable_quote)
        self.assertEqual(click.call_count, 2)
        press_key.assert_not_called()

    def test_top_navigation_capture_includes_sale_inventory_heading(self):
        image = Image.new("RGB", (1920, 1080))
        with patch.object(game, "take_screenshot", return_value="frame.png"), \
             patch.object(game, "_load_screenshot", return_value=image), \
             patch.object(game, "read_rapidocr_items", return_value={"items": []}) as read:
            auto_trade.read_screen(top_only=True)
        self.assertEqual(read.call_args.args[0].size, (1920, 216))

    def test_market_navigation_retries_until_sale_tab_is_visible(self):
        image = Image.new("RGB", (1920, 1080))
        trading = [{'text': text, 'box': {'x': x, 'y': 50}}
                   for text, x in (('交易行', 700), ('特勤处', 850))]
        sale = [{'text': text, 'box': {'x': x, 'y': 110}}
                for text, x in (('出售', 300), ('购买', 400))]
        with patch.object(auto_trade, "read_screen", side_effect=[
                (image, trading, "1.png"), (image, trading, "2.png"),
                (image, sale, "3.png")]), \
             patch.object(game, "_click_client_point", return_value=True) as click, \
             patch.object(auto_trade.time, "sleep"):
            self.assertEqual(auto_trade.open_market(), (image, sale, "3.png"))
        self.assertEqual(click.call_count, 2)

    def test_sale_tab_on_second_navigation_row_is_clickable(self):
        image = Image.new("RGB", (1920, 1080))
        sale = [{"text": "①出售", "box": {"x": 310, "y": 110}}]
        with patch.object(game, "_click_client_point", return_value=True) as click, \
             patch.object(auto_trade.time, "sleep"):
            auto_trade.click_unique("出售", sale, top_only=True, image=image)
        click.assert_called_once_with((310, 110))

    def test_sale_overview_waits_through_transition_frame(self):
        image = Image.new("RGB", (1920, 1080))
        sale = [{"text": "出售", "box": {"x": 310, "y": 110}}]
        overview = [{"text": "请选择要上架的道具", "box": {"x": 400, "y": 155}}]
        with patch.object(auto_trade, "open_market", return_value=(image, sale, "market.png")), \
             patch.object(auto_trade, "click_unique"), \
             patch.object(auto_trade, "read_screen", side_effect=[
                 (image, [], "black.png"), (image, overview, "overview.png")]), \
             patch.object(auto_trade.time, "sleep"):
            self.assertEqual(auto_trade.open_sale_overview(), (image, overview, "overview.png"))

    def test_sale_overview_reuses_current_sale_tab_without_redundant_click(self):
        image = Image.new("RGB", (1920, 1080))
        already_sale = [
            {"text": "出售", "box": {"x": 310, "y": 110}},
            {"text": "上架数量 1/9", "box": {"x": 140, "y": 155}},
            {"text": "请选择要上架的道具", "box": {"x": 1240, "y": 155}},
        ]
        with patch.object(auto_trade, "open_market", return_value=(image, already_sale, "already.png")), \
             patch.object(auto_trade, "click_unique") as click, \
             patch.object(auto_trade, "read_screen") as read:
            self.assertEqual(auto_trade.open_sale_overview(), (image, already_sale, "already.png"))
        click.assert_not_called()
        read.assert_not_called()

    def test_two_line_ammo_caption_still_requires_exact_dialog_identity(self):
        image = Image.new("RGB", (2560, 1600))
        items = [{"text": text, "box": {"x": 30, "y": y, "width": 35}}
                 for text, y in ((".45", 100), ("Super", 120))]
        overview = [{"text": "请选择要上架的道具"}, {"text": "上架数量2/15"}]
        for title, matches in ((".45 ACP Super", True), (".45 ACP FMJ", False)):
            quote = {"itemTitle": title, "currentQuantity": 60, "maxQuantity": 60}
            with patch.object(auto_trade, "open_sale_overview", return_value=(image, overview, "overview.png")), \
                 patch.object(auto_trade, "inventory_scroll_position", return_value=(0, 10)), \
                 patch.object(game, "take_screenshot", return_value="frame.png"), \
                 patch.object(game, "_load_screenshot", return_value=image), \
                 patch.object(game, "read_rapidocr_items", return_value={"items": items}), \
                 patch.object(game, "scroll", return_value=True), \
                 patch.object(game, "_click_client_point", return_value=True), \
                 patch.object(game, "press_key"), \
                 patch.object(game, "read_market_sale_detail_state", return_value=quote), \
                 patch.object(auto_trade.time, "sleep"):
                if matches:
                    self.assertEqual(auto_trade.open_sale_dialog(".45 ACP Super", 120), quote)
                else:
                    with self.assertRaisesRegex(RuntimeError, "完整名称不一致"):
                        auto_trade.open_sale_dialog(".45 ACP Super", 120)

    def test_missing_dialog_title_fails_as_identity_mismatch(self):
        quote = {"itemTitle": None, "currentQuantity": 60, "maxQuantity": 120,
                 "screenshotPath": "frame.png"}
        with self.assertRaisesRegex(RuntimeError, "完整名称不匹配"):
            auto_trade.set_sale_quantity(quote, ".45 ACP Super", 120)

    def test_hover_tooltip_candidate_retries_at_scroll_pointer(self):
        image = Image.new("RGB", (2560, 1600))
        items = [{"text": "QJB201轻机枪", "box": {"x": 230, "y": 418, "width": 80}}]
        overview = [{"text": "请选择要上架的道具"}, {"text": "上架数量2/15"}]
        missing = {"itemTitle": None, "currentQuantity": None, "maxQuantity": None}
        quote = {"itemTitle": "QJB201轻机枪", "currentQuantity": 1, "maxQuantity": 1,
                 "singleItem": True, "expectedIncome": 100000, "screenshotPath": "detail.png"}
        with patch.object(auto_trade, "open_sale_overview", return_value=(image, overview, "overview.png")), \
             patch.object(auto_trade, "inventory_scroll_position", return_value=(0, 10)), \
             patch.object(game, "take_screenshot", return_value="frame.png"), \
             patch.object(game, "_load_screenshot", return_value=image), \
             patch.object(game, "read_rapidocr_items", return_value={"items": items}), \
             patch.object(game, "scroll", return_value=True), \
             patch.object(game, "_click_client_point", return_value=True) as click, \
             patch.object(game, "read_market_sale_detail_state", side_effect=[missing, quote]), \
             patch.object(auto_trade.time, "sleep"):
            result = auto_trade.open_sale_dialog("QJB201轻机枪", 1)
        self.assertEqual(result["itemTitle"], "QJB201轻机枪")
        self.assertEqual(click.call_args_list[-1].args[0], (2380, 1040))

    def test_another_idle_station_does_not_confirm_target_collection(self):
        with patch.object(game, 'check_teqinchu_overview', return_value={'success': False}), \
             patch.object(game, 'take_screenshot', return_value='notice.png'), \
             patch.object(game, '_load_screenshot', return_value=Image.new('RGB', (1920, 1080))), \
             patch.object(game, 'read_rapidocr_items', return_value={'items': []}), \
             patch.object(game, "_load_production_state", return_value={"stations": {
            "workbench": {"itemName": "ammo", "outputQuantity": 120}}}), \
             patch.object(game, "click_collect_button_if_visible", return_value={"clicked": True, "identityVerified": True}), \
             patch.object(game, "dismiss_possible_reward_overlay"), \
             patch.object(game, "check_teqinchu_idle_slot", side_effect=lambda station_name: {'success': station_name == 'tech_center'}) as idle, \
             patch.object(game, "_record_collected_production") as record, \
             patch.object(game.time, "sleep"):
            self.assertFalse(game.collect_station_if_complete("workbench", ensure_window=False)["collected"])
            record.assert_not_called()
            idle.assert_called_once_with(station_name='workbench')

    def test_inventory_backdrop_animation_does_not_change_scroll_position(self):
        positions = []
        for shade in (30, 55):
            image = Image.new("RGB", (2560, 1600), (shade, shade, shade))
            ImageDraw.Draw(image).line((2430, 1105, 2430, 1463), fill=(125, 125, 125))
            positions.append(auto_trade.inventory_scroll_position(image))
        self.assertEqual(positions[0], positions[1])
        with self.assertRaisesRegex(RuntimeError, "滚动条"):
            auto_trade.inventory_scroll_position(Image.new("RGB", (2560, 1600)))


if __name__ == "__main__":
    unittest.main()
