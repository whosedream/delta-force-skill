"""Scheduled manufacturing and listing of recorded production batches."""

import argparse
import json
import math
import time
import traceback
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path

import production
import sale_test
from scripts.app_paths import app_root
from scripts.config import load_config
from scripts.desktop_runtime import operation_lock
from scripts.device_activity import ActivityMonitor, UserActive, assert_input_allowed
from scripts.operation_control import WorkMode
from scripts import daily_strategy, round_runtime
from scripts.price_trends import CHINA
from scripts.games import delta_force as game

ROOT = app_root()
DEFAULTS = {"interval_minutes": 30, "start_delay_minutes": 0,
            "idle_minutes": 1, "close_game_after_round": True, "defer_when_active": True,
            "round_purchase_limit": 1000000}
STATION_LABELS = {
    "tech_center": "技术中心",
    "workbench": "工作台",
    "pharmacy_station": "制药台",
    "armor_bench": "防具台",
}


def format_idle_summary(state, sale_batches=None):
    producing = list((state or {}).get("producing") or [])
    pending_count = sum(1 for b in (sale_batches or {}).values()
                        if isinstance(b, dict) and b.get("status") == "pending")
    if producing:
        soonest = min(
            (item for item in producing if item.get("nextCollectAt")),
            key=lambda item: item["nextCollectAt"],
            default=None,
        )
        if soonest:
            st_name = STATION_LABELS.get(soonest.get("station", ""), soonest.get("station", ""))
            try:
                due_txt = datetime.fromisoformat(soonest["nextCollectAt"]).strftime("%H:%M")
            except ValueError:
                due_txt = str(soonest["nextCollectAt"])
            prod_txt = f"{len(producing)} 台生产中（最早 {due_txt} {st_name}到期）"
        else:
            prod_txt = f"{len(producing)} 台生产中"
    else:
        prod_txt = "暂无到期工位"
    sale_txt = f"待售 {pending_count} 批暂未到卖出线" if pending_count else "待售 0 批"
    return f"巡检完成：{prod_txt}，{sale_txt}，本轮无需启动游戏。"


def settings():
    options = {**DEFAULTS, **load_config().get("automation", {})}
    for key in ("interval_minutes", "start_delay_minutes", "idle_minutes"):
        if type(options[key]) is not int:
            raise ValueError(f"{key} 必须是整数。")
    if not 1 <= options["interval_minutes"] <= 1440 or not 0 <= options["start_delay_minutes"] <= 1440:
        raise ValueError("检查间隔应为 1–1440 分钟，首次延迟应为 0–1440 分钟。")
    if not 0 <= options["idle_minutes"] <= 120 or type(options["close_game_after_round"]) is not bool:
        raise ValueError("启动前空闲等待应为 0–120 分钟（0 表示不等待），退出游戏开关必须为布尔值。")
    if type(options["defer_when_active"]) is not bool:
        raise ValueError("使用电脑时延后开关必须为布尔值。")
    if type(options['round_purchase_limit']) is not int or options['round_purchase_limit'] <= 0:
        raise ValueError('本轮补料额度须为正整数')
    options['defer_when_active'] = True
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


def sell_batch(batch_id, *, preview=False, rule=None, scan=None):
    from scripts.auto_trade import close_sale_dialog, open_sale_dialog

    state = game._load_production_state()
    batch = state["saleBatches"][batch_id]
    if batch["status"] != "pending":
        raise RuntimeError("批次不处于待售状态，禁止自动重试。")
    remaining = batch.get("remainingQuantity", batch["quantity"])
    minimum = math.ceil(batch["expectedRevenue"] / batch["quantity"])
    if rule is not None:
        minimum = rule['minimumNetUnitPrice']
    quote = open_sale_dialog(batch["itemName"], remaining, scan=scan) if scan is not None else open_sale_dialog(batch["itemName"], remaining)
    if type(quote.get("maxQuantity")) is not int or quote["maxQuantity"] <= 0:
        raise ValueError("未能确认库存可售数量。")
    quantity = min(remaining, quote["maxQuantity"])
    options = {"item_name": batch["itemName"], "quantity": quantity, "minimum_unit_price": minimum}
    if (type(quote.get("usedSlots")) is int and type(quote.get("maxSlots")) is int
            and quote["usedSlots"] > quote["maxSlots"]):
        close_sale_dialog()
        return {"batchId": batch_id, "status": "waiting_slots", "quote": quote}
    # Validate identity, quantity and readable income even if price is too low.
    checked = sale_test.validate_quote(quote, {**options, "minimum_unit_price": 1})
    required_income = minimum * quantity
    if rule is not None and rule.get('reason') == 'held_24h':
        required_income = math.floor(rule['fullMaterialCost'] * quantity / batch['quantity']) + 1
    if rule is not None and rule['grossFloor'] is not None:
        if type(quote.get('lowestPrice')) is not int:
            raise ValueError('无法读取当前上架单价，禁止以税后收入替代分位比较')
        if quote['lowestPrice'] < rule['grossFloor']:
            close_sale_dialog()
            return {'batchId': batch_id, 'status': 'waiting_price', 'quote': quote, 'rule': rule}
    if checked["expectedIncome"] < required_income:
        close_sale_dialog()
        return {"batchId": batch_id, "status": "waiting_price", "quote": quote,
                "minimumNetUnitPrice": minimum, 'minimumNetIncome': required_income}
    sale_test.validate_quote(quote, options)
    if preview:
        return {"batchId": batch_id, "status": "preview", "quote": quote}
    round_runtime.require_transaction()
    # A crash or unknown click outcome remains blocked across process restarts.
    batch.update(status="submitting", quote=quote, attemptedAt=datetime.now().isoformat())
    game._save_production_state(state)
    result = game.sell_market_selected_item(batch["itemName"], expected_quote=quote, button_text="上架")
    batch["result"] = result
    if result["success"]:
        if scan is not None:
            scan.invalidate()
        batch["remainingQuantity"] = remaining - quantity
        batch["status"] = "listed" if batch["remainingQuantity"] == 0 else "pending"
    elif result.get("reason") in ("sale_quote_changed", "sale_button_not_unique", "sell_detail_read_failed",
                                  "not_on_sale_detail_page", "sale_detail_item_mismatch"):
        batch["status"] = "pending"
    else:
        batch["status"] = "needs_review"
    game._save_production_state(state)
    if result.get("reason") == "sale_quote_changed":
        close_sale_dialog()
        return {"batchId": batch_id, "status": "waiting_quote", "result": result}
    if not result["success"]:
        raise RuntimeError(f"上架未完成或结果不明：{result.get('reason')}。请检查交易行及批次记录。")
    return {"batchId": batch_id, "status": "listed" if batch["status"] == "listed" else "partially_listed",
            "remainingQuantity": batch["remainingQuantity"], "result": result}


def run_cycle(prepared=None, result=None):
    if prepared is None:
        raise RuntimeError('market_not_prepared')
    cycle_started = time.monotonic()
    if prepared is not None and not prepared['gameRequired']:
        return {'status': 'no_action', 'state': game.compute_next_action(), 'sales': []}
    plan = prepared['plan']
    market_finished = time.monotonic()
    print(json.dumps({'plan': {'sourceVersion': plan.get('sourceVersion'),
        'selected': [{'station': i['station'], 'itemName': i['itemName'], 'economics': i['economics']}
                     for i in plan['selected']]}}, ensure_ascii=False), flush=True)
    if result is None:
        result = {}
    result.setdefault('collection', {})
    result.setdefault('production', {})
    result.setdefault('warehouseFull', [])
    sales = result.setdefault('sales', [])
    timings = result.setdefault('stageTimings', {})
    phase, phase_started = 'manufacturing', time.monotonic()
    account = ExitStack()
    try:
        result.update(production.run_round(plan, result=result))
        account.enter_context(game.production_account(result.get('cnuid')))
        result['collection'] = result.get('collected', result['collection'])
        sales_started = time.monotonic()
        timings['manufacturing'] = round(sales_started - phase_started, 2)
        phase, phase_started = 'sales', sales_started
        batches = game._load_production_state().get('saleBatches', {})
        if any(b['status'] in ('submitting', 'needs_review') for b in batches.values()):
            raise RuntimeError('上次上架结果待人工核对，停止自动循环')
        from scripts.auto_trade import InventorySelectionError, InventoryScan, return_to_manufacturing
        scan = InventoryScan()
        attempted_sale = False
        for batch_id, batch in batches.items():
            if batch['status'] != 'pending':
                continue
            curve = daily_strategy.cached_curve(batch['itemName'], prepared, datetime.now(CHINA))
            if curve is None:
                sales.append({'batchId': batch_id, 'status': 'history_unavailable'})
                continue
            rule = daily_strategy.sale_rule(batch, curve, datetime.now(CHINA))
            if not rule['eligible']:
                sales.append({'batchId': batch_id, 'status': 'waiting_price', 'rule': rule})
                continue
            while True:
                sale_started = time.monotonic()
                sale = {'batchId': batch_id, 'status': 'checking'}
                sales.append(sale)
                try:
                    round_runtime.require_transaction()
                    attempted_sale = True
                    sale.update(sell_batch(batch_id, rule=rule, scan=scan) if rule is not None else sell_batch(batch_id))
                except InventorySelectionError as exc:
                    sale.update(status='inventory_not_found', reason=str(exc))
                except round_runtime.RoundTimeout as exc:
                    sale.update(status='interrupted', reason=str(exc))
                    raise
                except (RuntimeError, ValueError) as exc:
                    sale.update(status='failed', reason=str(exc))
                    raise
                finally:
                    sale['elapsedSeconds'] = round(time.monotonic() - sale_started, 2)
                print(json.dumps(sale, ensure_ascii=False), flush=True)
                if sale['status'] != 'partially_listed':
                    break
        if attempted_sale and not result['warehouseFull']:
            return_to_manufacturing()
        timings['sales'] = round(time.monotonic() - phase_started, 2)
        if result['warehouseFull']:
            confirmed_sale = any(s.get('status') in ('listed', 'partially_listed')
                                 and s.get('result', {}).get('success') is True for s in sales)
            if confirmed_sale:
                round_runtime.require_transaction()
                phase, phase_started = 'collectionRetry', time.monotonic()
                # Attach these containers before entering the retry so a timeout
                # preserves both the original notice and all completed actions.
                retry_progress = {'collection': {}, 'production': {}, 'stageTimings': {},
                    'blockedStations': [s for s in result.get('blockedStations', []) if s not in result['warehouseFull']]}
                result['collectionRetry'] = retry_progress['collection']
                if result['production']:
                    result['productionBeforeRetry'] = result['production']
                result['production'] = retry_progress['production']
                timings['retry'] = retry_progress['stageTimings']
                return_to_manufacturing()
                retry = production.run_round(plan, retry_stations=tuple(result['warehouseFull']), result=retry_progress)
                result['collectionRetry'] = retry.get('collected')
                result.update({key: value for key, value in retry.items()
                               if key not in ('collected', 'collection', 'stageTimings', 'timingsSeconds')})
            if result['warehouseFull']:
                result['reason'] = 'warehouse_full'
            elif result.get('blockedStations'):
                result['reason'] = 'collection_retry_unconfirmed'
            else:
                result.pop('reason', None)
        result['cycleTimingsSeconds'] = {'market': round(market_finished - cycle_started, 2),
                                        'manufacturing': round(sales_started - market_finished, 2),
                                        'salesAndReturn': round(time.monotonic() - sales_started, 2),
                                        'total': round(time.monotonic() - cycle_started, 2)}
        print('本轮耗时：' + json.dumps(result['cycleTimingsSeconds'], ensure_ascii=False), flush=True)
        return result
    finally:
        account.close()
        timings[phase] = round(time.monotonic() - phase_started, 2)
        timings['cycle'] = round(time.monotonic() - cycle_started, 2)


def main():
    parser = argparse.ArgumentParser(description="定时启动游戏、制造；仅上架已记录并领取的制造批次。")
    parser.add_argument("--run", action="store_true", help="执行制造和条件上架；默认仅打印配置及待售批次")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--stop-file", type=Path)
    parser.add_argument('--preview-strategy', action='store_true', help='仅生成近期行情策略，不操作游戏')
    parser.add_argument('--assume-idle', action='store_true', help='临时测试：不等待空闲，仍遵守面板许可与锁屏检查')
    parser.add_argument('--verify-at', nargs='+', type=datetime.fromisoformat, help='本次验收的本地时间，保留接管保护')
    pilot = parser.add_mutually_exclusive_group()
    pilot.add_argument('--workbench-preview', action='store_true', help='单次核对工作台详情，不交易')
    pilot.add_argument('--workbench-trial', help='单次试产，指定工作台预览记录文件名')
    args = parser.parse_args()
    options = settings()
    if args.workbench_preview or args.workbench_trial:
        if not args.run or len(args.verify_at or []) != 1 or args.preview_strategy:
            parser.error('工作台预览仅适用于单次预约')
        options['workbench_preview'] = args.workbench_preview
        options['workbench_trial'] = args.workbench_trial
    print(json.dumps({"automation": options, "saleBatches": game._load_production_state().get("saleBatches", {})},
                     ensure_ascii=False, indent=2), flush=True)
    if args.preview_strategy:
        prepared = prepare_recent_market(options)
        print(json.dumps(prepared, ensure_ascii=False, indent=2))
        return
    if not args.run:
        return
    if args.verify_at:
        if args.once or args.assume_idle or any(t.tzinfo is not None for t in args.verify_at):
            parser.error('--verify-at 使用本地时间，不能与单轮模式混用')
        options['verify_at'] = sorted(set(args.verify_at))
    if args.assume_idle:
        if not args.once:
            parser.error('--assume-idle 仅允许与 --once 一起使用')
        options['start_delay_minutes'] = 0
        options['archive_replay'] = True
        print("临时实机测试：视电脑持续空闲；手动停止、锁屏和交易限制仍然有效。", flush=True)
    with ActivityMonitor(0 if args.assume_idle else options["idle_minutes"]):
        run_schedule(args, options)


def prepare_recent_market(options):
    state = game._load_production_state()
    plan = production.build_multilevel_plan(production.read_settings())
    return daily_strategy.prepare(plan, state)


def run_daily_cycle(options):
    from scripts.desktop_runtime import close_game
    print('@STATUS ' + json.dumps({'phase': '准备近期行情；尚未启动游戏'}, ensure_ascii=False), flush=True)
    preparation_started = time.monotonic()
    preview = options.get('workbench_preview', False)
    trial = options.get('workbench_trial')
    if preview or trial:
        from scripts import workbench_catalog
        cfg = production.read_settings()
        if cfg['source'] != 'kkrb' or cfg['station_levels']['workbench'] < 1:
            raise ValueError('工作台或 KKRB 未启用')
        if trial:
            import re
            if not re.fullmatch(r'\d{8}_\d{6}_\d{6}\.json', trial):
                raise ValueError('请指定单次预览记录的文件名')
            record = json.loads((ROOT / 'logs' / 'daily' / trial).read_text(encoding='utf8'))
            if record['status'] != 'preview' or not record['gameExit']['closed']:
                raise ValueError('工作台预览未正常结束')
            evidence = record['workbenchPreview']
            expected = evidence['candidate']
            game.workbench_detail(game._load_screenshot(evidence['detail']), record['cnuid'], expected, {})
            plan = workbench_catalog.prepare(expected)
            plan['trialAccount'] = record['cnuid']
        else:
            plan = workbench_catalog.prepare()
        prepared = {'plan': plan, 'gameRequired': True, 'unavailable': {}}
    else:
        prepared = prepare_recent_market(options)
    preparation_seconds = round(time.monotonic() - preparation_started, 2)
    if not prepared['gameRequired']:
        out = {**run_cycle(prepared), 'marketPreparationSeconds': preparation_seconds}
        batches = game._load_production_state().get('saleBatches', {})
        summary = format_idle_summary(out.get('state'), batches)
        print(summary, flush=True)
        print('@STATUS ' + json.dumps({'phase': '待机守候', 'gameActive': False, 'summary': summary}, ensure_ascii=False), flush=True)
        return out
    assert_input_allowed()
    print('@STATUS ' + json.dumps({'phase': '30秒后启动游戏；可随时进入工作模式', 'countdown': 30, 'gameActive': True}, ensure_ascii=False), flush=True)
    for _ in range(120):
        assert_input_allowed()
        time.sleep(.25)
    result = {'status': 'failed', 'marketPreparationSeconds': preparation_seconds, 'sales': [],
              'strategy': {'sourceVersion': prepared['plan']['sourceVersion'],
                           'unavailable': prepared['unavailable'], 'skipped': prepared['plan']['skipped']}}
    with round_runtime.RoundSession(options['round_purchase_limit']) as session:
        if options.get('archive_replay'):
            # A resumed budget can span several distinct attempts.
            session.replay_dir = ROOT / 'logs' / 'replay' / datetime.now().strftime('%Y%m%d_%H%M%S_%f')
            result['replayDir'] = str(session.replay_dir.relative_to(ROOT))
        session.start()
        print('@STATUS ' + json.dumps({'phase': '操作游戏', 'roundId': session.data['id'], 'gameActive': True}, ensure_ascii=False), flush=True)
        close_when_finished = True
        try:
            if preview or trial:
                result['workbenchTrial' if trial else 'workbenchPreview'] = {'candidate': prepared['plan']['selected'][0]}
                production.run_round(prepared['plan'], result=result, workbench_preview=preview,
                                     workbench_trial=bool(trial))
                result['status'] = 'trial' if trial else 'preview'
                return result
            run_cycle(prepared, result)
            failed_sales = any(s['status'] in ('inventory_not_found', 'history_unavailable') for s in result['sales'])
            result['status'] = ('incomplete' if failed_sales or result.get('warehouseFull')
                                or result.get('blockedStations') else 'complete')
        except (UserActive, WorkMode):
            close_when_finished = False
            result['status'] = 'paused'
            raise
        except Exception as exc:
            result['error'] = f'{type(exc).__name__}: {exc}'
            if isinstance(exc, game.UnsafeNavigation):
                close_when_finished = False
                result['gameExit'] = {'closed': False, 'reason': 'unsafe_not_in_lobby'}
            raise
        finally:
            try:
                if close_when_finished:
                    session.begin_close()
                    result['gameExit'] = close_game()
            except (UserActive, WorkMode):
                result['status'] = 'paused'
                raise
            except Exception as exc:
                result['exitError'] = f'{type(exc).__name__}: {exc}'
                raise
            finally:
                result['gameOperationSeconds'] = round(session.elapsed(), 2)
                complete = result['status'] == 'complete' and result.get('gameExit', {}).get('closed') is True and session.elapsed() <= 300
                if not complete and result['status'] == 'complete':
                    result['status'] = 'incomplete'
                session.finish(complete)
                result['round'] = session.data
                folder = ROOT / 'logs' / 'daily'
                folder.mkdir(parents=True, exist_ok=True)
                (folder / (datetime.now().strftime('%Y%m%d_%H%M%S_%f') + '.json')).write_text(
                    json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
                print('@STATUS ' + json.dumps({'phase': result['status'], 'elapsedSeconds': result['gameOperationSeconds'],
                                               'spent': session.data['spent'], 'gameActive': False,
                                               'blockedStations': result.get('blockedStations', []),
                                               'warehouseFull': result.get('warehouseFull', [])}, ensure_ascii=False), flush=True)
    return result


def run_schedule(args, options):
    deadline = time.monotonic() + options["start_delay_minutes"] * 60
    windows = iter(options['verify_at']) if options.get('verify_at') else None
    if windows is not None:
        options = {**options, 'archive_replay': True}
    while True:
        if windows is not None:
            now = datetime.now()
            target = next((t for t in windows if t > now), None)
            if target is None:
                print('本次验收时段已结束。', flush=True)
                return
            deadline = time.monotonic() + (target - now).total_seconds()
        print("下次运行：" + (datetime.now() + timedelta(seconds=max(0, deadline-time.monotonic()))).isoformat(timespec="seconds"), flush=True)
        notify_protection = windows is not None
        while time.monotonic() < deadline:
            if args.stop_file and args.stop_file.exists():
                print("定时任务已停止。", flush=True)
                return
            from scripts.device_activity import require_permission
            try:
                require_permission()
            except WorkMode as exc:
                if windows is not None:
                    print('@STATUS ' + json.dumps({'phase': 'paused'}), flush=True)
                print(str(exc) + ' 已取消下一次自动运行。', flush=True)
                return
            remaining = max(0, deadline - time.monotonic())
            if notify_protection and 0 < remaining <= 30:
                print('@STATUS ' + json.dumps({
                    'phase': f'接管保护已开启，{target:%H:%M:%S} 检查行情。操作其他应用将停止验收',
                    'countdown': math.ceil(remaining)}, ensure_ascii=False), flush=True)
                notify_protection = False
            time.sleep(min(1, remaining))
        if args.stop_file and args.stop_file.exists():
            return
        if windows is not None and datetime.now() >= target + timedelta(minutes=5):
            print(f'已错过验收时间 {target}，跳过本次操作。', flush=True)
            continue
        started = time.monotonic()
        try:
            daily = load_config().get('price_strategy', {}).get('enabled', False)
            if not daily or windows is not None:
                assert_input_allowed()
            else:
                from scripts.device_activity import require_permission
                require_permission()
            if (options.get('workbench_preview') or options.get('workbench_trial')) and not daily:
                raise RuntimeError('工作台预览要求启用每日策略')
            close_when_finished = options["close_game_after_round"] and not daily
            game_exit = None
            try:
                result = run_daily_cycle(options) if daily else run_cycle(prepare_recent_market(options))
            except (UserActive, WorkMode, game.UnsafeNavigation):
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
        except WorkMode as exc:
            print('@STATUS ' + json.dumps({'phase': 'paused', 'gameActive': False}, ensure_ascii=False), flush=True)
            print(str(exc) + ' 调度已停止，需从面板手动恢复。', flush=True)
            return
        except UserActive as exc:
            print('@STATUS ' + json.dumps({'phase': '等待电脑空闲', 'gameActive': False}, ensure_ascii=False), flush=True)
            if args.once or windows is not None:
                print(str(exc) + " 本次任务已暂停。", flush=True)
                return
            print(str(exc) + " 自动收菜保持开启，30 秒后复查。", flush=True)
            deadline = time.monotonic() + 30
            continue
        except Exception as exc:
            print('@STATUS ' + json.dumps({'phase': 'failed', 'gameActive': False}, ensure_ascii=False), flush=True)
            if windows is not None:
                print(f"验收失败：{exc}；停止本次调度。", flush=True)
                raise
            retry_seconds = 1800 if load_config().get('price_strategy', {}).get('enabled', False) else 60
            if isinstance(exc, round_runtime.RoundTimeout):
                wait_text = f"{retry_seconds // 60} 分钟" if retry_seconds >= 60 else f"{retry_seconds} 秒"
                print(f"本轮已达 240 秒安全上限，已保存进度并退出游戏；{wait_text}后自动继续剩余事项。", flush=True)
            else:
                print(f"本轮失败：{exc}；{retry_seconds} 秒后重新检查。", flush=True)
                traceback.print_exc()
            if args.once:
                raise
            deadline = time.monotonic() + retry_seconds
            continue
        logs = ROOT / "logs" / "automation"
        logs.mkdir(parents=True, exist_ok=True)
        (logs / (datetime.now().strftime("%Y%m%d_%H%M%S") + ".json")).write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        if args.once:
            return
        if windows is not None:
            continue
        deadline = time.monotonic() + next_delay(result["state"], options["interval_minutes"], datetime.now(),
                                                time.monotonic() - started)


if __name__ == "__main__":
    with operation_lock():
        main()
