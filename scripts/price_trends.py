"""Public price curves and a bounded one-day manufacturing reserve."""

import json
import math
import statistics
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib import parse, request

from scripts.app_paths import app_root
from scripts.swat_product_strategy import (
    _open_browser_session, _fetch_live_built_version, _build_browser_ajax_headers,
)

ROOT = app_root()
STATE_PATH = ROOT / "logs" / "reserve_state.json"
CURVE_CACHE_PATH = ROOT / "logs" / "price_curve_cache.json"
REFERER = "https://www.kkrb.net/?viewpage=view%2Fmarket%2Fall_item_price_curve"
CHINA = timezone(timedelta(hours=8))
DEFAULTS = {"enabled": False, "reserve_hours": 24, "history_hours": 72,
            "buy_percentile": 25, "sell_percentile": 75, "max_age_minutes": 40}


def settings(config):
    options = {**DEFAULTS, **config.get("price_strategy", {})}
    if type(options["enabled"]) is not bool:
        raise ValueError("价格策略开关必须为布尔值。")
    if options["reserve_hours"] != 24 or options["history_hours"] != 72:
        raise ValueError("当前支持一天备料、三天历史曲线。")
    if not 0 < options["buy_percentile"] < options["sell_percentile"] < 100:
        raise ValueError("分位数须满足 0 < 买入 < 卖出 < 100。")
    if not 1 <= options["max_age_minutes"] <= 120:
        raise ValueError("行情有效期应为 1–120 分钟。")
    return options


def load_state():
    if not STATE_PATH.exists():
        return {"plans": {}, "stock": {}, "orders": [], "consumedProductions": []}
    return json.loads(STATE_PATH.read_text(encoding="utf-8"))


def save_state(state):
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = STATE_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(STATE_PATH)


def price_band(prices, options, now):
    points = []
    for stamp, value in prices.items():
        timestamp = datetime.strptime(stamp, "%Y%m%d%H%M").replace(tzinfo=CHINA)
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError("历史行情含无效价格。")
        if now - timedelta(hours=options["history_hours"]) <= timestamp <= now:
            points.append((timestamp, float(value)))
    points.sort()
    if len(points) < 24 or (points[-1][0] - points[0][0]).total_seconds() < 24 * 3600:
        raise ValueError("历史行情不足一天，暂不判断高低价。")
    if (now - points[-1][0]).total_seconds() > options["max_age_minutes"] * 60:
        raise ValueError("最新行情已过期，暂不启动买卖。")
    values = sorted(value for _, value in points)
    low = values[math.floor((len(values) - 1) * options["buy_percentile"] / 100)]
    high = values[math.ceil((len(values) - 1) * options["sell_percentile"] / 100)]
    current = points[-1][1]
    return {"current": current, "median": statistics.median(values), "buyCeiling": math.floor(low), "sellFloor": math.ceil(high),
            "buy": current <= low, "sell": current >= high,
            "timestamp": points[-1][0].isoformat(), "samples": len(points)}


def fetch_curves(names, options, now, *, allow_network=True):
    cache = json.loads(CURVE_CACHE_PATH.read_text(encoding="utf-8")) if CURVE_CACHE_PATH.exists() else {"items": {}}
    if allow_network and cache.get("retryAfter") and datetime.fromisoformat(cache["retryAfter"]) > now:
        raise RuntimeError(f"行情服务限流，{cache['retryAfter']} 后再查询；本轮不启动游戏。")
    opener = None
    curves = {}
    for name in sorted(set(names)):
        cached = cache["items"].get(name)
        quote_fresh = cached and (now - datetime.strptime(max(cached['prices']), '%Y%m%d%H%M').replace(tzinfo=CHINA)).total_seconds() <= options['max_age_minutes'] * 60
        if quote_fresh and (now - datetime.fromisoformat(cached["fetchedAt"])).total_seconds() < 1800:
            try:
                curves[name] = {**price_band(cached["prices"], options, now), "objectID": cached["objectID"]}
            except ValueError:
                if allow_network:
                    raise
            continue
        if not allow_network:
            continue
        if opener is None:
            opener = _open_browser_session(REFERER)
            menu = _fetch_live_built_version(opener, REFERER, None)
            if not menu["success"]:
                raise RuntimeError(f"行情初始化失败：{menu}")
        if cache.get("lastQueryAt"):
            wait = 30 - (datetime.now(CHINA) - datetime.fromisoformat(cache["lastQueryAt"])).total_seconds()
            if wait > 0:
                time.sleep(wait)
        print(f"读取历史行情：{name}", flush=True)
        data = parse.urlencode({"type": "query_all_item_curve", "time": 72, "itemName": name,
                                "itemInfo": "true", "globalData": "false"}).encode()
        req = request.Request("https://www.kkrb.net/getQueryItemPriceCurveData", data=data,
                              headers=_build_browser_ajax_headers(REFERER), method="POST")
        with opener.open(req, timeout=30) as response:
            payload = json.load(response)
        cache["lastQueryAt"] = datetime.now(CHINA).isoformat()
        if payload["code"] != 1:
            if "速率限制" in payload.get("msg", "") or "频繁" in payload.get("msg", ""):
                cache["retryAfter"] = (datetime.now(CHINA) + timedelta(minutes=30)).isoformat()
            CURVE_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            CURVE_CACHE_PATH.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
            raise RuntimeError(f"{name} 行情查询失败：{payload.get('msg')}")
        matches = [item for item in payload["data"] if item["objectName"].replace(" ", "") == name.replace(" ", "")]
        if len(matches) != 1:
            raise ValueError(f"{name} 行情名称不唯一或缺失。")
        cache["items"][name] = {"prices": matches[0]["prices"], "objectID": matches[0]["objectID"],
                                 "fetchedAt": datetime.now(CHINA).isoformat()}
        CURVE_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        CURVE_CACHE_PATH.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        curves[name] = {**price_band(matches[0]["prices"], options, now), "objectID": matches[0]["objectID"]}
    return curves


def reconcile_production(reserve, production_state):
    # Deduct once only after the existing manufacturing flow confirmed a start.
    records = list(production_state["stations"].items())
    records += [(b["station"], b) for b in production_state.get("saleBatches", {}).values() if "station" in b]
    for station, record in records:
        key = f"{station}:{record.get('startedAt')}"
        plan = reserve["plans"].get(station)
        if (not plan or key in reserve["consumedProductions"] or not record.get("startedAt")
                or record["startedAt"] < plan["reservedAt"] or record["itemName"] != plan["itemName"]):
            continue
        plan["remainingRuns"] -= 1
        if plan["remainingRuns"] < 0:
            raise RuntimeError("实际生产超过备料计划，需核对库存。")
        for material in plan["materials"]:
            name = material["itemName"]
            reserve["stock"][name] = max(0, reserve["stock"].get(name, 0) - material["count"])
        reserve["consumedProductions"].append(key)


def reserve_requirements(reserve):
    required = {}
    for plan in reserve["plans"].values():
        for material in plan["materials"]:
            name = material["itemName"]
            required[name] = required.get(name, 0) + material["count"] * plan["remainingRuns"]
    return {name: max(0, count - reserve["stock"].get(name, 0)) for name, count in required.items()}


def prepare(production_state, market_plan, options, now):
    reserve = load_state()
    if any(order["status"] in ("submitting", "needs_review") for order in reserve["orders"]):
        raise RuntimeError("上次备料购买结果待核对，禁止重复购买。")
    reconcile_production(reserve, production_state)
    for item in market_plan["selected"]:
        station = item["station"]
        if station not in reserve["plans"] or reserve["plans"][station]["remainingRuns"] == 0:
            if not item["materials"] or any(type(m["count"]) is not int or m["count"] <= 0 for m in item["materials"]):
                raise ValueError("备料配方含无效材料数量。")
            recipe = {key: value for key, value in item.items() if key != "alternatives"}
            recipe.update(remainingRuns=math.ceil(options["reserve_hours"] * 3600 / item["economics"]["durationSeconds"]),
                          reservedAt=now.replace(tzinfo=None).isoformat())
            reserve["plans"][station] = recipe
    requirements = reserve_requirements(reserve)
    exchange_only = [name for name in requirements if "军需处兑换" in name]
    if exchange_only:
        raise ValueError(f"一天备料计划包含兑换材料，兑换流程尚未验证，禁止按普通商品购买：{exchange_only}")
    sale_names = {b["itemName"] for b in production_state.get("saleBatches", {}).values() if b["status"] == "pending"}
    sale_names.update(s["itemName"] for s in production_state["stations"].values())
    names = sale_names | set(requirements) | {p["itemName"] for p in reserve["plans"].values()}
    save_state(reserve)
    curves = fetch_curves(names, options, now)
    purchases = [{"itemName": name, "quantity": quantity, "maximumUnitPrice": curves[name]["buyCeiling"]}
                 for name, quantity in requirements.items() if quantity and curves[name]["buy"]]
    due = [station for station, record in production_state["stations"].items()
           if record.get("nextCollectAt") and datetime.fromisoformat(record["nextCollectAt"]) <= now.replace(tzinfo=None)]
    sale_records = [b for b in production_state.get("saleBatches", {}).values() if b["status"] == "pending"]
    sale_records += [production_state["stations"][station] for station in due]
    sales = {b["itemName"]: curves[b["itemName"]]["sellFloor"] for b in sale_records
             if curves[b["itemName"]]["sell"] and curves[b["itemName"]]["current"] >=
             b["expectedRevenue"] / (b["quantity"] if "quantity" in b else b["outputQuantity"])}
    idle_ready = [station for station, plan in reserve["plans"].items()
                  if station not in production_state["stations"] and plan["remainingRuns"] > 0
                  and all(reserve["stock"].get(m["itemName"], 0) >= m["count"] for m in plan["materials"])]
    save_state(reserve)
    return {"gameRequired": bool(purchases or sales or due or idle_ready), "purchases": purchases,
            "sales": sales, "dueStations": due, "idleReady": idle_ready, "curves": curves,
            "state": {"producing": list(production_state["stations"].values())}, "reserve": reserve}
