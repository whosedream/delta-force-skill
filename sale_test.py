"""Preview or submit one explicitly configured listing from an open sale dialog."""

import argparse
import json
from datetime import datetime
from pathlib import Path

from scripts.app_paths import app_root
from scripts.config import load_config
from scripts.desktop_runtime import check_game_size, operation_lock
from scripts.games import delta_force as game

ROOT = app_root()


def validate_quote(quote, options):
    name = options["item_name"].strip()
    quantity = options["quantity"]
    minimum = options["minimum_unit_price"]
    if not name or type(quantity) is not int or quantity <= 0 or type(minimum) is not int or minimum <= 0:
        raise ValueError("请填写物品完整名称、正整数数量和最低税后单价。")
    if game._normalize_sale_item_text(quote.get("itemTitle") or "") != game._normalize_sale_item_text(name):
        raise ValueError("待售物品名称与配置不一致，停止上架。")
    if quote.get("currentQuantity") != quantity:
        raise ValueError("窗口上架数量与配置不一致，请调整数量后重新预览。")
    income = quote.get("expectedIncome")
    if type(income) is not int or income <= 0:
        raise ValueError("未能识别预计收入，停止上架。")
    if income < minimum * quantity:
        raise ValueError(f"税后单价 {income / quantity:.2f} 低于设置的 {minimum}，停止上架。")
    # Detail dialog shows required slots / currently available slots.
    if (type(quote.get("usedSlots")) is not int or type(quote.get("maxSlots")) is not int
            or quote["usedSlots"] <= 0 or quote["usedSlots"] > quote["maxSlots"]):
        raise ValueError("无法确认有空闲上架栏位，停止上架。")
    return {"itemName": name, "quantity": quantity, "expectedIncome": income,
            "netUnitPrice": income / quantity, "minimumNetUnitPrice": minimum}


def run(submit=False):
    options = load_config()["sale_test"]
    check_game_size()
    quote = game.read_market_sale_detail_state()
    print(json.dumps({"quote": quote}, ensure_ascii=False, indent=2), flush=True)
    checked = validate_quote(quote, options)
    image = game._load_screenshot(quote["screenshotPath"])
    ocr = game.read_rapidocr_items(image)
    buttons = [item for item in ocr["items"] if item["text"].strip() == "上架"]
    if len(buttons) != 1:
        raise ValueError("没有识别到唯一的交易行“上架”按钮，请打开交易行上架窗口。")
    result = {"preview": checked, "submitted": False, "screenshotPath": quote["screenshotPath"]}
    if submit:
        # Re-read immediately before submitting; a changed name, quantity or income stops the test.
        final_quote = game.read_market_sale_detail_state()
        final_checked = validate_quote(final_quote, options)
        if final_checked != checked:
            raise ValueError("出售预览已变化，请重新读取预览后再执行。")
        sale = game.sell_market_selected_item(item_name=options["item_name"], expected_quote=final_quote, button_text="上架")
        submitted = any(step.get("action") == "click_market_sell_button" and step.get("success") for step in sale["steps"])
        result.update(submitted=submitted, sale=sale)
        if not sale["success"]:
            result["warning"] = "提交结果未确认，可能已经上架。请检查交易行；不要直接重试。"
    folder = ROOT / "logs" / "sale_tests"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (datetime.now().strftime("%Y%m%d_%H%M%S_%f") + ".json")
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
    if result.get("warning"):
        raise RuntimeError(result["warning"])
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="只预览；--submit 执行一次测试上架。")
    parser.add_argument("--submit", action="store_true")
    args = parser.parse_args(argv)
    with operation_lock():
        run(args.submit)


if __name__ == "__main__":
    main()
