"""Recent-price decisions; no desktop input and no reserve purchasing."""

import math
import re
from datetime import datetime, timedelta

from scripts.price_trends import CHINA, DEFAULTS, price_band, fetch_curves


def sale_rule(batch, curve, now):
    minimum = math.ceil(batch['expectedRevenue'] / batch['quantity'])
    cost = batch.get('fullMaterialCost')
    if cost is not None:
        collected = datetime.fromisoformat(batch['collectedAt'])
        if collected.tzinfo is None:
            collected = collected.replace(tzinfo=CHINA)
        if now - collected >= timedelta(hours=24):
            return {'eligible': curve['current'] * batch['quantity'] > cost, 'minimumNetUnitPrice': 1, 'fullMaterialCost': cost,
                    'grossFloor': None, 'reason': 'held_24h'}
    # Net proceeds cannot exceed the gross quote. This only excludes impossible
    # opportunities; eligible batches still require a live net-income check.
    return {'eligible': curve['sell'] and curve['current'] >= minimum, 'minimumNetUnitPrice': minimum,
            'grossFloor': curve['sellFloor'],
            'reason': 'legacy_cost_missing' if cost is None else 'recent_high'}


def full_cost(materials, shortages, purchase_spend):
    names = {m['itemName'] for m in materials}
    if set(shortages) - names:
        raise ValueError('补料清单包含配方之外的材料')
    owned_value = 0
    for material in materials:
        missing = shortages.get(material['itemName'], 0)
        count, price = material['count'], material['perPrice']
        if type(missing) is not int or not 0 <= missing <= count or not math.isfinite(price) or price <= 0:
            raise ValueError('补料数量或完整材料估值无效')
        owned_value += (count - missing) * price
    return math.ceil(owned_value + purchase_spend)


def _extract_fill_page(items, materials, width):
    names = {re.sub(r'\s+', '', m['itemName']): m['itemName'] for m in materials}
    rows = []
    for item in items:
        text = re.sub(r'\s+', '', item['text'])
        match = re.fullmatch(r'(.+?)(?:[*×x](\d+))?', text)
        if match and match[1] in names:
            rows.append((item['box']['y'], names[match[1]], int(match[2] or 1)))
    rows.sort()
    shortages, amounts = {}, {}
    for index, (y, name, quantity) in enumerate(rows):
        if name in shortages:
            raise ValueError('补料材料名称重复，无法确认完整清单')
        next_y = rows[index + 1][0] - 20 if index + 1 < len(rows) else float('inf')
        money = [i for i in items if i['box']['x'] > width * .7 and y - 20 <= i['box']['y'] < next_y
                 and re.fullmatch(r'(?:单价[:：]?|总价[:：]?)?[\d,，]+', re.sub(r'\s+', '', i['text']))]
        if not money:
            raise ValueError(f'{name} 补料行金额无法读取')
        last = max(money, key=lambda i: i['box']['y'])
        amounts[name] = int(re.sub(r'\D', '', last['text']))
        shortages[name] = quantity
    return shortages, amounts


def parse_fill_pages(pages, materials, total, width):
    shortages, amounts = {}, {}
    for items in pages:
        page_shortages, page_amounts = _extract_fill_page(items, materials, width)
        for name, quantity in page_shortages.items():
            amount = page_amounts[name]
            if name in shortages:
                if shortages[name] != quantity or amounts[name] != amount:
                    raise ValueError('补料材料名称重复，无法确认完整清单')
                continue
            shortages[name] = quantity
            amounts[name] = amount
    if not shortages or sum(amounts.values()) != total:
        raise ValueError('补料明细合计与付款总价不一致，禁止付款')
    full_cost(materials, shortages, total)
    return shortages


def parse_fill_rows(items, materials, total, width):
    return parse_fill_pages([items], materials, total, width)


def rank_plan(plan, curves):
    selected, skipped = [], list(plan['skipped'])
    for first in plan['selected']:
        candidates = []
        for original in [first, *first.get('alternatives', [])]:
            name = original['itemName']
            if name not in curves:
                skipped.append({'station': original['station'], 'itemName': name, 'reason': 'history_unavailable'})
                continue
            item = {k: v for k, v in original.items() if k != 'alternatives'}
            curve = curves[name]
            economics = dict(item['economics'])
            if item.get('catalogCandidate'):
                if str(curve.get('objectID', '')) != str(item.get('objectID', '')):
                    skipped.append({'station': item['station'], 'itemName': name, 'reason': 'catalog_object_id_mismatch'})
                    continue
                market_unit = float(curve['current'])
                unit_rev = market_unit * (1 - float(item['feeRate']))
                economics.update(
                    source='market_api',
                    unitExpectedRevenue=unit_rev,
                    expectedRevenue=unit_rev * economics['outputQuantity'],
                )
                item['economics'] = economics
                item['marketUnitPrice'] = market_unit
                item['timestamp'] = curve['timestamp']
            income = economics['expectedRevenue'] * min(1, curve['median'] / item['marketUnitPrice'])
            profit = income - economics['estimatedCost']
            if profit <= 0:
                skipped.append({'station': item['station'], 'itemName': name, 'reason': 'nonpositive_recent_profit'})
                continue
            item.update(conservativeRevenue=income,
                        conservativeHourProfit=profit * 3600 / economics['durationSeconds'])
            candidates.append(item)
        candidates.sort(key=lambda i: (-i['conservativeHourProfit'], i['economics']['durationSeconds'], i['itemName']))
        if candidates:
            selected.append({**candidates[0], 'alternatives': candidates[1:]})
    return {**plan, 'selected': selected, 'skipped': skipped}


def prepare(plan, state, now=None):
    now = now or datetime.now(CHINA)
    options = {**DEFAULTS, 'enabled': True}
    curves, unavailable, embedded = {}, {}, {}
    for level_plan in plan.get('plansByLevel', {'configured': plan}).values():
        for first in level_plan['selected']:
            for item in [first, *first.get('alternatives', [])]:
                embedded[item['itemName']] = item.get('priceCurve', {})
    ledger = state.get('accounts', {}).get(state.get('lastCnuid'), {}) if 'accounts' in state else state
    batches = ledger.get('saleBatches', {})
    stations = ledger.get('stations', {})
    collect_horizon = now + timedelta(minutes=10)
    due_items = {
        item['itemName'] for item in stations.values()
        if item.get('itemName')
        and (not item.get('nextCollectAt')
             or datetime.fromisoformat(item['nextCollectAt']).replace(tzinfo=CHINA) <= collect_horizon)
    }
    names = set(embedded) | {b['itemName'] for b in batches.values() if b['status'] == 'pending'} | due_items
    for name in sorted(names):
        try:
            if embedded.get(name):
                try:
                    curves[name] = price_band(embedded[name], options, now)
                    continue
                except ValueError as exc:
                    print(f'{name} 推荐接口曲线不可用：{exc}；读取完整历史曲线', flush=True)
            curves.update(fetch_curves([name], options, datetime.now(CHINA)))
        except ValueError as exc:
            unavailable[name] = str(exc)
    now = datetime.now(CHINA)
    for name, band in list(curves.items()):
        if (now - datetime.fromisoformat(band['timestamp'])).total_seconds() > options['max_age_minutes'] * 60:
            unavailable[name] = '准备结束时行情已过期'
            del curves[name]
    ranked = rank_plan(plan, curves)
    if 'plansByLevel' in plan:
        ranked['plansByLevel'] = {level: rank_plan(p, curves) for level, p in plan['plansByLevel'].items()}
    sales = {key: sale_rule(batch, curves[batch['itemName']], now)
             for key, batch in batches.items()
             if batch['status'] == 'pending' and batch['itemName'] in curves}
    stations = ledger.get('stations', {})
    due = [station for station, item in stations.items()
           if not item.get('nextCollectAt') or datetime.fromisoformat(item['nextCollectAt']).replace(tzinfo=CHINA) <= now]
    idle = [item['station'] for item in ranked['selected'] if item['station'] not in stations]
    return {'plan': ranked, 'curves': curves, 'unavailable': unavailable, 'sales': sales,
            'dueStations': due, 'idleStations': idle,
            'gameRequired': bool(due or idle or any(r['eligible'] for r in sales.values()))}


def cached_curve(name, prepared, now):
    curve = prepared['curves'].get(name)
    if curve and 0 <= (now - datetime.fromisoformat(curve['timestamp'])).total_seconds() <= DEFAULTS['max_age_minutes'] * 60:
        return curve
    return fetch_curves([name], DEFAULTS, now, allow_network=False).get(name)
