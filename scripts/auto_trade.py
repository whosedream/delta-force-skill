"""Verified menu navigation for manufactured-item listings."""

import json
import re
import time

import numpy as np
from PIL import ImageOps

from scripts.games import delta_force as game


class InventorySelectionError(RuntimeError):
    pass


def read_screen(*, top_only=False):
    path = game.take_screenshot(game.WINDOW_TITLE)
    image = game._load_screenshot(path)
    region = image.crop((0, 0, image.width, int(image.height * 0.20))) if top_only else image
    return image, game.read_rapidocr_items(region)["items"], path


def click_unique(text, items, *, top_only=False, image=None):
    # The unselected sale tab's icon is sometimes recognized as a circled digit.
    matches = [item for item in items if item["text"].strip().lstrip("①") == text
               and (not top_only or item["box"]["y"] < image.height * 0.15)]
    if len(matches) != 1:
        raise RuntimeError(f"没有识别到唯一的“{text}”，停止自动导航。")
    box = matches[0]["box"]
    if not game._click_client_point((int(box["x"]), int(box["y"]))):
        raise RuntimeError(f"无法点击“{text}”，请检查助手权限。")
    time.sleep(0.8)


def open_market():
    for attempt in range(5):
        image, items, _ = read_screen(top_only=True)
        tabs = {i['text'].strip().lstrip('①') for i in items if i['box']['y'] < image.height * .20}
        if len(tabs & {'购买', '出售', '交易记录'}) >= 2:
            return image, items, _
        if game.classify_navigation_screen(image, items) == 'lobby' and '交易行' in tabs:
            click_unique("交易行", items, top_only=True, image=image)
            # The manufacturing overview can ignore the first navigation click
            # while it is still settling. Confirm the market tabs before moving on.
            time.sleep(0.8)
            continue
        if not game.ensure_manufacturing()['safe']:
            raise game.UnsafeNavigation('unsafe_not_in_lobby')
    raise RuntimeError("未找到大厅顶部交易行入口，停止自动导航。")


def open_sale_overview():
    image, items, path = open_market()
    if any("请选择要上架的道具" in item["text"] for item in items):
        return image, items, path
    click_unique("出售", items, top_only=True, image=image)
    for attempt in range(5):
        image, items, path = read_screen(top_only=True)
        if any("请选择要上架的道具" in item["text"] for item in items):
            return image, items, path
        if attempt < 4:
            time.sleep(0.8)
    raise RuntimeError("点击“出售”后未等到库存区域。")


def set_sale_quantity(quote, item_name, quantity):
    normalized = game._normalize_sale_item_text
    if normalized(quote.get("itemTitle") or "") != normalized(item_name):
        raise RuntimeError("上架详情完整名称不匹配，停止。")
    if (type(quantity) is not int or quantity <= 0 or type(quote.get("maxQuantity")) is not int
            or type(quote.get("currentQuantity")) is not int
            or not 1 <= quote["currentQuantity"] <= quote["maxQuantity"]):
        raise ValueError("出售数量无效或无法识别可售数量。")
    if quantity > quote["maxQuantity"]:
        raise RuntimeError("仓库可售数量少于记录批次数量，请核对库存。")
    if quote["currentQuantity"] == quantity:
        return quote
    image = game._load_screenshot(quote["screenshotPath"])
    # Measured in the verified listing dialog. Every slider adjustment is re-read.
    _, slider_y, _, _ = game._resolve_sale_roi((0, 0.516, 1, 0), image)
    max_quantity = quote["maxQuantity"]
    x = 0.610 + 0.148 * (quantity - 1) / (max_quantity - 1)
    if not game._click_client_point((int(image.width * x), slider_y)):
        raise RuntimeError("无法调整上架数量。")
    time.sleep(0.5)
    for attempt in range(4):
        quote = game.read_market_sale_detail_state()
        if normalized(quote.get("itemTitle") or "") != normalized(item_name) or type(quote.get("currentQuantity")) is not int:
            raise RuntimeError("调整数量后名称或数量无法核对。")
        if quote["currentQuantity"] == quantity:
            return quote
        if attempt >= 3:
            break
        diff = quantity - quote["currentQuantity"]
        abs_diff = abs(diff)
        if abs_diff > 15:
            if attempt == 0 and max_quantity > 1:
                x = min(0.758, max(0.610, x + 0.148 * diff / (max_quantity - 1)))
                if not game._click_client_point((int(image.width * x), slider_y)):
                    raise RuntimeError("无法调整上架数量。")
                time.sleep(0.5)
                continue
            break
        step_x = 0.777 if diff > 0 else 0.588
        for step_idx in range(abs_diff):
            if not game._click_client_point((int(image.width * step_x), slider_y)):
                raise RuntimeError("无法微调上架数量。")
            if step_idx + 1 < abs_diff:
                time.sleep(0.08)
        time.sleep(0.4)
    raise RuntimeError("未能设置并核对准确上架数量，停止。")


def inventory_scroll_position(image):
    # The scrollbar stays still at the end while the animated backdrop does not.
    column = np.asarray(image.convert("L"))[int(image.height * 0.15):int(image.height * 0.917),
                                            round(image.width * 0.9492)]
    thumb = np.flatnonzero(column > 100)
    if not len(thumb):
        raise RuntimeError("未能识别出售库存滚动条，停止扫描。")
    return int(thumb[0]) // 3, int(thumb[-1]) // 3


_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_METRIC_AMMO_RE = re.compile(r"^(\d+(?:\.\d+)?\s*[x×]\s*\d+r?)\s*(?:mm)?\s+(.+)$", re.IGNORECASE)
_IMPERIAL_AMMO_RE = re.compile(r"^\.?(\d+(?:\.\d+)?)\s+(?:acp|ae|magnum|blk)\s+(.+)$", re.IGNORECASE)
MAX_PREVIEW_MISMATCHES = 8


def _parse_ammo_caliber(item_name):
    normalize = game._normalize_sale_item_text
    text = (item_name or "").strip()
    match = _IMPERIAL_AMMO_RE.match(text)
    if match:
        return normalize(match.group(1)), normalize(match.group(2))
    match = _METRIC_AMMO_RE.match(text)
    if match:
        return normalize(match.group(1)), normalize(match.group(2))
    return None, None


def _is_ordered_subsequence(needle, haystack):
    it = iter(haystack)
    return all(ch in it for ch in needle)


def _caption_match_rank(item_name, text):
    """Rank how a possibly-truncated sell-grid tile caption matches target item_name.

    Returns 0 (exact), 1 (prefix), 2 (substring/suffix), 3 (ordered abbreviation),
    or None. Grid captions are ONLY used to open the listing preview modal; the
    opened modal still enforces exact full-title identity before any listing.
    """
    normalize = game._normalize_sale_item_text
    target = normalize(item_name)
    caption = normalize((text or "").rstrip(".…,，"))
    if not target or not caption:
        return None
    if caption == target:
        return 0
    if caption.isdigit():
        return None
    caliber, _ = _parse_ammo_caliber(item_name)
    if caliber and (caption in (caliber, caliber + "mm") or (caliber + "mm").startswith(caption)):
        return None
    if len(caption) >= 3 and target.startswith(caption):
        return 1
    min_sub = 3 if _CJK_RE.search(caption) else 4
    if len(caption) >= min_sub and caption in target:
        return 2
    if (
        len(caption) >= 4
        and len(caption) * 2 >= len(target)
        and caption[:2] == target[:2]
        and _is_ordered_subsequence(caption, target)
    ):
        return 3
    return None


def _caliber_text_matches(caliber, text):
    if not caliber:
        return False
    norm = game._normalize_sale_item_text((text or "").rstrip(".…,，"))
    return norm in (caliber, caliber + "mm")


def _ammo_two_line_match(item_name, item, items, cell_width):
    caliber, variant = _parse_ammo_caliber(item_name)
    if not caliber or not variant or not _caliber_text_matches(caliber, item.get("text")):
        return False
    box = item.get("box") or {}
    if "x" not in box or "y" not in box:
        return False
    normalize = game._normalize_sale_item_text
    item_col = int(box["x"] / cell_width)
    for part in items:
        if part is item:
            continue
        pbox = part.get("box") or {}
        if "x" not in pbox or "y" not in pbox:
            continue
        dy = pbox["y"] - box["y"]
        if not (0 < dy < cell_width * 0.45):
            continue
        if int(pbox["x"] / cell_width) != item_col and abs(pbox["x"] - box["x"]) > cell_width * 0.65:
            continue
        pnorm = normalize((part.get("text") or "").rstrip(".…,，"))
        if len(pnorm) >= 2 and not pnorm.isdigit() and (variant.startswith(pnorm) or pnorm.startswith(variant)):
            return True
    return False


def _merged_line_may_match(item_name, text):
    if _caption_match_rank(item_name, text) is not None:
        return True
    normalize = game._normalize_sale_item_text
    target = normalize(item_name)
    line_norm = normalize(text)
    if len(target) >= 3 and target[:3] in line_norm:
        return True
    caliber, _ = _parse_ammo_caliber(item_name)
    if caliber and caliber in line_norm:
        return True
    for chunk in re.split(r"\s+", (text or "").strip()):
        if chunk and _caption_match_rank(item_name, chunk) is not None:
            return True
    return False


class InventoryScan:
    """One round's inventory pages; invalidated as soon as a listing changes stock."""
    def __init__(self):
        self.pages = {}
        self.complete = False
        self.position = 0
        self.signature = None

    def remember(self, page, signature, items):
        self.pages[page] = {'signature': signature, 'items': items}
        self.position, self.signature = page, signature

    def locate(self, name):
        caliber, _ = _parse_ammo_caliber(name)
        for page, data in self.pages.items():
            for item in data['items']:
                text = item.get('text') or ''
                if (_caption_match_rank(name, text) is not None
                        or _caliber_text_matches(caliber, text)
                        or _merged_line_may_match(name, text)):
                    return page
        return None

    def invalidate(self):
        self.pages.clear()
        self.complete = False
        self.signature = None


def open_sale_dialog(item_name, quantity, *, scan=None):
    image, items, overview_path = open_sale_overview()
    if not any("请选择要上架的道具" in item["text"] for item in items):
        raise RuntimeError("未确认出售页库存区域。")
    slot_text = next((item["text"] for item in items if "上架数量" in item["text"]), "")
    occupied, capacity = game._extract_quantity_pair(slot_text)
    scroll_point = (int(image.width * 0.93), int(image.height * 0.65))
    first_page = 0
    current_page = 0
    if scan is not None and scan.signature == inventory_scroll_position(image):
        current_page = scan.position
    else:
        # New round or a changed inventory: establish the bottom once.
        if not game.scroll(*scroll_point, game.WINDOW_TITLE, wheel_delta=-12000):
            raise RuntimeError("无法滚动出售库存。")
        time.sleep(0.6)
    if scan is not None and scan.pages:
        known = scan.locate(item_name)
        if known is None and scan.complete:
            raise InventorySelectionError(f'本轮完整扫描中未找到 {item_name}')
        first_page = known if known is not None else max(scan.pages)
        for _ in range(abs(first_page - current_page)):
            if not game.scroll(*scroll_point, game.WINDOW_TITLE, wheel_delta=720 if first_page > current_page else -720):
                raise RuntimeError('无法定位本轮已识别库存页')
            time.sleep(.15)
    seen = set()
    normalized = game._normalize_sale_item_text
    target = normalized(item_name)
    caliber, ammo_variant = _parse_ammo_caliber(item_name)
    tried_cells_by_sig = {}
    preview_mismatches = 0
    last_mismatch = None
    for page in range(first_page, 30):
        from scripts.round_runtime import count
        count('inventoryPages')
        signature = None
        for attempt in range(3):
            path = game.take_screenshot(game.WINDOW_TITLE)
            image = game._load_screenshot(path)
            if seen:
                signature = inventory_scroll_position(image)
                if signature in seen:
                    if scan is not None:
                        scan.complete = True
                    items = None
                    break
            left, top = int(image.width * 0.643), int(image.height * 0.15)
            inventory = image.crop((left, top, int(image.width * 0.947), int(image.height * 0.917)))
            cached = scan.pages.get(page) if scan is not None else None
            if cached is not None and cached['signature'] == inventory_scroll_position(image):
                items = list(cached['items'])
            else:
                if cached is not None:
                    scan.invalidate()
                items = game.read_rapidocr_items(inventory)["items"]
            if items:
                break
            if attempt == 2:
                raise InventorySelectionError(f"出售库存连续三次未识别到文字，未上架：{item_name}；截图：{path}")
            time.sleep(0.6)
        if items is None:
            break
        if signature is None:
            signature = inventory_scroll_position(image)
        if signature in seen:
            if scan is not None:
                scan.complete = True
            break
        seen.add(signature)
        # Adjacent inventory titles can be merged into one OCR line. Split only
        # matching lines at the nine visible grid columns, then read them again.
        cell_width = inventory.width / 9
        split_items = []
        for item in items:
            box = item["box"]
            small_ammo_label = (
                caliber is not None and ammo_variant is not None
                and _caliber_text_matches(caliber, item["text"])
                and not _ammo_two_line_match(item_name, item, items, cell_width)
            )
            if not small_ammo_label and (
                box.get("width", 0) <= cell_width * 1.15
                or not all(k in box for k in ("left", "right", "top", "bottom"))
                or not _merged_line_may_match(item_name, item["text"])
            ):
                continue
            for column in range(int(box["left"] / cell_width), min(9, int(box["right"] / cell_width) + 1)):
                x0, x1 = round(column * cell_width), round((column + 1) * cell_width)
                y0 = max(0, box["top"] - 10)
                y1 = min(inventory.height, box["bottom"] + (round(cell_width * .4) if small_ammo_label else 10))
                crop = ImageOps.expand(inventory.crop((x0, y0, x1, y1)), border=10, fill="black")
                crop = crop.resize((crop.width * 3, crop.height * 3))
                for part in game.read_rapidocr_items(crop)["items"]:
                    part["box"]["x"] = part["box"]["x"] / 3 - 10 + x0
                    part["box"]["y"] = part["box"]["y"] / 3 - 10 + y0
                    split_items.append(part)
        items.extend(split_items)
        if scan is not None:
            scan.remember(page, signature, list(items))
        print(f"查找待售物品 {item_name}：库存第 {page + 1} 页", flush=True)
        tried_cells = tried_cells_by_sig.setdefault(signature, set())
        best_by_cell = {}
        for item in items:
            rank = _caption_match_rank(item_name, item.get("text"))
            if rank is None and _ammo_two_line_match(item_name, item, items, cell_width):
                rank = 1
            if rank is None:
                continue
            box = item["box"]
            cell = (int(box["x"] / cell_width), int(box["y"] / cell_width))
            if cell in tried_cells:
                continue
            prev = best_by_cell.get(cell)
            if prev is None or rank < prev[0]:
                best_by_cell[cell] = (rank, item)
        candidates = sorted(
            best_by_cell.items(),
            key=lambda entry: (entry[1][0], entry[1][1]["box"]["y"], entry[1][1]["box"]["x"]),
        )
        for cell, (_, item) in candidates:
            tried_cells.add(cell)
            box = item["box"]
            # Click the item body below the caption rather than its hover label.
            if not game._click_client_point((left + int(box["x"]), top + int(box["y"] + cell_width * 0.4))):
                raise RuntimeError("无法选择待售物品。")
            time.sleep(0.8)
            quote = game.read_market_sale_detail_state()
            # Scrolling can leave the pointer over a large weapon card. OCR then
            # sees its hover tooltip instead of the card caption; click the point
            # that produced that tooltip and verify the full dialog title again.
            if quote.get("itemTitle") is None:
                if not game._click_client_point(scroll_point):
                    raise RuntimeError("无法选择悬停的待售物品。")
                time.sleep(0.8)
                quote = game.read_market_sale_detail_state()
            if normalized(quote.get("itemTitle") or "") == target:
                for _ in range(2):
                    if type(quote.get('expectedIncome')) is int and quote['expectedIncome'] > 0:
                        break
                    time.sleep(0.5)
                    quote = game.read_market_sale_detail_state()
                    if normalized(quote.get('itemTitle') or '') != target:
                        raise RuntimeError('等待报价加载时物品名称发生变化，停止上架。')
                if quote.get("singleItem"):
                    if type(occupied) is not int or type(capacity) is not int or not 0 <= occupied <= capacity:
                        raise RuntimeError("无法从出售总览核对单件武器的可用售位。")
                    quote["slotOverview"] = {"usedSlots": occupied, "maxSlots": capacity,
                                             "screenshotPath": overview_path}
                    quote["maxSlots"] = capacity - occupied
                if type(quote.get("maxQuantity")) is not int or quote["maxQuantity"] <= 0:
                    raise RuntimeError("无法识别当前物品堆叠的可售数量。")
                return set_sale_quantity(quote, item_name, min(quantity, quote["maxQuantity"]))
            if quote.get("modalOpen") is False:
                # Clicking a bound/unsellable item leaves the sell overview open
                # with a toast ("绑定状态的物品不可上架"). Never press Esc here or
                # we would exit the market to the lobby and corrupt the scan.
                continue
            if quote.get("itemTitle") is None:
                game.press_key("esc")
                time.sleep(0.5)
                raise InventorySelectionError(
                    f"库存候选与完整名称不一致，未上架：{item_name}；详情识别：{quote.get('itemTitle')!r}")
            # A truncated grid caption opened a different item's preview dialog.
            # Close the preview without listing and continue trying remaining tiles.
            last_mismatch = quote.get("itemTitle")
            preview_mismatches += 1
            game.press_key("esc")
            time.sleep(0.5)
            if preview_mismatches >= MAX_PREVIEW_MISMATCHES:
                raise InventorySelectionError(
                    f"库存候选与完整名称不一致，未上架：{item_name}；详情识别：{last_mismatch!r}")
        if not game.scroll(*scroll_point, game.WINDOW_TITLE, wheel_delta=720):
            raise RuntimeError("无法滚动出售库存。")
        time.sleep(0.6)
    if last_mismatch is not None:
        raise InventorySelectionError(
            f"库存候选与完整名称不一致，未上架：{item_name}；详情识别：{last_mismatch!r}")
    raise InventorySelectionError(f"出售库存中未找到 {item_name}，未上架。")


def close_sale_dialog():
    """Dismiss an open listing modal after a non-submitting quote check."""
    game.press_key("esc")
    time.sleep(0.5)


def return_to_manufacturing():
    safe = game.ensure_manufacturing()
    if not safe['safe']:
        raise game.UnsafeNavigation('unsafe_not_in_lobby')
    return safe


if __name__ == "__main__":
    import argparse
    from pathlib import Path
    from scripts.desktop_runtime import check_game_size, operation_lock
    parser = argparse.ArgumentParser(description="只导航并读取，不提交上架。")
    parser.add_argument("--preview-item")
    parser.add_argument("--quantity", type=int, default=1)
    parser.add_argument("--manufacturing", action="store_true")
    args = parser.parse_args()
    with operation_lock():
        check_game_size()
        if args.preview_item:
            result = open_sale_dialog(args.preview_item, args.quantity)
        elif args.manufacturing:
            return_to_manufacturing()
            result = {"manufacturing": True}
        else:
            _, items, path = open_sale_overview()
            result = {"screenshotPath": path, "texts": [item["text"] for item in items]}
        from scripts.app_paths import app_root
        (app_root() / "logs" / "market-navigation.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False), flush=True)
