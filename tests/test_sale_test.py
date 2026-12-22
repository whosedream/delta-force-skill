import unittest
from unittest.mock import Mock, patch

import sale_test
from PIL import Image
from scripts.games import delta_force as game


class SaleGuardTests(unittest.TestCase):
    def test_single_weapon_requires_known_title_and_permanent_listing_heading(self):
        for title, banner, expected in (("QJB201轻机枪", "上架物品", 1),
                                        ("QJB201轻机枪", "", None),
                                        (".45 ACP Super", "上架物品", None)):
            with patch.object(game, "take_screenshot", return_value="frame.png"), \
                 patch.object(game, "_load_screenshot", return_value=Image.new("RGB", (2560, 1600))), \
                 patch.object(game, "read_rapidocr_items", return_value={"items": [
                     {"text": title, "box": {"y": 42}}, {"text": "130713", "box": {"y": 137}},
                     {"text": "113588", "box": {"y": 456}}, {"text": banner, "box": {"y": 582}}]}) as ocr:
                quote = game.read_market_sale_detail_state()
                ocr.assert_called_once()
            self.assertEqual(quote["currentQuantity"], expected)
            self.assertIsNone(quote["maxSlots"])

    def test_combined_quote_separates_fields_and_rereads_changed_income(self):
        base = [{"text": "M2肌肉注射剂", "box": {"y": 42}},
                {"text": "68,125", "box": {"y": 137}},
                {"text": "1/1", "box": {"y": 242}},
                {"text": "1/12", "box": {"y": 347}},
                {"text": "上架物品", "box": {"y": 582}},
                {"text": "999999", "box": {"y": 90}}]
        with patch.object(game, "take_screenshot", side_effect=["first.png", "second.png"]), \
             patch.object(game, "_load_screenshot", return_value=Image.new("RGB", (2560, 1600))), \
             patch.object(game, "read_rapidocr_items", side_effect=[
                 {"items": base + [{"text": str(value), "box": {"y": 456}}]} for value in (58927, 58000)]) as ocr:
            first, second = game.read_market_sale_detail_state(), game.read_market_sale_detail_state()
        self.assertEqual((first["currentQuantity"], first["maxSlots"]), (1, 12))
        self.assertEqual((first["expectedIncome"], second["expectedIncome"]), (58927, 58000))
        self.assertEqual(ocr.call_count, 2)

    def setUp(self):
        self.options = {"item_name": ".45 ACP Super", "quantity": 1, "minimum_unit_price": 1000}
        self.quote = {"success": True, "itemTitle": ".45 ACP Super", "currentQuantity": 1,
                      "maxQuantity": 60, "expectedIncome": 1200, "usedSlots": 1, "maxSlots": 8,
                      "screenshotPath": "test.png"}

    def test_substring_name_does_not_pass(self):
        self.quote["itemTitle"] = "45"
        with self.assertRaisesRegex(ValueError, "名称"):
            sale_test.validate_quote(self.quote, self.options)

    def test_missing_title_is_reported_as_invalid_quote(self):
        self.quote['itemTitle'] = None
        with self.assertRaisesRegex(ValueError, '名称'):
            sale_test.validate_quote(self.quote, self.options)

    def test_armor_condition_suffix_keeps_exact_base_name(self):
        self.options["item_name"] = "GN 久战重型夜视头盔"
        self.quote["itemTitle"] = "GN 久战重型夜视头盔（全新）"
        sale_test.validate_quote(self.quote, self.options)
        self.quote["itemTitle"] = "GN 久战重型夜视头盔 全新）"
        sale_test.validate_quote(self.quote, self.options)
        self.quote["itemTitle"] = "GN 久战重型夜视头盔（全新"
        sale_test.validate_quote(self.quote, self.options)
        for name in ("GN 久战重型夜视头盔（破损）", "久战重型夜视头盔（全新）"):
            self.quote["itemTitle"] = name
            with self.assertRaisesRegex(ValueError, "名称"):
                sale_test.validate_quote(self.quote, self.options)

    def test_larger_quantity_does_not_pass(self):
        self.quote["currentQuantity"] = 60
        with self.assertRaisesRegex(ValueError, "数量"):
            sale_test.validate_quote(self.quote, self.options)

    def test_below_threshold_does_not_pass(self):
        self.quote["expectedIncome"] = 999
        with self.assertRaisesRegex(ValueError, "低于"):
            sale_test.validate_quote(self.quote, self.options)

    def test_missing_income_does_not_pass(self):
        self.quote["expectedIncome"] = None
        with self.assertRaisesRegex(ValueError, "收入"):
            sale_test.validate_quote(self.quote, self.options)

    def test_full_listing_slots_do_not_pass(self):
        self.quote["maxSlots"] = 0
        with self.assertRaisesRegex(ValueError, "栏位"):
            sale_test.validate_quote(self.quote, self.options)

    def test_exact_quote_passes(self):
        self.assertEqual(sale_test.validate_quote(self.quote, self.options)["netUnitPrice"], 1200)

    def test_last_available_slot_is_usable(self):
        self.quote["maxSlots"] = 1
        self.assertEqual(sale_test.validate_quote(self.quote, self.options)["quantity"], 1)

    def test_price_change_at_submission_never_clicks(self):
        changed = {**self.quote, "expectedIncome": 900}
        with patch.object(game, "read_market_sale_detail_state", return_value=changed), \
             patch.object(game, "_load_screenshot", return_value=object()), \
             patch.object(game, "_click_client_point_pyautogui") as click:
            result = game.sell_market_selected_item(self.options["item_name"], expected_quote=self.quote, button_text="上架")
            self.assertFalse(result["success"])
            self.assertEqual(result["reason"], "sale_quote_changed")
            click.assert_not_called()

    def test_uncertain_input_is_not_repeated_with_another_backend(self):
        with patch.object(game, "read_market_sale_detail_state", return_value=self.quote), \
             patch.object(game, "_load_screenshot", return_value=object()), \
             patch.object(game, "read_rapidocr_items", return_value={"items": [
                 {"text": "上架", "box": {"x": 100, "y": 100}}]}), \
             patch.object(game, "read_market_sale_overview_state", return_value={}), \
             patch.object(game, "_click_client_point", return_value=False) as click, \
             patch.object(game, "_click_client_point_pyautogui") as other_click, \
             patch.object(game.time, "sleep"):
            result = game.sell_market_selected_item(self.options["item_name"], expected_quote=self.quote, button_text="上架")
        self.assertFalse(result["success"])
        click.assert_called_once()
        other_click.assert_not_called()

    def test_existing_listing_does_not_confirm_a_new_submission(self):
        for occupied, expected in ((7, False), (8, True)):
            overview = {"listingCountText": ".45 ACP Super", "hasListingControls": True,
                        "usedSlots": occupied, "maxSlots": 15}
            with patch.object(game, "read_market_sale_detail_state", side_effect=[self.quote, {}]), \
                 patch.object(game, "_load_screenshot", return_value=object()), \
                 patch.object(game, "read_rapidocr_items", return_value={"items": [
                     {"text": "上架", "box": {"x": 100, "y": 100}}]}), \
                 patch.object(game, "read_market_sale_overview_state", return_value=overview), \
                 patch.object(game, "_click_client_point", return_value=True), \
                 patch.object(game.time, "sleep"):
                result = game.sell_market_selected_item(self.options["item_name"], expected_quote=self.quote, button_text="上架")
            self.assertEqual(result["success"], expected)

    def test_single_weapon_submission_uses_observed_overview_slot_count(self):
        quote = {**self.quote, "itemTitle": "QJB201轻机枪", "maxQuantity": 1,
                 "singleItem": True, "maxSlots": 13,
                 "slotOverview": {"usedSlots": 2, "maxSlots": 15, "screenshotPath": "overview.png"}}
        raw = {**quote, "maxSlots": None}
        with patch.object(game, "read_market_sale_detail_state", side_effect=[raw, {}]), \
             patch.object(game, "_load_screenshot", return_value=object()), \
             patch.object(game, "read_rapidocr_items", return_value={"items": [
                 {"text": "上架", "box": {"x": 100, "y": 100}}]}), \
             patch.object(game, "read_market_sale_overview_state", return_value={
                 "listingCountText": "QJB201轻机枪", "hasListingControls": True, "usedSlots": 3, "maxSlots": 15}), \
             patch.object(game, "_click_client_point", return_value=True) as click, \
             patch.object(game.time, "sleep"):
            result = game.sell_market_selected_item("QJB201轻机枪", expected_quote=quote, button_text="上架")
        self.assertTrue(result["success"])
        click.assert_called_once()

    def test_new_item_success_notice_confirms_even_when_slot_count_is_unchanged(self):
        notice = ".45 ACP Super已成功上架,售卖结果会以邮件通知"
        for before_notice, after_notice, expected in (("", notice, True), (notice, notice, False),
                                                       ("", "M2肌肉注射剂已成功上架", False)):
            overview = {"listingCountText": ".45 ACP Super", "hasListingControls": True,
                        "usedSlots": 7, "maxSlots": 15, "ocrTexts": [after_notice]}
            with patch.object(game, "read_market_sale_detail_state", side_effect=[self.quote, {}]), \
                 patch.object(game, "_load_screenshot", return_value=object()), \
                 patch.object(game, "read_rapidocr_items", return_value={"items": [
                     {"text": "上架", "box": {"x": 100, "y": 100}}, {"text": before_notice}]}), \
                 patch.object(game, "read_market_sale_overview_state", return_value=overview), \
                 patch.object(game, "_click_client_point", return_value=True), \
                 patch.object(game.time, "sleep"):
                result = game.sell_market_selected_item(self.options["item_name"], expected_quote=self.quote, button_text="上架")
            self.assertEqual(result["success"], expected)
            if expected:
                self.assertEqual(result["confirmationMethod"], "success_notice")

    def test_caliber_ctc_duplicate_x_confirms_exact_listing_overview_without_loosening_variant(self):
        quote = {**self.quote, "itemTitle": "7.62×39mm PS", "currentQuantity": 180,
                 "maxQuantity": 300, "expectedIncome": 74469, "usedSlots": 1, "maxSlots": 9}
        self.assertEqual(game._normalize_market_item_text("7.62×x39mm PS"), game._normalize_sale_item_text("7.62×39mm PS"))
        self.assertEqual(game._normalize_market_item_text("4.6x×30mm Subsonic SX"), game._normalize_sale_item_text("4.6x30mm Subsonic SX"))
        self.assertNotEqual(game._normalize_market_item_text("7.62×x39mm BP"), game._normalize_sale_item_text("7.62×39mm PS"))
        self.assertEqual(game._normalize_market_item_text("XX测试"), "xx测试")

        for overview_title, used_slots, expected in (
            ("7.62×x39mm PS", 1, True),
            ("7.62×x39mm PS", 0, False),
            ("7.62×x39mm BP", 1, False),
        ):
            overview = {
                "listingCountText": f"上架数量{used_slots}/9\n7.62x39m可mPS已成功上架\n{overview_title}\nx180\n查看\n下架",
                "hasListingControls": True,
                "usedSlots": used_slots,
                "maxSlots": 9,
                "ocrTexts": ["7.62x39m可mPS已成功上架", overview_title, "查看", "下架"],
            }
            with patch.object(game, "read_market_sale_detail_state", side_effect=[quote, {}]), \
                 patch.object(game, "_load_screenshot", return_value=object()), \
                 patch.object(game, "read_rapidocr_items", return_value={"items": [
                     {"text": "上架", "box": {"x": 1310, "y": 748}}]}), \
                 patch.object(game, "read_market_sale_overview_state", return_value=overview), \
                 patch.object(game, "_click_client_point", return_value=True), \
                 patch.object(game.time, "sleep"):
                result = game.sell_market_selected_item("7.62x39mm PS", expected_quote=quote, button_text="上架")
            self.assertEqual(result["success"], expected)
            if expected:
                self.assertEqual(result["confirmationMethod"], "overview")

    def test_confirmed_listing_skips_redundant_post_click_detail_ocr(self):
        overview = {
            "listingCountText": ".45 ACP Super\n上架数量8/15\n查看\n下架",
            "hasListingControls": True,
            "usedSlots": 8,
            "maxSlots": 15,
            "ocrTexts": [".45 ACP Super已成功上架,售卖结果会以邮件通知"],
            "screenshotPath": "after_overview.png",
        }
        with patch.object(game, "read_market_sale_detail_state", side_effect=[self.quote]) as detail, \
             patch.object(game, "_load_screenshot", return_value=object()), \
             patch.object(game, "read_rapidocr_items", return_value={"items": [
                 {"text": "上架", "box": {"x": 100, "y": 100}}]}), \
             patch.object(game, "read_market_sale_overview_state", return_value=overview), \
             patch.object(game, "_click_client_point", return_value=True), \
             patch.object(game.time, "sleep"):
            result = game.sell_market_selected_item(self.options["item_name"], expected_quote=self.quote, button_text="上架")
        self.assertTrue(result["success"])
        self.assertEqual(result["confirmationMethod"], "success_notice")
        self.assertEqual(detail.call_count, 1)


if __name__ == "__main__":
    unittest.main()
