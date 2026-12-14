"""Workbench recipe catalog integration (Lv.1-3, single & multi-material).

Catalog pages supply recipe structure, material quantities, level-specific durations,
and fee rate hints. All material prices and finished-product 72h curves MUST be
verified against KKRB live quotes matching exact name + objectID before production.
"""

from datetime import datetime, timedelta
import json
import math
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.request import urlopen

from scripts.daily_strategy import rank_plan
from scripts.price_trends import CHINA, DEFAULTS, fetch_curves
from scripts.swat_product_strategy import fetch_swat_product_data


CATALOG = 'https://www.yunmaku.com/crafting?place=workbench&level=1'
CATALOG_URL_TEMPLATE = 'https://www.yunmaku.com/crafting?place=workbench&level={level}'
ALLOWED_FILL_CHANNELS = ('交易行', '军需处')

# Reference 1920x1080 proportions for workbench detail verification.
_DETAIL_BASE_W = 1920.0
_DETAIL_BASE_H = 1080.0
_DETAIL_UID_ROI = (0.0, 0.0, 864.0 / _DETAIL_BASE_W, 86.0 / _DETAIL_BASE_H)
_DETAIL_MAT_HEADER_ROI = (600.0 / _DETAIL_BASE_W, 845.0 / _DETAIL_BASE_H, 760.0 / _DETAIL_BASE_W, 910.0 / _DETAIL_BASE_H)
_DETAIL_TITLE_ROI = (620.0 / _DETAIL_BASE_W, 153.0 / _DETAIL_BASE_H, 1540.0 / _DETAIL_BASE_W, 201.0 / _DETAIL_BASE_H)
_DETAIL_DURATION_ROI = (1630.0 / _DETAIL_BASE_W, 865.0 / _DETAIL_BASE_H, 1810.0 / _DETAIL_BASE_W, 918.0 / _DETAIL_BASE_H)
_DETAIL_TAX_LABEL_ROI = (620.0 / _DETAIL_BASE_W, 249.0 / _DETAIL_BASE_H, 850.0 / _DETAIL_BASE_W, 280.0 / _DETAIL_BASE_H)
_DETAIL_TAX_PRICE_ROI = (850.0 / _DETAIL_BASE_W, 249.0 / _DETAIL_BASE_H, 985.0 / _DETAIL_BASE_W, 280.0 / _DETAIL_BASE_H)

# Reference 960x454 proportions for fill-confirm modal crop (0.30..0.80w, 0.22..0.64h).
_FILL_BASE_W = 960.0
_FILL_BASE_H = 454.0
_FILL_LABEL_TOP_RATIO = 65.0 / _FILL_BASE_H
_FILL_LABEL_RIGHT_RATIO = 650.0 / _FILL_BASE_W


def parse_catalog_html(html: str) -> List[Dict[str, Any]]:
    marker = re.search(r'\binitialRecipes:\s*', html)
    if not marker or not re.search(r'\bstale:\s*false\b', html):
        raise ValueError('工作台目录缺失或过期')
    rows, _ = json.JSONDecoder().raw_decode(html, marker.end())
    if not isinstance(rows, list):
        raise ValueError('工作台目录结构无效')
    return rows


def extract_kkrb_material_quotes(markets: Iterable[Dict[str, Any]]) -> Dict[Tuple[str, str], float]:
    """Extract unambiguous KKRB live material prices keyed by (itemName, str(itemID))."""
    grouped: Dict[Tuple[str, str], set] = {}
    for market in markets:
        if not market or not market.get('products'):
            continue
        for product in market['products']:
            for mat in product.get('totalMaterialLists', []):
                price = mat.get('perPrice')
                if isinstance(price, (int, float)) and math.isfinite(price) and price > 0:
                    grouped.setdefault((mat['itemName'], str(mat['itemID'])), set()).add(price)
    return {key: next(iter(prices)) for key, prices in grouped.items() if len(prices) == 1}


def fetch_workbench_catalog_rows(max_level: int = 3, *, timeout: int = 15) -> List[Dict[str, Any]]:
    """Fetch level 1..max_level workbench catalog entries, deduplicated by (objectId, requiredLevel)."""
    all_rows: List[Dict[str, Any]] = []
    seen = set()
    for level in range(1, max(1, min(3, int(max_level))) + 1):
        url = CATALOG_URL_TEMPLATE.format(level=level)
        with urlopen(url, timeout=timeout) as response:
            html = response.read().decode('utf-8')
        for row in parse_catalog_html(html):
            if row.get('place') != 'workbench':
                continue
            out = row.get('output') or {}
            key = (str(out.get('objectId', '')), row.get('requiredLevel'))
            if key in seen:
                continue
            seen.add(key)
            all_rows.append(row)
    return all_rows


def build_catalog_candidates(
    rows: Iterable[Dict[str, Any]],
    quotes: Dict[Tuple[str, str], float],
    *,
    station_level: int,
    stamp: datetime,
    max_candidates: int = 3,
    single_slot_only: bool = False,
    expected_name: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Convert catalog rows into KKRB-material-verified workbench candidates for ``station_level``."""
    eligible: Dict[str, Tuple[float, Dict[str, Any]]] = {}
    level_key = str(station_level)
    for row in rows:
        if row.get('place') != 'workbench' or row.get('isSpecialOpsVisible') is not True:
            continue
        req_level = row.get('requiredLevel')
        if type(req_level) is not int or not 1 <= req_level <= station_level:
            continue
        materials_raw = row.get('materials') or []
        if not materials_raw or row.get('materialsCount') != len(materials_raw):
            continue
        if single_slot_only and len(materials_raw) != 1:
            continue

        verified_materials = []
        total_cost = 0.0
        materials_valid = True
        for mat in materials_raw:
            m_name = mat.get('name') or ''
            m_id = mat.get('objectId')
            req_count = mat.get('requiredCount')
            if (not m_name or '兑换' in m_name
                    or type(req_count) is not int or req_count <= 0
                    or (single_slot_only and req_count != 1)):
                materials_valid = False
                break
            per_price = quotes.get((m_name, str(m_id)))
            if per_price is None or not math.isfinite(per_price) or per_price <= 0:
                materials_valid = False
                break
            total_cost += per_price * req_count
            verified_materials.append({
                'itemName': m_name,
                'itemID': m_id,
                'count': req_count,
                'perPrice': per_price,
            })
        if not materials_valid or not math.isfinite(total_cost) or total_cost <= 0:
            continue

        dur_entry = (row.get('durationsByLevel') or {}).get(level_key)
        seconds = dur_entry.get('duration_seconds') if isinstance(dur_entry, dict) else None
        quantity = row.get('perCount')
        rate = row.get('feeRate')
        if (type(seconds) is not int or seconds <= 0
                or type(quantity) is not int or quantity <= 0
                or not isinstance(rate, (int, float)) or not 0 < rate < 1):
            continue

        output = row.get('output') or {}
        name = output.get('name')
        object_id = output.get('objectId')
        if expected_name and name != expected_name:
            continue
        if not name or object_id in (None, '') or name in eligible:
            raise ValueError('工作台目录缺少唯一名称')

        # Hint price is used ONLY to bound cold-start KKRB curve lookups when there are many
        # verified recipes; final revenue and profitability always use KKRB 72h curves.
        hint_price = output.get('currentPrice')
        if isinstance(hint_price, (int, float)) and math.isfinite(hint_price) and hint_price > 0:
            est_profit = hint_price * (1 - rate) * quantity - total_cost
            priority = est_profit * 3600 / seconds
        else:
            priority = 0.0

        candidate = {
            'station': 'workbench',
            'requiredLevel': req_level,
            'itemName': name,
            'objectID': str(object_id),
            'feeRate': float(rate),
            'catalogCandidate': True,
            'priceCurve': {},
            'materials': verified_materials,
            'quoteStamp': stamp.isoformat(),
            'economics': {
                'estimatedCost': total_cost,
                'durationSeconds': seconds,
                'outputQuantity': quantity,
                'source': 'workbench_catalog',
            },
        }
        eligible[name] = (priority, candidate)

    if not eligible:
        return []
    if single_slot_only:
        # Preserve original insertion order cap for Lv.1 single-slot pilot compatibility.
        return [pair[1] for pair in list(eligible.values())[:max_candidates]]
    ordered = sorted(eligible.values(), key=lambda pair: (-pair[0], pair[1]['economics']['durationSeconds'], pair[1]['itemName']))
    return [pair[1] for pair in ordered[:max_candidates]]


def enrich_workbench_candidates(
    market: Dict[str, Any],
    *,
    station_level: int,
    catalog_rows: Iterable[Dict[str, Any]],
    extra_markets: Iterable[Dict[str, Any]] = (),
    max_candidates: int = 3,
    now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Build KKRB-material-verified catalog candidates for standard multi-level planning."""
    stamp = datetime.strptime(market['version'], '%Y%m%d%H%M').replace(tzinfo=CHINA)
    age = timedelta(minutes=DEFAULTS['max_age_minutes'])
    current_time = now or datetime.now(CHINA)
    if not timedelta() <= current_time - stamp <= age:
        return []
    quotes = extract_kkrb_material_quotes([market, *extra_markets])
    return build_catalog_candidates(
        catalog_rows,
        quotes,
        station_level=station_level,
        stamp=stamp,
        max_candidates=max_candidates,
        single_slot_only=False,
    )


def select(html, market, now=None, *, expected=None):
    """Legacy Lv.1 single-slot pilot selector used by ``--workbench-preview`` / ``--workbench-trial``."""
    stamp = datetime.strptime(market['version'], '%Y%m%d%H%M').replace(tzinfo=CHINA)
    age = timedelta(minutes=DEFAULTS['max_age_minutes'])
    if not timedelta() <= (now or datetime.now(CHINA)) - stamp <= age:
        return None
    rows = parse_catalog_html(html)
    quotes = extract_kkrb_material_quotes([market])
    candidates_raw = build_catalog_candidates(
        rows,
        quotes,
        station_level=1,
        stamp=stamp,
        max_candidates=3,
        single_slot_only=True,
        expected_name=expected['itemName'] if expected else None,
    )
    if not candidates_raw:
        return None
    names = [item['itemName'] for item in candidates_raw]
    curves = fetch_curves(names, DEFAULTS, now or datetime.now(CHINA))
    finished = now or datetime.now(CHINA)
    candidates = []
    for item in candidates_raw:
        name = item['itemName']
        curve = curves.get(name)
        if not curve or str(curve['objectID']) != item['objectID']:
            continue
        ts = datetime.fromisoformat(curve['timestamp'])
        if not timedelta() <= finished - ts <= age or finished - stamp > age:
            continue
        economics = item['economics']
        unit = curve['current'] * (1 - item['feeRate'])
        economics.update(source='market_api', unitExpectedRevenue=unit, expectedRevenue=unit * economics['outputQuantity'])
        item.update(
            marketUnitPrice=curve['current'],
            timestamp=ts.isoformat(),
            median=curve['median'],
            validUntil=(min(ts, stamp) + age).isoformat(),
        )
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


def check_detail(words, uid, item, *, image_size: Tuple[int, int] = (1920, 1080)):
    width, height = image_size

    def region(roi: Tuple[float, float, float, float]) -> List[str]:
        left, top, right, bottom = roi[0] * width, roi[1] * height, roi[2] * width, roi[3] * height
        return [w['text'].strip() for w in words if left <= w['box']['x'] < right and top <= w['box']['y'] < bottom]

    ids = re.findall(r'CN\s*UID\s*[:：]\s*(\d{10,})', ' '.join(region(_DETAIL_UID_ROI)))
    if ids != [uid] or region(_DETAIL_MAT_HEADER_ROI) != ['材料']:
        raise ValueError('工作台详情页账号或材料区不明')
    economics = item['economics']
    titles = region(_DETAIL_TITLE_ROI)
    if len(titles) != 1 or not re.fullmatch(re.escape(item['itemName']) + r'\s*[*×]\s*'
                                          + str(economics['outputQuantity']), titles[0]):
        raise ValueError('工作台详情品名或产量不符')
    h, remainder = divmod(economics['durationSeconds'], 3600)
    m, s = divmod(remainder, 60)
    if region(_DETAIL_DURATION_ROI) != [f'{h:02}:{m:02}:{s:02}']:
        raise ValueError('工作台制造时长不符')
    price = region(_DETAIL_TAX_PRICE_ROI)
    if (not any('税后' in label for label in region(_DETAIL_TAX_LABEL_ROI))
            or len(price) != 1 or not re.fullmatch(r'(?:\d+|\d{1,3}(?:,\d{3})+)', price[0])):
        raise ValueError('工作台税后单价无法确认')
    unit = int(price[0].replace(',', ''))
    if unit * economics['outputQuantity'] <= economics['estimatedCost']:
        raise ValueError('工作台税后收入不足')
    return unit


def check_fill(words, item, price, *, crop_size: Tuple[int, int] = (960, 454)):
    from scripts.daily_strategy import parse_fill_rows

    crop_width, crop_height = crop_size
    top_cut = crop_height * _FILL_LABEL_TOP_RATIO
    right_cut = crop_width * _FILL_LABEL_RIGHT_RATIO
    materials = item['materials']
    label_words = sorted(
        (w for w in words if w['box']['y'] > top_cut and w['box']['x'] < right_cut),
        key=lambda w: (w['box']['y'], w['box']['x']),
    )
    labels = [w['text'].strip() for w in label_words]
    if len(labels) == 0 or len(labels) % 2 != 0 or len(labels) // 2 > len(materials):
        raise ValueError('工作台补料名称、数量或总价不符')
    if len(materials) == 1:
        material = materials[0]
        if (len(labels) != 2 or labels[1] not in ALLOWED_FILL_CHANNELS
                or not re.fullmatch(re.escape(material['itemName']) + r'(?:\s*[*×x]\s*' + str(material['count']) + r')?', labels[0])
                or price <= 0 or parse_fill_rows(words, materials, price, crop_width) != {material['itemName']: material['count']}):
            raise ValueError('工作台补料名称、数量或总价不符')
    else:
        allowed_names = {m['itemName']: m['count'] for m in materials}
        seen_names = set()
        for idx in range(0, len(labels), 2):
            name_label, channel = labels[idx], labels[idx + 1]
            if channel not in ALLOWED_FILL_CHANNELS:
                raise ValueError('工作台补料名称、数量或总价不符')
            matched_name = None
            for m_name, max_qty in allowed_names.items():
                m = re.fullmatch(re.escape(m_name) + r'(?:\s*[*×x]\s*(\d+))?', name_label)
                if m:
                    qty = int(m[1] or 1)
                    if not 1 <= qty <= max_qty:
                        raise ValueError('工作台补料名称、数量或总价不符')
                    matched_name = m_name
                    break
            if matched_name is None or matched_name in seen_names:
                raise ValueError('工作台补料名称、数量或总价不符')
            seen_names.add(matched_name)
        if price <= 0:
            raise ValueError('工作台补料名称、数量或总价不符')
        shortages = parse_fill_rows(words, materials, price, crop_width)
        if set(shortages) != seen_names:
            raise ValueError('工作台补料名称、数量或总价不符')
    if item.get('validUntil') and datetime.now(CHINA) >= datetime.fromisoformat(item['validUntil']):
        raise ValueError('工作台报价已过期')
