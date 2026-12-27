"""Current market recommendations and production; no trading actions."""

import argparse
import json
import math
import os
import time
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib import parse, request

from scripts.app_paths import app_root
from scripts.config import load_config
from scripts.swat_product_strategy import fetch_swat_product_data


ROOT = app_root()
API_BASE = "https://df-api.shallow.ink"
_LAST_KKRB_FETCH = None
PLACES = {
    "tech_center": "tech",
    "workbench": "workbench",
    "pharmacy_station": "pharmacy",
    "armor_bench": "armory",
}


def read_settings():
    settings = load_config()["market_production"]
    levels = settings["station_levels"]
    for station in PLACES:
        if type(levels[station]) is not int or not 0 <= levels[station] <= 3:
            raise ValueError(f"请在 config.json 填写 {station} 的等级（0–3，0 表示跳过）。")
    if not any(levels.values()):
        raise ValueError("请至少启用一个制造台。")
    if settings["metric"] not in ("hour", "total"):
        raise ValueError("metric 必须是 hour 或 total。")
    if settings["source"] not in ("kkrb", "shallow"):
        raise ValueError("source 必须是 kkrb 或 shallow。")
    if settings["max_price_age_minutes"] <= 0:
        raise ValueError("max_price_age_minutes 必须大于 0。")
    return settings


def api_data(path, params):
    key = os.environ.get("DELTA_FORCE_API_KEY", "").strip()
    if not key:
        raise ValueError("请在项目 .env 中填写 DELTA_FORCE_API_KEY；获取地址：https://df.shallow.ink")
    req = request.Request(
        f"{API_BASE}{path}?{parse.urlencode(params)}",
        headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
    )
    with request.urlopen(req, timeout=30) as response:
        payload = json.load(response)
    if str(payload["code"]) != "0":
        raise RuntimeError(f"行情接口失败：{payload['code']} {payload.get('message', '')}")
    return payload["data"]


def check_timestamp(value, max_age_minutes, now):
    # The API client uses JavaScript Date: ISO strings or epoch milliseconds.
    if isinstance(value, (int, float)):
        timestamp = datetime.fromtimestamp(value / 1000, timezone.utc)
    else:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if timestamp.tzinfo is None:
            raise ValueError(f"行情时间缺少时区：{value}")
    age = (now - timestamp).total_seconds()
    if age < -300 or age > max_age_minutes * 60:
        raise ValueError(f"行情时间不可用或已过期：{value}")
    return timestamp.isoformat()


def build_plan(settings):
    if settings["source"] == "kkrb":
        return build_kkrb_plan(settings)
    now = datetime.now(timezone.utc)
    selected = []
    skipped = []
    metric = "hourProfit" if settings["metric"] == "hour" else "profit"
    for station, place in PLACES.items():
        level = settings["station_levels"][station]
        if level == 0:
            continue
        data = api_data("/df/place/profitRank/v1", {
            "type": settings["metric"], "place": place, "limit": 50,
        })
        # Both response shapes are documented in delta-force-plugin/Price.js.
        items = data["groups"][place] if "groups" in data else data["items"]
        eligible = []
        for item in items:
            if int(item["level"]) > level:
                continue
            profit = float(item["profit"] if "profit" in item else item["totalProfit"])
            hourly = float(item["hourProfit"])
            if not math.isfinite(profit) or not math.isfinite(hourly):
                raise ValueError("行情包含无效利润数值。")
            if profit > 0 and hourly > 0:
                check_timestamp(item["timestamp"], settings["max_price_age_minutes"], now)
                eligible.append((hourly if metric == "hourProfit" else profit, item))
        if not eligible:
            skipped.append({"station": station, "reason": "当前返回的行情中没有已解锁的正利润配方"})
            continue

        _, best = max(eligible, key=lambda pair: pair[0])
        detail = api_data("/df/place/profitHistory", {"objectId": best["objectID"]})
        recipes = [item for item in detail["items"]
                   if str(item["objectID"]) == str(best["objectID"])
                   and int(item["level"]) == int(best["level"])]
        if len(recipes) != 1:
            raise ValueError(f"制造配方不唯一或缺失：{best['objectName']} Lv.{best['level']}")
        recipe = recipes[0]
        if recipe["objectName"] != best["objectName"]:
            raise ValueError("利润排行与配方的物品名称不一致。")
        quote = recipe["latestData"]
        timestamp = check_timestamp(quote["timestamp"], settings["max_price_age_minutes"], now)
        profit = float(quote["profit"])
        cost = float(quote["costPrice"])
        hourly = float(quote["hourProfit"])
        quantity = int(recipe["perCount"])
        hours = float(recipe["period"])
        if not all(math.isfinite(value) for value in (profit, cost, hourly, hours)):
            raise ValueError("制造配方包含无效数值。")
        if cost < 0 or quantity <= 0 or hours <= 0:
            raise ValueError("制造配方的成本、数量或耗时无效。")
        if profit <= 0 or hourly <= 0:
            skipped.append({"station": station, "reason": "最新明细利润已不为正，跳过本轮"})
            continue
        selected.append({
            "station": station, "itemName": recipe["objectName"],
            "objectID": recipe["objectID"], "requiredLevel": int(recipe["level"]),
            "profit": profit, "hourProfit": hourly, "timestamp": timestamp,
            "economics": {
                # cost + net profit already includes the API's trading deductions.
                "expectedRevenue": cost + profit, "estimatedCost": cost,
                "unitExpectedRevenue": (cost + profit) / quantity,
                "outputQuantity": quantity, "durationSeconds": int(hours * 3600),
                "source": "market_api",
            },
        })
    return {"createdAt": now.isoformat(), "source": API_BASE,
            "metric": settings["metric"], "selected": selected, "skipped": skipped}


def build_kkrb_plan(settings):
    metric = "hourlyProfit" if settings["metric"] == "hour" else "profit"
    for attempt in range(3):
        fetched = fetch_swat_product_data(metric=metric)
        if fetched["success"] or not fetched.get("retryable") or attempt == 2:
            break
        print(f"行情读取暂时失败：{fetched['error']}；3 秒后重试（{attempt + 2}/3）。", flush=True)
        time.sleep(3)
    if not fetched["success"]:
        raise RuntimeError(f"kkrb 行情失败：{fetched['reason']} {fetched.get('error', fetched.get('message', ''))}")
    global _LAST_KKRB_FETCH
    _LAST_KKRB_FETCH = fetched
    now = datetime.now(timezone.utc)
    china_time = timezone(timedelta(hours=8))
    version = datetime.strptime(fetched["version"], "%Y%m%d%H%M").replace(tzinfo=china_time)
    check_timestamp(version.isoformat(), settings["max_price_age_minutes"], now)
    selected, skipped = [], []
    for station, place in PLACES.items():
        level = settings["station_levels"][station]
        if level == 0:
            continue
        products = [item for item in fetched["products"] if item["place"] == place]
        if not products:
            raise ValueError(f"kkrb 行情缺少制造台：{station}")
        eligible = []
        for item in products:
            if any("军需处兑换" in material["itemName"] for material in item["totalMaterialLists"]):
                continue
            profit = float(item["profit"])
            for forge in item["itemForge"]:
                if int(forge["requiredLevel"]) > level:
                    continue
                hourly = float(forge["hourlyProfit"])
                if not math.isfinite(profit) or not math.isfinite(hourly):
                    raise ValueError("kkrb 行情包含无效利润数值。")
                if profit > 0 and hourly > 0:
                    eligible.append((hourly if metric == "hourlyProfit" else profit, item, forge))
        if not eligible:
            skipped.append({"station": station, "reason": "当前返回的行情中没有已解锁的正利润配方"})
            continue
        candidates = []
        for _, item, forge in sorted(eligible, key=lambda row: (row[0], -float(row[2]["productionTime"])), reverse=True):
            if any(candidate["itemName"] == item["itemName"] for candidate in candidates):
                continue
            quote_time = datetime.strptime(max(item["priceCurve"]), "%Y%m%d%H%M").replace(tzinfo=china_time)
            timestamp = check_timestamp(quote_time.isoformat(), settings["max_price_age_minutes"], now)
            cost, profit = float(item["totalMaterialValue"]), float(item["profit"])
            quantity, hours = int(item["perCount"]), float(forge["productionTime"])
            if not all(math.isfinite(value) for value in (cost, hours)) or cost < 0 or quantity <= 0 or hours <= 0:
                raise ValueError("kkrb 制造配方的成本、数量或耗时无效。")
            candidates.append({
                "station": station, "itemName": item["itemName"], "objectID": item["itemID"],
                "materials": item["totalMaterialLists"], "marketUnitPrice": item["singlePrice"],
                "priceCurve": item["priceCurve"],
                "requiredLevel": int(forge["requiredLevel"]), "profit": profit,
                "hourProfit": float(forge["hourlyProfit"]), "timestamp": timestamp,
                "economics": {
                    "expectedRevenue": cost + profit, "estimatedCost": cost,
                    "unitExpectedRevenue": (cost + profit) / quantity,
                    "outputQuantity": quantity, "durationSeconds": int(hours * 3600),
                    "source": "market_api",
                },
            })
        selected.append({**candidates[0], "alternatives": candidates[1:]})
    return {"createdAt": now.isoformat(), "source": "https://www.kkrb.net",
            "metric": settings["metric"], "sourceVersion": fetched["version"],
            "selected": selected, "skipped": skipped}


def _merge_workbench_candidates(plan, extra_candidates):
    if not extra_candidates:
        return plan
    selected = list(plan['selected'])
    skipped = list(plan['skipped'])
    wb_index = next((idx for idx, item in enumerate(selected) if item['station'] == 'workbench'), None)
    if wb_index is None:
        selected.append({**extra_candidates[0], 'alternatives': extra_candidates[1:]})
        skipped = [s for s in skipped if s.get('station') != 'workbench']
    else:
        existing = selected[wb_index]
        seen = {existing['itemName'], *(alt['itemName'] for alt in existing.get('alternatives', []))}
        added = [item for item in extra_candidates if item['itemName'] not in seen]
        if added:
            selected[wb_index] = {**existing, 'alternatives': [*existing.get('alternatives', []), *added]}
    return {**plan, 'selected': selected, 'skipped': skipped}


def _enrich_multilevel_workbench(plans, settings, *, catalog_rows=None, market=None):
    wb_cap = settings.get('station_levels', {}).get('workbench', 0)
    if settings.get('source') != 'kkrb' or wb_cap < 1:
        return plans
    from scripts import workbench_catalog
    snapshot = market or _LAST_KKRB_FETCH
    if not snapshot or not snapshot.get('success'):
        return plans
    if catalog_rows is None:
        try:
            catalog_rows = workbench_catalog.fetch_workbench_catalog_rows(max_level=wb_cap)
        except (OSError, ValueError) as exc:
            print(f"工作台配方目录读取失败，保留原 KKRB 候选：{exc}", flush=True)
            return plans
    enriched = {}
    for level_str, level_plan in plans.items():
        effective_level = min(wb_cap, int(level_str))
        extra = workbench_catalog.enrich_workbench_candidates(
            snapshot,
            station_level=effective_level,
            catalog_rows=catalog_rows,
        )
        enriched[level_str] = _merge_workbench_candidates(level_plan, extra)
    return enriched


def build_multilevel_plan(settings, *, catalog_rows=None):
    levels = settings['station_levels']
    max_cap = max(levels.values())
    plans = {str(level): build_plan({**settings, 'station_levels': {
        station: min(configured, level) for station, configured in levels.items()}})
        for level in range(1, max_cap + 1)}
    plans = _enrich_multilevel_workbench(plans, settings, catalog_rows=catalog_rows)
    # Levels above a configured cap still select only that cap's prepared recipes.
    for level in range(max_cap + 1, 4):
        plans[str(level)] = plans[str(max_cap)]
    return {**plans[str(max_cap)], 'plansByLevel': plans}


def run_round(plan, *, retry_stations=None, result=None, workbench_preview=False, workbench_trial=False):
    from scripts import round_runtime
    from scripts.games import delta_force as game
    from scripts.window import get_window_info

    capture_progress = result is not None
    result = result if result is not None else {}
    collection = result.setdefault('collection', {})
    blocked = result.setdefault('blockedStations', [])
    result['collected'] = collection
    result['warehouseFull'] = collection.setdefault('warehouseFull', [])
    timings = result.setdefault('stageTimings', {})
    result['timingsSeconds'] = timings
    started = time.monotonic()
    phase, phase_started = 'startupAndNavigation', started
    account = ExitStack()
    try:
        window_open = get_window_info(game.WINDOW_TITLE)
        if not window_open:
            from scripts.desktop_runtime import ensure_game, settings
            if not settings()['auto_start']:
                raise RuntimeError('未找到三角洲行动窗口。请启动游戏，或在界面启用自动启动。')
            result['startup'] = ensure_game()
        launched_at = time.monotonic()
        timings['gameStartup'] = round(launched_at - started, 2)
        if 'desktop' in load_config():
            from scripts.desktop_runtime import check_game_size
            window = check_game_size()
            if round_runtime.current is not None:
                round_runtime.current.observe_game(window['hwnd'])
        safe = game.ensure_manufacturing()
        if window_open and safe.get('reason') == 'pre_lobby_startup':
            from scripts.desktop_runtime import ensure_game
            result['startup'] = ensure_game()
            timings['gameStartup'] = round(time.monotonic() - launched_at, 2)
            safe = game.ensure_manufacturing()
        if not safe['safe']:
            evidence = ROOT / 'logs' / 'market_production' / (datetime.now().strftime('%Y%m%d_%H%M%S') + '_navigation_failure.json')
            evidence.parent.mkdir(parents=True, exist_ok=True)
            evidence.write_text(json.dumps(safe, ensure_ascii=False, indent=2), encoding='utf-8')
            raise game.UnsafeNavigation(f"当前画面不可生产：{safe['reason']}；识别记录：{evidence}")
        overview = safe.get('overview', {})
        cnuid = overview.get('cnuid')
        if not overview.get('success') or not cnuid:
            raise RuntimeError('cnuid_not_verified')
        if workbench_trial and plan['trialAccount'] != cnuid:
            raise game.UnsafeNavigation('工作台试产账号与预览不符')
        account.enter_context(game.production_account(cnuid))
        if round_runtime.current is not None:
            round_runtime.current.bind_account(cnuid)
        result['cnuid'] = cnuid
        state = game._load_production_state()
        if any(b['status'] in ('submitting', 'needs_review') for b in state['saleBatches'].values()):
            raise RuntimeError('上次上架结果待人工核对，停止自动循环')
        overview = game.clear_preparation_guide(overview, result)
        levels = dict(overview.get('stationLevels', {}))
        result['stationLevels'] = levels
        if workbench_preview or workbench_trial:
            if workbench_trial and 'workbench' in state['stations']:
                raise RuntimeError('工作台存在生产记录，禁止重复试产')
            evidence = result.setdefault('workbenchTrial' if workbench_trial else 'workbenchPreview', {})
            game.preview_workbench(overview, plan['selected'][0], evidence, trial=workbench_trial)
            return result
        game._save_production_state(state)
        print('已确认制造页面，开始检查并领取已完成产物。', flush=True)
        ready_at = time.monotonic()
        timings.update(startupAndNavigation=round(ready_at - started, 2),
                       manufacturingNavigation=round(ready_at - launched_at, 2))
        phase, phase_started = 'collection', ready_at
        before = game.sync_overview_remaining_times(overview=overview)
        busy = tuple(item['station'] for item in before.get('updatedStations', []) if item['remainingSeconds'] > 0)
        if busy:
            print('总览已确认仍在生产，跳过逐台收取与续产检查：' + ', '.join(busy), flush=True)
        idle = tuple(before.get('idleStations', []))
        excluded = tuple(station for station in game.STATIONS
                         if station in blocked or (retry_stations is not None and station not in retry_stations))
        if retry_stations is not None:
            from scripts.round_runtime import require_transaction
            require_transaction()
        reusable_overview = game._reusable_overview(overview)
        collected = game.collect_completed_stations(skip_stations=busy + idle + excluded,
            **({'result': collection} if capture_progress else {}),
            **({'retry': True} if retry_stations is not None else {}),
            **({'overview': reusable_overview} if reusable_overview is not None else {}))
        result.update(collected=collected, collection=collected, warehouseFull=collected.get('warehouseFull', []))
        if retry_stations is not None:
            freed = set(collected.get('collected', [])) | set(idle)
            freed.update(step['station'] for step in collected.get('steps', [])
                         if step.get('idleVerified') or step.get('reason') == 'due_without_yellow_cleared_idle')
            blocked.extend(station for station in retry_stations
                           if station not in freed and station not in blocked)
        if blocked:
            result['reason'] = 'collection_retry_unconfirmed'
        if collected.get('success') is False:
            if collected['reason'] == 'unsafe_not_in_lobby':
                raise game.UnsafeNavigation(f"收取失败：unsafe_not_in_lobby，截图：{collected['screenshotPath']}")
            raise RuntimeError(f"收取失败：{collected['reason']}")
        collected_at = time.monotonic()
        print('本轮已领取：' + ', '.join(collected.get('collected', [])), flush=True)
        for station in result['warehouseFull']:
            if station not in blocked:
                blocked.append(station)
        if result['warehouseFull']:
            result['reason'] = 'warehouse_full'
        timings['collection'] = round(collected_at - phase_started, 2)
        phase, phase_started = 'production', collected_at
        available = []
        station_skips = result.setdefault('stationSkips', {})
        # A tutorial can obscure a station until its reward has been dismissed.
        for step in collected.get('steps', []):
            if step.get('postRewardLevel') is not None and levels.get(step['station']) is None:
                levels[step['station']] = step['postRewardLevel']
        for station in dict.fromkeys(item['station'] for item in plan['selected']):
            if station in busy or station in blocked or (retry_stations is not None and station not in retry_stations):
                continue
            level = levels.get(station)
            if type(level) is not int or level not in (1, 2, 3):
                station_skips[station] = 'station_level_not_verified'
                blocked.append(station)
                continue
            level_plan = plan.get('plansByLevel', {}).get(str(level), plan)
            for first in level_plan['selected']:
                if first['station'] != station:
                    continue
                unlocked = [item for item in [first, *first.get('alternatives', [])]
                            if item.get('requiredLevel', 1) <= level]
                if unlocked:
                    available.append({**unlocked[0], 'alternatives': unlocked[1:]})
        if available:
            if retry_stations is not None:
                require_transaction()
            candidates = {item['station']: [item, *item.get('alternatives', [])] for item in available}
            if capture_progress:
                result.setdefault('production', {})['warehouseFull'] = result['warehouseFull']
            prod_overview = game._reusable_overview(collected.get('postOverview'))
            result['production'] = game.produce_station_items(
                {station: [item['itemName'] for item in items] for station, items in candidates.items()},
                profit_guard=True,
                economic_overrides={item['itemName']: {**item['economics'],
                    **({'materials': item['materials'], 'conservativeRevenue': item['conservativeRevenue'],
                        'costBasis': {'method': 'owned_market_value_plus_actual_purchase', 'materials': item['materials'],
                                      'quotedAt': item['timestamp'], 'sourceVersion': plan['sourceVersion']}}
                       if 'conservativeRevenue' in item else {})} for items in candidates.values() for item in items},
                **({'result': result.setdefault('production', {})} if capture_progress else {}),
                **({'overview': prod_overview} if prod_overview is not None else {}),
            )
            if result['production'].get('reason') == 'unsafe_not_in_lobby':
                raise game.UnsafeNavigation(f"制造后未能确认总览：unsafe_not_in_lobby，截图：{result['production']['screenshotPath']}")
            if result['production'].get('warehouseFull'):
                result.update(warehouseFull=result['production']['warehouseFull'], reason='warehouse_full',
                              state=game.compute_next_action())
                return result
            if not result['production']['success']:
                skipped = result['production'].get('skippedReasons', {})
                if not result['production'].get('finalOverviewReady') or set(skipped.values()) != {'recipe_not_found'}:
                    reason = result['production'].get('reason')
                    detail = '；'.join(f'{k}:{v}' for k, v in skipped.items()) if skipped else (reason or 'production_failed')
                    raise RuntimeError(f'制造未完成（{detail}），完整诊断已写入 logs/daily/')
                station_skips.update(skipped)
                blocked.extend(skipped)
                print('配方列表已到底，未找到完整名称，本轮未完成：' + ', '.join(skipped), flush=True)
        print('开始核对制造倒计时。', flush=True)
        produced_at = time.monotonic()
        timings['production'] = round(produced_at - phase_started, 2)
        phase, phase_started = 'finalSync', produced_at
        result['synced'] = game.sync_overview_remaining_times() if available or collected.get('collected') else before
        result['state'] = game.compute_next_action()
        return result
    finally:
        account.close()
        timings[phase] = round(time.monotonic() - phase_started, 2)
        print('制造阶段耗时：' + json.dumps(timings, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description="按行情选择特勤处制造物品；默认只显示计划。")
    parser.add_argument("--run", action="store_true", help="收取并生产，材料不足时一键补齐")
    parser.add_argument("--once", action="store_true", help="与 --run 配合，仅执行一轮")
    parser.add_argument("--stop-file", type=Path, help="界面请求在本轮结束后停止")
    args = parser.parse_args()
    settings = read_settings()
    os.chdir(ROOT)
    while True:
        if args.stop_file and args.stop_file.exists():
            return
        plan = build_multilevel_plan(settings) if args.run else build_plan(settings)
        print(json.dumps(plan, ensure_ascii=False, indent=2), flush=True)
        logs = ROOT / "logs" / "market_production"
        logs.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        (logs / f"{stamp}_plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
        if not args.run:
            return
        result = run_round(plan)
        (logs / f"{stamp}_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(result["state"], ensure_ascii=False, indent=2), flush=True)
        if args.once:
            return
        state = result["state"]
        enabled = {station for station, level in settings["station_levels"].items() if level}
        pending = enabled.intersection(state["dueStations"] + state["idleStations"] + state["unknownStations"])
        finishes = [datetime.fromisoformat(item["nextCollectAt"]) for item in state["producing"]
                    if item["station"] in enabled and item["nextCollectAt"]]
        delay = 1800 if pending or not finishes else max(60, int((min(finishes) - datetime.now()).total_seconds()) + 120)
        print(f"下一轮将在 {delay} 秒后开始；Ctrl+C 停止。", flush=True)
        deadline = time.monotonic() + delay
        while time.monotonic() < deadline:
            if args.stop_file and args.stop_file.exists():
                print("已按请求停止。", flush=True)
                return
            time.sleep(min(1, max(0, deadline - time.monotonic())))


if __name__ == "__main__":
    from scripts.desktop_runtime import operation_lock
    with operation_lock():
        main()
