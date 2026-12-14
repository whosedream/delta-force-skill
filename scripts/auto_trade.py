"""Verified menu navigation for manufactured-item listings."""

import json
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
    image, items, _ = open_market()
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
    x = 0.610 + 0.148 * (quantity - 1) / (quote["maxQuantity"] - 1)
    if not game._click_client_point((int(image.width * x), slider_y)):
        raise RuntimeError("无法调整上架数量。")
    time.sleep(0.5)
    for attempt in range(3):
        quote = game.read_market_sale_detail_state()
        if normalized(quote.get("itemTitle") or "") != normalized(item_name) or type(quote.get("currentQuantity")) is not int:
            raise RuntimeError("调整数量后名称或数量无法核对。")
        if quote["currentQuantity"] == quantity:
            return quote
        if attempt < 2 and abs(quote["currentQuantity"] - quantity) <= 2:
            x = 0.777 if quote["currentQuantity"] < quantity else 0.588
            if not game._click_client_point((int(image.width * x), slider_y)):
                raise RuntimeError("无法微调上架数量。")
            time.sleep(0.5)
        else:
            break
    raise RuntimeError("未能设置并核对准确上架数量，停止。")


def inventory_scroll_position(image):
    # The scrollbar stays still at the end while the animated backdrop does not.
    column = np.asarray(image.convert("L"))[int(image.height * 0.15):int(image.height * 0.917),
                                            round(image.width * 0.9492)]
    thumb = np.flatnonzero(column > 100)
    if not len(thumb):
        raise RuntimeError("未能识别出售库存滚动条，停止扫描。")
    return int(thumb[0]) // 3, int(thumb[-1]) // 3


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
        normalize = game._normalize_sale_item_text
        target = normalize(name)
        for page, data in self.pages.items():
            for item in data['items']:
                caption = normalize(item['text'].rstrip('.…'))
                if (len(caption) >= 3 and target.startswith(caption)) or (
                        name.startswith('.45 ACP ') and item['text'].strip() in ('.45', '45')):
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
    for page in range(first_page, 30):
        from scripts.round_runtime import count
        count('inventoryPages')
        for attempt in range(3):
            path = game.take_screenshot(game.WINDOW_TITLE)
            image = game._load_screenshot(path)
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
        ammo_variant = normalized(item_name.removeprefix(".45 ACP ")) if item_name.startswith(".45 ACP ") else None
        for item in items:
            box = item["box"]
            small_ammo_label = (ammo_variant is not None and item["text"].strip() in (".45", "45")
                and not any(normalized(part["text"]).startswith(ammo_variant) for part in items))
            if not small_ammo_label and (target[:3] not in normalized(item["text"]) or box["width"] <= cell_width):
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
        for item in items:
            caption = normalized(item["text"].rstrip(".…"))
            # .45 ACP rounds render the calibre and variant on separate lines.
            ammo_caption = (ammo_variant is not None and item["text"].strip() in (".45", "45")
                and any(normalized(part["text"]).startswith(ammo_variant)
                        and int(part["box"]["x"] / cell_width) == int(item["box"]["x"] / cell_width)
                        and 0 < part["box"]["y"] - item["box"]["y"] < cell_width * .4 for part in items))
            if caption != target and not (len(caption) >= 3 and target.startswith(caption)) and not ammo_caption:
                continue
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
            game.press_key("esc")
            time.sleep(0.5)
            # Reopen/observe on the next cycle instead of reusing stale positions.
            raise InventorySelectionError(
                f"库存候选与完整名称不一致，未上架：{item_name}；详情识别：{quote.get('itemTitle')!r}")
        if not game.scroll(*scroll_point, game.WINDOW_TITLE, wheel_delta=720):
            raise RuntimeError("无法滚动出售库存。")
        time.sleep(0.6)
    raise InventorySelectionError(f"出售库存中未找到 {item_name}，未上架。")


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
        (Path(__file__).resolve().parent.parent / "logs" / "market-navigation.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False), flush=True)
