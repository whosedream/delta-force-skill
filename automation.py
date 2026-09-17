"""Scheduled manufacturing and listing of recorded production batches."""

import argparse
import json
import math
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path

import production
import sale_test
from scripts.config import load_config
from scripts.desktop_runtime import operation_lock
from scripts.device_activity import ActivityMonitor, UserActive, assert_input_allowed
from scripts.games import delta_force as game

ROOT = Path(__file__).resolve().parent
DEFAULTS = {"interval_minutes": 30, "start_delay_minutes": 0,
            "idle_minutes": 5, "close_game_after_round": True, "defer_when_active": True}


def settings():
    options = {**DEFAULTS, **load_config().get("automation", {})}
    for key in ("interval_minutes", "start_delay_minutes", "idle_minutes"):
        if type(options[key]) is not int:
            raise ValueError(f"{key} 必须是整数。")
    if not 1 <= options["interval_minutes"] <= 1440 or not 0 <= options["start_delay_minutes"] <= 1440:
        raise ValueError("检查间隔应为 1–1440 分钟，首次延迟应为 0–1440 分钟。")
    if not 1 <= options["idle_minutes"] <= 120 or type(options["close_game_after_round"]) is not bool:
        raise ValueError("连续空闲时间应为 1–120 分钟，退出游戏开关必须为布尔值。")
    if type(options["defer_when_active"]) is not bool:
        raise ValueError("使用电脑时延后开关必须为布尔值。")
    return options


def next_delay(state, interval_minutes, now, elapsed_seconds=0):
    # Keep the interval measured from the round's start; never overlap missed ticks.
    interval = interval_minutes * 60
    check_delay = interval - int(elapsed_seconds) % interval
    finishes = [datetime.fromisoformat(item["nextCollectAt"]) for item in state["producing"]
                if item["nextCollectAt"]]
    if not finishes:
        return check_delay
    return min(check_delay, max(60, int((min(finishes) - now).total_seconds()) + 120))


def sell_batch(batch_id, *, preview=False):
    from scripts.auto_trade import open_sale_dialog

    state = game._load_production_state()
    batch = state["saleBatches"][batch_id]
    if batch["status"] != "pending":
        raise RuntimeError("批次不处于待售状态，禁止自动重试。")
    remaining = batch.get("remainingQuantity", batch["quantity"])
    minimum = math.ceil(batch["expectedRevenue"] / batch["quantity"])
    quote = open_sale_dialog(batch["itemName"], remaining)
    if type(quote.get("maxQuantity")) is not int or quote["maxQuantity"] <= 0:
        raise ValueError("未能确认库存可售数量。")
    quantity = min(remaining, quote["maxQuantity"])
    options = {"item_name": batch["itemName"], "quantity": quantity, "minimum_unit_price": minimum}
    if (type(quote.get("usedSlots")) is int and type(quote.get("maxSlots")) is int
            and quote["usedSlots"] > quote["maxSlots"]):
        return {"batchId": batch_id, "status": "waiting_slots", "quote": quote}
    # Validate identity, quantity and readable income even if price is too low.
    checked = sale_test.validate_quote(quote, {**options, "minimum_unit_price": 1})
    if checked["expectedIncome"] < minimum * quantity:
        return {"batchId": batch_id, "status": "waiting_price", "quote": quote,
                "minimumNetUnitPrice": minimum}
    sale_test.validate_quote(quote, options)
    if preview:
        return {"batchId": batch_id, "status": "preview", "quote": quote}
    # A crash or unknown click outcome remains blocked across process restarts.
    batch.update(status="submitting", quote=quote, attemptedAt=datetime.now().isoformat())
    game._save_production_state(state)
    result = game.sell_market_selected_item(batch["itemName"], expected_quote=quote, button_text="上架")
    batch["result"] = result
    if result["success"]:
        batch["remainingQuantity"] = remaining - quantity
        batch["status"] = "listed" if batch["remainingQuantity"] == 0 else "pending"
    elif result.get("reason") in ("sale_quote_changed", "sale_button_not_unique", "sell_detail_read_failed",
                                  "not_on_sale_detail_page", "sale_detail_item_mismatch"):
        batch["status"] = "pending"
    else:
        batch["status"] = "needs_review"
    game._save_production_state(state)
    if result.get("reason") == "sale_quote_changed":
        return {"batchId": batch_id, "status": "waiting_quote", "result": result}
    if not result["success"]:
        raise RuntimeError(f"上架未完成或结果不明：{result.get('reason')}。请检查交易行及批次记录。")
    return {"batchId": batch_id, "status": "listed" if batch["status"] == "listed" else "partially_listed",
            "remainingQuantity": batch["remainingQuantity"], "result": result}


def run_cycle():
    cycle_started = time.monotonic()
    state = game._load_production_state()
    uncertain = [key for key, batch in state.get("saleBatches", {}).items()
                 if batch["status"] in ("submitting", "needs_review")]
    if uncertain:
        raise RuntimeError(f"上次上架结果待人工核对，停止自动循环：{uncertain}")
    plan = production.build_plan(production.read_settings())
    market_finished = time.monotonic()
    print(json.dumps({"plan": plan}, ensure_ascii=False), flush=True)
    result = production.run_round(plan)
    sales_started = time.monotonic()
    batches = game._load_production_state().get("saleBatches", {})
    result["sales"] = []
    from scripts.auto_trade import InventorySelectionError
    for batch_id, batch in batches.items():
        if batch["status"] == "pending":
            while True:
                sale_started = time.monotonic()
                try:
                    sale = sell_batch(batch_id)
                except InventorySelectionError as exc:
                    sale = {"batchId": batch_id, "status": "inventory_not_found", "reason": str(exc)}
                sale["elapsedSeconds"] = round(time.monotonic() - sale_started, 2)
                result["sales"].append(sale)
                print(json.dumps(sale, ensure_ascii=False), flush=True)
                if sale["status"] != "partially_listed":
                    break
    if result["sales"]:
        from scripts.auto_trade import return_to_manufacturing
        return_to_manufacturing()
    result["cycleTimingsSeconds"] = {"market": round(market_finished - cycle_started, 2),
                                    "manufacturing": round(sales_started - market_finished, 2),
                                    "salesAndReturn": round(time.monotonic() - sales_started, 2),
                                    "total": round(time.monotonic() - cycle_started, 2)}
    print("本轮耗时：" + json.dumps(result["cycleTimingsSeconds"], ensure_ascii=False), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description="定时启动游戏、制造；仅上架已记录并领取的制造批次。")
    parser.add_argument("--run", action="store_true", help="执行制造和条件上架；默认仅打印配置及待售批次")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--stop-file", type=Path)
    args = parser.parse_args()
    options = settings()
    print(json.dumps({"automation": options, "saleBatches": game._load_production_state().get("saleBatches", {})},
                     ensure_ascii=False, indent=2), flush=True)
    if not args.run:
        return
    if not options["defer_when_active"]:
        print("开发调试：键鼠使用避让已关闭，桌面可操作时直接执行。", flush=True)
    with ActivityMonitor(options["idle_minutes"] if options["defer_when_active"] else 0):
        run_schedule(args, options)


def run_schedule(args, options):
    deadline = time.monotonic() + options["start_delay_minutes"] * 60
    while True:
        print("下次运行：" + (datetime.now() + timedelta(seconds=max(0, deadline-time.monotonic()))).isoformat(timespec="seconds"), flush=True)
        while time.monotonic() < deadline:
            if args.stop_file and args.stop_file.exists():
                print("定时任务已停止。", flush=True)
                return
            time.sleep(min(1, max(0, deadline - time.monotonic())))
        if args.stop_file and args.stop_file.exists():
            return
        started = time.monotonic()
        try:
            assert_input_allowed()
            close_when_finished = options["close_game_after_round"]
            game_exit = None
            try:
                result = run_cycle()
            except UserActive:
                close_when_finished = False
                raise
            finally:
                if close_when_finished:
                    from scripts.desktop_runtime import close_game
                    game_exit = close_game()
                    print("本轮已结束，游戏未运行。" if game_exit.get("alreadyClosed") else
                          "本轮已结束，游戏已正常退出；未售产物留待下次检查。", flush=True)
            if game_exit is not None:
                result["gameExit"] = game_exit
        except UserActive as exc:
            print(str(exc) + " 已暂停后续输入；空闲后重新核对页面和批次。", flush=True)
            deadline = time.monotonic() + 60
            continue
        except Exception as exc:
            print(f"本轮失败：{exc}；定时任务仍在运行，1 分钟后重新检查。", flush=True)
            traceback.print_exc()
            if args.once:
                raise
            deadline = time.monotonic() + 60
            continue
        logs = ROOT / "logs" / "automation"
        logs.mkdir(parents=True, exist_ok=True)
        (logs / (datetime.now().strftime("%Y%m%d_%H%M%S") + ".json")).write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        if args.once:
            return
        deadline = time.monotonic() + next_delay(result["state"], options["interval_minutes"], datetime.now(),
                                                time.monotonic() - started)


if __name__ == "__main__":
    with operation_lock():
        main()
