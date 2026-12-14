"""Level-one workbench pilot. Fetch all external data before entering the game."""

import json
import math
import re
from datetime import datetime, timedelta
from urllib.request import urlopen

from scripts.daily_strategy import rank_plan
from scripts.price_trends import CHINA, DEFAULTS, fetch_curves
from scripts.swat_product_strategy import fetch_swat_product_data

CATALOG = 'https://www.yunmaku.com/crafting?place=workbench&level=1'


def select(html, market, now=None, *, expected=None):
    stamp = datetime.strptime(market['version'], '%Y%m%d%H%M').replace(tzinfo=CHINA)
    age = timedelta(minutes=DEFAULTS['max_age_minutes'])
    if not timedelta() <= (now or datetime.now(CHINA)) - stamp <= age:
        return None
    marker = re.search(r'\binitialRecipes:\s*', html)
    if not marker or not re.search(r'\bstale:\s*false\b', html):
        raise ValueError('工作台目录缺失或过期')
    rows, _ = json.JSONDecoder().raw_decode(html, marker.end())
    quotes = {}
    for product in market['products']:
        for m in product['totalMaterialLists']:
            quotes.setdefault((m['itemName'], str(m['itemID'])), set()).add(m['perPrice'])

    eligible = {}
    for row in rows:
        # The pilot can independently check only a single material slot.
        if (row['place'] != 'workbench' or row['requiredLevel'] != 1 or row['isSpecialOpsVisible'] is not True
                or row['materialsCount'] != 1 or len(row['materials']) != 1):
            continue
        material = row['materials'][0]
        prices = quotes.get((material['name'], str(material['objectId'])), set())
        if len(prices) != 1 or '兑换' in material['name'] or material['requiredCount'] != 1:
            continue
        cost = next(iter(prices))
        seconds = row['durationsByLevel']['1']['duration_seconds']
        quantity = row['perCount']
        rate = row['feeRate']
        if (not math.isfinite(cost) or cost <= 0 or type(seconds) is not int or seconds <= 0
                or type(quantity) is not int or quantity <= 0 or not 0 < rate < 1):
            continue
        name = row['output']['name']
        if expected and name != expected['itemName']:
            continue
        if not name or name in eligible:
            raise ValueError('工作台目录缺少唯一名称')
        eligible[name] = dict(station='workbench', requiredLevel=1, itemName=name,
                              objectID=str(row['output']['objectId']), feeRate=rate,
                              materials=[dict(itemName=material['name'], itemID=material['objectId'],
                                              count=1, perPrice=cost)],
                              economics=dict(estimatedCost=cost, durationSeconds=seconds, outputQuantity=quantity))
    if not eligible:
        return None
    # Bound cold-start requests. Only rank the sample for which quotes were obtained.
    names = list(eligible)[:3]
    curves = fetch_curves(names, DEFAULTS, now or datetime.now(CHINA))
    finished = now or datetime.now(CHINA)
    candidates = []
    for name in names:
        item = eligible[name]
        curve = curves.get(name)
        if not curve or str(curve['objectID']) != item['objectID']:
            continue
        ts = datetime.fromisoformat(curve['timestamp'])
        if not timedelta() <= finished - ts <= age or finished - stamp > age:
            continue
        economics = item['economics']
        unit = curve['current'] * (1 - item['feeRate'])
        economics.update(source='market_api', unitExpectedRevenue=unit, expectedRevenue=unit * economics['outputQuantity'])
        item.update(marketUnitPrice=curve['current'], timestamp=ts.isoformat(),
                    median=curve['median'],
                    validUntil=(min(ts, stamp) + age).isoformat())
        candidates.append(item)
    ranked = rank_plan({'selected': candidates, 'skipped': []}, curves)['selected']
    return max(ranked, key=lambda i: i['conservativeHourProfit'], default=None)


def prepare(expected=None):
    with urlopen(CATALOG, timeout=15) as response:
        html = response.read().decode('utf-8')
    market = fetch_swat_product_data(metric='hourlyProfit')
    if not market['success']:
        raise RuntimeError(f"工作台材料报价不可用：{market['reason']}")
    item = select(html, market, expected=expected)
    if item is None:
        raise ValueError('一级工作台没有通过报价及成本核验的目录候选')
    if expected:
        if (item['objectID'] != expected['objectID']
                or any(item['economics'][k] != expected['economics'][k] for k in ('outputQuantity', 'durationSeconds'))
                or any(item['materials'][0][k] != expected['materials'][0][k] for k in ('itemID', 'itemName', 'count'))):
            raise ValueError('目录配方与预览不一致')
    return {'sourceVersion': market['version'], 'selected': [item], 'skipped': []}


def check_detail(words, uid, item):
    def region(left, top, right, bottom):
        return [w['text'].strip() for w in words if left <= w['box']['x'] < right and top <= w['box']['y'] < bottom]

    ids = re.findall(r'CN\s*UID\s*[:：]\s*(\d{10,})', ' '.join(region(0, 0, 864, 86)))
    if ids != [uid] or region(600, 845, 760, 910) != ['材料']:
        raise ValueError('工作台详情页账号或材料区不明')
    economics = item['economics']
    titles = region(620, 153, 1540, 201)
    if len(titles) != 1 or not re.fullmatch(re.escape(item['itemName']) + r'\s*[*×]\s*'
                                          + str(economics['outputQuantity']), titles[0]):
        raise ValueError('工作台详情品名或产量不符')
    h, remainder = divmod(economics['durationSeconds'], 3600)
    m, s = divmod(remainder, 60)
    if region(1630, 865, 1810, 918) != [f'{h:02}:{m:02}:{s:02}']:
        raise ValueError('工作台制造时长不符')
    price = region(850, 249, 985, 280)
    if (not any('税后' in label for label in region(620, 249, 850, 280))
            or len(price) != 1 or not re.fullmatch(r'(?:\d+|\d{1,3}(?:,\d{3})+)', price[0])):
        raise ValueError('工作台税后单价无法确认')
    unit = int(price[0].replace(',', ''))
    if unit * economics['outputQuantity'] <= economics['estimatedCost']:
        raise ValueError('工作台税后收入不足')
    return unit


def check_fill(words, item, price):
    from scripts.daily_strategy import parse_fill_rows
    material, = item['materials']
    labels = [w['text'].strip() for w in words if w['box']['y'] > 65 and w['box']['x'] < 650]
    if (len(labels) != 2 or labels[1] not in ('交易行', '军需处')
            or not re.fullmatch(re.escape(material['itemName']) + r'(?:\s*[*×x]\s*1)?', labels[0])
            or price <= 0 or parse_fill_rows(words, [material], price, 960) != {material['itemName']: 1}):
        raise ValueError('工作台补料名称、数量或总价不符')
    if datetime.now(CHINA) >= datetime.fromisoformat(item['validUntil']):
        raise ValueError('工作台报价已过期')
