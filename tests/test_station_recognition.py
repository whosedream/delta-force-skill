import json
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from scripts.games import delta_force as game
from tests.consensus_fixtures import VERIFIED_SAFE
from scripts import rapidocr_reader


class OverviewRecoveryTests(unittest.TestCase):
    def test_map_sidebar_labels_are_not_manufacturing_cards(self):
        for x, expected in ((1520, False), (580, True)):
            with self.subTest(x=x), patch.multiple(game,
                _load_screenshot=Mock(return_value=Image.new('RGB', (1920, 1080))),
                read_rapidocr_items=Mock(return_value={'items': []}),
                _find_station_anchor=Mock(return_value={'x': x, 'y': 430}),
            ):
                result = game.check_teqinchu_overview(screenshot_path='frame.png')
                self.assertEqual(result['success'], expected)

    def test_overview_idle_is_forwarded_even_without_countdown(self):
        with patch.object(game, 'read_teqinchu_overview_remaining_times', return_value={
                'success': False, 'idleStations': ['workbench'], 'screenshotPath': 'frame.png'}):
            result = game.sync_overview_remaining_times()
        self.assertEqual(result['idleStations'], ['workbench'])

    def test_overview_identifies_idle_without_additional_ocr(self):
        image = Image.new('RGB', (1920, 1080))
        ocr = {'items': [{'text': '空闲中', 'score': 1, 'box': {'x': 100, 'y': 300}}]}
        with patch.multiple(game,
            take_screenshot=Mock(return_value='frame.png'), _load_screenshot=Mock(return_value=image),
            read_rapidocr_items=Mock(return_value=ocr),
            check_teqinchu_overview=Mock(return_value={'success': True, 'foundStations': {
                'workbench': {'x': 100, 'y': 100, 'width': 60, 'height': 30}}}),
        ):
            result = game.read_teqinchu_overview_remaining_times()
            self.assertEqual(result['idleStations'], ['workbench'])
            game.read_rapidocr_items.assert_called_once()

    def test_station_completion_reuses_one_frame_ocr(self):
        image=Image.new('RGB',(1920,1080))
        with patch.multiple(game,
            take_screenshot=Mock(return_value='frame.png'), _load_screenshot=Mock(return_value=image),
            read_rapidocr_items=Mock(return_value={'items':[]}),
            _find_station_anchor=Mock(return_value={'x':583,'y':617,'width':67,'height':28}),
            _find_yellow_complete_badge=Mock(return_value={'found':True}),
            _find_yellow_slot_highlight=Mock(return_value=None),
            find_all_template_matches=Mock(return_value=[]),
            _station_due_for_collect=Mock(return_value=(False,None)),
        ):
            self.assertTrue(game.check_station_complete('armor_bench')['complete'])
            game.read_rapidocr_items.assert_called_once()

    def test_target_idle_check_cannot_use_another_station_slot(self):
        image=Image.new('RGB',(1920,1080))
        ocr={'items':[{'text':'空闲中','score':1,'box':{'x':150,'y':400}}]}
        for x, expected in ((600,False),(150,True)):
            with self.subTest(x=x), patch.multiple(game,
                take_screenshot=Mock(return_value='frame.png'), _load_screenshot=Mock(return_value=image),
                read_rapidocr_items=Mock(return_value=ocr),
                _find_station_anchor=Mock(return_value={'x':x,'y':200,'width':100,'height':30}),
            ):
                self.assertEqual(game.check_teqinchu_idle_slot(station_name='workbench')['success'],expected)
                game.read_rapidocr_items.assert_called_once()

    def test_idle_detection_avoids_four_repeated_full_frame_reads(self):
        for slots, calls in (([], 0), ([{"x": 1}], 1)):
            with self.subTest(slots=slots), patch.multiple(game,
                take_screenshot=Mock(return_value="fresh.png"),
                _load_screenshot=Mock(return_value=Image.new("RGB", (2560, 1600))),
                _find_idle_slots=Mock(return_value=slots),
                read_rapidocr_items=Mock(return_value={"items": []}),
                _find_station_anchor=Mock(return_value={"x": 1}),
                _idle_slot_for_station=Mock(return_value=True),
            ):
                result = game._detect_visual_idle_stations()
                self.assertEqual(result, list(game.STATIONS) if slots else [])
                self.assertEqual(game.read_rapidocr_items.call_count, calls)
                for call in game._find_station_anchor.call_args_list:
                    self.assertEqual(call.kwargs["ocr"], {"items": []})

    def test_countdown_reuses_the_same_overview_ocr(self):
        ocr = {"items": [{"text": "01:00:00", "score": 1, "box": {"x": 100, "y": 100}}]}
        with patch.multiple(game,
            take_screenshot=Mock(return_value="fresh.png"),
            _load_screenshot=Mock(return_value=Image.new("RGB", (2560, 1600))),
            read_rapidocr_items=Mock(return_value=ocr),
            check_teqinchu_overview=Mock(return_value={"success": True, "foundStations": {"workbench": {"x": 100, "y": 100}}}),
            _station_overview_card_roi=Mock(return_value=(0, 0, 200, 200)),
            _ensure_teqinchu_overview=Mock(),
        ):
            result = game.read_teqinchu_overview_remaining_times()
            self.assertEqual(result["stations"]["workbench"]["remainingSeconds"], 3600)
            game.read_rapidocr_items.assert_called_once()
            game.take_screenshot.assert_called_once()
            game.check_teqinchu_overview.assert_called_once_with(screenshot_path="fresh.png", ocr=ocr)
            game._ensure_teqinchu_overview.assert_not_called()

    def test_collection_only_checks_stations_without_a_fresh_countdown(self):
        with patch.multiple(game,
            ensure_game_window_front=Mock(return_value={"success": True}),
            check_game_safe_for_automation=Mock(return_value={"safe": True}),
            dismiss_possible_reward_overlay=Mock(return_value={}),
            collect_station_if_complete=Mock(return_value={"collected": True}),
            take_screenshot=Mock(return_value="fresh.png"), record_collection=Mock(),
        ), patch.object(game.time, "sleep"):
            result = game.collect_completed_stations(skip_stations=("tech_center", "pharmacy_station", "armor_bench"))
            game.collect_station_if_complete.assert_called_once_with("workbench", background=False, ensure_window=False)
            game.dismiss_possible_reward_overlay.assert_not_called()
            self.assertEqual(result["collected"], ["workbench"])

    def test_collection_subtab_returns_to_manufacturing_before_becoming_safe(self):
        with patch.multiple(game,
            check_teqinchu_overview=Mock(side_effect=[{"success": False}, {"success": False}, {"success": False}, {"success": True}]),
            check_teqinchu_idle_slot=Mock(return_value={"success": False}),
            enter_game_by_tab_prompt=Mock(return_value={"success": True}),
            detect_text_by_ocr=Mock(return_value={"found": True, "bestMatch": {"matchType": "exact"}}),
            click_text_by_ocr=Mock(return_value={"clicked": True}),
        ), patch.object(game.time, "sleep"):
            result = game.check_game_safe_for_automation()
            self.assertTrue(result["safe"])
            self.assertEqual([call.args[0] for call in game.click_text_by_ocr.call_args_list], ["特勤处", "升级制造"])


class CompletionBadgeTests(unittest.TestCase):
    def test_title_anchors_find_card_edge_badges_without_marking_idle_station(self):
        image = Image.new("RGB", (2560, 1600), (30, 30, 30))
        draw = ImageDraw.Draw(image)
        # Badge locations measured from the live overview; workbench is idle.
        for x, y in ((580, 534), (580, 1002), (1052, 1002)):
            draw.rectangle((x - 4, y - 9, x + 4, y + 8), fill=(245, 210, 80))
        for name, x, y, complete in (
            ("tech_center", 317, 434, True),
            ("workbench", 777, 434, False),
            ("pharmacy_station", 305, 902, True),
            ("armor_bench", 777, 902, True),
        ):
            with self.subTest(station=name):
                anchor = {"x": x, "y": y, "width": 90, "height": 37, "source": "rapidocr"}
                roi = game._station_complete_roi(anchor, image.size)
                badge = game._find_yellow_complete_badge(image, roi)
                self.assertEqual(badge is not None, complete)


class RecipeSelectionTests(unittest.TestCase):
    def test_transaction_deadline_stops_before_scanning_another_recipe(self):
        from scripts.round_runtime import RoundTimeout
        with patch.object(game, '_station_has_active_production', return_value=(False, None)), \
             patch('scripts.round_runtime.require_transaction', side_effect=RoundTimeout('deadline')), \
             patch.object(game, 'evaluate_production_item') as evaluate:
            with self.assertRaises(RoundTimeout):
                game.produce_station_item('armor_bench', 'DICH 训练头盔')
        evaluate.assert_not_called()

    def test_price_change_confirm_roi_covers_live_dialog_button(self):
        image = Image.new("RGB", (1920, 1080), (15, 25, 30))
        ImageDraw.Draw(image).rectangle((826, 728, 1094, 780), fill=(15, 150, 100))
        with patch.multiple(game,
            take_screenshot=Mock(return_value="test.png"),
            _load_screenshot=Mock(return_value=image),
        ):
            result = game.find_price_change_confirm_button()
            self.assertTrue(result["found"])
            self.assertEqual((result["button"]["x"], result["button"]["y"]), (960, 754))

    def test_exact_fill_cost_accepts_live_low_confidence_result(self):
        config = {"fill_confirm_cost": {"roi": ["0", "0", "100", "100"], "kind": "number"}}
        with patch.object(rapidocr_reader, "_load_reader_config", return_value=config), \
             patch.object(rapidocr_reader, "read_rapidocr_items", return_value={
                 "items": [{"text": "8,050", "score": 0.8469}], "engine": "rapidocr"
             }):
            result = rapidocr_reader.read_rapidocr_value(
                Image.new("RGB", (100, 100)), "delta-force", "fill_confirm_cost")
            self.assertTrue(result["success"])
            self.assertEqual(result["value"], 8050)

    def test_start_is_confirmed_when_countdown_and_abort_button_are_detected_separately(self):
        with patch.multiple(game,
            _station_has_active_production=Mock(return_value=(False, None)),
            evaluate_production_item=Mock(return_value={"profitKnown": True, "expectedProfit": 100, "outputQuantity": 180}),
            ensure_manufacturing=Mock(return_value=VERIFIED_SAFE),
            check_station_state=Mock(return_value={"state": "idle"}),
            click_station_idle_slot=Mock(return_value={"clicked": True}),
            click_item_by_ocr_text=Mock(return_value={"clicked": True}),
            take_screenshot=Mock(return_value="test.png"),
            _load_screenshot=Mock(return_value=Image.new("RGB", (2560, 1600))),
            read_rapidocr_items=Mock(return_value={"items": [{"text": ".45 ACP FMJ * 180"}]}),
            read_screen_metric=Mock(return_value={"success": False}),
            prepare_materials_if_needed=Mock(return_value={"success": True}),
            click_produce_button=Mock(return_value={"clicked": True}),
            find_button=Mock(return_value={"x": 2200, "y": 1450, "text": "中止"}),
            read_rapidocr_value=Mock(return_value={"success": True, "value": 18000, "text": "剩余时间：05:00:00"}),
            _record_station_production=Mock(),
            record_production=Mock(),
        ), patch.object(game.time, "sleep"):
            result = game.produce_station_item("workbench", ".45 ACP FMJ", ensure_window=False)
            self.assertTrue(result["success"])
            self.assertTrue(result["productionInProgress"])
            game._record_station_production.assert_called_once()

    def test_start_is_confirmed_when_ocr_reads_abort_without_countdown(self):
        with patch.multiple(game,
            _station_has_active_production=Mock(return_value=(False, None)),
            evaluate_production_item=Mock(return_value={"profitKnown": True, "expectedProfit": 100, "outputQuantity": 1}),
            ensure_manufacturing=Mock(return_value=VERIFIED_SAFE),
            check_station_state=Mock(return_value={"state": "idle"}),
            click_station_idle_slot=Mock(return_value={"clicked": True}),
            click_item_by_ocr_text=Mock(return_value={"clicked": True}),
            take_screenshot=Mock(return_value="test.png"),
            _load_screenshot=Mock(return_value=Image.new("RGB", (2560, 1600))),
            read_rapidocr_items=Mock(return_value={"items": [{"text": "高级头盔维修组合"}]}),
            read_screen_metric=Mock(return_value={"success": False}),
            prepare_materials_if_needed=Mock(return_value={"success": True}),
            click_produce_button=Mock(return_value={"clicked": True}),
            find_button=Mock(return_value=None),
            read_rapidocr_value=Mock(return_value={"success": False, "value": None, "text": "不 中止"}),
            _record_station_production=Mock(),
            record_production=Mock(),
        ), patch.object(game.time, "sleep"):
            result = game.produce_station_item("pharmacy_station", "高级头盔维修组合", ensure_window=False)
            self.assertTrue(result["success"])
            self.assertTrue(result["abortVisible"])
            game._record_station_production.assert_called_once()

    def test_alternative_uses_its_own_economics_and_result_is_serializable(self):
        with patch.multiple(game,
            ensure_game_window_front=Mock(return_value={"success": True}),
            check_game_safe_for_automation=Mock(return_value={"safe": True}),
            dismiss_possible_reward_overlay=Mock(return_value={}),
            produce_station_item=Mock(side_effect=[
                {"success": False, "reason": "item_not_selected"}, {"success": True},
            ]),
            _ensure_teqinchu_overview=Mock(return_value=({"success": True}, [])),
            take_screenshot=Mock(return_value="test.png"),
        ), patch.object(game.time, "sleep"):
            result = game.produce_station_items({"workbench": ["A", "B"]},
                economic_overrides={"A": {"expectedRevenue": 900}, "B": {"expectedRevenue": 100}})
            calls = game.produce_station_item.call_args_list
            self.assertEqual(calls[1].kwargs["economic_overrides"], {"expectedRevenue": 100})
            self.assertTrue(result["success"])
            json.dumps(result)

    def test_unavailable_material_stops_before_any_partial_purchase(self):
        for text in ("军需处/交易行暂无售卖", "前去兑换"):
            with self.subTest(text=text), patch.multiple(game,
                detect_text_by_ocr=Mock(return_value={"found": True}),
                click_text_by_ocr=Mock(return_value={"clicked": True}),
                read_screen_metric=Mock(return_value={"success": True, "value": 100, "screenshotPath": "test.png"}),
                _load_screenshot=Mock(return_value=Image.new("RGB", (2560, 1600))),
                read_rapidocr_items=Mock(return_value={"items": [{"text": text}]}),
                click_fill_confirm=Mock(), press_key=Mock(),
            ):
                result = game.prepare_materials_if_needed(expected_revenue=1000)
                self.assertEqual(result["reason"], "materials_not_purchasable")
                game.click_fill_confirm.assert_not_called()

    def test_quantity_and_shorter_ammo_name_are_not_recipe_matches(self):
        items = [
            {"text": text, "score": score, "box": {"x": 200, "y": y}}
            for text, score, y in (
                ("30", 0.99999, 1400),
                (".300 BLK", 0.9999, 1000),
                (".300 BLK TAC-TX", 0.97, 400),
            )
        ]
        found = game._find_ocr_item_candidate(items, game._normalize_ocr_match_text(".300 BLK TAC-TX"))
        self.assertEqual([item["text"] for item in found], [".300 BLK TAC-TX"])

    def test_wrong_or_unreadable_selected_title_stops_before_buying(self):
        for texts in ([], ["30"], [".50 BMG M10 RAZOR * 30"]):
            with self.subTest(texts=texts), patch.multiple(game,
                _station_has_active_production=Mock(return_value=(False, None)),
                evaluate_production_item=Mock(return_value={"profitKnown": True, "expectedProfit": 100}),
                ensure_manufacturing=Mock(return_value=VERIFIED_SAFE),
                check_station_state=Mock(return_value={"state": "idle"}),
                click_station_idle_slot=Mock(return_value={"clicked": True}),
                click_item_by_ocr_text=Mock(return_value={"clicked": True}),
                take_screenshot=Mock(return_value="test.png"),
                _load_screenshot=Mock(return_value=Image.new("RGB", (2560, 1600))),
                read_rapidocr_items=Mock(return_value={"items": [{"text": text} for text in texts]}),
                prepare_materials_if_needed=Mock(),
                click_produce_button=Mock(),
            ), patch.object(game.time, "sleep"):
                result = game.produce_station_item("workbench", ".300 BLK TAC-TX", ensure_window=False)
                self.assertEqual(result["reason"], "selected_item_mismatch")
                game.prepare_materials_if_needed.assert_not_called()
                game.click_produce_button.assert_not_called()

    def test_duration_parser_never_misreads_item_model_numbers_as_countdown(self):
        from scripts.rapidocr_reader import parse_duration_text

        for bad in ("OLIGHT WARRIOR 3S战术手电", "3S", "M4A1 2S", "5.7x28mm SS190", "Lv.1"):
            self.assertIsNone(parse_duration_text(bad), bad)
            self.assertIsNone(game._parse_duration_text(bad), bad)
        for text, expected in (
            ("06:44:55", 24295),
            ("剩余时间 08:59:58", 32398),
            ("1小时30分20秒", 5420),
            ("45秒", 45),
            ("2h 15m 5s", 8105),
        ):
            self.assertEqual(parse_duration_text(text), expected, text)
            self.assertEqual(game._parse_duration_text(text), expected, text)


if __name__ == "__main__":
    unittest.main()
