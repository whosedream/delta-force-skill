import json
import os
import re
import subprocess
import time
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from pathlib import Path
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from types import SimpleNamespace
from typing import Dict, List, Optional, Tuple, Union

import cv2
import numpy as np
from PIL import Image

from scripts import round_runtime
from scripts.analytics_db import record_collection, record_production, record_purchase, record_redemption
from scripts.app_paths import app_root, resource_root
from scripts.click import click, scroll
from scripts.config import get_api_key, get_gui_agent_config
from scripts.gui_agent import AliyunGUIAgent
from scripts.keyboard import press_key
from scripts.rapidocr_reader import parse_duration_text as parse_rapidocr_duration_text
from scripts.rapidocr_reader import read_rapidocr_items, read_rapidocr_value
from scripts.recognition import find_all_template_matches, find_button
from scripts.screenshot import take_screenshot
from scripts.window import activate_window, get_window_info


GAME_ID = "delta-force"
WINDOW_TITLE = "三角洲行动"
ROOT_DIR = app_root()
STATIONS = ("tech_center", "workbench", "pharmacy_station", "armor_bench")
STATION_LABELS = {
    "tech_center": "技术中心",
    "workbench": "工作台",
    "pharmacy_station": "制药台",
    "armor_bench": "防具台",
}
ITEM_762X51MM_M62 = "762x51mm M62"
FILL_CONFIRM_ROI = (0.40, 0.55, 0.20, 0.28)
PRICE_CHANGE_CONFIRM_ROI = (1450 / 3840, 1350 / 2160, 1200 / 3840, 450 / 2160)
PRODUCTION_ITEMS_PATH = resource_root() / "games" / GAME_ID / "assets" / "production_items.json"
PRODUCTION_STATE_PATH = ROOT_DIR / "logs" / "production_state.json"
TRADING_HOUSE_BASE_SIZE = (3840, 2160)
TRADING_HOUSE_RESULTS_ROI = (860 / 3840, 300 / 2160, 3000 / 3840, 1160 / 2160)
TRADING_HOUSE_DETAIL_NAME_ROI = (860 / 3840, 300 / 2160, 1200 / 3840, 220 / 2160)
TRADING_HOUSE_SELECTED_DETAIL_TITLE_ROI = (3050 / 3840, 260 / 2160, 760 / 3840, 140 / 2160)
TRADING_HOUSE_LOWEST_PRICE_ROI = (250 / 3840, 320 / 2160, 520 / 3840, 110 / 2160)
TRADING_HOUSE_QUANTITY_ROI = (3120 / 3840, 1440 / 2160, 380 / 3840, 90 / 2160)
TRADING_HOUSE_SELL_SLOT_ROI = (3360 / 3840, 1440 / 2160, 360 / 3840, 90 / 2160)
TRADING_HOUSE_TOTAL_PRICE_ROI = (3110 / 3840, 1680 / 2160, 420 / 3840, 90 / 2160)
TRADING_HOUSE_BANNER_ROI = (1280 / 3840, 300 / 2160, 1550 / 3840, 90 / 2160)
TRADING_HOUSE_SELL_TITLE_ROI = (2220 / 3840, 600 / 2160, 820 / 3840, 80 / 2160)
TRADING_HOUSE_SELL_LOWEST_PRICE_ROI = (880 / 3840, 630 / 2160, 650 / 3840, 110 / 2160)
TRADING_HOUSE_SELL_QUANTITY_ROI = (2200 / 3840, 990 / 2160, 360 / 3840, 110 / 2160)
TRADING_HOUSE_SELL_SLOT_ROI = (2760 / 3840, 990 / 2160, 360 / 3840, 110 / 2160)
TRADING_HOUSE_SELL_EXPECTED_INCOME_ROI = (2320 / 3840, 1340 / 2160, 440 / 3840, 120 / 2160)
TRADING_HOUSE_TRACK_RANGE = (3072 / 3840, 3458 / 3840)
TRADING_HOUSE_TRACK_Y = 1548 / 2160
TRADING_HOUSE_MINUS_BUTTON = (2958 / 3840, 1548 / 2160)
TRADING_HOUSE_PLUS_BUTTON = (3565 / 3840, 1548 / 2160)
TRADING_HOUSE_BUY_BUTTON = (3265 / 3840, 1720 / 2160)
TRADING_HOUSE_SELL_BUTTON = (2621 / 3840, 1514 / 2160)
TRADING_HOUSE_SELL_BUTTON_SEARCH_ROI = (2200 / 3840, 1380 / 2160, 980 / 3840, 260 / 2160)
MARKET_ITEM_DETAIL_SELL_BUTTON = (2370 / 3840, 744 / 2160)
MARKET_SALE_CHOICE_LIST_BUTTON = (2808 / 3840, 1402 / 2160)
MARKET_LISTING_CONFIRM_BUTTON = (2630 / 3840, 1500 / 2160)
MARKET_LISTING_SUCCESS_MARKERS = ("已成功上架", "成功上架")
PRODUCTION_ITEM_LIST_SCROLL_REGION = (270 / 3840, 815 / 2160, 500 / 3840, 590 / 2160)
WAREHOUSE_STASH_GRID_ROI = (2670 / 3840, 260 / 2160, 1140 / 3840, 1660 / 2160)
WAREHOUSE_STASH_SCROLL_POINT = (3785 / 3840, 1080 / 2160)
WAREHOUSE_STASH_GRID_COLS = 9
WAREHOUSE_STASH_GRID_CELL_HEIGHT = 128 / 2160
WAREHOUSE_STASH_SCROLL_DELTA = -2200
WAREHOUSE_CATEGORY_NAMES = [
    "warehouse",
    "gti_1",
    "gti_2",
    "gti_3",
    "gti_4",
    "special_1",
    "special_2",
    "special_3",
]
WAREHOUSE_CATEGORY_CLICK_X = 2408 / 3840
WAREHOUSE_CATEGORY_CLICK_YS = [
    305 / 2160,
    410 / 2160,
    506 / 2160,
    604 / 2160,
    704 / 2160,
    808 / 2160,
    909 / 2160,
    1014 / 2160,
]
FORCED_OFFLINE_GREEN_BUTTON_HSV_MIN = np.array([65, 60, 40], dtype=np.uint8)
FORCED_OFFLINE_GREEN_BUTTON_HSV_MAX = np.array([95, 255, 255], dtype=np.uint8)
_production_items_cache: Optional[Dict] = None
_active_cnuid = ContextVar('production_cnuid', default=None)
_CNUID_PATTERN = re.compile(r'CN\s*UID\s*[:：]\s*(\d{10,})')


def _result(action: str, **kwargs) -> Dict:
    data = {"action": action, "game": GAME_ID, "windowTitle": WINDOW_TITLE}
    data.update(kwargs)
    return data


def _load_screenshot(path: str) -> Image.Image:
    from scripts.game_backend import current_backend
    backend = current_backend()
    if backend is not None:
        return backend.load_screenshot(path)
    return Image.open(ROOT_DIR / path).convert("RGB")


def _ocr_texts(image: Image.Image, *, items_out=None) -> List[str]:
    try:
        ocr = read_rapidocr_items(image)
    except Exception:
        return []
    if items_out is not None:
        items_out.extend(ocr.get('items', []))
    return [str(item.get("text") or "") for item in ocr.get("items", [])]


def _texts_have_lobby_markers(texts: List[str]) -> bool:
    # Department signs also exist in the walkable 3D base, outside the menus.
    lobby_markers = ("特勤处", "交易行", "仓库")
    return sum(any(marker in text for text in texts) for marker in lobby_markers) >= 2


def _focus_game_window() -> Dict:
    activated = activate_window(WINDOW_TITLE)
    info = get_window_info(WINDOW_TITLE)
    clicked = False
    if info:
        clicked = click(int(info["width"] / 2), int(info["height"] / 2), WINDOW_TITLE, background=False)
        time.sleep(0.2)
    return {"activated": bool(activated), "clickedCenter": bool(clicked), "windowInfo": info}


POPUP_COMBAT_MARKERS = ('退出战局', '放弃行动', '继续游戏', '撤离倒计时', '战局结算')
POPUP_SYSTEM_MARKERS = ('购买', '上架', '确认支付', '价格变化', '使用售位', '在售最低价', '缺料补齐',
                        '补齐材料', '交易记录', '离开特勤处', '退出游戏', '扫码登录', '二维码登录',
                        '请输入密码', '安全功能提示', '与三角洲行动网络断开')


def _popup_space_reason(text):
    label = re.sub(r'\s+', '', text)
    label = re.sub(r'^(?:空格|SPACE)', '', label, flags=re.IGNORECASE)
    if label in ('继续', '关闭', '点击继续', '按空格继续', '按任意键继续'):
        return 'promotion_dismissed'
    if label == '跳过':
        return 'intro_skipped'
    return None


def _popup_safety_veto(image, items):
    texts = [re.sub(r'\s+', '', i['text']) for i in items]
    joined = ''.join(texts)
    if any(marker in joined for marker in POPUP_COMBAT_MARKERS + POPUP_SYSTEM_MARKERS):
        return 'system_or_combat'
    positioned = [i for i in items if i.get('box') and 'x' in i['box'] and 'y' in i['box']]
    top = {re.sub(r'\s+', '', i['text']) for i in positioned if i['box']['y'] < image.height * .12}
    # Text-only providers cannot prove layout; conservatively veto strong page markers.
    if not positioned:
        top = set(texts)
    if '特勤处' in top and len(top & {'开始游戏', '仓库', '特战干员', '部门', '交易行', '特勤处', '改枪台'}) >= 2:
        return 'lobby'
    if positioned:
        anchors = [_station_by_ocr_label(image, station, ocr={'items': positioned}) for station in STATIONS]
        if sum(bool(a and a['x'] < image.width * .65) for a in anchors) >= 2:
            return 'manufacturing'
    mode_top = {re.sub(r'\s+', '', i['text']) for i in positioned if i['box']['y'] < image.height * .14}
    if not positioned:
        mode_top = top
    if ('烽火地带' in joined and '前往游玩' in joined) or (
            len(mode_top & {'常驻', '精选', '战役'}) >= 2 and ('选择' in texts or '烽火地带' in joined)):
        return 'mode_select'
    settings_top = {re.sub(r'\s+', '', i['text']) for i in positioned if i['box']['y'] < image.height * .14}
    bottom = ''.join(i['text'] for i in positioned if i['box']['y'] > image.height * .88)
    if not positioned:
        settings_top, bottom = top, joined
    if '游戏' in settings_top and settings_top & {'键盘&鼠标', '视频', '控制器', '音频', '界面'} \
            and re.search('esc', bottom, re.IGNORECASE) and '返回' in bottom:
        return 'settings'
    if 'tab' in joined.casefold() and '开始游戏' in joined:
        return 'base_prompt'
    return None


def _match_optional_anticheat_trial_cancel(image, items):
    """Match only the optional trial pre-boot anti-cheat invite and return its 取消 button (never 安装)."""
    positioned = [i for i in items if i.get('box') and 'x' in i['box'] and 'y' in i['box']]
    if not positioned:
        return None
    joined = ''.join(re.sub(r'\s+', '', i['text']) for i in items)
    if any(marker in joined for marker in POPUP_COMBAT_MARKERS + POPUP_SYSTEM_MARKERS
           if marker != '退出游戏'):
        return None
    if '安装反作弊预启动模式' not in joined or '试运营阶段' not in joined:
        return None
    modal_footer = ''.join(i['text'] for i in positioned if i['box']['y'] > image.height * .82)
    if not (re.search('esc', modal_footer, re.IGNORECASE) and '返回' in modal_footer):
        return None
    cancel_buttons = [i for i in positioned if re.sub(r'\s+', '', i['text']) == '取消']
    if len(cancel_buttons) != 1:
        return None
    return {'action': 'click', 'reason': 'popup_closed', 'box': cancel_buttons[0]['box'], 'text': cancel_buttons[0]['text']}


def _is_lobby_side_drawer(texts) -> bool:
    labels = {re.sub(r'\s+', '', t) for t in texts}
    return {'进入特勤处', '客服', '设置', '退出游戏'} <= labels


def _detect_structural_popup_dismiss(image, items):
    if _popup_safety_veto(image, items):
        return None
    positioned = [i for i in items if i.get('box') and 'x' in i['box'] and 'y' in i['box']]
    for item in positioned:
        box = item['box']
        reason = _popup_space_reason(item['text'])
        if reason and image.width * .38 <= box['x'] <= image.width * .62 and box['y'] >= image.height * .88:
            return {'action': 'space', 'reason': reason, 'text': item['text']}
    joined = ''.join(re.sub(r'\s+', '', i['text']) for i in items)
    if any(marker in joined for marker in ('地图', '撤离点', '标记', '距离', '任务追踪', '装备价值',
                                            '胸挂', '安全箱', '背包', '口袋', '负重', '仓库')):
        # Raid/stash footers must not fall through to a click when OCR misses Esc.
        return None
    left_footer = ''.join(i['text'] for i in positioned if i['box']['x'] < image.width * .28
                          and i['box']['y'] > image.height * .88)
    if re.search('esc', left_footer, re.IGNORECASE) and any(t in left_footer for t in ('关闭', '跳过')):
        return {'action': 'esc', 'reason': 'popup_escaped'}
    anticheat_cancel = _match_optional_anticheat_trial_cancel(image, items)
    if anticheat_cancel is not None:
        return anticheat_cancel
    neutral = {'关闭', '跳过', '我知道了', '暂不', '暂不前往', '暂不参与', '以后再说', '关闭弹窗'}
    blacklist = ('购买', '上架', '支付', '兑换', '前往', '参与', '领取', '获取', '充值', '抽奖', '开始', '退出', '放弃', '确定', '确认')
    buttons = [i for i in positioned if re.sub(r'\s+', '', i['text']).strip('✕×X[]') in neutral
               and not any(t in re.sub(r'\s+', '', i['text']) for t in blacklist)]
    if len(buttons) == 1:
        return {'action': 'click', 'reason': 'popup_closed', 'box': buttons[0]['box'], 'text': buttons[0]['text']}
    return None


def inspect_mode_select(items, image_size):
    """Inspect positioned mode-selection evidence without sending input."""
    width, height = image_size
    if _popup_safety_veto(SimpleNamespace(width=width, height=height), items) != 'mode_select':
        return None
    modes = {'烽火地带', '全面战场', '黑潮爆破', '红鼠窝竞技场', '黑鹰坠落'}
    heroes = {re.sub(r'\s+', '', item['text']) for item in items
              if .12 * height <= item['box']['y'] <= .42 * height and item['box']['x'] < .55 * width}
    heroes &= modes
    play_item = next((item for item in items if re.sub(r'\s+', '', item['text']).rstrip('>›»') == '前往游玩'
                      and item['box']['y'] >= .78 * height), None)
    cards = [item for item in items if re.sub(r'\s+', '', item['text']) == '烽火地带'
             and item['box']['y'] >= .78 * height]
    fenghuo_selected = (play_item is not None and not heroes - {'烽火地带'}
                        and ('烽火地带' in heroes or play_item['box']['x'] < .28 * width))
    if fenghuo_selected:
        return {'state': 'ready_to_play', 'click': (int(play_item['box']['x']), int(play_item['box']['y']))}
    if cards:
        card = min(cards, key=lambda item: item['box']['x'])
        return {'state': 'switch_card', 'click': (int(card['box']['x']),
                max(int(.80 * height), int(card['box']['y'] - .04 * height)))}
    return {'state': 'transitioning'}


def enter_game_by_tab_prompt(*, popup_guard=None) -> Dict:
    before_path = take_screenshot(WINDOW_TITLE)
    before_image = _load_screenshot(before_path)
    items = []
    texts = _ocr_texts(before_image, items_out=items)
    frame_evidence = {'ocrItems': items, 'imageSize': list(before_image.size)}
    has_tab = any("tab" in text.lower() for text in texts)
    has_start_game = any("开始游戏" in text for text in texts)
    joined = ''.join(re.sub(r'\s+', '', text) for text in texts)
    if any(marker in joined for marker in POPUP_COMBAT_MARKERS + POPUP_SYSTEM_MARKERS
           if marker not in ('离开特勤处', '退出游戏')):
        return _result('enter_game_by_tab_prompt', success=False, reason='popup_safety_veto',
                       ocrTexts=texts, screenshotPath=before_path, **frame_evidence)
    anticheat_cancel = _match_optional_anticheat_trial_cancel(before_image, items)
    if anticheat_cancel is not None:
        if popup_guard is not None:
            popup_guard(before_image, texts)
        if not activate_window(WINDOW_TITLE):
            return _result('enter_game_by_tab_prompt', success=False, reason='game_activation_failed', **frame_evidence)
        box = anticheat_cancel['box']
        sent = click(int(box['x']), int(box['y']), WINDOW_TITLE, background=False)
        time.sleep(0.8)
        return _result('enter_game_by_tab_prompt', success=False, reason=anticheat_cancel['reason'],
                       dismissed=bool(sent), popupAction='click', clicked=sent,
                       screenshotPath=before_path, ocrTexts=texts, **frame_evidence)
    if ("离开特勤处" in texts and "退出游戏" in texts) or _is_lobby_side_drawer(texts):
        if not activate_window(WINDOW_TITLE):
            return _result("enter_game_by_tab_prompt", success=False, reason="game_activation_failed", **frame_evidence)
        pressed = press_key("esc")
        time.sleep(0.8)
        return _result("enter_game_by_tab_prompt", success=False, reason="base_pause_dismissed",
                       pressed=pressed, screenshotPath=before_path, ocrTexts=texts, **frame_evidence)
    if _texts_have_lobby_markers(texts):
        return _result(
            "enter_game_by_tab_prompt",
            success=True,
            alreadyInLobby=True,
            screenshotPath=before_path,
            ocrTexts=texts,
            hasTab=has_tab,
            hasStartGame=has_start_game,
            lobbyOcrItems=items,
            lobbyImageSize=list(before_image.size),
        )
    evidence = items or [{'text': text} for text in texts]
    veto = _popup_safety_veto(before_image, evidence)
    popup = _detect_structural_popup_dismiss(before_image, evidence) if not veto else None
    bottom_start_game = any(
        '开始游戏' in i['text']
        and before_image.width * .40 <= i.get('box', {}).get('x', -1) <= before_image.width * .62
        and i.get('box', {}).get('y', -1) >= before_image.height * .86
        for i in items
    )
    if (
        not veto
        and popup is None
        and not bottom_start_game
        and (len(texts) >= 2 or any(_popup_space_reason(text) for text in texts))
    ):
        prompt = before_image.crop((int(before_image.width * .43), int(before_image.height * .93),
                                    int(before_image.width * .58), before_image.height))
        prompt_texts = _ocr_texts(prompt.resize((prompt.width * 3, prompt.height * 3)))
        for text in prompt_texts:
            reason = _popup_space_reason(text)
            if reason:
                popup = {'action': 'space', 'reason': reason, 'text': text}
                break
    if popup:
        if popup_guard is not None:
            popup_guard(before_image, texts)
        if not activate_window(WINDOW_TITLE):
            return _result('enter_game_by_tab_prompt', success=False, reason='game_activation_failed', **frame_evidence)
        if popup['action'] == 'click':
            box = popup['box']
            sent = click(int(box['x']), int(box['y']), WINDOW_TITLE, background=False)
        else:
            sent = press_key(popup['action'])
        time.sleep(.8)
        return _result('enter_game_by_tab_prompt', success=False, reason=popup['reason'],
                       dismissed=bool(sent), popupAction=popup['action'], screenshotPath=before_path, ocrTexts=texts,
                       **frame_evidence,
                       **({'clicked': sent} if popup['action'] == 'click' else {'pressed': sent}))
    if veto and veto != 'base_prompt':
        return _result('enter_game_by_tab_prompt', success=False, reason='popup_safety_veto',
                       ocrTexts=texts, screenshotPath=before_path, veto=veto, **frame_evidence)
    if not (has_start_game and has_tab) and (
        not items or has_start_game or any(marker in joined for marker in ('部门', '特勤处'))
    ):
        width, height = before_image.size
        prompt = before_image.crop((int(width * .43), int(height * .87),
                                    int(width * .58), int(height * .96)))
        prompt_texts = _ocr_texts(prompt.resize((prompt.width * 3, prompt.height * 3)))
        has_tab = any(text.strip().lower() == "tab" for text in prompt_texts)
        has_start_game = any("开始游戏" in text for text in prompt_texts)
    if not (has_tab and has_start_game):
        return _result(
            "enter_game_by_tab_prompt",
            success=False,
            reason="tab_start_prompt_not_found",
            screenshotPath=before_path,
            ocrTexts=texts,
            hasTab=has_tab,
            hasStartGame=has_start_game,
            **frame_evidence,
        )

    focus = {"activated": bool(activate_window(WINDOW_TITLE))}
    if not focus["activated"]:
        return _result("enter_game_by_tab_prompt", success=False, reason="game_activation_failed", focus=focus,
                       **frame_evidence)
    pressed = press_key("tab")
    time.sleep(1.0)
    after_path = take_screenshot(WINDOW_TITLE)
    after_image = _load_screenshot(after_path)
    after_items = []
    after_texts = _ocr_texts(after_image, items_out=after_items)
    reached_lobby = _texts_have_lobby_markers(after_texts)
    prompt_still_visible = (
        not reached_lobby
        and any("tab" in text.lower() for text in after_texts)
        and any("开始游戏" in text for text in after_texts)
    )
    return _result(
        "enter_game_by_tab_prompt",
        success=bool(pressed and reached_lobby),
        key="tab",
        focus=focus,
        beforeScreenshotPath=before_path,
        afterScreenshotPath=after_path,
        beforeOcrTexts=texts,
        afterOcrTexts=after_texts,
        reachedLobby=reached_lobby,
        lobbyMarkers=["特勤处", "交易行", "仓库"],
        promptStillVisible=prompt_still_visible,
        **({"lobbyOcrItems": after_items, "lobbyImageSize": list(after_image.size)} if reached_lobby else {}),
        **frame_evidence,
    )


def _trading_house_size(image: Optional[Image.Image] = None) -> Tuple[int, int]:
    if image is not None:
        return image.size
    info = get_window_info(WINDOW_TITLE) or {}
    width = int(info.get("width") or TRADING_HOUSE_BASE_SIZE[0])
    height = int(info.get("height") or TRADING_HOUSE_BASE_SIZE[1])
    return width, height


def _resolve_trading_roi(roi: Tuple[float, float, float, float], image: Optional[Image.Image] = None) -> Tuple[int, int, int, int]:
    width, height = _trading_house_size(image)
    left = int(round(width * roi[0]))
    top = int(round(height * roi[1]))
    roi_width = int(round(width * roi[2]))
    roi_height = int(round(height * roi[3]))
    return left, top, roi_width, roi_height


def _resolve_trading_roi_bounds(roi: Tuple[float, float, float, float], image: Optional[Image.Image] = None) -> Tuple[int, int, int, int]:
    left, top, roi_width, roi_height = _resolve_trading_roi(roi, image)
    return left, top, left + roi_width, top + roi_height


def _resolve_trading_point(point: Tuple[float, float], image: Optional[Image.Image] = None) -> Tuple[int, int]:
    width, height = _trading_house_size(image)
    return int(round(width * point[0])), int(round(height * point[1]))


def _scale_x(image_size: Tuple[int, int], value: float) -> int:
    return max(1, int(round(value * image_size[0] / 3840)))


def _scale_y(image_size: Tuple[int, int], value: float) -> int:
    return max(1, int(round(value * image_size[1] / 2160)))


def _scale_area(image_size: Tuple[int, int], value: float) -> int:
    return max(1, int(round(value * image_size[0] * image_size[1] / (3840 * 2160))))


def _load_production_items() -> Dict:
    global _production_items_cache
    if _production_items_cache is not None:
        return _production_items_cache
    if not PRODUCTION_ITEMS_PATH.exists():
        _production_items_cache = {}
        return _production_items_cache
    with PRODUCTION_ITEMS_PATH.open("r", encoding="utf-8-sig") as handle:
        _production_items_cache = json.load(handle)
    return _production_items_cache


def _record_cnuids(value):
    if isinstance(value, str):
        return set(_CNUID_PATTERN.findall(value))
    if isinstance(value, dict):
        return _record_cnuids(list(value.keys()) + list(value.values()))
    if isinstance(value, list):
        return set().union(*(_record_cnuids(v) for v in value))
    return set()


def migrate_production_state(payload: Dict) -> Dict:
    """Copy legacy records by their own evidence; never infer ownership from lastCnuid."""
    state = deepcopy(payload)
    if not isinstance(state, dict):
        raise ValueError("生产状态文件格式错误，请检查 logs/production_state.json。")
    accounts = state.setdefault('accounts', {})
    state.setdefault('lastCnuid', None)
    unassigned = state.setdefault('legacyUnassigned', {'stations': {}, 'saleBatches': {}})
    for kind in ('stations', 'saleBatches'):
        unassigned.setdefault(kind, {})
        for key, record in state.pop(kind, {}).items():
            evidence = _record_cnuids(record)
            if kind == 'stations' and isinstance(record, dict) and record.get('cnuid') is not None:
                explicit = str(record['cnuid'])
                if re.fullmatch(r'\d{10,}', explicit):
                    evidence.add(explicit)
                else:
                    evidence.add('invalid_cnuid')
            if len(evidence) == 1 and 'invalid_cnuid' not in evidence:
                ledger = accounts.setdefault(next(iter(evidence)), {'stations': {}, 'saleBatches': {}})
            else:
                ledger = unassigned
            target = ledger.setdefault(kind, {})
            if key in target and target[key] != record:
                raise ValueError(f'生产状态迁移记录冲突，禁止覆盖：{kind}/{key}')
            target[key] = record
    return state


@contextmanager
def production_account(cnuid):
    if not isinstance(cnuid, str) or not re.fullmatch(r'\d{10,}', cnuid):
        raise RuntimeError('cnuid_not_verified')
    token = _active_cnuid.set(cnuid)
    try:
        yield
    finally:
        _active_cnuid.reset(token)


def _load_production_state() -> Dict:
    payload = json.loads(PRODUCTION_STATE_PATH.read_text(encoding='utf-8')) if PRODUCTION_STATE_PATH.exists() else {}
    state = migrate_production_state(payload)
    cnuid = _active_cnuid.get()
    ledger = state['accounts'].setdefault(cnuid, {'stations': {}, 'saleBatches': {}}) if cnuid else {}
    # Runtime aliases only. No unverified account can read the legacy ledger.
    state['stations'] = ledger.setdefault('stations', {})
    state['saleBatches'] = ledger.setdefault('saleBatches', {})
    return state


def _save_production_state(state: Dict) -> None:
    cnuid = _active_cnuid.get()
    if cnuid:
        state = {**state, 'accounts': dict(state.get('accounts', {})), 'lastCnuid': cnuid}
        state['accounts'][cnuid] = {'stations': state.pop('stations', {}), 'saleBatches': state.pop('saleBatches', {})}
    state = migrate_production_state(state)
    PRODUCTION_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = PRODUCTION_STATE_PATH.with_suffix(".json.tmp")
    with tmp_path.open("w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2)
    tmp_path.replace(PRODUCTION_STATE_PATH)


def _record_station_production(report: Dict) -> None:
    if not report or not report.get("station"):
        return
    state = _load_production_state()
    state.setdefault("stations", {})[report["station"]] = {
        "station": report.get("station"),
        "itemName": report.get("itemName"),
        "displayName": report.get("displayName"),
        "startedAt": report.get("startedAt"),
        "nextCollectAt": report.get("nextCollectAt"),
        "durationSeconds": report.get("durationSeconds"),
        "durationText": report.get("durationText"),
        "outputQuantity": report.get("outputQuantity"),
        "expectedRevenue": report.get("expectedRevenue"),
        "estimatedCost": report.get("estimatedCost"),
        "fullMaterialCost": report.get("fullMaterialCost"),
        "purchaseSpend": report.get("purchaseSpend"),
        "costBasis": report.get("costBasis"),
        "updatedAt": datetime.now().isoformat(timespec="seconds"),
    }
    _save_production_state(state)


def _clear_station_production(station_name: str) -> None:
    state = _load_production_state()
    if state.get("stations", {}).pop(station_name, None) is not None:
        state["updatedAt"] = datetime.now().isoformat(timespec="seconds")
        _save_production_state(state)


def _defer_station_production_check(station_name: str, seconds: int = 600, reason: str = "visual_still_producing") -> Optional[Dict]:
    state = _load_production_state()
    record = state.get("stations", {}).get(station_name)
    if not record:
        return None
    now = datetime.now()
    record["nextCollectAt"] = (now + timedelta(seconds=seconds)).isoformat(timespec="seconds")
    record["deferredAt"] = now.isoformat(timespec="seconds")
    record["deferSeconds"] = seconds
    record["deferReason"] = reason
    record["updatedAt"] = now.isoformat(timespec="seconds")
    state["updatedAt"] = now.isoformat(timespec="seconds")
    _save_production_state(state)


def _record_collected_production(station_name: str, *, identity_verified: bool) -> None:
    # Move an observed collection into the sale queue in the same state write.
    # Older records without batch economics are deliberately not sale inventory.
    from math import isfinite
    state = _load_production_state()
    record = state["stations"].pop(station_name, None)
    if record and identity_verified:
        quantity, revenue = record.get("outputQuantity"), record.get("expectedRevenue")
        if (type(quantity) is int and quantity > 0 and type(revenue) in (int, float)
                and isfinite(revenue) and revenue > 0):
            batch_id = f"{station_name}:{record['startedAt']}"
            state.setdefault("saleBatches", {}).setdefault(batch_id, {
                "itemName": record["itemName"], "quantity": quantity,
                "expectedRevenue": revenue, "status": "pending",
                "collectedAt": datetime.now().isoformat(timespec="seconds"),
                "fullMaterialCost": record.get("fullMaterialCost"),
                "purchaseSpend": record.get("purchaseSpend"),
                "costBasis": record.get("costBasis"),
            })
    _save_production_state(state)
    return record


def _station_due_for_collect(station_name: str, grace_seconds: int = 60) -> Tuple[bool, Optional[Dict]]:
    record = _load_production_state().get("stations", {}).get(station_name)
    if not record:
        return False, None
    next_collect_at = record.get("nextCollectAt")
    if not next_collect_at:
        started_at = record.get("startedAt")
        if not started_at:
            return False, record
        try:
            started_time = datetime.fromisoformat(started_at)
        except ValueError:
            return False, record
        # Some recipes do not have a configured duration yet. Use a conservative
        # fallback so non-yellow completed slots are still eventually collected.
        return datetime.now() >= started_time + timedelta(hours=10), record
    try:
        due_time = datetime.fromisoformat(next_collect_at)
    except ValueError:
        return False, record
    return datetime.now() >= due_time + timedelta(seconds=grace_seconds), record


def _station_has_active_production(station_name: str, grace_seconds: int = 60) -> Tuple[bool, Optional[Dict]]:
    due, record = _station_due_for_collect(station_name, grace_seconds=grace_seconds)
    if not record or due:
        return False, record
    if record.get("startedAt") and record.get("nextCollectAt"):
        return True, record
    return False, record


def compute_next_action(grace_seconds: int = 60) -> Dict:
    """
    Determine if any collect/produce action is needed.

    Returns:
      needAction: True if any station is due for collection or visually idle
      dueStations: stations whose nextCollectAt has passed
      idleStations: stations whose overview slot visually matches the idle template
      producing: stations currently producing (with nextCollectAt)
      nextSuggestedRun: ISO timestamp of earliest nextCollectAt (for scheduling)
      nextSuggestedRunDelta: human-readable time until next run
    """
    state = _load_production_state()
    stations_state = state.get("stations", {})

    due_stations: List[str] = []
    producing: List[Dict] = []
    idle_stations: List[str] = []
    unknown_stations: List[str] = []

    now = datetime.now()
    next_run_times: List[datetime] = []
    visual_idle_stations = _detect_visual_idle_stations()

    for station_name in STATIONS:
        record = stations_state.get(station_name)
        if not record or not record.get("startedAt"):
            if station_name in visual_idle_stations:
                idle_stations.append(station_name)
            else:
                unknown_stations.append(station_name)
            continue

        is_due, due_record = _station_due_for_collect(station_name, grace_seconds=grace_seconds)
        if is_due:
            due_stations.append(station_name)
            continue

        next_collect_at = record.get("nextCollectAt")
        if next_collect_at:
            try:
                next_run_times.append(datetime.fromisoformat(next_collect_at))
            except ValueError:
                pass

        producing.append({
            "station": station_name,
            "itemName": record.get("itemName"),
            "displayName": record.get("displayName"),
            "startedAt": record.get("startedAt"),
            "nextCollectAt": next_collect_at,
            "durationText": record.get("durationText"),
        })

    need_action = bool(due_stations or idle_stations)
    next_run = min(next_run_times) if next_run_times else None
    delta = None
    if next_run:
        diff = next_run - now
        total_seconds = int(diff.total_seconds())
        hours, remainder = divmod(max(0, total_seconds), 3600)
        minutes, seconds = divmod(remainder, 60)
        delta = f"{hours:02d}:{minutes:02d}:{seconds:02d}"

    return _result(
        "compute_next_action",
        needAction=need_action,
        dueStations=due_stations,
        idleStations=idle_stations,
        unknownStations=unknown_stations,
        visualIdleStations=visual_idle_stations,
        producing=producing,
        nextSuggestedRun=next_run.isoformat() if next_run else None,
        nextSuggestedRunDelta=delta,
        checkedAt=now.isoformat(timespec="seconds"),
        totalStations=len(STATIONS),
    )


def _detect_visual_idle_stations() -> List[str]:
    """Return stations whose overview card has a matched "空闲中" slot."""
    try:
        path = take_screenshot(WINDOW_TITLE)
        image = _load_screenshot(path)
        game_width = image.width
        idle_slots = _find_idle_slots(image, game_width, threshold=0.75)
        if not idle_slots:
            return []
        ocr = read_rapidocr_items(image)
        visual_idle: List[str] = []
        for station_name in STATIONS:
            station = _find_station_anchor(image, station_name, game_width, ocr=ocr)
            if station and _idle_slot_for_station(station, idle_slots, image.size):
                visual_idle.append(station_name)
        return visual_idle
    except Exception:
        return []


def _number_or_none(value) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        normalized = value.replace(",", "").strip()
        if not normalized:
            return None
        try:
            return float(normalized)
        except ValueError:
            return None
    return None


def _seconds_or_none(value) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        parts = value.strip().split(":")
        if len(parts) == 3 and all(part.isdigit() for part in parts):
            hours, minutes, seconds = [int(part) for part in parts]
            return hours * 3600 + minutes * 60 + seconds
        if value.strip().isdigit():
            return int(value.strip())
    return None


def _format_duration(seconds: Optional[int]) -> Optional[str]:
    if seconds is None:
        return None
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def _parse_duration_text(text: Optional[str]) -> Optional[int]:
    if not isinstance(text, str):
        return None
    cleaned = text.strip()
    if not cleaned:
        return None
    colon_match = re.search(r"(?<!\d)(\d{1,3})\s*[:：]\s*(\d{1,2})\s*[:：]\s*(\d{1,2})(?!\d)", cleaned)
    if colon_match:
        hours, minutes, seconds = [int(part) for part in colon_match.groups()]
        if minutes < 60 and seconds < 60:
            return hours * 3600 + minutes * 60 + seconds
        return None
    zh_match = re.fullmatch(
        r"(?:(?:剩余时间|剩餘時間|制造时间|製造時間|生产时间|生產時間|耗时|耗時)\s*[:：]?\s*)?"
        r"(?:(\d{1,3})\s*(?:小时|小時|时|時|h))?\s*"
        r"(?:(\d{1,2})\s*(?:分钟|分鐘|分|m))?\s*"
        r"(?:(\d{1,2})\s*(?:秒|s))?",
        cleaned,
    )
    if zh_match and any(group is not None for group in zh_match.groups()):
        hours = int(zh_match.group(1) or 0)
        minutes = int(zh_match.group(2) or 0)
        seconds = int(zh_match.group(3) or 0)
        if minutes < 60 and seconds < 60:
            return hours * 3600 + minutes * 60 + seconds
    return None


def evaluate_production_item(station_name: str, item_name: str) -> Dict:
    catalog = _load_production_items()
    config = catalog.get(item_name, {})
    configured_station = config.get("station")
    estimated_cost = _number_or_none(config.get("estimatedCost"))
    expected_revenue = _number_or_none(config.get("expectedRevenue"))
    unit_expected_revenue = _number_or_none(config.get("unitExpectedRevenue"))
    output_quantity = int(_number_or_none(config.get("outputQuantity")) or 1)
    if expected_revenue is None and unit_expected_revenue is not None:
        expected_revenue = unit_expected_revenue * output_quantity
    duration_seconds = _seconds_or_none(config.get("durationSeconds"))
    expected_profit = None
    if estimated_cost is not None and expected_revenue is not None:
        expected_profit = expected_revenue - estimated_cost
    if expected_profit is None:
        profit_status = "unknown"
    elif expected_profit < 0:
        profit_status = "negative"
    elif expected_profit > 0:
        profit_status = "positive"
    else:
        profit_status = "break_even"

    return _result(
        "evaluate_production_item",
        station=station_name,
        itemName=item_name,
        configured=bool(config),
        configuredStation=configured_station,
        stationMatches=(configured_station in (None, station_name)),
        displayName=config.get("displayName", item_name),
        estimatedCost=estimated_cost,
        unitExpectedRevenue=unit_expected_revenue,
        outputQuantity=output_quantity,
        expectedRevenue=expected_revenue,
        expectedProfit=expected_profit,
        profitable=(expected_profit is None or expected_profit >= 0),
        profitStatus=profit_status,
        profitKnown=expected_profit is not None,
        durationSeconds=duration_seconds,
        durationText=_format_duration(duration_seconds),
        currency=config.get("currency"),
        source=config.get("source"),
        configPath=str(PRODUCTION_ITEMS_PATH),
    )


def _merge_runtime_economics(evaluation: Dict, runtime: Dict) -> Dict:
    merged = dict(evaluation)
    if runtime.get("source") == "market_api":
        # Fresh API economics replace historical catalog values, including falls
        # of more than 50%. Later OCR updates still use the existing checks.
        merged.update({key: runtime[key] for key in (
            "unitExpectedRevenue", "expectedRevenue", "estimatedCost",
            "outputQuantity", "durationSeconds",
        )})
    output_quantity = int(runtime.get("outputQuantity") or merged.get("outputQuantity") or 1)
    merged["outputQuantity"] = output_quantity
    configured_unit_revenue = _number_or_none(merged.get("unitExpectedRevenue"))
    runtime_unit_revenue = _number_or_none(runtime.get("unitExpectedRevenue"))
    if runtime_unit_revenue is not None and (
        configured_unit_revenue is None or runtime_unit_revenue >= configured_unit_revenue * 0.5
    ):
        merged["unitExpectedRevenue"] = runtime_unit_revenue
        merged["expectedRevenue"] = float(runtime_unit_revenue) * output_quantity
    elif runtime_unit_revenue is not None:
        raise ValueError(f'界面税后收入 {runtime_unit_revenue} 远低于行情，需复核；不使用旧高报价替代')
    elif runtime.get("unitExpectedRevenue") is not None:
        merged["unitExpectedRevenue"] = runtime["unitExpectedRevenue"]
        merged["expectedRevenue"] = float(runtime["unitExpectedRevenue"]) * output_quantity
    elif runtime.get("expectedRevenue") is not None:
        merged["expectedRevenue"] = runtime["expectedRevenue"]
    if runtime.get("estimatedCost") is not None:
        merged["estimatedCost"] = runtime["estimatedCost"]
    if runtime.get("durationSeconds") is not None:
        runtime_duration = int(runtime["durationSeconds"])
        configured_duration = merged.get("durationSeconds")
        if runtime_duration >= 300 and (
            configured_duration is None or runtime_duration >= int(configured_duration) * 0.25
        ):
            merged["durationSeconds"] = runtime_duration
            merged["durationText"] = _format_duration(runtime_duration)
        else:
            merged.setdefault("runtimeWarnings", []).append(
                f"ignored implausible runtime duration: {runtime_duration}s"
            )

    expected_cost = merged.get("estimatedCost")
    expected_revenue = merged.get("expectedRevenue")
    expected_profit = None
    if expected_cost is not None and expected_revenue is not None:
        expected_profit = float(expected_revenue) - float(expected_cost)
    if expected_profit is None:
        profit_status = "unknown"
    elif expected_profit < 0:
        profit_status = "negative"
    elif expected_profit > 0:
        profit_status = "positive"
    else:
        profit_status = "break_even"

    merged["expectedProfit"] = expected_profit
    merged["profitStatus"] = profit_status
    merged["profitKnown"] = expected_profit is not None
    merged["profitable"] = expected_profit is None or expected_profit >= 0
    merged["runtimeEconomics"] = runtime
    if runtime:
        merged["source"] = "runtime_screen_reader"
    return merged


def _production_report(station_name: str, item_name: str, evaluation: Dict, started_at: datetime) -> Dict:
    duration_seconds = evaluation.get("durationSeconds")
    next_collect_at = None
    if duration_seconds is not None:
        next_collect_at = (started_at + timedelta(seconds=int(duration_seconds))).isoformat(timespec="seconds")
    return _result(
        "production_report",
        station=station_name,
        itemName=item_name,
        displayName=evaluation.get("displayName", item_name),
        startedAt=started_at.isoformat(timespec="seconds"),
        nextCollectAt=next_collect_at,
        durationSeconds=duration_seconds,
        durationText=evaluation.get("durationText"),
        estimatedCost=evaluation.get("estimatedCost"),
        unitExpectedRevenue=evaluation.get("unitExpectedRevenue"),
        outputQuantity=evaluation.get("outputQuantity"),
        expectedRevenue=evaluation.get("expectedRevenue"),
        expectedProfit=evaluation.get("expectedProfit"),
        profitStatus=evaluation.get("profitStatus"),
        profitKnown=evaluation.get("profitKnown", False),
        currency=evaluation.get("currency"),
        source=evaluation.get("source"),
    )


def find_fill_confirm_button() -> Dict:
    path = take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(path)
    width, height = image.size
    roi_left = int(width * FILL_CONFIRM_ROI[0])
    roi_top = int(height * FILL_CONFIRM_ROI[1])
    roi_width = int(width * FILL_CONFIRM_ROI[2])
    roi_height = int(height * FILL_CONFIRM_ROI[3])
    roi = (roi_left, roi_top, roi_left + roi_width, roi_top + roi_height)

    crop = np.array(image.crop(roi).convert("RGB"))
    hsv = cv2.cvtColor(crop, cv2.COLOR_RGB2HSV)
    mask = cv2.inRange(hsv, np.array([55, 70, 50]), np.array([100, 255, 255]))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    candidates = []
    for contour in contours:
        area = cv2.contourArea(contour)
        if area < 900:
            continue
        x, y, candidate_width, candidate_height = cv2.boundingRect(contour)
        if candidate_width < 40 or candidate_height < 20:
            continue
        score = area + candidate_width * 3 + candidate_height * 10
        candidates.append(
            {
                "x": roi_left + x + candidate_width // 2,
                "y": roi_top + y + candidate_height // 2,
                "width": int(candidate_width),
                "height": int(candidate_height),
                "area": round(float(area), 1),
                "score": round(float(score), 1),
            }
        )

    button = max(candidates, key=lambda item: item["score"]) if candidates else None
    return _result(
        "find_fill_confirm",
        found=button is not None,
        button=button,
        roi={"left": roi[0], "top": roi[1], "right": roi[2], "bottom": roi[3]},
        screenshotPath=path,
    )


def find_price_change_confirm_button() -> Dict:
    path = take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(path)
    width, height = image.size
    roi_left = int(width * PRICE_CHANGE_CONFIRM_ROI[0])
    roi_top = int(height * PRICE_CHANGE_CONFIRM_ROI[1])
    roi_width = int(width * PRICE_CHANGE_CONFIRM_ROI[2])
    roi_height = int(height * PRICE_CHANGE_CONFIRM_ROI[3])
    roi = (roi_left, roi_top, roi_left + roi_width, roi_top + roi_height)

    crop = np.array(image.crop(roi).convert("RGB"))
    hsv = cv2.cvtColor(crop, cv2.COLOR_RGB2HSV)
    mask = cv2.inRange(hsv, np.array([55, 70, 50]), np.array([100, 255, 255]))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    candidates = []
    for contour in contours:
        area = cv2.contourArea(contour)
        if area < 2500:
            continue
        x, y, candidate_width, candidate_height = cv2.boundingRect(contour)
        if candidate_width < 180 or candidate_height < 45:
            continue
        score = area + candidate_width * 3 + candidate_height * 10
        candidates.append(
            {
                "x": roi_left + x + candidate_width // 2,
                "y": roi_top + y + candidate_height // 2,
                "width": int(candidate_width),
                "height": int(candidate_height),
                "area": round(float(area), 1),
                "score": round(float(score), 1),
            }
        )

    button = max(candidates, key=lambda item: item["score"]) if candidates else None
    return _result(
        "find_price_change_confirm",
        found=button is not None,
        button=button,
        roi={"left": roi[0], "top": roi[1], "right": roi[2], "bottom": roi[3]},
        screenshotPath=path,
    )


def click_fill_confirm(background: bool = False) -> Dict:
    found = find_fill_confirm_button()
    button = found.get("button")
    if not button:
        return _result(
            "click_fill_confirm",
            found=False,
            clicked=False,
            detection=found,
            screenshotPath=found.get("screenshotPath"),
        )
    clicked = click(button["x"], button["y"], WINDOW_TITLE, background=background)
    time.sleep(0.8)
    after_path = take_screenshot(WINDOW_TITLE)
    return _result(
        "click_fill_confirm",
        found=True,
        clicked=clicked,
        button=button,
        detection=found,
        afterScreenshotPath=after_path,
    )


def click_price_change_confirm(background: bool = False) -> Dict:
    found = find_price_change_confirm_button()
    button = found.get("button")
    if not button:
        return _result(
            "click_price_change_confirm",
            found=False,
            clicked=False,
            detection=found,
            screenshotPath=found.get("screenshotPath"),
        )
    clicked = click(button["x"], button["y"], WINDOW_TITLE, background=background)
    time.sleep(0.8)
    after_path = take_screenshot(WINDOW_TITLE)
    return _result(
        "click_price_change_confirm",
        found=True,
        clicked=clicked,
        button=button,
        detection=found,
        afterScreenshotPath=after_path,
    )


def screenshot() -> Dict:
    path = take_screenshot(WINDOW_TITLE)
    return _result("screenshot", screenshotPath=path)


def read_screen_metric(reader_name: str) -> Dict:
    path = take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(path)
    result = read_rapidocr_value(image, GAME_ID, reader_name)
    result.update(_result("read_screen_metric", readerName=reader_name, reader="rapidocr", screenshotPath=path))
    return result


def detect_button(button_name: str, threshold: float = 0.8) -> Dict:
    path = take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(path)
    game_width = image.width
    button = find_button(image, GAME_ID, button_name, threshold=threshold, game_width=game_width)
    return _result("detect_button", buttonName=button_name, found=button is not None, button=button, screenshotPath=path)


def ensure_game_window_front() -> Dict:
    activated = activate_window(WINDOW_TITLE)
    time.sleep(0.5)
    window_info = get_window_info(WINDOW_TITLE)
    return _result(
        "ensure_game_window_front",
        success=bool(activated and window_info),
        activated=activated,
        windowInfo=window_info,
    )


def classify_navigation_screen(image, items):
    """Positive screen evidence only; in-match markers always veto navigation."""
    texts = [re.sub(r'\s+', '', i['text']) for i in items]
    if any(marker in text for text in texts for marker in POPUP_COMBAT_MARKERS):
        return 'unsafe'
    top = [re.sub(r'\s+', '', i['text']) for i in items if i['box']['y'] < image.height * .14]
    bottom = ''.join(i['text'] for i in items if i['box']['y'] > image.height * .90)
    if '游戏' in top and any(t in top for t in ('键盘&鼠标', '视频', '控制器', '音频', '界面')) \
            and re.search(r'Esc', bottom, re.IGNORECASE) and '返回' in bottom:
        return 'settings'
    tabs = {'开始游戏', '仓库', '特战干员', '部门', '交易行', '特勤处', '改枪台'}
    detected = {i['text'].strip() for i in items if i['box']['y'] < image.height * .12} & tabs
    if '特勤处' in detected and len(detected) >= 2:
        return 'lobby'
    back = re.search(r'Esc', bottom, re.IGNORECASE) and '返回' in bottom
    market_tabs = {i['text'].strip().lstrip('①') for i in items if i['box']['y'] < image.height * .20}
    modal_bottom = ''.join(i['text'] for i in items if i.get('box', {}).get('y', image.height) > image.height * .82)
    modal_back = bool(re.search(r'Esc', modal_bottom, re.IGNORECASE) and '返回' in modal_bottom)
    if (back and len(market_tabs & {'购买', '出售', '交易记录'}) >= 2) or (
            modal_back and '上架物品' in texts
            and any(t in text for text in texts for t in ('在售最低价', '预期收入', '出售数量'))):
        return 'market'
    recipe_filters = {re.sub(r'\s+', '', i['text']) for i in items
                      if i.get('box', {}).get('y', image.height) < image.height * .20
                      and i.get('box', {}).get('x', image.width) < image.width * .30}
    if (back and any(t in text for text in texts for t in ('请放入生产图纸', '已解锁'))) or (
            back and len(recipe_filters & {'价格', '品质', '全部类型'}) >= 2
            and any(t in text for text in texts for t in ('参考价格', '剩余时间', '键补齐', '中止', '领取'))) or (
            modal_back and any('键补齐清单' in text for text in texts)):
        return 'recipe'
    if back and '升级制造' in texts and sum(label in texts for label in STATION_LABELS.values()) >= 2:
        return 'base_map'
    joined = ''.join(texts)
    mode_select = ('烽火地带' in joined and '前往游玩' in joined) or (
        len(set(top) & {'常驻', '精选', '战役'}) >= 2 and ('选择' in texts or '烽火地带' in joined))
    if (mode_select or _detect_structural_popup_dismiss(image, items) is not None
            or _match_optional_anticheat_trial_cancel(image, items) is not None
            or _is_lobby_side_drawer(texts)
            or '与三角洲行动网络断开' in joined):
        return 'pre_lobby'
    if 'Tab' in joined and '开始游戏' in joined:
        return 'base_entry'
    if hasattr(image, 'crop') and any(
        '开始游戏' in i['text']
        and image.width * .40 <= i.get('box', {}).get('x', -1) <= image.width * .62
        and i.get('box', {}).get('y', -1) >= image.height * .86
        for i in items
    ):
        prompt = image.crop((int(image.width * .43), int(image.height * .87),
                             int(image.width * .58), int(image.height * .96)))
        prompt_texts = _ocr_texts(prompt.resize((prompt.width * 3, prompt.height * 3)))
        if (any(text.strip().lower() == 'tab' for text in prompt_texts)
                and any('开始游戏' in text for text in prompt_texts)):
            return 'base_entry'
    return 'unknown'


class UnsafeNavigation(RuntimeError):
    """Navigation stopped. Exit cleanup must not start a new sequence of inputs."""


def ensure_manufacturing(background=False) -> Dict:
    """Recover a verified out-of-match page; never escape blindly or close a match."""
    overview = check_teqinchu_overview()
    steps = [overview]
    if overview.get('success'):
        return _result('ensure_manufacturing', safe=True, overview=overview, steps=steps)
    path = overview.get('screenshotPath') or take_screenshot(WINDOW_TITLE)
    origin = None
    for escapes in range(3):
        image = _load_screenshot(path)
        ocr = read_rapidocr_items(image)
        overview = check_teqinchu_overview(screenshot_path=path, ocr=ocr)
        if overview.get('success'):
            return _result('ensure_manufacturing', safe=True, overview=overview, steps=steps)
        kind = classify_navigation_screen(image, ocr['items'])
        if (
            escapes >= 1
            and kind == 'unknown'
            and not any(
                i.get('box', {}).get('x', 0) < image.width * .45
                or i.get('box', {}).get('y', image.height) < image.height * .14
                for i in ocr.get('items', [])
            )
        ):
            # Esc from a verified recipe/market page can capture the 3D base
            # backdrop mid-fade-in before the left overview UI cards render.
            # Re-observe once without sending any additional input.
            time.sleep(.8)
            path = take_screenshot(WINDOW_TITLE)
            image = _load_screenshot(path)
            ocr = read_rapidocr_items(image)
            overview = check_teqinchu_overview(screenshot_path=path, ocr=ocr)
            if overview.get('success'):
                return _result('ensure_manufacturing', safe=True, overview=overview, steps=steps)
            kind = classify_navigation_screen(image, ocr['items'])
        steps.append({'screen': kind, 'screenshotPath': path})
        if escapes == 0 and kind == 'pre_lobby':
            return _result('ensure_manufacturing', safe=False, reason='pre_lobby_startup',
                           detectedState='pre_lobby', overview=overview, steps=steps, screenshotPath=path)
        if kind == 'lobby':
            matches = [i for i in ocr['items'] if i['text'].strip() == '特勤处'
                       and i['box']['y'] < image.height * .12]
            if len(matches) != 1 or not click(int(matches[0]['box']['x']), int(matches[0]['box']['y']),
                                             WINDOW_TITLE, background=background):
                break
            time.sleep(.8)
            # Existing verified base/tab-transition handling, from a proven lobby only.
            safe = check_game_safe_for_automation()
            if safe.get('safe') and safe.get('overview', {}).get('success'):
                return {**safe, 'steps': steps}
            break
        if escapes == 0 and kind == 'base_entry':
            safe = check_game_safe_for_automation()
            if safe.get('safe') and safe.get('overview', {}).get('success'):
                return {**safe, 'steps': steps}
            break
        allowed = (escapes == 0 and kind in ('settings', 'market', 'recipe', 'base_map')) or (
            escapes == 1 and origin in ('market', 'recipe') and kind in ('market', 'recipe'))
        if not allowed:
            break
        origin = origin or kind
        press_key('esc')
        time.sleep(.6)
        path = take_screenshot(WINDOW_TITLE)
    return _result('ensure_manufacturing', safe=False, reason='unsafe_not_in_lobby', steps=steps, screenshotPath=path)


def check_game_safe_for_automation() -> Dict:
    """
    Check if the game is in a safe state for automation.
    Safe = user is at teqinchu base/menu (not in a match/raid).

    This MUST be called before high-impact automation. It may click the top
    Teqinchu navigation tab and the manufacturing subtab when visible, because
    those are safe recovery paths back to the base overview.
    """
    overview = check_teqinchu_overview()
    if overview.get("success"):
        return _result(
            "check_game_safe_for_automation",
            safe=True,
            detectedState="teqinchu_overview",
            reason=None,
            overview=overview,
        )

    idle = check_teqinchu_idle_slot(screenshot_path=overview.get('screenshotPath'), ocr=overview.get('ocr'))
    if idle.get("success"):
        return _result(
            "check_game_safe_for_automation",
            safe=True,
            detectedState="teqinchu_idle_slot",
            reason=None,
            idleSlot=idle,
        )

    # A running game may be in the 3D base with a Tab/start prompt.
    # The helper sends no input without that explicit prompt.
    recovery_started = False
    for _ in range(6):
        lobby_entry = enter_game_by_tab_prompt()
        if lobby_entry["success"]:
            break
        recovery_started |= (lobby_entry.get("reason") in ("promotion_dismissed", "intro_skipped", "popup_escaped", "popup_closed", "base_pause_dismissed")
                             or lobby_entry.get("key") == "tab")
        if not recovery_started:
            break
        time.sleep(2)
    lobby_items = lobby_entry.get("lobbyOcrItems") if lobby_entry.get("success") else None
    lobby_size = lobby_entry.get("lobbyImageSize") if lobby_entry.get("success") else None
    lobby_teqinchu = None
    if isinstance(lobby_items, list) and isinstance(lobby_size, (list, tuple)) and len(lobby_size) == 2:
        matches = [
            item for item in lobby_items
            if item.get("text", "").strip() == "特勤处"
            and isinstance(item.get("box"), dict)
            and "x" in item["box"] and "y" in item["box"]
            and item["box"]["y"] < lobby_size[1] * 0.12
        ]
        if len(matches) == 1:
            lobby_teqinchu = matches[0]["box"]
    if lobby_teqinchu is not None:
        teqinchu_entry = {
            "found": True,
            "bestMatch": {**lobby_teqinchu, "matchType": "exact", "normalizedText": "特勤处"},
            "source": "lobby_entry_ocr",
        }
        entry_click = {
            "clicked": bool(click(int(lobby_teqinchu["x"]), int(lobby_teqinchu["y"]), WINDOW_TITLE)),
            "text": "特勤处",
            "x": int(lobby_teqinchu["x"]),
            "y": int(lobby_teqinchu["y"]),
            "source": "lobby_entry_ocr",
        }
    else:
        teqinchu_entry = detect_text_by_ocr("特勤处")
        best_teqinchu_entry = teqinchu_entry.get("bestMatch") or {}
        if not teqinchu_entry.get("found") or best_teqinchu_entry.get("matchType") != "exact":
            teqinchu_entry = detect_text_by_ocr("进入特勤处")
        if not teqinchu_entry.get("found"):
            teqinchu_entry = detect_button("teqinchu", threshold=0.95)
        entry_click = None
    if teqinchu_entry.get("found"):
        if entry_click is None:
            entry_text = "进入特勤处" if (teqinchu_entry.get("bestMatch") or {}).get("normalizedText") == "进入特勤处" else "特勤处"
            entry_click = click_text_by_ocr(entry_text)
        if not entry_click.get("clicked"):
            entry_click = click_button("teqinchu")
        time.sleep(0.8)
        after_overview = check_teqinchu_overview()
        if not after_overview.get("success"):
            # The first capture can still contain the tab transition. Observe
            # the completed page before issuing another navigation click.
            time.sleep(0.8)
            after_overview = check_teqinchu_overview()
        manufacturing_click = None
        if not after_overview.get("success"):
            manufacturing_click = click_text_by_ocr("升级制造")
            if manufacturing_click.get("clicked"):
                time.sleep(0.8)
                after_overview = check_teqinchu_overview()
        if after_overview.get("success"):
            return _result(
                "check_game_safe_for_automation",
                safe=True,
                detectedState="teqinchu_entry_recovered",
                reason=None,
                overview=after_overview,
                entry=teqinchu_entry,
                entryClick=entry_click,
                manufacturingClick=manufacturing_click,
                lobbyEntry=lobby_entry,
            )

    return _result(
        "check_game_safe_for_automation",
        safe=False,
        detectedState="unknown",
        reason="not_in_teqinchu_base",
        overview=overview,
        idleSlot=idle,
        teqinchuEntry=locals().get("teqinchu_entry"),
        lobbyEntry=lobby_entry,
        screenshotPath=overview.get("screenshotPath") or idle.get("screenshotPath"),
    )


def dismiss_possible_reward_overlay() -> Dict:
    pressed = press_key("space")
    time.sleep(0.8)
    path = take_screenshot(WINDOW_TITLE)
    return _result("dismiss_possible_reward_overlay", key="space", pressed=pressed, screenshotPath=path)


def check_forced_offline() -> Dict:
    try:
        path = take_screenshot(WINDOW_TITLE)
    except RuntimeError as exc:
        return _result(
            "check_forced_offline",
            detected=False,
            button=None,
            success=False,
            reason="game_window_not_capturable",
            error=str(exc),
        )
    image = _load_screenshot(path)
    game_width = image.width
    button = find_button(image, GAME_ID, "forced_offline_exit", game_width=game_width)
    return _result(
        "check_forced_offline",
        success=True,
        detected=button is not None,
        button=button,
        screenshotPath=path,
    )


def _find_forced_offline_exit_by_color(image: Image.Image) -> Optional[Dict]:
    rgb = np.array(image.convert("RGB"))
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    mask = cv2.inRange(hsv, FORCED_OFFLINE_GREEN_BUTTON_HSV_MIN, FORCED_OFFLINE_GREEN_BUTTON_HSV_MAX)
    mask[: int(rgb.shape[0] * 0.55), :] = 0
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best = None
    best_score = 0.0
    for contour in contours:
        x, y, width, height = cv2.boundingRect(contour)
        area = width * height
        if area < 12000 or width < 260 or height < 60:
            continue
        aspect = width / max(1, height)
        if aspect < 2.5:
            continue
        score = float(area)
        if score > best_score:
            best_score = score
            best = {
                "x": int(x + width // 2),
                "y": int(y + height // 2),
                "left": int(x),
                "top": int(y),
                "width": int(width),
                "height": int(height),
                "confidence": round(min(0.99, 0.6 + area / 200000.0), 3),
                "source": "color_fallback",
            }
    return best


def _list_game_processes() -> List[Dict]:
    try:
        output = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq DeltaForceClient-Win64-Shipping.exe", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except Exception:
        return []
    processes: List[Dict] = []
    for line in (output.stdout or "").splitlines():
        row = line.strip().strip('"')
        if not row or row.startswith("INFO:"):
            continue
        parts = [part.strip('"') for part in line.split('","')]
        if len(parts) < 2:
            continue
        try:
            pid = int(parts[1])
        except ValueError:
            continue
        processes.append({"name": parts[0].strip('"'), "pid": pid})
    return processes


def _close_game_processes() -> Dict:
    processes = _list_game_processes()
    if not processes:
        return {"attempted": False, "found": False, "closed": [], "forced": []}
    closed: List[int] = []
    forced: List[int] = []
    for proc in processes:
        pid = proc["pid"]
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid)],
                capture_output=True,
                text=True,
                timeout=10,
            )
            time.sleep(2.0)
        except Exception:
            pass
        if any(item["pid"] == pid for item in _list_game_processes()):
            try:
                subprocess.run(
                    ["taskkill", "/F", "/PID", str(pid)],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                forced.append(pid)
            except Exception:
                continue
        else:
            closed.append(pid)
    remaining = _list_game_processes()
    return {
        "attempted": True,
        "found": True,
        "initial": processes,
        "closed": closed,
        "forced": forced,
        "remaining": remaining,
        "success": len(remaining) == 0,
    }


def handle_forced_offline(background: bool = False) -> Dict:
    steps = []
    window_ready = ensure_game_window_front()
    steps.append(window_ready)
    if not window_ready.get("success"):
        return _result(
            "handle_forced_offline",
            success=False,
            detected=False,
            clicked=False,
            reason="game_window_not_ready",
            steps=steps,
        )

    state = check_forced_offline()
    steps.append(state)
    if not state.get("detected"):
        return _result(
            "handle_forced_offline",
            success=True,
            detected=False,
            clicked=False,
            steps=steps,
            screenshotPath=state.get("screenshotPath"),
        )

    exit_click = click_button("forced_offline_exit", background=background)
    exit_click["action"] = "click_forced_offline_exit"
    steps.append(exit_click)
    time.sleep(1.0)

    final_path = None
    final_state = None
    process_close = None
    if exit_click.get("clicked"):
        try:
            final_path = take_screenshot(WINDOW_TITLE)
            final_state = check_forced_offline()
            steps.append(final_state)
        except RuntimeError:
            final_state = {"detected": False, "reason": "game_window_not_capturable_after_click"}

    if not exit_click.get("clicked") or (final_state and final_state.get("detected")):
        try:
            fallback_path = take_screenshot(WINDOW_TITLE)
            fallback_image = _load_screenshot(fallback_path)
            fallback_button = _find_forced_offline_exit_by_color(fallback_image)
        except RuntimeError:
            fallback_path = None
            fallback_button = None
        fallback_step = _result(
            "detect_forced_offline_exit_color",
            found=fallback_button is not None,
            button=fallback_button,
            screenshotPath=fallback_path,
        )
        steps.append(fallback_step)
        if fallback_button:
            fallback_click = click(
                int(fallback_button["x"]),
                int(fallback_button["y"]),
                WINDOW_TITLE,
                background=background,
            )
            time.sleep(1.0)
            fallback_result = _result(
                "click_forced_offline_exit_color",
                found=True,
                clicked=fallback_click,
                button=fallback_button,
            )
            steps.append(fallback_result)
            try:
                final_path = take_screenshot(WINDOW_TITLE)
                final_state = check_forced_offline()
                steps.append(final_state)
            except RuntimeError:
                final_state = {"detected": False, "reason": "game_window_not_capturable_after_fallback_click"}

    if final_state is None or final_state.get("detected"):
        process_close = _close_game_processes()
        steps.append(_result("close_game_processes", **process_close))
        if not final_path:
            try:
                final_path = take_screenshot(WINDOW_TITLE)
            except RuntimeError:
                final_path = None

    return _result(
        "handle_forced_offline",
        success=bool(
            (final_state and not final_state.get("detected"))
            or (process_close and process_close.get("success"))
            or exit_click.get("clicked")
        ),
        detected=True,
        clicked=bool(exit_click.get("clicked")),
        closedByProcess=bool(process_close and process_close.get("attempted")),
        steps=steps,
        screenshotPath=final_path,
    )


def check_teqinchu_idle_slot(station_name: Optional[str] = None, *, screenshot_path=None, ocr=None) -> Dict:
    path = screenshot_path or take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(path)
    game_width = image.width
    if ocr is None:
        ocr = read_rapidocr_items(image.crop((0, 0, int(image.width * .45), image.height)))
    idle_slots = _find_idle_slots(image, game_width, threshold=0.75, ocr=ocr)
    if station_name is not None:
        station = _find_station_anchor(image, station_name, game_width, ocr=ocr)
        button = _idle_slot_for_station(station, idle_slots, image.size) if station else None
    else:
        button = idle_slots[0] if idle_slots else None
    return _result(
        "check_teqinchu_idle",
        success=button is not None,
        idleSlotFound=button is not None,
        idleSlot=button,
        detectionMethod="rapidocr" if _find_ocr_item_candidate(ocr['items'], '空闲中') else "template",
        screenshotPath=path,
    )


def _find_idle_slots(image: Image.Image, game_width: int, threshold: float = 0.40, ocr: Optional[Dict] = None) -> List[Dict]:
    candidates = (_find_ocr_item_candidate(ocr['items'], '空闲中') if ocr is not None
                  else _find_ocr_text_candidates(image, "空闲中").get('candidates', []))
    if candidates:
        return candidates
    return find_all_template_matches(
        image,
        GAME_ID,
        "idle_slot",
        game_width=game_width,
        threshold=threshold,
        max_results=10,
    )


def _idle_slot_for_station(station: Dict, idle_slots: List[Dict], image_size: Optional[Tuple[int, int]] = None) -> Optional[Dict]:
    # OCR station anchors are usually the title text box, not the full station
    # card. Use screenshot scale instead of title width so the idle slot below
    # each station is not filtered out on high-resolution captures.
    if image_size:
        scale = max(0.5, image_size[1] / 2160)
    else:
        scale = max(0.5, min(2.5, station.get("y", 550) / 550))
    min_delta = int(250 * scale)
    max_delta = int(500 * scale)
    x_tolerance = int(450 * scale)
    candidates = [
        slot for slot in idle_slots
        if (
            slot["y"] > station["y"]
            and min_delta <= slot["y"] - station["y"] <= max_delta
            and abs(slot["x"] - station["x"]) <= x_tolerance
        )
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda item: (abs(item["x"] - station["x"]), item["y"] - station["y"]))


def check_idle_slot() -> Dict:
    return check_teqinchu_idle_slot()


def _station_complete_roi(station: Dict, image_size: Tuple[int, int]) -> Tuple[int, int, int, int]:
    image_width, image_height = image_size
    if station.get("source") == "rapidocr":
        # OCR anchors cover the title text; the badge sits at the card's right edge.
        return (
            max(0, station["x"] + _scale_x(image_size, 200)),
            max(0, station["y"] + _scale_y(image_size, 50)),
            min(image_width, station["x"] + _scale_x(image_size, 480)),
            min(image_height, station["y"] + _scale_y(image_size, 200)),
        )
    station_top = station["y"] - station["height"] // 2
    station_right = station["x"] + station["width"] // 2
    slot_top = station_top + station["height"] + _scale_y(image_size, 20)
    left = max(0, station_right - _scale_x(image_size, 95))
    top = max(0, slot_top - _scale_y(image_size, 25))
    right = min(image_width, station_right + _scale_x(image_size, 35))
    bottom = min(image_height, slot_top + _scale_y(image_size, 95))
    return left, top, right, bottom


def _station_slot_highlight_roi(station: Dict, image_size: Tuple[int, int]) -> Tuple[int, int, int, int]:
    image_width, image_height = image_size
    station_left = station["x"] - station["width"] // 2
    station_right = station["x"] + station["width"] // 2
    station_top = station["y"] - station["height"] // 2
    slot_top = station_top + station["height"] + _scale_y(image_size, 10)
    left = max(0, station_left)
    top = max(0, slot_top)
    right = min(image_width, station_right)
    # Lower-row station result cards are taller than the first-row cards in a
    # 4K screenshot. Keep enough vertical area to include the yellow completion
    # band/outline near the bottom of the card.
    bottom = min(image_height, slot_top + _scale_y(image_size, 650))
    return left, top, right, bottom


def _find_yellow_complete_badge(image: Image.Image, roi: Tuple[int, int, int, int]) -> Optional[Dict]:
    left, top, right, bottom = roi
    if right <= left or bottom <= top:
        return None

    crop = np.array(image.crop(roi).convert("RGB"))
    hsv = cv2.cvtColor(crop, cv2.COLOR_RGB2HSV)
    mask = cv2.inRange(hsv, np.array([18, 80, 120]), np.array([45, 255, 255]))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    candidates: List[Dict] = []
    for contour in contours:
        area = cv2.contourArea(contour)
        if area < _scale_area(image.size, 60):
            continue
        x, y, width, height = cv2.boundingRect(contour)
        if height < _scale_y(image.size, 20) or width < _scale_x(image.size, 5):
            continue
        aspect = height / max(1, width)
        if aspect < 1.4:
            continue
        candidates.append(
            {
                "x": left + x + width // 2,
                "y": top + y + height // 2,
                "width": int(width),
                "height": int(height),
                "area": round(float(area), 1),
                "aspect": round(float(aspect), 2),
            }
        )

    if not candidates:
        return None
    return max(candidates, key=lambda item: (item["area"], item["height"]))


def _find_yellow_slot_highlight(image: Image.Image, roi: Tuple[int, int, int, int]) -> Optional[Dict]:
    left, top, right, bottom = roi
    if right <= left or bottom <= top:
        return None

    crop = np.array(image.crop(roi).convert("RGB"))
    hsv = cv2.cvtColor(crop, cv2.COLOR_RGB2HSV)
    mask = cv2.inRange(hsv, np.array([18, 55, 110]), np.array([45, 255, 255]))
    yellow_pixels = int(cv2.countNonZero(mask))
    if yellow_pixels < _scale_area(image.size, 1500):
        return None

    height, width = mask.shape
    border_width = max(2, _scale_x(image.size, 12))
    border_mask = np.zeros_like(mask)
    border_mask[:border_width, :] = mask[:border_width, :]
    border_mask[-border_width:, :] = mask[-border_width:, :]
    border_mask[:, :border_width] = mask[:, :border_width]
    border_mask[:, -border_width:] = mask[:, -border_width:]
    border_yellow_pixels = int(cv2.countNonZero(border_mask))

    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    boxes = []
    wide_boxes = []
    for contour in contours:
        area = cv2.contourArea(contour)
        if area < _scale_area(image.size, 40):
            continue
        x, y, width, height = cv2.boundingRect(contour)
        box = {
            "x": left + x + width // 2,
            "y": top + y + height // 2,
            "width": int(width),
            "height": int(height),
            "area": round(float(area), 1),
        }
        boxes.append(box)
        if width >= int(mask.shape[1] * 0.55) and height >= _scale_y(image.size, 35) and area >= _scale_area(image.size, 1000):
            wide_boxes.append(box)

    if not boxes:
        return None
    if wide_boxes:
        marker = max(wide_boxes, key=lambda item: (item["area"], item["width"]))
        return {
            "x": marker["x"],
            "y": marker["y"],
            "yellowPixels": yellow_pixels,
            "borderYellowPixels": border_yellow_pixels,
            "roi": {"left": left, "top": top, "right": right, "bottom": bottom},
            "boxes": boxes[:10],
            "mode": "wide_yellow_completion_band",
        }
    if border_yellow_pixels < _scale_area(image.size, 600):
        return None
    xs = [box["x"] for box in boxes]
    ys = [box["y"] for box in boxes]
    return {
        "x": int(sum(xs) / len(xs)),
        "y": int(sum(ys) / len(ys)),
        "yellowPixels": yellow_pixels,
        "borderYellowPixels": border_yellow_pixels,
        "roi": {"left": left, "top": top, "right": right, "bottom": bottom},
        "boxes": boxes[:10],
    }


def check_station_complete(station_name: str, *, screenshot_path=None, ocr=None) -> Dict:
    path = screenshot_path or take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(path)
    game_width = image.width
    if ocr is None:
        ocr = read_rapidocr_items(image.crop((0, 0, int(image.width * .45), image.height)))
    station = _find_station_anchor(image, station_name, game_width, ocr=ocr)
    if not station:
        return _result("check_complete", station=station_name, found=False, complete=False, screenshotPath=path)

    roi = _station_complete_roi(station, image.size)
    badge = _find_yellow_complete_badge(image, roi)
    highlight_roi = _station_slot_highlight_roi(station, image.size)
    highlight = _find_yellow_slot_highlight(image, highlight_roi)
    idle_slots = _find_idle_slots(image, game_width, threshold=0.75, ocr=ocr)
    idle_slot = _idle_slot_for_station(station, idle_slots, image.size)
    due_for_collect, due_record = _station_due_for_collect(station_name)
    remaining = _read_station_overview_remaining_from_image(image, station, ocr=ocr)
    complete_by_no_timer = bool(
        due_record
        and due_for_collect
        and not idle_slot
        and not remaining.get("parsed")
    )
    complete_marker = bool(badge or highlight or complete_by_no_timer)
    complete_mode = None
    if badge:
        complete_mode = "yellow_badge"
    elif highlight:
        complete_mode = "yellow_slot_highlight"
    elif complete_by_no_timer:
        complete_mode = "due_no_countdown_not_idle"
    return _result(
        "check_complete",
        station=station_name,
        found=True,
        complete=complete_marker,
        stationButton=station,
        badge=badge,
        highlight=highlight,
        completeMode=complete_mode,
        idle=idle_slot is not None,
        idleSlot=idle_slot,
        due=due_for_collect,
        productionRecord=due_record,
        remainingTime=remaining,
        badgeRoi={"left": roi[0], "top": roi[1], "right": roi[2], "bottom": roi[3]},
        highlightRoi={"left": highlight_roi[0], "top": highlight_roi[1], "right": highlight_roi[2], "bottom": highlight_roi[3]},
        screenshotPath=path,
    )


def check_station_state(station_name: str, overview: Dict) -> Dict:
    path = overview['screenshotPath']
    image = _load_screenshot(path)
    game_width = image.width
    ocr = overview['ocr']
    station = overview['foundStations'].get(station_name)
    if not station:
        return _result(
            "check_station_state",
            station=station_name,
            found=False,
            state="not_found",
            complete=False,
            idle=False,
            screenshotPath=path,
        )

    complete_roi = _station_complete_roi(station, image.size)
    badge = _find_yellow_complete_badge(image, complete_roi)
    highlight_roi = _station_slot_highlight_roi(station, image.size)
    highlight = _find_yellow_slot_highlight(image, highlight_roi)
    idle_slots = _find_idle_slots(image, game_width, threshold=0.75, ocr=ocr)
    idle_slot = _idle_slot_for_station(station, idle_slots, image.size)
    due_for_collect, due_record = _station_due_for_collect(station_name)
    remaining = _read_station_overview_remaining_from_image(image, station, ocr=ocr)
    complete_by_no_timer = bool(
        due_record
        and due_for_collect
        and not idle_slot
        and not remaining.get("parsed")
    )
    if badge or highlight:
        state = "complete_yellow"
    elif idle_slot:
        state = "idle"
    elif complete_by_no_timer:
        state = "complete_no_countdown"
    else:
        state = "busy_or_not_ready"
    complete_mode = None
    if badge:
        complete_mode = "yellow_badge"
    elif highlight:
        complete_mode = "yellow_slot_highlight"
    elif complete_by_no_timer:
        complete_mode = "due_no_countdown_not_idle"

    return _result(
        "check_station_state",
        station=station_name,
        found=True,
        state=state,
        complete=(badge is not None or highlight is not None or complete_by_no_timer),
        idle=idle_slot is not None,
        stationButton=station,
        badge=badge,
        highlight=highlight,
        completeMode=complete_mode,
        idleSlot=idle_slot,
        idleSlots=idle_slots,
        due=due_for_collect,
        productionRecord=due_record,
        remainingTime=remaining,
        badgeRoi={"left": complete_roi[0], "top": complete_roi[1], "right": complete_roi[2], "bottom": complete_roi[3]},
        highlightRoi={"left": highlight_roi[0], "top": highlight_roi[1], "right": highlight_roi[2], "bottom": highlight_roi[3]},
        screenshotPath=path,
    )


def check_teqinchu_overview(screenshot_path: Optional[str] = None, ocr: Optional[Dict] = None) -> Dict:
    path = screenshot_path or take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(path)
    game_width = image.width
    if ocr is None:
        ocr = read_rapidocr_items(image.crop((0, 0, int(image.width * .45), image.height)))
    found = {}
    for station_name in STATIONS:
        station = _find_station_anchor(image, station_name, game_width, ocr=ocr)
        # The map sidebar repeats these labels on the right; only the left
        # manufacturing cards establish that this is the production overview.
        if station and station['x'] < image.width * .65:
            found[station_name] = station
    cnuids = set().union(*(_record_cnuids(item['text']) for item in ocr.get('items', [])
                          if item.get('box', {}).get('y', image.height) < image.height * .08
                          and item.get('box', {}).get('x', image.width) < image.width * .45))
    levels = dict.fromkeys(STATIONS)
    for name, station in found.items():
        values = {int(match[1]) for item in ocr.get('items', [])
                  if abs(item['box']['x'] - station['x']) <= max(station.get('width', 0), image.width * .04)
                  and station['y'] + station.get('height', 0) / 2 < item['box']['y'] < station['y'] + image.height * .075
                  for match in [re.search(r'Lv\.?\s*([123])\b', item['text'], re.IGNORECASE)] if match}
        if len(values) == 1:
            levels[name] = values.pop()
    return _result(
        "check_teqinchu_overview",
        success=len(found) >= 2,
        foundStations=found,
        cnuid=next(iter(cnuids)) if len(cnuids) == 1 else None,
        stationLevels=levels,
        ocr=ocr,
        screenshotPath=path,
    )


def clear_preparation_guide(overview: Dict, result: Dict) -> Dict:
    """Handle the map tutorial only after run_round has verified the manufacturing account."""
    items = overview.get('ocr', {}).get('items', [])
    if not any(i['text'] == '战前准备' for i in items):
        return overview
    width, height = _load_screenshot(overview['screenshotPath']).size

    def matches(label, x, y):
        return any(i['text'] == label and abs(i['box']['x'] / width - x) < .025
                   and abs(i['box']['y'] / height - y) < .025 for i in items)

    def checked_text(words):
        joined = ''.join(re.sub(r'\s+', '', i['text']) for i in words)
        if any(marker in joined for marker in POPUP_SYSTEM_MARKERS + POPUP_COMBAT_MARKERS):
            raise UnsafeNavigation('preparation_guide_unsafe')
        return joined

    if not (matches('战前准备', .054, .377) and matches('了解', .068, .595)
            and matches('已为您选择了适合的地图，并配置了标准制式装备券，开', .142, .412)):
        return overview
    checked_text(items)
    evidence = result['preparationGuide'] = {'before': overview['screenshotPath']}
    if not press_key('space'):
        raise UnsafeNavigation('preparation_guide_input_failed')
    time.sleep(.8)
    after = check_teqinchu_overview()
    evidence['after'] = after['screenshotPath']
    if not after['success'] or after['cnuid'] != overview['cnuid']:
        raise UnsafeNavigation('preparation_guide_overview_unverified')
    refreshed = checked_text(after['ocr']['items'])
    if '战前准备' in refreshed or '已为您选择了适合的地图' in refreshed:
        raise RuntimeError('preparation_guide_still_visible')
    return after


def _station_overview_card_roi(station: Dict, image_size: Tuple[int, int]) -> Tuple[int, int, int, int]:
    image_width, image_height = image_size
    left = max(0, station["x"] - station["width"] // 2)
    top = max(0, station["y"] - station["height"] // 2)
    right = min(image_width, station["x"] + station["width"] // 2)
    bottom = min(image_height, top + station["height"] + _scale_y(image_size, 570))
    return left, top, right, bottom


def _ocr_items_in_roi(items: List[Dict], roi: Tuple[int, int, int, int]) -> List[Dict]:
    left, top, right, bottom = roi
    matched = []
    for item in items:
        box = item.get("box") or {}
        x = box.get("x")
        y = box.get("y")
        if x is not None and y is not None and left <= x <= right and top <= y <= bottom:
            matched.append(item)
    return sorted(matched, key=lambda item: ((item.get("box") or {}).get("y", 0), (item.get("box") or {}).get("x", 0)))


def _resolve_inventory_roi(image: Image.Image) -> Tuple[int, int, int, int]:
    return _resolve_trading_roi_bounds(WAREHOUSE_STASH_GRID_ROI, image)


def _normalize_inventory_item_name(value: str) -> str:
    text = (value or "").strip()
    text = text.replace("脳", "x").replace("Ԫ", "").replace("#", "").replace("*", "").replace("%", "")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _canonical_inventory_item_name(texts: List[Dict]) -> Optional[str]:
    raw = " ".join(str(item.get("text") or "") for item in texts)
    normalized = raw.replace("脳", "x").replace("鑴?", "x").replace("Ԫ", "").replace("元", "")
    normalized = normalized.replace("#", "").replace("*", "").replace("%", "")
    compact = _normalize_market_item_text(normalized)
    if not compact:
        return None

    if "338" in compact and "ap" in compact:
        return ".338 AP"
    if ("762x54" in compact or "762x54r" in compact) and "bt" in compact:
        return "7.62x54R BT"
    if ("762x51" in compact or "762x51mm" in compact) and "m62" in compact:
        return "7.62x51mm M62"
    if "ftx" in compact:
        return "FTX"
    if ("46x30" in compact or "6x30" in compact or "5x30" in compact) and ("apsx" in compact or "ap" in compact or "sx" in compact):
        return "4.6x30 APSX"
    if "46x30" in compact or re.fullmatch(r".*[56]x30.*", compact):
        return "4.6x30"
    if ("57x28" in compact or "53x28" in compact or "7x28" in compact) and "ss193" in compact:
        return "5.7x28 SS193"
    if ("57x28" in compact or "53x28" in compact or "7x28" in compact) and "ss190" in compact:
        return "5.7x28 SS190"
    if "57x28" in compact or "53x28" in compact or "7x28" in compact:
        return "5.7x28"
    if "545x39" in compact or "45x39" in compact:
        return "5.45x39"
    if "762x39" in compact or "62x39" in compact:
        return "7.62x39"
    if "556x45" in compact and "m995" in compact:
        return "5.56x45 M995"
    if "556x45" in compact:
        return "5.56x45"
    if "12gauge" in compact or compact == "gauge":
        return "12-Gauge"
    if "9x39" in compact:
        return "9x39"
    return None


INVENTORY_NAME_ALIASES = {
    "g3神射枪管": "G3 神射枪管",
    "g3.神射枪管": "G3 神射枪管",
    "全球力": "全球力量",
    "5x30": "4.6x30",
    "6x30": "4.6x30",
    "gauge": "12-Gauge",
    "12gauge": "12-Gauge",
}


def _normalize_inventory_item_name(value: str) -> str:
    text = (value or "").strip()
    text = text.replace("#", "").replace("*", "").replace("%", "")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _canonical_inventory_item_name(texts: List[Dict]) -> Optional[str]:
    raw = " ".join(str(item.get("text") or "") for item in texts)
    normalized = raw.replace("#", "").replace("*", "").replace("%", "")
    compact = _normalize_market_item_text(normalized)
    if not compact:
        return None

    alias = INVENTORY_NAME_ALIASES.get(compact)
    if alias:
        return alias
    if "338" in compact and "ap" in compact:
        return ".338 AP"
    if ("762x54" in compact or "762x54r" in compact) and "bt" in compact:
        return "7.62x54R BT"
    if ("762x51" in compact or "762x51mm" in compact) and "m62" in compact:
        return "7.62x51mm M62"
    if "ftx" in compact:
        return "FTX"
    if ("46x30" in compact or "6x30" in compact or "5x30" in compact) and ("apsx" in compact or "ap" in compact or "sx" in compact):
        return "4.6x30 APSX"
    if "46x30" in compact or re.fullmatch(r".*[56]x30.*", compact):
        return "4.6x30"
    if ("57x28" in compact or "53x28" in compact or "7x28" in compact) and "ss193" in compact:
        return "5.7x28 SS193"
    if ("57x28" in compact or "53x28" in compact or "7x28" in compact) and "ss190" in compact:
        return "5.7x28 SS190"
    if "57x28" in compact or "53x28" in compact or "7x28" in compact:
        return "5.7x28"
    if "545x39" in compact or "45x39" in compact:
        return "5.45x39"
    if "762x39" in compact or "62x39" in compact:
        return "7.62x39"
    if "556x45" in compact and "m995" in compact:
        return "5.56x45 M995"
    if "556x45" in compact:
        return "5.56x45"
    if "12gauge" in compact or compact == "gauge":
        return "12-Gauge"
    if "9x39" in compact:
        return "9x39"
    return None


def _inventory_cell_key(image: Image.Image, x: int, y: int) -> Tuple[int, int]:
    left, top, right, bottom = _resolve_inventory_roi(image)
    width = right - left
    height = bottom - top
    cell_width = width / max(1, WAREHOUSE_STASH_GRID_COLS)
    cell_height = image.height * WAREHOUSE_STASH_GRID_CELL_HEIGHT
    col = int(max(0, min(WAREHOUSE_STASH_GRID_COLS - 1, (x - left) // max(1, cell_width))))
    row = int(max(0, (y - top) // max(1, cell_height)))
    return int(col), int(row)


def _extract_inventory_metric_value(texts: List[Dict]) -> Optional[int]:
    numeric_items = []
    for item in texts:
        text = str(item.get("text") or "").strip()
        if re.fullmatch(r"\d+", text):
            numeric_items.append(item)
    if not numeric_items:
        return None
    numeric_items.sort(key=lambda item: (((item.get("box") or {}).get("y", 0)), ((item.get("box") or {}).get("x", 0))))
    text = str(numeric_items[-1].get("text") or "")
    try:
        return int(text)
    except ValueError:
        return None


def _inventory_item_type(name: Optional[str], texts: List[Dict]) -> str:
    normalized_name = _normalize_inventory_item_name(name or "")
    compact = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", normalized_name.lower())
    joined_text = " ".join(_normalize_inventory_item_name(str(item.get("text") or "")) for item in texts)
    joined_compact = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", joined_text.lower())
    haystack = f"{compact} {joined_compact}"

    ammo_markers = (
        "gauge",
        "12gauge",
        "9x39",
        "46x30",
        "57x28",
        "545x39",
        "556x45",
        "762x39",
        "762x51",
        "762x54",
        "子弹",
        "弹药",
        "霰弹",
    )
    equipment_markers = (
        "护甲",
        "背心",
        "头盔",
        "胸挂",
        "背包",
        "枪",
        "步枪",
        "冲锋枪",
        "狙击",
        "手枪",
        "弹挂",
        "瞄具",
        "枪管",
        "消音",
        "火控",
        "扳机",
        "底座",
        "维修包",
        "夜视",
    )
    stackable_markers = (
        "模型",
        "终端",
        "燃油",
        "燃料",
        "咖啡豆",
        "档案",
        "电话",
        "马达",
        "收音机",
        "内存条",
        "敷料包",
        "打火机",
        "信息",
        "零件",
        "材料",
    )
    weapon_model_markers = (
        "ak",
        "ar",
        "aug",
        "dtk",
        "g3",
        "m14",
        "m22",
        "m24",
        "m7",
        "mp7",
        "mk2",
        "r93",
        "sv98",
        "svd",
        "ur",
    )

    if any(marker in haystack for marker in ammo_markers):
        return "ammo"
    if any(marker in haystack for marker in equipment_markers):
        return "equipment"
    if compact in weapon_model_markers or any(token in compact for token in weapon_model_markers):
        return "equipment"
    if any(marker in haystack for marker in stackable_markers):
        return "stackable"
    return "unknown"


def _inventory_quantity_from_metric(item_type: str, metric_value: Optional[int]) -> Optional[int]:
    if item_type in {"ammo", "stackable"}:
        return metric_value
    if item_type == "equipment":
        return 1
    return None


def _extract_inventory_name(texts: List[Dict]) -> Optional[str]:
    canonical = _canonical_inventory_item_name(texts)
    if canonical:
        return canonical

    name_parts = []
    for item in texts:
        text = _normalize_inventory_item_name(str(item.get("text") or ""))
        if not text:
            continue
        if re.fullmatch(r"\d+", text):
            continue
        if text in {"AP", "BT", "FTX", "APSX", "M995", "M62", "SS190", "SS193"}:
            name_parts.append(text)
            continue
        if any(ch.isalpha() for ch in text) or any("\u4e00" <= ch <= "\u9fff" for ch in text):
            name_parts.append(text)
    if not name_parts:
        return None
    joined = " ".join(name_parts)
    joined = re.sub(r"\s+", " ", joined).strip()
    return joined or None


def _read_inventory_visible_from_image(image: Image.Image) -> Dict:
    roi = _resolve_inventory_roi(image)
    try:
        ocr = read_rapidocr_items(image)
    except Exception as exc:
        return {"success": False, "reason": "rapidocr_error", "error": str(exc), "items": [], "aggregate": {}}

    items = _ocr_items_in_roi(ocr.get("items", []), roi)
    by_cell: Dict[Tuple[int, int], List[Dict]] = {}
    for item in items:
        box = item.get("box") or {}
        x = box.get("x")
        y = box.get("y")
        if x is None or y is None:
            continue
        key = _inventory_cell_key(image, int(x), int(y))
        by_cell.setdefault(key, []).append(item)

    parsed_items = []
    aggregate: Dict[str, Dict[str, Union[int, List[Dict]]]] = {}
    for (col, row), cell_items in sorted(by_cell.items(), key=lambda pair: (pair[0][1], pair[0][0])):
        name = _extract_inventory_name(cell_items)
        metric_value = _extract_inventory_metric_value(cell_items)
        item_type = _inventory_item_type(name, cell_items)
        quantity = _inventory_quantity_from_metric(item_type, metric_value)
        if not name and metric_value is None:
            continue
        parsed = {
            "name": name,
            "quantity": quantity,
            "itemType": item_type,
            "metricValue": metric_value,
            "metricKind": "stack_quantity" if item_type in {"ammo", "stackable"} else "status_value",
            "col": col,
            "row": row,
            "texts": [item.get("text") for item in cell_items],
        }
        parsed_items.append(parsed)
        if name:
            bucket = aggregate.setdefault(
                name,
                {
                    "quantity": 0,
                    "stackCount": 0,
                    "itemType": item_type,
                    "metricKind": "stack_quantity" if item_type in {"ammo", "stackable"} else "status_value",
                    "statusValues": [],
                    "stacks": [],
                },
            )
            if isinstance(quantity, int):
                bucket["quantity"] += quantity
            if item_type == "equipment" and isinstance(metric_value, int):
                bucket["statusValues"].append(metric_value)
            bucket["stackCount"] += 1
            bucket["stacks"].append(
                {
                    "row": row,
                    "col": col,
                    "quantity": quantity,
                    "metricValue": metric_value,
                    "itemType": item_type,
                }
            )

    return {
        "success": True,
        "roi": {"left": roi[0], "top": roi[1], "right": roi[2], "bottom": roi[3]},
        "items": parsed_items,
        "aggregate": aggregate,
        "ocrTexts": [item.get("text") for item in items],
    }


def read_inventory_visible() -> Dict:
    path = take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(path)
    read = _read_inventory_visible_from_image(image)
    read.update(_result("read_inventory_visible", screenshotPath=path))
    return read


def _inventory_page_signature(items: List[Dict]) -> str:
    visible = []
    for item in items:
        name = _normalize_inventory_item_name(str(item.get("name") or ""))
        quantity = item.get("quantity")
        metric_value = item.get("metricValue")
        row = item.get("row")
        col = item.get("col")
        if name or quantity is not None or metric_value is not None:
            visible.append(f"{row}:{col}:{name}:{quantity}:{metric_value}")
    return "|".join(visible)


def _inventory_item_sequence_signature(item: Dict) -> str:
    name = _normalize_inventory_item_name(str(item.get("name") or ""))
    quantity = item.get("quantity")
    metric_value = item.get("metricValue")
    item_type = item.get("itemType")
    return f"{name}:{item_type}:{quantity}:{metric_value}"


def _inventory_overlap_count(previous_items: List[Dict], current_items: List[Dict]) -> int:
    previous = [_inventory_item_sequence_signature(item) for item in previous_items]
    current = [_inventory_item_sequence_signature(item) for item in current_items]
    max_overlap = min(len(previous), len(current))
    for size in range(max_overlap, 0, -1):
        if previous[-size:] == current[:size]:
            return size
    return 0


def _add_inventory_items_to_aggregate(aggregate: Dict, items: List[Dict]) -> None:
    for item in items:
        name = item.get("name")
        if not name:
            continue
        item_type = item.get("itemType") or "unknown"
        current = aggregate.setdefault(
            name,
            {
                "quantity": 0,
                "stackCount": 0,
                "pages": 0,
                "itemType": item_type,
                "metricKind": "stack_quantity" if item_type in {"ammo", "stackable"} else "status_value",
                "statusValues": [],
            },
        )
        quantity = item.get("quantity")
        metric_value = item.get("metricValue")
        if isinstance(quantity, int):
            current["quantity"] += quantity
        if item_type == "equipment" and isinstance(metric_value, int):
            current["statusValues"].append(metric_value)
        current["stackCount"] += 1
        current["pages"] += 1


def _inventory_visual_signature(image: Image.Image) -> str:
    left, top, right, bottom = _resolve_inventory_roi(image)
    crop = image.crop((left, top, right, bottom)).resize((96, 128)).convert("L")
    arr = np.array(crop, dtype=np.uint8)
    step = max(1, int(arr.mean()) // 16)
    quantized = (arr // max(1, step)).astype(np.uint8)
    return str(hash(quantized.tobytes()))


def scan_inventory_stash(max_scrolls: int = 20, background: bool = False) -> Dict:
    pages = []
    aggregate: Dict[str, Dict[str, Union[int, int]]] = {}
    seen_signatures = set()
    seen_visual_signatures = set()
    last_path = None
    previous_items: List[Dict] = []

    for attempt in range(max_scrolls + 1):
        path = take_screenshot(WINDOW_TITLE)
        image = _load_screenshot(path)
        read = _read_inventory_visible_from_image(image)
        read["pageIndex"] = attempt
        read["screenshotPath"] = path
        pages.append(read)
        last_path = path

        if not read.get("success"):
            return _result(
                "scan_inventory_stash",
                success=False,
                reason=read.get("reason", "inventory_read_failed"),
                pages=pages,
                screenshotPath=path,
            )

        signature = _inventory_page_signature(read.get("items", []))
        visual_signature = _inventory_visual_signature(image)
        read["visualSignature"] = visual_signature
        if signature in seen_signatures or visual_signature in seen_visual_signatures:
            pages[-1]["repeatedSignature"] = True
            break
        seen_signatures.add(signature)
        seen_visual_signatures.add(visual_signature)

        current_items = read.get("items", [])
        overlap_count = _inventory_overlap_count(previous_items, current_items) if previous_items else 0
        new_items = current_items[overlap_count:]
        read["overlapCount"] = overlap_count
        read["newItemCount"] = len(new_items)
        _add_inventory_items_to_aggregate(aggregate, new_items)
        if previous_items and not new_items:
            pages[-1]["noNewItems"] = True
            break
        previous_items = current_items

        if attempt >= max_scrolls:
            break

        width, height = _trading_house_size(image)
        scroll_x = int(round(width * WAREHOUSE_STASH_SCROLL_POINT[0]))
        scroll_y = int(round(height * WAREHOUSE_STASH_SCROLL_POINT[1]))
        scrolled = scroll(scroll_x, scroll_y, WINDOW_TITLE, wheel_delta=WAREHOUSE_STASH_SCROLL_DELTA, background=background)
        pages[-1]["scroll"] = {"x": scroll_x, "y": scroll_y, "wheelDelta": WAREHOUSE_STASH_SCROLL_DELTA, "success": scrolled}
        if not scrolled:
            break
        time.sleep(0.5)

    return _result(
        "scan_inventory_stash",
        success=True,
        pageCount=len(pages),
        aggregate=aggregate,
        pages=pages,
        screenshotPath=last_path,
    )


def _ensure_warehouse_page(background: bool = False) -> Dict:
    path = take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(path)
    found = _find_ocr_text_candidates(image, "仓库")
    candidates = found.get("candidates") or []
    top_nav = [
        candidate
        for candidate in candidates
        if 0 <= int(candidate.get("y") or 0) <= int(image.height * 0.09)
    ]
    if not top_nav:
        return _result(
            "ensure_warehouse_page",
            success=False,
            reason="warehouse_nav_not_found",
            candidates=candidates,
            screenshotPath=path,
        )

    target = top_nav[0]
    clicked = click(int(target["x"]), int(target["y"]), WINDOW_TITLE, background=background)
    time.sleep(0.8)
    after_path = take_screenshot(WINDOW_TITLE)
    return _result(
        "ensure_warehouse_page",
        success=clicked,
        target=target,
        screenshotPath=after_path,
    )


def _warehouse_category_points(image: Image.Image) -> List[Dict]:
    width, height = image.size
    points = []
    for index, y_ratio in enumerate(WAREHOUSE_CATEGORY_CLICK_YS):
        points.append(
            {
                "index": index,
                "name": WAREHOUSE_CATEGORY_NAMES[index] if index < len(WAREHOUSE_CATEGORY_NAMES) else f"box_{index + 1}",
                "x": int(round(width * WAREHOUSE_CATEGORY_CLICK_X)),
                "y": int(round(height * y_ratio)),
            }
        )
    return points


def _merge_inventory_aggregate(target: Dict, source: Dict, box_name: str) -> None:
    for name, bucket in source.items():
        item_type = bucket.get("itemType") or "unknown"
        metric_kind = bucket.get("metricKind") or ("stack_quantity" if item_type in {"ammo", "stackable"} else "status_value")
        current = target.setdefault(
            name,
            {
                "quantity": 0,
                "stackCount": 0,
                "boxes": 0,
                "itemType": item_type,
                "metricKind": metric_kind,
                "statusValues": [],
                "boxBreakdown": [],
            },
        )
        quantity = int(bucket.get("quantity") or 0)
        stack_count = int(bucket.get("stackCount") or len(bucket.get("stacks") or []))
        current["quantity"] += quantity
        current["stackCount"] += stack_count
        current["boxes"] += 1
        current["statusValues"].extend(bucket.get("statusValues") or [])
        current["boxBreakdown"].append(
            {
                "box": box_name,
                "quantity": quantity,
                "stackCount": stack_count,
                "itemType": item_type,
                "metricKind": metric_kind,
                "statusValues": bucket.get("statusValues") or [],
            }
        )


def _compact_inventory_scan(scan: Dict) -> Dict:
    return {
        "success": scan.get("success"),
        "reason": scan.get("reason"),
        "pageCount": scan.get("pageCount"),
        "aggregate": scan.get("aggregate"),
        "screenshotPath": scan.get("screenshotPath"),
    }


def scan_inventory_all_boxes(
    max_scrolls: int = 0,
    background: bool = False,
    include_pages: bool = False,
) -> Dict:
    steps = []
    navigation = _ensure_warehouse_page(background=background)
    steps.append(navigation)
    if not navigation.get("success"):
        return _result(
            "scan_inventory_all_boxes",
            success=False,
            reason="warehouse_navigation_failed",
            steps=steps,
            aggregate={},
            boxes=[],
            screenshotPath=navigation.get("screenshotPath"),
        )

    start_path = take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(start_path)
    category_points = _warehouse_category_points(image)
    boxes = []
    aggregate: Dict[str, Dict] = {}
    last_path = start_path

    for point in category_points:
        clicked = click(point["x"], point["y"], WINDOW_TITLE, background=background)
        time.sleep(0.7)
        scan = scan_inventory_stash(max_scrolls=max_scrolls, background=background)
        last_path = scan.get("screenshotPath") or last_path
        box_name = point["name"]
        box_summary = {
            "box": box_name,
            "index": point["index"],
            "x": point["x"],
            "y": point["y"],
            "clicked": clicked,
            "success": scan.get("success"),
            "pageCount": scan.get("pageCount"),
            "aggregate": scan.get("aggregate"),
            "screenshotPath": scan.get("screenshotPath"),
        }
        if include_pages:
            box_summary["pages"] = scan.get("pages")
        boxes.append(box_summary)
        if clicked and scan.get("success"):
            _merge_inventory_aggregate(aggregate, scan.get("aggregate", {}), box_name)

    return _result(
        "scan_inventory_all_boxes",
        success=True,
        categoryCount=len(boxes),
        aggregate=aggregate,
        boxes=boxes,
        categoryPoints=category_points,
        steps=steps,
        screenshotPath=last_path,
    )


def _read_station_overview_remaining_from_image(image: Image.Image, station: Dict, ocr: Optional[Dict] = None) -> Dict:
    roi = _station_overview_card_roi(station, image.size)
    try:
        if ocr is None:
            ocr = read_rapidocr_items(image)
    except Exception as exc:
        return {
            "parsed": False,
            "text": None,
            "remainingSeconds": None,
            "reason": "rapidocr_error",
            "error": str(exc),
            "roi": {"left": roi[0], "top": roi[1], "right": roi[2], "bottom": roi[3]},
        }
    items = _ocr_items_in_roi(ocr.get("items", []), roi)
    parsed_items = []
    for item in items:
        seconds = parse_rapidocr_duration_text(item.get("text"))
        if seconds is not None:
            parsed_items.append((item, seconds))
    selected = max(parsed_items, key=lambda pair: pair[0].get("score") or 0) if parsed_items else None
    return {
        "parsed": selected is not None,
        "text": selected[0].get("text") if selected else None,
        "remainingSeconds": selected[1] if selected else None,
        "confidence": selected[0].get("score") if selected else None,
        "roi": {"left": roi[0], "top": roi[1], "right": roi[2], "bottom": roi[3]},
        "ocrTexts": [item.get("text") for item in items],
    }


def read_teqinchu_overview_remaining_times(*, screenshot_path=None, ocr=None) -> Dict:
    overview_steps = []
    path = screenshot_path or take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(path)
    if ocr is None:
        ocr = read_rapidocr_items(image.crop((0, 0, int(image.width * .45), image.height)))
    overview = check_teqinchu_overview(screenshot_path=path, ocr=ocr)
    if not overview.get("success"):
        _, overview_steps = _ensure_teqinchu_overview()
        path = take_screenshot(WINDOW_TITLE)
        image = _load_screenshot(path)
        ocr = read_rapidocr_items(image.crop((0, 0, int(image.width * .45), image.height)))
        overview = check_teqinchu_overview(screenshot_path=path, ocr=ocr)
    if not overview.get("success"):
        return _result(
            "read_teqinchu_overview_remaining_times",
            success=False,
            reason="teqinchu_overview_not_found",
            steps=overview_steps,
            overview=overview,
            screenshotPath=path,
        )

    try:
        stations = {}
        found_stations = overview.get("foundStations", {})
        idle_slots = _find_idle_slots(image, image.width, threshold=0.75, ocr=ocr)
        idle_stations = [station for station, anchor in found_stations.items()
                         if _idle_slot_for_station(anchor, idle_slots, image.size)]
        for station in STATIONS:
            station_button = found_stations.get(station)
            if not station_button:
                stations[station] = {
                    "text": None,
                    "remainingSeconds": None,
                    "state": "unknown",
                    "confidence": None,
                    "parsed": False,
                    "reason": "station_not_found",
                }
                continue

            roi = _station_overview_card_roi(station_button, image.size)
            items = _ocr_items_in_roi(ocr.get("items", []), roi)
            parsed_items = []
            for item in items:
                seconds = parse_rapidocr_duration_text(item.get("text"))
                if seconds is not None:
                    parsed_items.append((item, seconds))
            selected = max(parsed_items, key=lambda pair: pair[0].get("score") or 0) if parsed_items else None
            text = selected[0].get("text") if selected else None
            seconds = selected[1] if selected else None
            stations[station] = {
                "text": text,
                "remainingSeconds": seconds,
                "state": "producing" if seconds is not None else "unknown",
                "confidence": selected[0].get("score") if selected else None,
                "parsed": seconds is not None,
                "roi": {"left": roi[0], "top": roi[1], "right": roi[2], "bottom": roi[3]},
                "ocrTexts": [item.get("text") for item in items],
            }
        return _result(
            "read_teqinchu_overview_remaining_times",
            success=any(item["parsed"] for item in stations.values()),
            stations=stations,
            cnuid=overview.get('cnuid'),
            stationLevels=overview.get('stationLevels', {}),
            idleStations=idle_stations,
            provider="rapidocr",
            engine=ocr.get("engine"),
            steps=overview_steps,
            screenshotPath=path,
        )
    except Exception as exc:
        return _result(
            "read_teqinchu_overview_remaining_times",
            success=False,
            reason="rapidocr_error",
            error=str(exc),
            steps=overview_steps,
            screenshotPath=path,
        )


def sync_overview_remaining_times(*, overview=None) -> Dict:
    now = datetime.now()
    read = (read_teqinchu_overview_remaining_times(screenshot_path=overview['screenshotPath'], ocr=overview['ocr'])
            if overview is not None else read_teqinchu_overview_remaining_times())
    steps = [read]
    if not read.get("success"):
        return _result(
            "sync_overview_remaining_times",
            success=False,
            reason=read.get("reason", "no_remaining_times_parsed"),
            updatedStations=[],
            idleStations=read.get('idleStations', []),
            cnuid=read.get('cnuid'),
            stationLevels=read.get('stationLevels', {}),
            steps=steps,
            screenshotPath=read.get("screenshotPath"),
        )

    state = _load_production_state()
    stations_state = state.setdefault("stations", {})
    updated = []
    skipped = []
    for station, parsed in read.get("stations", {}).items():
        seconds = parsed.get("remainingSeconds")
        if seconds is None:
            skipped.append({"station": station, "reason": "remaining_time_not_parsed", "text": parsed.get("text")})
            continue
        record = stations_state.get(station)
        if not record or not record.get("startedAt"):
            skipped.append({"station": station, "reason": "no_existing_production_record", "text": parsed.get("text")})
            continue
        next_collect_at = (now + timedelta(seconds=int(seconds))).isoformat(timespec="seconds")
        record["nextCollectAt"] = next_collect_at
        record["durationText"] = _format_duration(record.get("durationSeconds"))
        record["remainingSecondsSynced"] = int(seconds)
        record["remainingTextSynced"] = parsed.get("text")
        record["remainingSyncedAt"] = now.isoformat(timespec="seconds")
        record["updatedAt"] = now.isoformat(timespec="seconds")
        updated.append({"station": station, "remainingSeconds": int(seconds), "nextCollectAt": next_collect_at, "text": parsed.get("text")})
    if updated:
        state["updatedAt"] = now.isoformat(timespec="seconds")
        _save_production_state(state)
    return _result(
        "sync_overview_remaining_times",
        success=bool(updated),
        updatedStations=updated,
        cnuid=read.get('cnuid'),
        stationLevels=read.get('stationLevels', {}),
        idleStations=read.get('idleStations', []),
        skippedStations=skipped,
        steps=steps,
        screenshotPath=read.get("screenshotPath"),
    )


def _reusable_overview(overview: Optional[Dict]) -> Optional[Dict]:
    if (
        isinstance(overview, dict)
        and overview.get("success")
        and overview.get("screenshotPath")
        and isinstance(overview.get("ocr"), dict)
        and overview["ocr"].get("items")
    ):
        return overview
    return None


def _is_reward_overlay(image: Image.Image, items: List[Dict]) -> bool:
    popup = _detect_structural_popup_dismiss(image, items)
    return bool(
        popup and popup["action"] == "space"
        and re.sub(r"\s+", "", popup["text"]) == "继续"
        and any(re.sub(r"\s+", "", item["text"]) == "获得奖励" for item in items)
    )


def click_station_idle_slot(station_name: str, background: bool = False, *, overview: Optional[Dict] = None) -> Dict:
    reusable = _reusable_overview(overview)
    if reusable is not None:
        path = reusable["screenshotPath"]
        image = _load_screenshot(path)
        game_width = image.width
        ocr = reusable["ocr"]
    else:
        path = take_screenshot(WINDOW_TITLE)
        image = _load_screenshot(path)
        game_width = image.width
        ocr = read_rapidocr_items(image.crop((0, 0, int(image.width * .45), image.height)))
    station = _find_station_anchor(image, station_name, game_width, ocr=ocr)
    if not station:
        return _result(
            "click_station_idle_slot",
            station=station_name,
            found=False,
            clicked=False,
            reason="station_not_found",
            screenshotPath=path,
        )

    idle_slots = _find_idle_slots(image, game_width, threshold=0.75, ocr=ocr)
    slot = _idle_slot_for_station(station, idle_slots, image.size)
    if not slot:
        return _result(
            "click_station_idle_slot",
            station=station_name,
            found=False,
            clicked=False,
            reason="idle_slot_not_found_under_station",
            stationButton=station,
            idleSlots=idle_slots,
            screenshotPath=path,
        )

    clicked = click(slot["x"], slot["y"], WINDOW_TITLE, background=background)
    time.sleep(0.8)
    after_path = take_screenshot(WINDOW_TITLE)
    return _result(
        "click_station_idle_slot",
        station=station_name,
        found=True,
        clicked=clicked,
        stationButton=station,
        idleSlot=slot,
        screenshotPath=path,
        afterScreenshotPath=after_path,
    )


def inspect_production_actions(item_name: str) -> Dict:
    one_click_fill = detect_text_by_ocr("一键补齐")
    if not one_click_fill.get("found"):
        one_click_fill = detect_button("one_click_fill")
    produce = detect_text_by_ocr("生产")
    if not produce.get("found"):
        produce = detect_button("produce_button")
    return _result(
        "inspect_production_actions",
        itemName=item_name,
        oneClickFillFound=one_click_fill.get("found", False),
        oneClickFill=one_click_fill.get("button"),
        produceButtonFound=produce.get("found", False),
        produceButton=produce.get("button"),
        steps=[one_click_fill, produce],
        screenshotPath=produce.get("screenshotPath") or one_click_fill.get("screenshotPath"),
    )


def prepare_materials_if_needed(
    background: bool = False,
    expected_revenue: Optional[float] = None,
    profit_guard: bool = True,
    recipe_materials: Optional[List[Dict]] = None,
    conservative_revenue: Optional[float] = None,
    item_name: str = "",
    pilot=None,
) -> Dict:
    from scripts import round_runtime
    from scripts.daily_strategy import full_cost, parse_fill_pages, parse_fill_rows
    round_runtime.require_transaction()
    if conservative_revenue is not None:
        conservative_revenue = min(conservative_revenue, expected_revenue)
    steps = []
    one_click_fill = detect_text_by_ocr("一键补齐")
    if not one_click_fill.get("found"):
        one_click_fill = detect_button("one_click_fill")
    steps.append(one_click_fill)
    if not one_click_fill.get("found"):
        if pilot:
            raise ValueError('工作台试产需核对补料清单，未见补齐入口')
        produce = detect_text_by_ocr("生产")
        if not produce.get("found"):
            produce = detect_button("produce_button")
        steps.append(produce)
        if produce.get("found"):
            complete_cost = full_cost(recipe_materials, {}, 0) if recipe_materials is not None else None
            if complete_cost is not None and conservative_revenue <= complete_cost:
                return _result('prepare_materials_if_needed', success=True, skipped=True,
                               reason='expected_profit_negative_after_fill_cost')
            return _result(
                "prepare_materials_if_needed",
                needed=False,
                success=True,
                estimatedCost=0.0,
                fullMaterialCost=complete_cost,
                expectedRevenue=expected_revenue,
                expectedProfit=expected_revenue if expected_revenue is not None else None,
                produceButtonFound=True,
                produceButton=produce.get("button"),
                steps=steps,
                screenshotPath=produce.get("screenshotPath"),
            )
        return _result(
            "prepare_materials_if_needed",
            needed=None,
            success=False,
            reason="production_action_button_not_found",
            expectedRevenue=expected_revenue,
            steps=steps,
            screenshotPath=produce.get("screenshotPath") or one_click_fill.get("screenshotPath"),
        )

    fill_click = click_text_by_ocr("一键补齐", background=background)
    if not fill_click.get("clicked"):
        fill_click = click_button("one_click_fill", background=background)
    steps.append(fill_click)
    if not fill_click.get("clicked"):
        return _result(
            "prepare_materials_if_needed",
            needed=True,
            success=False,
            reason="one_click_fill_not_clicked",
            steps=steps,
            screenshotPath=fill_click.get("screenshotPath"),
        )

    cost_read = read_screen_metric("fill_confirm_cost")
    cost_read["action"] = "read_fill_confirm_cost"
    steps.append(cost_read)
    estimated_cost = cost_read.get("value") if cost_read.get("success") else None
    if profit_guard and expected_revenue is not None and estimated_cost is None:
        press_key("esc")
        return _result(
            "prepare_materials_if_needed", needed=True, success=False,
            reason="fill_cost_unreadable", steps=steps,
            screenshotPath=cost_read.get("screenshotPath"),
        )
    material_image = _load_screenshot(cost_read["screenshotPath"])
    material_ocr = read_rapidocr_items(material_image.crop((
        int(material_image.width * 0.30), int(material_image.height * 0.22),
        int(material_image.width * 0.80), int(material_image.height * 0.64),
    )))
    unavailable_texts = [item["text"] for item in material_ocr["items"]
                         if "暂无售卖" in item["text"] or "前去兑换" in item["text"] or "对局内拾取" in item["text"]]
    if unavailable_texts:
        press_key("esc")
        return _result(
            "prepare_materials_if_needed", needed=True, success=False, skipped=True,
            reason="materials_not_purchasable", unavailableTexts=unavailable_texts,
            steps=steps, screenshotPath=cost_read["screenshotPath"],
        )
    expected_profit = None
    complete_cost = None
    if recipe_materials is not None:
        if pilot:
            from scripts.workbench_catalog import check_fill
            crop_size = (
                int(material_image.width * 0.80) - int(material_image.width * 0.30),
                int(material_image.height * 0.64) - int(material_image.height * 0.22),
            )
            check_fill(material_ocr['items'], pilot, estimated_cost, crop_size=crop_size)
        crop_width = int(material_image.width * 0.80) - int(material_image.width * 0.30)
        try:
            shortages = parse_fill_rows(material_ocr['items'], recipe_materials, estimated_cost, crop_width)
        except ValueError as exc:
            if pilot or len(recipe_materials) <= 3 or '补料明细合计与付款总价不一致' not in str(exc):
                press_key('esc')
                time.sleep(0.4)
                raise
            # The fill-confirm dialog displays at most 3 rows per viewport; scroll
            # inside the modal list to read remaining materials for 4+ item recipes.
            pages = [material_ocr['items']]
            shortages = None
            scroll_x = int(material_image.width * 0.50)
            scroll_y = int(material_image.height * 0.45)
            for _ in range(max(1, len(recipe_materials) - 3)):
                if not scroll(scroll_x, scroll_y, WINDOW_TITLE, wheel_delta=-720):
                    break
                time.sleep(0.5)
                next_path = take_screenshot(WINDOW_TITLE)
                next_image = _load_screenshot(next_path)
                next_ocr = read_rapidocr_items(next_image.crop((
                    int(next_image.width * 0.30), int(next_image.height * 0.22),
                    int(next_image.width * 0.80), int(next_image.height * 0.64),
                )))
                next_unavail = [item["text"] for item in next_ocr["items"]
                                if "暂无售卖" in item["text"] or "前去兑换" in item["text"] or "对局内拾取" in item["text"]]
                if next_unavail:
                    press_key("esc")
                    return _result(
                        "prepare_materials_if_needed", needed=True, success=False, skipped=True,
                        reason="materials_not_purchasable", unavailableTexts=next_unavail,
                        steps=steps, screenshotPath=next_path,
                    )
                pages.append(next_ocr['items'])
                try:
                    shortages = parse_fill_pages(pages, recipe_materials, estimated_cost, crop_width)
                    break
                except ValueError as page_exc:
                    if '补料明细合计与付款总价不一致' not in str(page_exc):
                        press_key('esc')
                        time.sleep(0.4)
                        raise
            if shortages is None:
                press_key('esc')
                time.sleep(0.4)
                raise
        complete_cost = full_cost(recipe_materials, shortages, estimated_cost)
        if complete_cost >= conservative_revenue:
            press_key('esc')
            return _result('prepare_materials_if_needed', success=True, skipped=True,
                           reason='expected_profit_negative_after_fill_cost', fullMaterialCost=complete_cost)
    if round_runtime.current is not None and estimated_cost is not None:
        if round_runtime.current.data['spent'] + estimated_cost > round_runtime.current.data['limit']:
            press_key('esc')
            return _result('prepare_materials_if_needed', success=True, skipped=True, reason='round_budget_exceeded')
    if estimated_cost is not None and expected_revenue is not None:
        expected_profit = float(expected_revenue) - float(estimated_cost)
        if profit_guard and expected_profit < 0:
            press_key("esc")
            time.sleep(0.4)
            return _result(
                "prepare_materials_if_needed",
                needed=True,
                success=False,
                skipped=True,
                reason="expected_profit_negative_after_fill_cost",
                estimatedCost=estimated_cost,
                expectedRevenue=expected_revenue,
                expectedProfit=expected_profit,
                steps=steps,
                screenshotPath=cost_read.get("screenshotPath"),
            )

    round_runtime.require_transaction()
    if round_runtime.current is not None:
        final_cost = read_screen_metric('fill_confirm_cost')
        if not final_cost.get('success') or final_cost['value'] != estimated_cost:
            raise ValueError('补料报价发生变化，本次不付款')
        if pilot:
            final_image = _load_screenshot(final_cost['screenshotPath'])
            fx0, fy0 = int(final_image.width * 0.30), int(final_image.height * 0.22)
            fx1, fy1 = int(final_image.width * 0.80), int(final_image.height * 0.64)
            check_fill(
                read_rapidocr_items(final_image.crop((fx0, fy0, fx1, fy1)))['items'],
                pilot,
                estimated_cost,
                crop_size=(fx1 - fx0, fy1 - fy0),
            )
            steps.append(final_cost)
        round_runtime.current.reserve_purchase(item_name, estimated_cost)
    confirm_click = click_fill_confirm(background=background)
    steps.append(confirm_click)
    if not confirm_click.get("clicked"):
        return _result(
            "prepare_materials_if_needed",
            needed=True,
            success=False,
            reason="fill_confirm_not_clicked",
            steps=steps,
            screenshotPath=confirm_click.get("screenshotPath") or confirm_click.get("afterScreenshotPath"),
        )

    time.sleep(0.8)
    produce = detect_text_by_ocr("生产")
    if not produce.get("found"):
        produce = detect_button("produce_button")
    steps.append(produce)
    price_change_confirm = None
    if not produce.get("found"):
        if round_runtime.current is not None:
            raise RuntimeError('付款后未确认材料就绪；可能存在涨价提示，保留待核对且禁止自动重买')
        price_change_confirm = click_price_change_confirm(background=background)
        steps.append(price_change_confirm)
        if price_change_confirm.get("clicked"):
            time.sleep(0.8)
            produce = detect_text_by_ocr("生产")
            if not produce.get("found"):
                produce = detect_button("produce_button")
            produce["action"] = "detect_button_after_price_change_confirm"
            steps.append(produce)
    if not produce.get("found"):
        for attempt in range(1, 3):
            time.sleep(1.0)
            retry = detect_text_by_ocr("生产")
            if not retry.get("found"):
                retry = detect_button("produce_button")
            retry["action"] = f"detect_button_retry_after_fill_{attempt}"
            steps.append(retry)
            if retry.get("found"):
                produce = retry
                break
    if produce.get('found') and round_runtime.current is not None:
        round_runtime.current.confirm_purchase()
    return _result(
        "prepare_materials_if_needed",
        needed=True,
        success=produce.get("found", False),
        reason=None if produce.get("found") else "produce_button_not_found_after_fill",
        estimatedCost=estimated_cost,
        fullMaterialCost=complete_cost,
        expectedRevenue=expected_revenue,
        expectedProfit=expected_profit,
        produceButtonFound=produce.get("found", False),
        produceButton=produce.get("button"),
        priceChangeConfirmClicked=bool(price_change_confirm and price_change_confirm.get("clicked")),
        steps=steps,
        screenshotPath=produce.get("screenshotPath"),
    )


def click_produce_button(background: bool = False) -> Dict:
    produce_click = click_text_by_ocr("生产", background=background)
    if not produce_click.get("clicked"):
        produce_click = click_button("produce_button", background=background)
    produce_click["action"] = "click_produce_button"
    if not produce_click.get("clicked"):
        produce_click["reason"] = "produce_button_not_clicked"
    return produce_click


def _read_collection_title() -> Dict:
    path = take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(path)
    # Run OCR on the full frame (already-warm DirectML shape) so post-click
    # reward detection can reuse the exact same OCR without a second pass or
    # compiling a narrow 1229x98 strip shader.
    full_ocr = read_rapidocr_items(image)
    all_items = full_ocr.get('items', [])
    left, top = int(image.width * 0.32), int(image.height * 0.11)
    right, bottom = int(image.width * 0.96), int(image.height * 0.20)
    title_items = [
        item for item in all_items
        if not item.get('box')
        or (left <= item['box'].get('x', -1) <= right and top <= item['box'].get('y', -1) <= bottom)
    ]
    texts = [item['text'] for item in title_items]
    names = [_normalize_ocr_match_text(re.sub(r"\s*[*×]\s*\d+\s*$", '', text)) for text in texts]
    all_names = [_normalize_ocr_match_text(item['text']) for item in all_items]
    return _result('read_collection_title', names=names, ocrTexts=texts, fullOcr=full_ocr,
                   reason='warehouse_full' if any('仓库空间不足' in name for name in all_names) else None,
                   screenshotPath=path)


def click_collect_button_if_visible(background: bool = False, expected_item_name: Optional[str] = None,
                                    *, retry: bool = False) -> Dict:
    title = _read_collection_title()
    if title['reason'] == 'warehouse_full':
        return {**title, 'clicked': False, 'identityVerified': False}
    if expected_item_name:
        if _normalize_ocr_match_text(expected_item_name) not in title['names']:
            return _result("click_collect_button_if_visible", clicked=False, identityVerified=False,
                           reason="collection_title_not_verified", screenshotPath=title['screenshotPath'],
                           fullOcr=title.get('fullOcr'))
    click_options = {'transaction_guard': True} if retry else {}
    collect_click = click_text_by_ocr("收取", background=background, **click_options)
    if not collect_click.get("clicked"):
        collect_click = click_button("collect_button", background=background, **click_options)
    collect_click["action"] = "click_collect_button_if_visible"
    collect_click["identityVerified"] = bool(expected_item_name and collect_click.get("clicked"))
    if not collect_click.get("clicked"):
        collect_click["reason"] = "collect_button_not_found"
        if title.get('fullOcr') is not None:
            collect_click['fullOcr'] = title['fullOcr']
    return collect_click


_CARD_NOISE_TEXTS = frozenset({"技术中心", "工作台", "制药台", "防具台", "lv1", "lv2", "lv3", "空闲中", "空闲"})


def _read_collection_card_names(image: Image.Image, station: Dict, ocr: Optional[Dict] = None) -> List[str]:
    left = max(0, int(station["x"] - image.width * 0.08))
    top = int(station["y"] + image.height * 0.06)
    right = min(image.width, int(station["x"] + image.width * 0.13))
    bottom = int(station["y"] + image.height * 0.10)

    def _clean(raw_items):
        cleaned = []
        for item in raw_items:
            norm = _normalize_ocr_match_text(item.get("text", ""))
            if len(norm) < 2 or norm in _CARD_NOISE_TEXTS:
                continue
            if re.fullmatch(r"\d{1,2}[:：]\d{2}[:：]\d{2}", item.get("text", "").strip()):
                continue
            cleaned.append(norm)
        return cleaned

    if isinstance(ocr, dict) and ocr.get("items"):
        in_box = [
            item for item in ocr["items"]
            if item.get("box")
            and left <= item["box"]["x"] <= right
            and top <= item["box"]["y"] <= bottom
        ]
        names = _clean(in_box)
        if names:
            return names
    title = image.crop((left, top, right, bottom))
    return _clean(read_rapidocr_items(title)["items"])


def _collection_card_matches(image: Image.Image, station: Dict, item_name: str, ocr: Optional[Dict] = None) -> bool:
    # The result title is below the station heading; the badge ROI is too narrow.
    left = max(0, int(station["x"] - image.width * 0.08))
    top = int(station["y"] + image.height * 0.06)
    right = min(image.width, int(station["x"] + image.width * 0.13))
    bottom = int(station["y"] + image.height * 0.10)
    target = _normalize_ocr_match_text(item_name)
    if isinstance(ocr, dict) and ocr.get("items"):
        in_box = [
            _normalize_ocr_match_text(item["text"])
            for item in ocr["items"]
            if item.get("box")
            and left <= item["box"]["x"] <= right
            and top <= item["box"]["y"] <= bottom
        ]
        if target in in_box:
            return True
    title = image.crop((left, top, right, bottom))
    names = [_normalize_ocr_match_text(item["text"]) for item in read_rapidocr_items(title)["items"]]
    return target in names


def collect_station_if_complete(station_name: str, background: bool = False, ensure_window: bool = True,
                                *, retry: bool = False, overview: Optional[Dict] = None) -> Dict:
    steps = []
    record = _load_production_state()["stations"].get(station_name, {})
    expected_name = record.get("itemName") if record.get("outputQuantity") else None
    if ensure_window:
        window_ready = ensure_game_window_front()
        steps.append(window_ready)
        if not window_ready.get("success"):
            return _result(
                "collect_station",
                station=station_name,
                complete=False,
                collected=False,
                reason="game_window_not_ready",
                steps=steps,
        )
        steps.append(dismiss_possible_reward_overlay())

    overview = _reusable_overview(overview) or check_teqinchu_overview()
    steps.append(overview)
    current_collect = ({'clicked': False, 'reason': 'already_in_overview'} if overview.get('success')
                       else click_collect_button_if_visible(background=background, expected_item_name=expected_name,
                                                            **({'retry': True} if retry else {})))
    steps.append(current_collect)
    if current_collect.get('reason') == 'warehouse_full':
        return _result('collect_station', station=station_name, complete=True, collected=False,
                       reason='warehouse_full', steps=steps, screenshotPath=current_collect['screenshotPath'])
    if current_collect.get("clicked"):
        time.sleep(0.8)
        notice = _read_collection_title()
        steps.append(notice)
        if notice['reason'] == 'warehouse_full':
            return _result('collect_station', station=station_name, complete=True, collected=False,
                           reason='warehouse_full', steps=steps, screenshotPath=notice['screenshotPath'])
        steps.append(dismiss_possible_reward_overlay())
        time.sleep(0.5)
        idle = check_teqinchu_idle_slot(station_name=station_name)
        idle["action"] = "check_teqinchu_idle_after_current_detail_collect"
        steps.append(idle)
        if idle.get("success"):
            _record_collected_production(station_name, identity_verified=current_collect.get("identityVerified", False))
        return _result(
            "collect_station",
            station=station_name,
            complete=True,
            collected=idle.get("success", False),
            click=current_collect,
            idleVerified=idle.get("success"),
            steps=steps,
            screenshotPath=idle.get("screenshotPath"),
        )

    if not overview.get("success"):
        safe = ensure_manufacturing(background=background)
        steps.append(safe)
        if not safe['safe']:
            return _result('collect_station', station=station_name, complete=False, collected=False,
                           reason='unsafe_not_in_lobby', steps=steps, screenshotPath=safe['screenshotPath'])
        overview = safe['overview']

    complete = (check_station_complete(station_name, screenshot_path=overview['screenshotPath'], ocr=overview['ocr'])
                if overview.get('success') else check_station_complete(station_name))
    steps.append(complete)
    station = complete.get("stationButton")
    due_for_collect, due_record = _station_due_for_collect(station_name)
    if due_record:
        steps.append(
            _result(
                "check_station_due_for_collect",
                station=station_name,
                due=due_for_collect,
                record=due_record,
            )
        )
    if not station:
        return _result(
            "collect_station",
            station=station_name,
            complete=False,
            collected=False,
            reason="station_not_found",
            steps=steps,
            screenshotPath=complete.get("screenshotPath"),
        )

    should_collect = bool(complete.get("complete") or due_for_collect)
    if not should_collect:
        return _result(
            "collect_station",
            station=station_name,
            complete=False,
            collected=False,
            reason="not_complete_or_due",
            steps=steps,
            screenshotPath=complete.get("screenshotPath"),
            **({"postOverview": overview} if _reusable_overview(overview) else {}),
        )

    # Three-state handling:
    # (1) complete_yellow: yellow badge visible → collect now
    # (2) due_without_yellow + idle: item was collected manually → clear state, ready for produce
    # (3) due_without_yellow + NOT idle: still producing → skip, do NOT click
    if not complete.get("complete"):
        # due_without_yellow: no yellow badge, item might still be producing
        idle_check = check_teqinchu_idle_slot(station_name=station_name)
        idle_check["action"] = "check_idle_before_due_without_yellow_click"
        steps.append(idle_check)
        if idle_check.get("success"):
            # Slot is idle: item was already collected manually. Clear state.
            _clear_station_production(station_name)
            return _result(
                "collect_station",
                station=station_name,
                complete=False,
                collected=False,
                reason="due_without_yellow_cleared_idle",
                steps=steps,
                screenshotPath=idle_check.get("screenshotPath"),
            )
        else:
            # Still producing: do NOT click the station
            deferred_record = _defer_station_production_check(
                station_name,
                seconds=600,
                reason="due_without_yellow_still_producing",
            )
            return _result(
                "collect_station",
                station=station_name,
                complete=False,
                collected=False,
                reason="still_producing_no_yellow_badge",
                deferredRecord=deferred_record,
                steps=steps,
                screenshotPath=idle_check.get("screenshotPath") or complete.get("screenshotPath"),
            )

    card_verified = False
    stale_card_names: List[str] = []
    if expected_name:
        shot_img = _load_screenshot(complete["screenshotPath"])
        card_verified = _collection_card_matches(shot_img, station, expected_name, overview.get("ocr"))
        if not card_verified:
            stale_card_names = _read_collection_card_names(shot_img, station, overview.get("ocr"))
            if not stale_card_names:
                return _result("collect_station", station=station_name, complete=True, collected=False,
                               reason="collection_card_name_not_verified", steps=steps,
                               screenshotPath=complete["screenshotPath"])
            print(
                f"领取核对 {station_name}：画面完成品与本地旧账本（{expected_name}）不一致，按未追踪完成品领取腾位，不记入自动出售。",
                flush=True,
            )
    collect_x = int(station["x"])
    collect_y = int(station["y"]) + _scale_y(_load_screenshot(complete['screenshotPath']).size, 300)
    if retry:
        round_runtime.require_transaction()
    clicked = click(collect_x, collect_y, WINDOW_TITLE, background=background)
    time.sleep(0.8)
    collect_button = click_collect_button_if_visible(
        background=background,
        expected_item_name=expected_name if card_verified else None,
        **({'retry': True} if retry else {}),
    )
    steps.append(collect_button)
    if collect_button.get('reason') == 'warehouse_full':
        return _result('collect_station', station=station_name, complete=True, collected=False,
                       reason='warehouse_full', steps=steps, screenshotPath=collect_button['screenshotPath'])
    prefetched_items = None
    post_overview = None
    if collect_button.get("clicked"):
        clicked = True
        time.sleep(0.8)
        notice = _read_collection_title()
        steps.append(notice)
        if notice['reason'] == 'warehouse_full':
            return _result('collect_station', station=station_name, complete=True, collected=False,
                           reason='warehouse_full', steps=steps, screenshotPath=notice['screenshotPath'])
        steps.append(dismiss_possible_reward_overlay())
        time.sleep(0.5)
        idle = check_teqinchu_idle_slot(station_name=station_name)
    elif collect_button.get("screenshotPath"):
        # Reuse the post-click frame once: identify the reward overlay directly
        # without an extra screenshot, duplicate OCR, or template fallback.
        post_path = collect_button["screenshotPath"]
        post_image = _load_screenshot(post_path)
        post_ocr = collect_button.get("fullOcr") or read_rapidocr_items(post_image)
        prefetched_items = post_ocr.get("items", [])
        if _is_reward_overlay(post_image, prefetched_items):
            idle = _result("check_teqinchu_idle", success=False, idleSlotFound=False,
                           idleSlot=None, reason="reward_overlay_detected", screenshotPath=post_path)
        else:
            idle = check_teqinchu_idle_slot(station_name=station_name, screenshot_path=post_path, ocr=post_ocr)
            if (
                clicked
                and not idle.get("success")
                and _popup_safety_veto(post_image, prefetched_items) != "system_or_combat"
            ):
                # Reward overlay fade-in (e.g. [Space] 继续 visible before "获得奖励")
                # or server collect latency can still be settling at 0.8s. Re-capture
                # once; never weaken _is_reward_overlay or repeat the collection click.
                time.sleep(0.8)
                settled_path = take_screenshot(WINDOW_TITLE)
                settled_image = _load_screenshot(settled_path)
                settled_ocr = read_rapidocr_items(settled_image)
                settled_items = settled_ocr.get("items", [])
                if any("仓库空间不足" in _normalize_ocr_match_text(item["text"]) for item in settled_items):
                    steps.append(_result(
                        "read_collection_title",
                        reason="warehouse_full",
                        ocrTexts=[item["text"] for item in settled_items],
                        screenshotPath=settled_path,
                    ))
                    return _result(
                        "collect_station",
                        station=station_name,
                        complete=True,
                        collected=False,
                        reason="warehouse_full",
                        steps=steps,
                        screenshotPath=settled_path,
                    )
                prefetched_items = settled_items
                if _is_reward_overlay(settled_image, settled_items):
                    idle = _result("check_teqinchu_idle", success=False, idleSlotFound=False,
                                   idleSlot=None, reason="reward_overlay_detected", screenshotPath=settled_path)
                else:
                    idle = check_teqinchu_idle_slot(
                        station_name=station_name, screenshot_path=settled_path, ocr=settled_ocr
                    )
    else:
        idle = check_teqinchu_idle_slot(station_name=station_name)
    steps.append(idle)
    post_reward_level = None
    if clicked and not idle.get("success"):
        # The reward can remain visible after Space. Never repeat the collection click.
        path = idle["screenshotPath"]
        returned = False
        for attempt in range(1 if collect_button.get("clicked") else 2):
            image = _load_screenshot(path)
            if attempt == 0 and prefetched_items is not None:
                items = prefetched_items
            else:
                items = read_rapidocr_items(image)["items"]
            if not _is_reward_overlay(image, items):
                break
            dismiss = dismiss_possible_reward_overlay()
            steps.append(dismiss)
            if dismiss.get("screenshotPath"):
                overview = check_teqinchu_overview(screenshot_path=dismiss["screenshotPath"])
            else:
                time.sleep(0.5)
                overview = check_teqinchu_overview()
            steps.append(overview)
            path = overview["screenshotPath"]
            if overview["success"]:
                if overview.get("cnuid") is None:
                    # Top CNUID/navigation bar can still be sliding in immediately after
                    # dismissing the reward overlay. Re-capture once without extra input.
                    time.sleep(0.8)
                    overview = check_teqinchu_overview()
                    steps.append(overview)
                    path = overview["screenshotPath"]
                returned = bool(overview.get("success") and overview.get("cnuid") and overview["cnuid"] == _active_cnuid.get())
                break
        if not returned:
            return _result("collect_station", station=station_name, complete=True, collected=False,
                           reason="unsafe_not_in_lobby", steps=steps, screenshotPath=path,
                           click={"x": collect_x, "y": collect_y, "success": clicked})
        idle = check_teqinchu_idle_slot(station_name=station_name, screenshot_path=path, ocr=overview["ocr"])
        idle["action"] = "check_teqinchu_idle_after_reward_dismiss"
        steps.append(idle)
        if idle["success"]:
            post_reward_level = overview["stationLevels"][station_name]
            post_overview = _reusable_overview(overview)

    collected = bool(clicked and idle.get("success"))
    if collected:
        _record_collected_production(station_name, identity_verified=card_verified or collect_button.get("identityVerified", False))

    return _result(
        "collect_station",
        station=station_name,
        complete=True,
        completeMode="yellow" if complete.get("complete") else "due_without_yellow",
        collected=collected,
        postRewardLevel=post_reward_level,
        click={"x": collect_x, "y": collect_y, "success": clicked},
        idleVerified=idle.get("success"),
        steps=steps,
        screenshotPath=idle.get("screenshotPath"),
        **({"postOverview": post_overview} if post_overview is not None else {}),
    )


def collect_completed_stations(background: bool = False, skip_stations: Tuple[str, ...] = (),
                               *, result: Optional[Dict] = None, retry: bool = False,
                               overview: Optional[Dict] = None) -> Dict:
    summary = result if result is not None else {}
    steps = summary.setdefault('steps', [])
    collected = summary.setdefault('collected', [])
    skipped = summary.setdefault('skipped', [])
    warehouse_full = summary.setdefault('warehouseFull', [])
    summary.update(_result('collect_completed', steps=steps, collected=collected, skipped=skipped,
                           warehouseFull=warehouse_full))
    if all(station in skip_stations for station in STATIONS):
        skipped.extend(STATIONS)
        if _reusable_overview(overview) is not None:
            summary['postOverview'] = overview
        return summary
    current_overview = _reusable_overview(overview)
    if current_overview is None:
        window_ready = ensure_game_window_front()
        steps.append(window_ready)
        if not window_ready.get("success"):
            return _result(
                "collect_completed",
                success=False,
                reason="game_window_not_ready",
                collected=collected,
                skipped=list(STATIONS),
                steps=steps,
            )

        safe_check = check_game_safe_for_automation()
        steps.append(safe_check)
        if not safe_check.get("safe"):
            return _result(
                "collect_completed",
                success=False,
                reason="game_unsafe_for_automation",
                reasonDetail=safe_check.get("reason"),
                detectedState=safe_check.get("detectedState"),
                collected=collected,
                skipped=list(STATIONS),
                steps=steps,
                screenshotPath=safe_check.get("screenshotPath"),
            )
        current_overview = _reusable_overview(safe_check.get("overview"))

    pending_stations = [station for station in STATIONS if station not in skip_stations]
    for station in STATIONS:
        if station in skip_stations:
            skipped.append(station)
            continue
        summary['currentStation'] = station
        station_result = collect_station_if_complete(
            station, background=background, ensure_window=False,
            **({'retry': True} if retry else {}),
            **({'overview': current_overview} if current_overview is not None else {}),
        )
        current_overview = _reusable_overview(station_result.get('postOverview'))
        steps.append(station_result)
        if station_result.get('reason') == 'unsafe_not_in_lobby':
            summary.update(success=False, reason=station_result['reason'], screenshotPath=station_result['screenshotPath'])
            record_collection(summary)
            return summary
        if station_result.get('reason') == 'warehouse_full':
            warehouse_full.append(station)
            summary['reason'] = 'warehouse_full'
        if station_result.get("collected"):
            collected.append(station)
        else:
            skipped.append(station)
        print(f"领取检查 {STATION_LABELS[station]}：collected={bool(station_result.get('collected'))}, reason={station_result.get('reason')}", flush=True)
        if station != pending_stations[-1]:
            time.sleep(0.4)
    final_path = current_overview['screenshotPath'] if current_overview is not None else take_screenshot(WINDOW_TITLE)
    summary.update(reason='warehouse_full' if warehouse_full else None, screenshotPath=final_path)
    if current_overview is not None:
        summary['postOverview'] = current_overview
    record_collection(summary)
    return summary


def _ensure_teqinchu_overview(background: bool = False) -> Tuple[Dict, List[Dict]]:
    safe = ensure_manufacturing(background=background)
    steps = [safe]
    if not safe['safe']:
        return {'success': False, 'reason': 'unsafe_not_in_lobby', 'screenshotPath': safe.get('screenshotPath')}, steps
    overview = safe['overview']
    idle = check_teqinchu_idle_slot(screenshot_path=overview['screenshotPath'], ocr=overview['ocr'])
    steps.append(idle)
    return idle, steps


def _normalize_ocr_match_text(value: str) -> str:
    return re.sub(r"[^0-9a-zA-Z\u4e00-\u9fff]+", "", (value or "").lower())


def _find_ocr_text_candidates(
    image: Image.Image,
    text: str,
    roi: Optional[Tuple[int, int, int, int]] = None,
    ocr: Optional[Dict] = None,
) -> Dict:
    query = _normalize_ocr_match_text(text)
    if not query:
        return {"success": False, "reason": "empty_query", "candidates": [], "ocrTexts": []}

    if ocr is None:
        ocr = read_rapidocr_items(image)

    items = _ocr_items_in_roi(ocr.get("items", []), roi) if roi else ocr.get("items", [])
    candidates = []
    for item in items:
        raw_text = item.get("text") or ""
        normalized = _normalize_ocr_match_text(raw_text)
        if not normalized:
            continue
        if query in normalized:
            pass
        elif normalized in query and len(normalized) >= max(2, len(query) // 2):
            pass
        else:
            continue
        box = item.get("box") or {}
        x = box.get("x")
        y = box.get("y")
        if x is None or y is None:
            continue
        candidates.append(
            {
                "text": raw_text,
                "normalizedText": normalized,
                "matchType": "exact" if normalized == query else "contains",
                "x": int(x),
                "y": int(y),
                "score": item.get("score"),
                "box": box,
            }
        )
    candidates.sort(
        key=lambda item: (
            item.get("matchType") == "exact",
            item.get("score") or 0,
            -len(item.get("normalizedText") or ""),
        ),
        reverse=True,
    )
    return {
        "success": bool(candidates),
        "candidates": candidates,
        "ocrTexts": [item.get("text") for item in items],
        "engine": ocr.get("engine"),
    }


def detect_text_by_ocr(
    text: str,
    roi: Optional[Tuple[int, int, int, int]] = None,
) -> Dict:
    path = take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(path)
    found = _find_ocr_text_candidates(image, text, roi=roi)
    best = found.get("candidates", [None])[0] if found.get("candidates") else None
    return _result(
        "detect_text_by_ocr",
        text=text,
        found=best is not None,
        bestMatch=best,
        candidates=found.get("candidates", []),
        ocrTexts=found.get("ocrTexts", []),
        engine=found.get("engine"),
        reason=None if best else found.get("reason", "ocr_text_not_found"),
        screenshotPath=path,
    )


def click_text_by_ocr(
    text: str,
    background: bool = False,
    roi: Optional[Tuple[int, int, int, int]] = None,
    capture_after: bool = True,
    transaction_guard: bool = False,
) -> Dict:
    detected = detect_text_by_ocr(text, roi=roi)
    target = detected.get("bestMatch")
    if not target:
        detected["action"] = "click_text_by_ocr"
        detected["clicked"] = False
        return detected

    if transaction_guard:
        round_runtime.require_transaction()
    clicked = click(int(target["x"]), int(target["y"]), WINDOW_TITLE, background=background)
    time.sleep(0.5)
    after_path = take_screenshot(WINDOW_TITLE) if capture_after else None
    return _result(
        "click_text_by_ocr",
        text=text,
        found=True,
        clicked=clicked,
        target=target,
        detection=detected,
        afterScreenshotPath=after_path,
    )


def _station_by_ocr_label(image: Image.Image, station_name: str, ocr: Optional[Dict] = None) -> Optional[Dict]:
    label = STATION_LABELS.get(station_name)
    if not label:
        return None
    found = _find_ocr_text_candidates(image, label, ocr=ocr)
    candidates = found.get("candidates") or []
    if not candidates:
        return None
    target = candidates[0]
    box = target.get("box") or {}
    width = int(box.get("width") or max(120, len(label) * 36))
    height = int(box.get("height") or 60)
    return {
        "x": int(target["x"]),
        "y": int(target["y"]),
        "width": width,
        "height": height,
        "label": label,
        "source": "rapidocr",
        "box": box,
        "score": target.get("score"),
    }


def _find_station_anchor(image: Image.Image, station_name: str, game_width: int, ocr: Optional[Dict] = None) -> Optional[Dict]:
    return _station_by_ocr_label(image, station_name, ocr=ocr) or find_button(image, GAME_ID, station_name, game_width=game_width)


def _normalize_market_item_text(value: str) -> str:
    text = (value or "").lower()
    replacements = {
        "×": "x",
        " mrn": " mm",
        "mrn": "mm",
        " rn": " m",
        "，": ",",
        "。": ".",
    }
    for src, target in replacements.items():
        text = text.replace(src, target)
    # RapidOCR PP-OCRv6 occasionally emits both '×' and 'x' for a single caliber glyph (e.g. '7.62×x39mm PS').
    text = re.sub(r"(?<=\d)x{2,}(?=\d)", "x", text)
    text = re.sub(r"\s+", " ", text).strip()
    compact = re.sub(r"[^0-9a-zA-Z\u4e00-\u9fff]+", "", text)
    return compact


def _extract_first_int(value: Optional[str]) -> Optional[int]:
    if not value:
        return None
    match = re.search(r"(\d[\d,]*)", value)
    if not match:
        return None
    try:
        return int(match.group(1).replace(",", ""))
    except ValueError:
        return None


def _extract_last_int(value: Optional[str]) -> Optional[int]:
    if not value:
        return None
    matches = re.findall(r"(\d[\d,]*)", value)
    if not matches:
        return None
    try:
        return int(matches[-1].replace(",", ""))
    except ValueError:
        return None


def _extract_quantity_pair(value: Optional[str]) -> Tuple[Optional[int], Optional[int]]:
    if not value:
        return None, None
    match = re.search(r"(\d+)\s*/\s*(\d+)", value)
    if not match:
        return None, None
    try:
        return int(match.group(1)), int(match.group(2))
    except ValueError:
        return None, None


def _market_text_similarity(target_name: str, candidate_text: str) -> float:
    target = _normalize_market_item_text(target_name)
    candidate = _normalize_market_item_text(candidate_text)
    if not target or not candidate:
        return 0.0
    if candidate == target:
        return 1.0
    if target in candidate or candidate in target:
        ratio = len(candidate) / max(1, len(target))
        return 0.94 + min(0.05, ratio * 0.05)
    return SequenceMatcher(None, target, candidate).ratio()


def _market_target_tokens(target_name: str) -> List[str]:
    normalized = _normalize_market_item_text(target_name)
    if not normalized:
        return []
    tokens = re.findall(r"[a-z]+|\d+", normalized)
    return [token for token in tokens if len(token) >= 2]


def _market_item_text_matches(target_name: str, candidate_text: str) -> bool:
    target = _normalize_market_item_text(target_name)
    candidate = _normalize_market_item_text(candidate_text)
    if not target or not candidate:
        return False
    if target in candidate or candidate in target:
        return True
    tokens = _market_target_tokens(target_name)
    token_hits = sum(1 for token in tokens if token in candidate)
    return token_hits >= max(2, min(len(tokens), 3)) or _market_text_similarity(target_name, candidate_text) >= 0.78


def _normalize_sale_item_text(value: str) -> str:
    # The listing dialog adds this condition label to newly manufactured armor.
    return _normalize_market_item_text(re.sub(r"(?:[（(]\s*全新\s*[）)]?|\s+全新\s*[）)])\s*$", "", value))


def _market_sale_detail_matches_item(detail: Dict, item_name: str) -> bool:
    if not detail.get("success"):
        return False
    return _market_item_text_matches(item_name, detail.get("itemTitle") or "")


def _ocr_joined_text(image: Image.Image) -> Tuple[str, List[str]]:
    texts = _ocr_texts(image)
    return "\n".join(texts), texts


def _ocr_text_has_any(joined_text: str, markers: Tuple[str, ...]) -> bool:
    normalized = _normalize_market_item_text(joined_text)
    return any(marker in joined_text or _normalize_market_item_text(marker) in normalized for marker in markers)


def _market_result_like_text_count(items: List[Dict]) -> int:
    count = 0
    for item in items:
        text = item.get("text") or ""
        normalized = _normalize_market_item_text(text)
        if not normalized:
            continue
        if "mm" in normalized and any(char.isdigit() for char in normalized):
            count += 1
            continue
        if re.search(r"\d+[x×]\d+", text):
            count += 1
    return count


def _find_market_item_candidates(target_name: str, image: Image.Image, roi: Optional[Tuple[int, int, int, int]] = None) -> Dict:
    roi = roi or _resolve_trading_roi_bounds(TRADING_HOUSE_RESULTS_ROI, image)
    try:
        ocr = read_rapidocr_items(image)
    except Exception as exc:
        return {
            "success": False,
            "reason": "rapidocr_error",
            "error": str(exc),
            "candidates": [],
            "ocrTexts": [],
            "roi": {"left": roi[0], "top": roi[1], "right": roi[2], "bottom": roi[3]},
        }

    items = _ocr_items_in_roi(ocr.get("items", []), roi)
    candidates = []
    target_normalized = _normalize_market_item_text(target_name)
    target_tokens = _market_target_tokens(target_name)
    for item in items:
        text = item.get("text") or ""
        normalized = _normalize_market_item_text(text)
        if not normalized:
            continue
        similarity = _market_text_similarity(target_name, text)
        token_hits = sum(1 for token in target_tokens if token in normalized)
        min_token_hits = 2 if target_tokens else 1
        if similarity < 0.68 and token_hits < min_token_hits:
            continue
        box = item.get("box") or {}
        if box.get("x") is None or box.get("y") is None:
            continue
        match_type = "fuzzy"
        if normalized == target_normalized:
            match_type = "exact"
        elif target_normalized in normalized or normalized in target_normalized:
            match_type = "contains"
        candidates.append(
            {
                "text": text,
                "normalizedText": normalized,
                "similarity": round(similarity, 4),
                "matchType": match_type,
                "tokenHits": token_hits,
                "score": item.get("score"),
                "box": box,
                "x": box.get("x"),
                "y": box.get("y"),
            }
        )

    candidates.sort(
        key=lambda item: (
            item.get("matchType") == "exact",
            item.get("matchType") == "contains",
            item.get("tokenHits") or 0,
            item.get("similarity") or 0,
            item.get("score") or 0,
        ),
        reverse=True,
    )
    return {
        "success": bool(candidates),
        "candidates": candidates,
        "ocrTexts": [item.get("text") for item in items],
        "roi": {"left": roi[0], "top": roi[1], "right": roi[2], "bottom": roi[3]},
        "engine": ocr.get("engine"),
    }


def find_market_item_by_name(target_name: str) -> Dict:
    path = take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(path)
    search = _find_market_item_candidates(target_name, image)
    candidates = search.get("candidates", [])
    best = candidates[0] if candidates else None
    return _result(
        "find_market_item_by_name",
        itemName=target_name,
        found=bool(best),
        bestMatch=best,
        candidates=candidates,
        roi=search.get("roi"),
        engine=search.get("engine"),
        reason=None if best else search.get("reason", "market_item_not_found"),
        ocrTexts=search.get("ocrTexts", []),
        screenshotPath=path,
    )


def _verify_market_selection(target_name: str, image: Image.Image, clicked_box: Dict) -> Dict:
    results_left, results_top, results_right, results_bottom = _resolve_trading_roi_bounds(TRADING_HOUSE_RESULTS_ROI, image)
    local_left = max(results_left, int(clicked_box.get("left", clicked_box.get("x", 0)) - 80))
    local_top = max(results_top, int(clicked_box.get("top", clicked_box.get("y", 0)) - 40))
    local_right = min(results_right, int(clicked_box.get("right", clicked_box.get("x", 0)) + 260))
    local_bottom = min(results_bottom, int(clicked_box.get("bottom", clicked_box.get("y", 0)) + 40))
    local_roi = (local_left, local_top, local_right, local_bottom)
    local_search = _find_market_item_candidates(target_name, image, roi=local_roi)
    if local_search.get("candidates"):
        best = local_search["candidates"][0]
        if (best.get("matchType") in {"exact", "contains"} or (best.get("similarity") or 0) >= 0.82):
            return {
                "verified": True,
                "method": "local_result_roi",
                "bestMatch": best,
                "roi": local_search.get("roi"),
                "ocrTexts": local_search.get("ocrTexts", []),
            }

    detail_search = _find_market_item_candidates(
        target_name,
        image,
        roi=_resolve_trading_roi_bounds(TRADING_HOUSE_SELECTED_DETAIL_TITLE_ROI, image),
    )
    if detail_search.get("candidates"):
        best = detail_search["candidates"][0]
        if (best.get("matchType") in {"exact", "contains"} or (best.get("similarity") or 0) >= 0.82):
            return {
                "verified": True,
                "method": "detail_name_roi",
                "bestMatch": best,
                "roi": detail_search.get("roi"),
                "ocrTexts": detail_search.get("ocrTexts", []),
            }

    return {
        "verified": False,
        "method": "unverified",
        "localOcrTexts": local_search.get("ocrTexts", []),
        "detailOcrTexts": detail_search.get("ocrTexts", []),
    }


def _market_result_list_looks_visible(image: Image.Image) -> bool:
    try:
        ocr = read_rapidocr_items(image)
    except Exception:
        return False
    items = _ocr_items_in_roi(ocr.get("items", []), _resolve_trading_roi_bounds(TRADING_HOUSE_RESULTS_ROI, image))
    return _market_result_like_text_count(items) >= 1


def _ensure_market_results_list(background: bool = False) -> Dict:
    steps = []
    path = take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(path)
    if _market_result_list_looks_visible(image):
        return _result("ensure_market_results_list", success=True, alreadyVisible=True, steps=steps, screenshotPath=path)

    press_key("esc")
    time.sleep(0.5)
    after_path = take_screenshot(WINDOW_TITLE)
    after_image = _load_screenshot(after_path)
    visible = _market_result_list_looks_visible(after_image)
    steps.append(_result("market_escape_to_results", success=True, screenshotPath=after_path))
    return _result(
        "ensure_market_results_list",
        success=visible,
        alreadyVisible=False,
        steps=steps,
        screenshotPath=after_path,
    )


def _market_listing_click_point(match: Dict) -> Tuple[int, int]:
    box = match.get("box") or {}
    left = int(box.get("left", match.get("x", 0)))
    right = int(box.get("right", match.get("x", 0)))
    top = int(box.get("top", match.get("y", 0)))
    bottom = int(box.get("bottom", match.get("y", 0)))
    center_x = int(match.get("x", (left + right) / 2))
    width, height = _trading_house_size()
    image_size = (width, height)
    results_left, results_top, results_right, results_bottom = _resolve_trading_roi_bounds(TRADING_HOUSE_RESULTS_ROI)
    pad_x = _scale_x(image_size, 40)
    pad_y = _scale_y(image_size, 40)
    body_x = max(results_left + pad_x, min(center_x, results_right - pad_x))
    body_y = bottom + _scale_y(image_size, 110)
    if body_y < top + _scale_y(image_size, 60):
        body_y = top + _scale_y(image_size, 80)
    body_y = max(results_top + pad_y, min(body_y, results_bottom - pad_y))
    return body_x, body_y


def _read_ocr_text_from_roi(image: Image.Image, roi: Tuple[int, int, int, int]) -> Dict:
    left, top, width, height = roi
    crop = image.crop((left, top, left + width, top + height))
    try:
        ocr = read_rapidocr_items(crop)
    except Exception as exc:
        return {"success": False, "reason": "rapidocr_error", "error": str(exc), "text": None, "items": []}
    texts = [item.get("text") for item in ocr.get("items", []) if item.get("text")]
    joined = " ".join(texts).strip() or None
    return {
        "success": bool(joined),
        "text": joined,
        "items": ocr.get("items", []),
        "roi": {"left": left, "top": top, "right": left + width, "bottom": top + height},
    }


def read_market_detail_state() -> Dict:
    path = take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(path)
    title = _read_ocr_text_from_roi(image, _resolve_trading_roi(TRADING_HOUSE_SELECTED_DETAIL_TITLE_ROI, image))
    lowest = _read_ocr_text_from_roi(image, _resolve_trading_roi(TRADING_HOUSE_LOWEST_PRICE_ROI, image))
    quantity = _read_ocr_text_from_roi(image, _resolve_trading_roi(TRADING_HOUSE_QUANTITY_ROI, image))
    total_price = _read_ocr_text_from_roi(image, _resolve_trading_roi(TRADING_HOUSE_TOTAL_PRICE_ROI, image))
    current_quantity, max_quantity = _extract_quantity_pair(quantity.get("text"))
    return _result(
        "read_market_detail_state",
        success=bool(title.get("text") or lowest.get("text") or quantity.get("text")),
        itemTitle=title.get("text"),
        lowestPriceText=lowest.get("text"),
        lowestPrice=_extract_first_int(lowest.get("text")),
        quantityText=quantity.get("text"),
        currentQuantity=current_quantity,
        maxQuantity=max_quantity,
        totalPriceText=total_price.get("text"),
        totalPrice=_extract_last_int(total_price.get("text")),
        screenshotPath=path,
    )


def _resolve_sale_roi(roi: Tuple[float, float, float, float], image: Image.Image) -> Tuple[int, int, int, int]:
    # The listing modal is centered; 16:10 adds vertical margin around its 16:9 layout.
    content_height = image.width * TRADING_HOUSE_BASE_SIZE[1] / TRADING_HOUSE_BASE_SIZE[0]
    return (round(image.width * roi[0]), round((image.height - content_height) / 2 + content_height * roi[1]),
            round(image.width * roi[2]), round(content_height * roi[3]))


def read_market_sale_detail_state() -> Dict:
    path = take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(path)
    # One fresh screenshot and one OCR pass for all fields. Black gutters keep
    # text from adjacent fields separate; no quote is reused across screenshots.
    rois = (TRADING_HOUSE_SELL_TITLE_ROI, TRADING_HOUSE_SELL_LOWEST_PRICE_ROI,
            TRADING_HOUSE_SELL_QUANTITY_ROI, TRADING_HOUSE_SELL_SLOT_ROI,
            TRADING_HOUSE_SELL_EXPECTED_INCOME_ROI, (.185, .20, .19, .075))
    crops = []
    for roi in rois:
        x, y, width, height = _resolve_sale_roi(roi, image)
        crops.append(image.crop((x, y, x + width, y + height)))
    strip = Image.new("RGB", (max(c.width for c in crops) + 32, sum(c.height + 32 for c in crops)))
    ranges = []
    top = 16
    for crop in crops:
        strip.paste(crop, (16, top))
        ranges.append((top, top + crop.height))
        top += crop.height + 32
    items = read_rapidocr_items(strip)["items"]
    fields = [{"text": " ".join(item["text"] for item in items if start <= item["box"]["y"] < end) or None}
              for start, end in ranges]
    title, lowest, quantity, slots, expected_income, header = fields
    current_quantity, max_quantity = _extract_quantity_pair(quantity.get("text"))
    used_slots, max_slots = _extract_quantity_pair(slots.get("text"))
    single_item = False
    if (title.get("text") or "").strip() in ("QJB201轻机枪", "M14射手步枪") and current_quantity is None:
        # These non-stackable weapons have no quantity control. The permanent
        # modal heading remains after the transient one-slot banner disappears.
        if "上架物品" in (header.get("text") or ""):
            single_item = True
            current_quantity = max_quantity = used_slots = 1
    header_text = header.get("text")
    modal_open = bool(
        "上架物品" in (header_text or "")
        or lowest.get("text")
        or quantity.get("text")
        or slots.get("text")
    )
    return _result(
        "read_market_sale_detail_state",
        success=bool(title.get("text") or quantity.get("text") or slots.get("text")),
        headerText=header_text,
        modalOpen=modal_open,
        itemTitle=title.get("text"),
        lowestPriceText=lowest.get("text"),
        lowestPrice=_extract_last_int(lowest.get("text")),
        quantityText=quantity.get("text"),
        currentQuantity=current_quantity,
        maxQuantity=max_quantity,
        sellSlotsText=slots.get("text"),
        usedSlots=used_slots,
        maxSlots=max_slots,
        singleItem=single_item,
        expectedIncomeText=expected_income.get("text"),
        expectedIncome=_extract_last_int(expected_income.get("text")),
        screenshotPath=path,
    )


def read_market_sale_overview_state() -> Dict:
    path = take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(path)
    texts = _ocr_texts(image)
    joined = "\n".join(texts)
    listing_count = _extract_quantity_pair(joined)
    return _result(
        "read_market_sale_overview_state",
        success=bool(texts),
        listingCountText=joined,
        usedSlots=listing_count[0],
        maxSlots=listing_count[1],
        hasListingControls=("鏌ョ湅" in joined or "查看" in joined) and ("涓嬫灦" in joined or "下架" in joined),
        ocrTexts=texts,
        screenshotPath=path,
    )


def _click_client_point(point: Tuple[int, int], background: bool = False) -> bool:
    return click(point[0], point[1], WINDOW_TITLE, background=background)


def _click_client_point_pyautogui(point: Tuple[int, int]) -> bool:
    # Retain the legacy call site while using tagged, permission-checked input.
    return _click_client_point(point)


def _click_market_point(point: Tuple[float, float], image: Image.Image, background: bool = False) -> Dict:
    client_point = _resolve_trading_point(point, image)
    clicked = False
    method = "foreground_pyautogui"
    if not background:
        clicked = _click_client_point_pyautogui(client_point)
    if not clicked:
        method = "standard_click"
        clicked = _click_client_point(client_point, background=background)
    return _result(
        "click_market_point",
        success=clicked,
        method=method,
        x=client_point[0],
        y=client_point[1],
    )


def _detect_market_sell_button(image: Image.Image) -> Optional[Dict]:
    left, top, width, height = _resolve_trading_roi(TRADING_HOUSE_SELL_BUTTON_SEARCH_ROI, image)
    crop = np.array(image.crop((left, top, left + width, top + height)).convert("RGB"))
    hsv = cv2.cvtColor(crop, cv2.COLOR_RGB2HSV)
    mask = cv2.inRange(hsv, FORCED_OFFLINE_GREEN_BUTTON_HSV_MIN, FORCED_OFFLINE_GREEN_BUTTON_HSV_MAX)
    num_labels, _labels, stats, centroids = cv2.connectedComponentsWithStats(mask)
    best = None
    for idx in range(1, num_labels):
        x, y, w, h, area = stats[idx]
        if area < 2500:
            continue
        if w < 180 or h < 50:
            continue
        score = area
        if best is None or score > best["score"]:
            best = {
                "x": int(left + centroids[idx][0]),
                "y": int(top + centroids[idx][1]),
                "width": int(w),
                "height": int(h),
                "area": int(area),
                "score": int(score),
                "roi": {"left": left, "top": top, "right": left + width, "bottom": top + height},
                "box": {
                    "left": int(left + x),
                    "top": int(top + y),
                    "right": int(left + x + w),
                    "bottom": int(top + y + h),
                },
            }
    return best


def set_market_purchase_quantity(target_quantity: int, background: bool = False) -> Dict:
    steps = []
    if target_quantity <= 0:
        return _result("set_market_purchase_quantity", success=False, reason="invalid_target_quantity", targetQuantity=target_quantity, steps=steps)

    state = read_market_detail_state()
    steps.append(state)
    current = state.get("currentQuantity")
    maximum = state.get("maxQuantity") or 200
    if current is None:
        return _result("set_market_purchase_quantity", success=False, reason="quantity_read_failed", targetQuantity=target_quantity, steps=steps, screenshotPath=state.get("screenshotPath"))

    target = min(target_quantity, maximum)
    if current != target:
        start_x, end_x = TRADING_HOUSE_TRACK_RANGE
        ratio = (target - 1) / max(1, maximum - 1)
        width, height = _trading_house_size()
        track_x = int(round(width * (start_x + (end_x - start_x) * ratio)))
        track_y = int(round(height * TRADING_HOUSE_TRACK_Y))
        clicked_track = _click_client_point((track_x, track_y), background=background)
        steps.append(_result("click_market_quantity_track", success=clicked_track, x=track_x, y=track_y, targetQuantity=target))
        time.sleep(0.5)
        state = read_market_detail_state()
        steps.append(state)
        current = state.get("currentQuantity")

    if current is None:
        return _result("set_market_purchase_quantity", success=False, reason="quantity_read_failed_after_track", targetQuantity=target, steps=steps, screenshotPath=state.get("screenshotPath"))

    delta = target - current
    if delta != 0:
        button = _resolve_trading_point(TRADING_HOUSE_PLUS_BUTTON if delta > 0 else TRADING_HOUSE_MINUS_BUTTON)
        action = "click_market_quantity_plus" if delta > 0 else "click_market_quantity_minus"
        for index in range(abs(delta)):
            _click_client_point(button, background=background)
            time.sleep(0.04)
        time.sleep(0.4)
        state = read_market_detail_state()
        steps.append(_result(action, clicks=abs(delta), x=button[0], y=button[1]))
        steps.append(state)
        current = state.get("currentQuantity")

    return _result(
        "set_market_purchase_quantity",
        success=current == target,
        targetQuantity=target,
        finalQuantity=current,
        maxQuantity=maximum,
        totalPrice=state.get("totalPrice"),
        steps=steps,
        screenshotPath=state.get("screenshotPath"),
    )


def buy_market_item(item_name: str, quantity: int, background: bool = False) -> Dict:
    steps = []
    select = click_market_item_by_name(item_name, background=background)
    steps.append(select)
    if not select.get("clicked"):
        return _result("buy_market_item", success=False, reason="market_item_not_selected", itemName=item_name, targetQuantity=quantity, steps=steps, screenshotPath=select.get("afterScreenshotPath") or select.get("screenshotPath"))

    set_quantity = set_market_purchase_quantity(quantity, background=background)
    steps.append(set_quantity)
    if not set_quantity.get("success"):
        return _result("buy_market_item", success=False, reason="market_quantity_not_set", itemName=item_name, targetQuantity=quantity, steps=steps, screenshotPath=set_quantity.get("screenshotPath"))

    buy_button = _resolve_trading_point(TRADING_HOUSE_BUY_BUTTON)
    clicked = _click_client_point(buy_button, background=background)
    time.sleep(1.0)
    after_path = take_screenshot(WINDOW_TITLE)
    after_image = _load_screenshot(after_path)
    banner = _read_ocr_text_from_roi(after_image, _resolve_trading_roi(TRADING_HOUSE_BANNER_ROI, after_image))
    success = "购买成功" in (banner.get("text") or "")
    steps.append(_result("click_market_buy_button", success=clicked, x=buy_button[0], y=buy_button[1]))
    steps.append(_result("read_market_buy_banner", success=success, text=banner.get("text")))
    exit_path = None
    if success:
        press_key("esc")
        time.sleep(0.6)
        exit_path = take_screenshot(WINDOW_TITLE)
        steps.append(_result("exit_market_purchase_detail", success=True, key="esc", screenshotPath=exit_path))
    return _result(
        "buy_market_item",
        success=success,
        itemName=item_name,
        targetQuantity=quantity,
        finalQuantity=set_quantity.get("finalQuantity"),
        totalPrice=set_quantity.get("totalPrice"),
        bannerText=banner.get("text"),
        steps=steps,
        screenshotPath=exit_path or after_path,
        detailScreenshotPath=after_path,
    )


def buy_market_item_quantity(item_name: str, quantity: int, background: bool = False) -> Dict:
    if quantity <= 0:
        return _result(
            "buy_market_item_quantity",
            success=False,
            reason="invalid_target_quantity",
            itemName=item_name,
            targetQuantity=quantity,
            completedQuantity=0,
            batches=[],
        )

    steps = []
    select = click_market_item_by_name(item_name, background=background)
    steps.append(select)
    if not select.get("clicked"):
        return _result(
            "buy_market_item_quantity",
            success=False,
            reason="market_item_not_selected",
            itemName=item_name,
            targetQuantity=quantity,
            completedQuantity=0,
            batches=[],
            steps=steps,
            screenshotPath=select.get("afterScreenshotPath") or select.get("screenshotPath"),
        )

    detail_state = read_market_detail_state()
    steps.append(detail_state)
    batch_limit = detail_state.get("maxQuantity") or 200
    if batch_limit <= 0:
        batch_limit = 200

    remaining = quantity
    completed = 0
    total_price = 0
    batches = []
    latest_screenshot = detail_state.get("screenshotPath")

    while remaining > 0:
        batch_quantity = min(remaining, batch_limit)
        batch_steps = []
        set_quantity = set_market_purchase_quantity(batch_quantity, background=background)
        batch_steps.append(set_quantity)
        if not set_quantity.get("success"):
            batches.append(
                {
                    "quantity": batch_quantity,
                    "success": False,
                    "reason": "market_quantity_not_set",
                    "steps": batch_steps,
                    "screenshotPath": set_quantity.get("screenshotPath"),
                }
            )
            latest_screenshot = set_quantity.get("screenshotPath") or latest_screenshot
            return _result(
                "buy_market_item_quantity",
                success=False,
                reason="market_quantity_not_set",
                itemName=item_name,
                targetQuantity=quantity,
                completedQuantity=completed,
                remainingQuantity=remaining,
                batchLimit=batch_limit,
                totalPrice=total_price,
                batches=batches,
                steps=steps,
                screenshotPath=latest_screenshot,
            )

        buy_button = _resolve_trading_point(TRADING_HOUSE_BUY_BUTTON)
        clicked = _click_client_point(buy_button, background=background)
        time.sleep(1.0)
        after_path = take_screenshot(WINDOW_TITLE)
        after_image = _load_screenshot(after_path)
        banner = _read_ocr_text_from_roi(after_image, _resolve_trading_roi(TRADING_HOUSE_BANNER_ROI, after_image))
        banner_text = banner.get("text") or ""
        success = ("购买成功" in banner_text) or ("璐拱鎴愬姛" in banner_text)
        batch_steps.append(_result("click_market_buy_button", success=clicked, x=buy_button[0], y=buy_button[1]))
        batch_steps.append(_result("read_market_buy_banner", success=success, text=banner.get("text")))

        batch_total_price = set_quantity.get("totalPrice") or 0
        batches.append(
            {
                "quantity": batch_quantity,
                "success": success,
                "totalPrice": batch_total_price,
                "bannerText": banner.get("text"),
                "steps": batch_steps,
                "screenshotPath": after_path,
            }
        )
        latest_screenshot = after_path

        if not success:
            return _result(
                "buy_market_item_quantity",
                success=False,
                reason="market_buy_not_confirmed",
                itemName=item_name,
                targetQuantity=quantity,
                completedQuantity=completed,
                remainingQuantity=remaining,
                batchLimit=batch_limit,
                totalPrice=total_price,
                batches=batches,
                steps=steps,
                screenshotPath=latest_screenshot,
            )

        completed += batch_quantity
        remaining -= batch_quantity
        total_price += batch_total_price

    exit_path = None
    press_key("esc")
    time.sleep(0.6)
    exit_path = take_screenshot(WINDOW_TITLE)
    steps.append(_result("exit_market_purchase_detail", success=True, key="esc", screenshotPath=exit_path))
    summary = _result(
        "buy_market_item_quantity",
        success=True,
        itemName=item_name,
        targetQuantity=quantity,
        completedQuantity=completed,
        remainingQuantity=remaining,
        batchLimit=batch_limit,
        totalPrice=total_price,
        batches=batches,
        steps=steps,
        screenshotPath=exit_path or latest_screenshot,
        detailScreenshotPath=latest_screenshot,
    )
    record_purchase(summary)
    return summary


def sell_market_selected_item(item_name: Optional[str] = None, background: bool = False,
                              expected_quote: Optional[Dict] = None, button_text: Optional[str] = None) -> Dict:
    steps = []
    before = read_market_sale_detail_state()
    steps.append(before)
    if not before.get("success"):
        return _result(
            "sell_market_selected_item",
            success=False,
            reason="sell_detail_read_failed",
            steps=steps,
            screenshotPath=before.get("screenshotPath"),
        )
    if before.get("currentQuantity") is None or before.get("maxQuantity") is None:
        return _result(
            "sell_market_selected_item",
            success=False,
            reason="not_on_sale_detail_page",
            itemName=item_name,
            steps=steps,
            screenshotPath=before.get("screenshotPath"),
        )
    if item_name and not _market_sale_detail_matches_item(before, item_name):
        return _result(
            "sell_market_selected_item",
            success=False,
            reason="sale_detail_item_mismatch",
            itemName=item_name,
            itemTitle=before.get("itemTitle"),
            steps=steps,
            screenshotPath=before.get("screenshotPath"),
        )

    before_image = _load_screenshot(before.get("screenshotPath"))
    if expected_quote is not None:
        if before.get("singleItem") and expected_quote.get("singleItem"):
            # This weapon modal only shows required slots. Available slots were
            # read from the overview immediately before selecting this weapon.
            slot_evidence = expected_quote["slotOverview"]
            before["maxSlots"] = slot_evidence["maxSlots"] - slot_evidence["usedSlots"]
            before["slotOverview"] = slot_evidence
        fields = ("itemTitle", "currentQuantity", "maxQuantity", "expectedIncome", "usedSlots", "maxSlots")
        if any(before.get(key) != expected_quote.get(key) for key in fields):
            return _result("sell_market_selected_item", success=False, reason="sale_quote_changed", steps=steps)
    if button_text is not None:
        items = read_rapidocr_items(before_image)["items"]
        buttons = [item for item in items if item["text"].strip() == button_text]
        if len(buttons) != 1:
            return _result("sell_market_selected_item", success=False, reason="sale_button_not_unique", steps=steps)
        box = buttons[0]["box"]
        detected_sell_button = {"x": int(box["x"]), "y": int(box["y"]), "text": button_text}
    else:
        detected_sell_button = _detect_market_sell_button(before_image)
    sell_button = (
        (detected_sell_button["x"], detected_sell_button["y"])
        if detected_sell_button
        else _resolve_trading_point(TRADING_HOUSE_SELL_BUTTON, before_image)
    )
    clicked = False
    click_method = "foreground_pyautogui_detected" if detected_sell_button else "foreground_pyautogui_fallback"
    if expected_quote is not None:
        # A verified listing gets one input attempt; do not repeat an ambiguous click.
        click_method = "verified_standard_click"
        clicked = _click_client_point(sell_button, background=background)
    elif not background:
        clicked = _click_client_point_pyautogui(sell_button)
    if expected_quote is None and not clicked:
        click_method = "standard_click_detected" if detected_sell_button else "standard_click_fallback"
        clicked = _click_client_point(sell_button, background=background)
    steps.append(
        _result(
            "click_market_sell_button",
            success=clicked,
            method=click_method,
            x=sell_button[0],
            y=sell_button[1],
            detectedButton=detected_sell_button,
        )
    )
    time.sleep(1.2)

    after = read_market_sale_overview_state()
    steps.append(after)

    before_title = before.get("itemTitle") or ""
    after_text = after.get("listingCountText") or ""
    announcement = _normalize_sale_item_text(before_title) + "已成功上架"
    # Another listing can sell during this click, leaving the slot count unchanged.
    # Accept a newly appeared, item-specific success notice; never a stale notice.
    success_notice = (clicked and button_text is not None
        and any(_normalize_market_item_text(text).startswith(announcement) for text in after.get("ocrTexts", []))
        and not any(_normalize_market_item_text(item["text"]).startswith(announcement) for item in items))
    item_visible = bool(before_title and _normalize_sale_item_text(before_title) in _normalize_market_item_text(after_text))
    overview_confirmed = (
        clicked
        and item_visible
        and bool(after.get("hasListingControls"))
    )
    if expected_quote is not None:
        # Detail: required / available. Overview: occupied / total.
        slots_readable = all(type(value) is int for value in (
            before.get("usedSlots"), before.get("maxSlots"), after.get("usedSlots"), after.get("maxSlots")))
        overview_confirmed = (overview_confirmed and slots_readable
            and after["maxSlots"] - after["usedSlots"] == before["maxSlots"] - before["usedSlots"])
    before_quantity = before.get("currentQuantity")
    before_max_quantity = before.get("maxQuantity")
    after_detail = {}
    if not (success_notice or overview_confirmed):
        after_detail = read_market_sale_detail_state()
        steps.append(after_detail)
    after_max_quantity = after_detail.get("maxQuantity")
    inventory_decreased = (
        clicked
        and _market_sale_detail_matches_item(after_detail, before_title)
        and isinstance(before_quantity, int)
        and before_quantity > 0
        and isinstance(before_max_quantity, int)
        and isinstance(after_max_quantity, int)
        and after_max_quantity <= before_max_quantity - before_quantity
    )
    success = success_notice or overview_confirmed or inventory_decreased
    reason = None if success else "sell_not_confirmed_by_listing_overview"

    return _result(
        "sell_market_selected_item",
        success=success,
        reason=reason,
        confirmationMethod="success_notice" if success_notice else ("overview" if overview_confirmed else ("inventory_decreased" if inventory_decreased else None)),
        itemTitle=before_title,
        itemVisibleInOverview=item_visible,
        hasListingControls=after.get("hasListingControls"),
        beforeUsedSlots=before.get("usedSlots"),
        afterUsedSlots=after.get("usedSlots"),
        beforeQuantity=before_quantity,
        beforeMaxQuantity=before_max_quantity,
        afterMaxQuantity=after_max_quantity,
        steps=steps,
        screenshotPath=after_detail.get("screenshotPath") or after.get("screenshotPath") or before.get("screenshotPath"),
        detailScreenshotPath=after_detail.get("screenshotPath") or after.get("screenshotPath"),
    )


def sell_market_selected_equipment_item(item_name: str, background: bool = False) -> Dict:
    steps = []
    detail = read_market_sale_detail_state()
    steps.append(detail)
    if not _market_sale_detail_matches_item(detail, item_name):
        return _result(
            "sell_market_selected_equipment_item",
            success=False,
            reason="sale_detail_item_mismatch",
            itemName=item_name,
            itemTitle=detail.get("itemTitle"),
            steps=steps,
            screenshotPath=detail.get("screenshotPath"),
        )

    detail_image = _load_screenshot(detail.get("screenshotPath"))
    click_sell = _click_market_point(MARKET_ITEM_DETAIL_SELL_BUTTON, detail_image, background=background)
    click_sell["stage"] = "item_detail_sell"
    steps.append(click_sell)
    if not click_sell.get("success"):
        return _result(
            "sell_market_selected_equipment_item",
            success=False,
            reason="item_detail_sell_click_failed",
            itemName=item_name,
            itemTitle=detail.get("itemTitle"),
            steps=steps,
            screenshotPath=detail.get("screenshotPath"),
        )

    time.sleep(0.8)
    choice_path = take_screenshot(WINDOW_TITLE)
    choice_image = _load_screenshot(choice_path)
    choice_text, choice_texts = _ocr_joined_text(choice_image)
    steps.append(
        _result(
            "read_market_sale_choice_page",
            success=bool(choice_texts),
            itemName=item_name,
            itemMatched=_market_item_text_matches(item_name, choice_text),
            ocrTexts=choice_texts,
            screenshotPath=choice_path,
        )
    )

    click_choice = _click_market_point(MARKET_SALE_CHOICE_LIST_BUTTON, choice_image, background=background)
    click_choice["stage"] = "sale_choice_listing"
    steps.append(click_choice)
    if not click_choice.get("success"):
        return _result(
            "sell_market_selected_equipment_item",
            success=False,
            reason="sale_choice_listing_click_failed",
            itemName=item_name,
            itemTitle=detail.get("itemTitle"),
            steps=steps,
            screenshotPath=choice_path,
        )

    time.sleep(1.0)
    confirm_detail = read_market_sale_detail_state()
    steps.append(confirm_detail)
    confirm_path = confirm_detail.get("screenshotPath")
    confirm_image = _load_screenshot(confirm_path)
    click_confirm = _click_market_point(MARKET_LISTING_CONFIRM_BUTTON, confirm_image, background=background)
    click_confirm["stage"] = "listing_confirm"
    steps.append(click_confirm)
    if not click_confirm.get("success"):
        return _result(
            "sell_market_selected_equipment_item",
            success=False,
            reason="listing_confirm_click_failed",
            itemName=item_name,
            itemTitle=detail.get("itemTitle"),
            expectedIncome=confirm_detail.get("expectedIncome"),
            steps=steps,
            screenshotPath=confirm_path,
        )

    time.sleep(1.2)
    final_path = take_screenshot(WINDOW_TITLE)
    final_image = _load_screenshot(final_path)
    final_text, final_texts = _ocr_joined_text(final_image)
    success_banner = _ocr_text_has_any(final_text, MARKET_LISTING_SUCCESS_MARKERS)
    item_confirmed = _market_item_text_matches(item_name, final_text) or _market_item_text_matches(detail.get("itemTitle") or "", final_text)
    success = success_banner and item_confirmed
    steps.append(
        _result(
            "read_market_listing_result",
            success=success,
            successBanner=success_banner,
            itemConfirmed=item_confirmed,
            ocrTexts=final_texts,
            screenshotPath=final_path,
        )
    )

    return _result(
        "sell_market_selected_equipment_item",
        success=success,
        reason=None if success else "listing_success_banner_not_confirmed",
        confirmationMethod="success_banner_ocr" if success else None,
        itemName=item_name,
        itemTitle=detail.get("itemTitle"),
        lowestPrice=confirm_detail.get("lowestPrice"),
        expectedIncome=confirm_detail.get("expectedIncome"),
        steps=steps,
        screenshotPath=final_path,
        detailScreenshotPath=confirm_path,
    )


def sell_market_item(item_name: str, background: bool = False) -> Dict:
    steps = []
    current_detail = read_market_sale_detail_state()
    steps.append(current_detail)
    sale_detail = current_detail
    if not _market_sale_detail_matches_item(sale_detail, item_name):
        select = click_market_item_by_name(item_name, background=background)
        steps.append(select)
        if not select.get("clicked"):
            return _result(
                "sell_market_item",
                success=False,
                reason="market_item_not_selected",
                itemName=item_name,
                steps=steps,
                screenshotPath=select.get("afterScreenshotPath") or select.get("screenshotPath"),
            )
        sale_detail = read_market_sale_detail_state()
        steps.append(sale_detail)
        if not _market_sale_detail_matches_item(sale_detail, item_name):
            return _result(
                "sell_market_item",
                success=False,
                reason="sale_detail_item_not_confirmed",
                itemName=item_name,
                selectedItemTitle=sale_detail.get("itemTitle"),
                steps=steps,
                screenshotPath=sale_detail.get("screenshotPath") or select.get("afterScreenshotPath") or select.get("screenshotPath"),
            )

    if sale_detail.get("currentQuantity") is not None and sale_detail.get("maxQuantity") is not None:
        sale = sell_market_selected_item(item_name=item_name, background=background)
    else:
        sale = sell_market_selected_equipment_item(item_name=item_name, background=background)
    steps.append(sale)
    return _result(
        "sell_market_item",
        success=bool(sale.get("success")),
        reason=sale.get("reason"),
        itemName=item_name,
        confirmationMethod=sale.get("confirmationMethod"),
        itemTitle=sale.get("itemTitle"),
        lowestPrice=sale.get("lowestPrice"),
        expectedIncome=sale.get("expectedIncome"),
        usedSlotsBefore=sale.get("beforeUsedSlots"),
        usedSlotsAfter=sale.get("afterUsedSlots"),
        steps=steps,
        screenshotPath=sale.get("screenshotPath"),
    )


def click_market_item_by_name(target_name: str, background: bool = False) -> Dict:
    ensure_list = _ensure_market_results_list(background=background)
    steps = [ensure_list]
    if not ensure_list.get("success"):
        return _result(
            "click_market_item_by_name",
            itemName=target_name,
            found=False,
            reason="market_results_not_visible",
            steps=steps,
            screenshotPath=ensure_list.get("screenshotPath"),
        )

    path = take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(path)
    search = _find_market_item_candidates(target_name, image)
    candidates = search.get("candidates", [])
    if not candidates:
        return _result(
            "click_market_item_by_name",
            itemName=target_name,
            found=False,
            reason=search.get("reason", "market_item_not_found"),
            steps=steps,
            roi=search.get("roi"),
            ocrTexts=search.get("ocrTexts", []),
            screenshotPath=path,
        )

    target = candidates[0]
    click_x, click_y = _market_listing_click_point(target)
    clicked = click(click_x, click_y, WINDOW_TITLE, background=background)
    time.sleep(0.4)
    after_path = take_screenshot(WINDOW_TITLE)
    after_image = _load_screenshot(after_path)
    verification = _verify_market_selection(target_name, after_image, target.get("box") or {})
    return _result(
        "click_market_item_by_name",
        itemName=target_name,
        found=True,
        clicked=clicked,
        selectedMatch=target,
        clickPoint={"x": click_x, "y": click_y},
        candidates=candidates[:5],
        verification=verification,
        verified=verification.get("verified", False),
        steps=steps,
        screenshotPath=path,
        afterScreenshotPath=after_path,
    )


def redeem_department_item(
    department_name: str,
    item_name: str,
    times: int = 1,
    background: bool = False,
) -> Dict:
    if times <= 0:
        return _result(
            "redeem_department_item",
            success=False,
            departmentName=department_name,
            itemName=item_name,
            requestedTimes=times,
            reason="invalid_times",
        )

    navigation = []
    quartermaster = detect_text_by_ocr("军需处")
    if quartermaster.get("found"):
        action = click_text_by_ocr("军需处", background=background)
        navigation.append(action)
        if not action.get("clicked"):
            return _result(
                "redeem_department_item",
                success=False,
                departmentName=department_name,
                itemName=item_name,
                requestedTimes=times,
                completedTimes=0,
                reason="navigation_failed",
                failedLabel="军需处",
                navigation=navigation,
            )
        time.sleep(0.8)

    for label in (department_name, item_name):
        action = click_text_by_ocr(label, background=background)
        navigation.append(action)
        if not action.get("clicked"):
            return _result(
                "redeem_department_item",
                success=False,
                departmentName=department_name,
                itemName=item_name,
                requestedTimes=times,
                completedTimes=0,
                reason="navigation_failed",
                failedLabel=label,
                navigation=navigation,
            )
        time.sleep(0.8)

    rounds = []
    completed_times = 0
    total_cost = 0
    for round_index in range(1, times + 1):
        sold_out = detect_text_by_ocr("已售")
        if sold_out.get("found"):
            rounds.append(
                {
                    "round": round_index,
                    "success": False,
                    "reason": "sold_out",
                    "soldOut": sold_out,
                }
            )
            break

        round_result = {"round": round_index}
        fill = detect_text_by_ocr("一键补齐")
        round_result["fillAvailable"] = fill
        if fill.get("found"):
            fill_click = click_text_by_ocr("一键补齐", background=background)
            round_result["fillClick"] = fill_click
            if not fill_click.get("clicked"):
                round_result.update(success=False, reason="fill_click_failed")
                rounds.append(round_result)
                break
            time.sleep(0.8)

            cost_read = read_screen_metric("fill_confirm_cost")
            cost_read["action"] = "read_fill_confirm_cost_for_redemption"
            round_result["fillConfirmCost"] = cost_read
            if cost_read.get("success") and cost_read.get("value") is not None:
                round_result["estimatedCost"] = cost_read.get("value")
                total_cost += cost_read.get("value")

            fill_confirm = click_fill_confirm(background=background)
            round_result["fillConfirm"] = fill_confirm
            if not fill_confirm.get("clicked"):
                round_result.update(success=False, reason="fill_confirm_not_found")
                rounds.append(round_result)
                break
            time.sleep(0.8)

        exchange_click = click_text_by_ocr("兑换", background=background)
        round_result["exchangeClick"] = exchange_click
        if not exchange_click.get("clicked"):
            round_result.update(success=False, reason="exchange_button_not_found")
            rounds.append(round_result)
            break
        time.sleep(0.8)

        confirm_click = click_text_by_ocr("确认", background=background)
        round_result["confirmClick"] = confirm_click
        if not confirm_click.get("clicked"):
            round_result.update(success=False, reason="exchange_confirm_not_found")
            rounds.append(round_result)
            break

        completed_times += 1
        round_result.update(success=True)
        rounds.append(round_result)
        time.sleep(1.0)

    final_path = take_screenshot(WINDOW_TITLE)
    summary = _result(
        "redeem_department_item",
        success=completed_times == times,
        departmentName=department_name,
        itemName=item_name,
        requestedTimes=times,
        completedTimes=completed_times,
        totalCost=total_cost,
        navigation=navigation,
        rounds=rounds,
        screenshotPath=final_path,
    )
    record_redemption(summary)
    return summary


def _production_item_list_scroll_point(image: Image.Image) -> Tuple[int, int]:
    region_left, region_top, region_width, region_height = PRODUCTION_ITEM_LIST_SCROLL_REGION
    return (
        int(round(image.width * (region_left + region_width * 0.5))),
        int(round(image.height * (region_top + region_height * 0.55))),
    )


def _ocr_visible_text_signature(items: List[Dict]) -> str:
    texts = []
    for item in items:
        text = _normalize_ocr_match_text(item.get("text") or "")
        if text:
            texts.append(text)
    return "|".join(texts)


def _find_ocr_item_candidate(items: List[Dict], query: str) -> List[Dict]:
    candidates = []
    for item in items:
        text = item.get("text") or ""
        normalized = _normalize_ocr_match_text(text)
        if normalized == query:
            box = item.get("box") or {}
            x = box.get("x")
            y = box.get("y")
            if x is None or y is None:
                continue
            candidates.append({"text": text, "x": x, "y": y, "score": item.get("score"), "box": box})
    return candidates


def click_item_by_ocr_text(
    item_name: str,
    background: bool = False,
    max_scrolls: int = 64,
    scroll_delta: int = -600,
    recipe_scan: Optional[Dict] = None,
) -> Dict:
    from scripts.round_runtime import count, require_transaction

    require_transaction()
    path = take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(path)
    query = _normalize_ocr_match_text(item_name)
    if not query:
        return _result("click_item_by_ocr_text", itemName=item_name, found=False, reason="empty_query", screenshotPath=path)

    attempts = []
    last_path = path
    last_ocr_texts = []
    scan = recipe_scan if recipe_scan is not None else {}
    matches = scan.setdefault('matches', {})
    known = matches.get(query)
    if scan.get('complete') and known is None:
        return _result('click_item_by_ocr_text', itemName=item_name, found=False,
                       reason='recipe_not_found', bottomDetected=True, attempts=[], screenshotPath=path)
    first_page = known['page'] if known else max(0, scan.get('scannedThrough', -1))
    scroll_x, scroll_y = _production_item_list_scroll_point(image)
    if 'page' not in scan or first_page < scan['page']:
        require_transaction()
        if not scroll(scroll_x, scroll_y, WINDOW_TITLE, wheel_delta=12000, background=background):
            raise RuntimeError('无法定位配方列表起点')
        scan['page'] = 0
        time.sleep(.3)
    while scan['page'] < first_page:
        require_transaction()
        if not scroll(scroll_x, scroll_y, WINDOW_TITLE, wheel_delta=scroll_delta, background=background):
            raise RuntimeError('无法定位已识别配方页')
        scan['page'] += 1
        time.sleep(.15)
    last_path = take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(last_path)

    for attempt in range(first_page, max_scrolls + 1):
        require_transaction()
        count('recipePages')
        # Preserve the frame origin; filter out headers, icon counts and detail
        # text before matching or deciding that scrolling reached the bottom.
        ocr = read_rapidocr_items(image.crop((0, 0, int(image.width * .35), image.height)))
        require_transaction()
        station_level = scan.get('stationLevel')
        locked_y = image.height
        if 'workbenchAccount' not in scan and station_level in (1, 2):
            for label in ocr.get('items', []):
                lock_match = re.search(r'Lv\.?\s*([123])\s*解锁', label['text'], re.I)
                if lock_match and int(lock_match.group(1)) > station_level:
                    locked_y = min(locked_y, label['box']['y'])
        items = sorted([item for item in ocr.get('items', [])
                        if image.width * .095 <= item['box']['x'] < image.width * .28
                        and image.height * .15 <= item['box']['y'] < min(image.height * .91, locked_y)
                        and _normalize_ocr_match_text(item['text'])],
                       key=lambda item: item['box']['y'])
        for item in items:
            matches.setdefault(_normalize_ocr_match_text(item['text']),
                               {'page': attempt, 'x': item['box']['x'], 'y': item['box']['y'],
                                'text': item['text']})
        last_ocr_texts = [item.get("text") for item in items]
        signature = _ocr_visible_text_signature(items)
        positions = [item['box']['y'] for item in items]
        previous_positions = scan.get('rowPositions', [])
        if (attempt > scan.get('scannedThrough', -1) and signature
                and signature == scan.get('signature')
                and len(positions) == len(previous_positions)
                and all(abs(y - old) <= 3 for y, old in zip(positions, previous_positions))):
            scan['complete'] = True
        if attempt >= scan.get('scannedThrough', -1):
            scan.update(scannedThrough=attempt, signature=signature, rowPositions=positions)
        candidates = _find_ocr_item_candidate(items, query)
        if 'workbenchAccount' not in scan and locked_y < image.height and not candidates:
            scan['complete'] = True
        if 'workbenchAccount' in scan:
            labels = ocr['items']
            ids = set().union(*(_record_cnuids(i['text']) for i in labels if i['box']['y'] < image.height * .08))
            if ids != {scan['workbenchAccount']} or not any(i['text'] == '全部类型' for i in labels):
                raise UnsafeNavigation('workbench_list_unverified')
            if attempt == 0 and not any(i['text'] == '已解锁' for i in labels):
                raise UnsafeNavigation('workbench_unlocked_header_missing')
            locked = min((i['box']['y'] for i in labels if re.search(r'Lv\.?\s*[23]\s*解锁', i['text'], re.I)),
                         default=image.height)
            if candidates:
                if len(candidates) != 1 or candidates[0]['text'] != item_name or candidates[0]['y'] >= locked:
                    raise UnsafeNavigation('workbench_name_or_level_unverified')
            elif locked < image.height:
                return _result('click_item_by_ocr_text', found=False, reason='recipe_not_unlocked',
                               screenshotPath=last_path, attempts=attempts)
        attempts.append(
            {
                "attempt": attempt,
                "screenshotPath": last_path,
                "candidateCount": len(candidates),
                "ocrTexts": last_ocr_texts,
            }
        )

        if candidates:
            target = max(candidates, key=lambda item: item.get("score") or 0)
            require_transaction()
            clicked = click(int(target["x"]), int(target["y"]), WINDOW_TITLE, background=background)
            time.sleep(0.3)
            after_path = take_screenshot(WINDOW_TITLE)
            return _result(
                "click_item_by_ocr_text",
                itemName=item_name,
                found=True,
                clicked=clicked,
                target=target,
                attempts=attempts,
                screenshotPath=last_path,
                afterScreenshotPath=after_path,
            )

        if scan.get('complete'):
            attempts[-1]["bottomDetected"] = True
            break
        if attempt >= max_scrolls or known is not None or not items:
            break

        require_transaction()
        scrolled = scroll(scroll_x, scroll_y, WINDOW_TITLE, wheel_delta=scroll_delta, background=background)
        attempts[-1]["scroll"] = {"x": scroll_x, "y": scroll_y, "wheelDelta": scroll_delta, "success": scrolled}
        if not scrolled:
            break
        scan['page'] = attempt + 1
        time.sleep(0.45)
        last_path = take_screenshot(WINDOW_TITLE)
        image = _load_screenshot(last_path)

    return _result(
        "click_item_by_ocr_text",
        itemName=item_name,
        found=False,
        reason='recipe_not_found' if scan.get('complete') and known is None else 'recipe_scan_incomplete',
        bottomDetected=bool(scan.get('complete')),
        attempts=attempts,
        ocrTexts=last_ocr_texts,
        screenshotPath=last_path,
    )


def workbench_detail(image, uid, item, evidence):
    from scripts.workbench_catalog import check_detail
    if image.size != (1920, 1080):
        raise UnsafeNavigation('workbench_size_unverified')
    words = read_rapidocr_items(image)['items']
    evidence['words'] = words
    unit = check_detail(words, uid, item, image_size=image.size)
    # One visible slot, followed by three empty spaces. Verify the red shortage independently.
    borders = [np.asarray(image.crop((x, 911, x+65, 912))).mean() for x in (614, 694, 774, 854)]
    slot = image.crop((610, 905, 687, 984))
    shortage = read_rapidocr_items(slot.resize((385, 395)))['items']
    evidence.update(slotBorders=borders, shortage=shortage, taxAfterUnit=unit)
    if borders[0] < 60 or max(borders[1:]) >= 50 or [i['text'] for i in shortage] != ['0/1']:
        raise ValueError('工作台单槽缺料数量未确认')
    return unit


def preview_workbench(overview, item, evidence, *, trial=False):
    from scripts.price_trends import CHINA

    if overview['stationLevels'].get('workbench') != 1 or item['station'] != 'workbench':
        raise RuntimeError('workbench_level_not_verified')
    if datetime.now(CHINA) >= datetime.fromisoformat(item['validUntil']):
        raise RuntimeError('workbench_quote_expired')
    state = check_station_state('workbench', overview)
    if state.get('state') != 'idle':
        raise RuntimeError('workbench_not_idle')
    round_runtime.require_transaction()
    entry = click_station_idle_slot('workbench')
    evidence['entry'] = entry
    if not entry.get('clicked'):
        raise RuntimeError('workbench_entry_failed')
    selected = click_item_by_ocr_text(item['itemName'], max_scrolls=3,
                                      recipe_scan={'workbenchAccount': overview['cnuid']})
    evidence['selection'] = selected
    if not selected.get('clicked'):
        raise RuntimeError(selected.get('reason', 'workbench_selection_failed'))
    time.sleep(.5)
    path = take_screenshot(WINDOW_TITLE)
    evidence['detail'] = path
    image = _load_screenshot(path)
    unit = workbench_detail(image, overview['cnuid'], item, evidence)
    if trial:
        if not round_runtime.current or round_runtime.current.data['cnuid'] != overview['cnuid']:
            raise UnsafeNavigation('workbench_trial_account_changed')
        economics = item['economics']
        evaluation = _merge_runtime_economics(evaluate_production_item('workbench', item['itemName']), economics)
        net = unit * economics['outputQuantity']
        limit = min(item['conservativeRevenue'], net * min(1, item['median'] / item['marketUnitPrice']))
        if limit <= economics['estimatedCost']:
            raise ValueError('工作台实时保守收入不足')
        overrides = dict(materials=item['materials'], conservativeRevenue=limit,
                         costBasis=dict(method='owned_market_value_plus_actual_purchase',
                                        materials=item['materials'], quotedAt=item['timestamp']))
        evidence['production'] = _start_selected('workbench', item['itemName'], evaluation,
            dict(unitExpectedRevenue=unit, outputQuantity=economics['outputQuantity']),
            overrides, False, True, [], pilot=item)
    back = ensure_manufacturing()
    evidence['return'] = back
    if not back['safe'] or back['overview'].get('cnuid') != overview['cnuid']:
        raise UnsafeNavigation('workbench_return_unverified')
    if trial:
        if not evidence['production'].get('productionInProgress') and not evidence['production'].get('abortVisible'):
            raise RuntimeError('工作台试产未确认')
        evidence['sync'] = sync_overview_remaining_times(overview=back['overview'])
        if not any(s['station'] == 'workbench' and s['remainingSeconds'] > 0
                   for s in evidence['sync']['updatedStations']):
            raise RuntimeError('工作台总览倒计时未确认')


def produce_station_item(
    station_name: str,
    item_name: str,
    background: bool = False,
    dry_run: bool = False,
    ensure_window: bool = True,
    profit_guard: bool = True,
    economic_overrides: Optional[Dict] = None,
    recipe_scan: Optional[Dict] = None,
    progress: Optional[Dict] = None,
    overview: Optional[Dict] = None,
) -> Dict:
    steps = []
    if progress is not None:
        progress.update(station=station_name, itemName=item_name, steps=steps,
                        success=False, reason='in_progress')

    if station_name not in STATIONS:
        return _result(
            "produce_station_item",
            success=False,
            reason="unknown_station",
            station=station_name,
            itemName=item_name,
            knownStations=list(STATIONS),
            steps=steps,
        )

    active_production, active_record = _station_has_active_production(station_name)
    if active_production:
        return _result(
            "produce_station_item",
            success=True,
            skipped=True,
            reason="station_already_producing_until_next_collect",
            station=station_name,
            itemName=item_name,
            productionRecord=active_record,
            steps=steps,
        )

    if not dry_run:
        from scripts.round_runtime import require_transaction
        require_transaction()
    evaluation = evaluate_production_item(station_name, item_name)
    if economic_overrides:
        evaluation = _merge_runtime_economics(evaluation, economic_overrides)
    steps.append(evaluation)
    if evaluation.get("configuredStation") and not evaluation.get("stationMatches"):
        return _result(
            "produce_station_item",
            success=False,
            skipped=True,
            reason="station_item_mismatch",
            station=station_name,
            itemName=item_name,
            expectedStation=evaluation.get("configuredStation"),
            productionEvaluation=evaluation,
            steps=steps,
        )

    if profit_guard and evaluation.get("profitKnown") and evaluation.get("expectedProfit", 0) < 0:
        return _result(
            "produce_station_item",
            success=True,
            skipped=True,
            reason="expected_profit_negative",
            station=station_name,
            itemName=item_name,
            productionEvaluation=evaluation,
            steps=steps,
        )

    if ensure_window:
        window_ready = ensure_game_window_front()
        steps.append(window_ready)
        if not window_ready.get("success"):
            return _result(
                "produce_station_item",
                success=False,
                reason="game_window_not_ready",
                station=station_name,
                itemName=item_name,
                steps=steps,
            )

        steps.append(dismiss_possible_reward_overlay())

    if recipe_scan is None or not recipe_scan.get('stationEntered'):
        # Recheck from a new frame after collection. A verified overview can have no idle slots.
        reusable_overview = _reusable_overview(overview)
        for after_collection in (False, True):
            if not after_collection and reusable_overview is not None:
                navigation = _result('ensure_manufacturing', safe=True, overview=reusable_overview,
                                     screenshotPath=reusable_overview['screenshotPath'])
            else:
                reusable_overview = None
                navigation = ensure_manufacturing(background=background)
            steps.append(navigation)
            if not navigation['safe']:
                return _result('produce_station_item', success=False, station=station_name,
                               itemName=item_name, reason='unsafe_not_in_lobby', steps=steps,
                               screenshotPath=navigation['screenshotPath'])
            nav_overview = navigation['overview']
            if recipe_scan is not None and 'stationLevel' not in recipe_scan:
                nav_level = (nav_overview.get('stationLevels') or {}).get(station_name)
                if nav_level in (1, 2):
                    recipe_scan['stationLevel'] = nav_level
            station_state = check_station_state(station_name, nav_overview)
            steps.append(station_state)
            due = station_state['state'] == 'busy_or_not_ready' and station_state['due']
            if after_collection or not (station_state.get('complete') or due):
                break
            reusable_overview = None
            collection = collect_station_if_complete(station_name, background=background, ensure_window=False)
            collection["action"] = "collect_station_before_produce"
            steps.append(collection)
            if collection.get('reason') in ('warehouse_full', 'unsafe_not_in_lobby'):
                return _result('produce_station_item', station=station_name, itemName=item_name,
                               success=False, reason=collection['reason'], steps=steps,
                               screenshotPath=collection['screenshotPath'])
            if not collection.get('collected'):
                break

        if station_state.get("state") != "idle":
            return _result(
                "produce_station_item",
                success=False,
                reason=f"station_state_{station_state.get('state', 'unknown')}",
                stationState=station_state.get("state"),
                station=station_name,
                itemName=item_name,
                steps=steps,
                screenshotPath=station_state.get("screenshotPath"),
            )

        idle_click = click_station_idle_slot(
            station_name, background=background,
            **({'overview': nav_overview} if _reusable_overview(nav_overview) is not None else {}),
        )
        steps.append(idle_click)
        if not idle_click.get("clicked"):
            return _result(
                "produce_station_item",
                success=False,
                reason="station_idle_slot_not_clicked",
                station=station_name,
                itemName=item_name,
                steps=steps,
                screenshotPath=idle_click.get("screenshotPath"),
            )

        if recipe_scan is not None:
            recipe_scan['stationEntered'] = True

    item_click = (click_item_by_ocr_text(item_name, background=background, recipe_scan=recipe_scan)
                  if recipe_scan is not None else click_item_by_ocr_text(item_name, background=background))
    item_click["action"] = "select_station_item_by_ocr"
    item_click["station"] = station_name
    steps.append(item_click)
    if not item_click.get("clicked"):
        final_path = take_screenshot(WINDOW_TITLE)
        return _result(
            "produce_station_item",
            success=False,
            reason=item_click.get('reason', 'item_not_selected'),
            station=station_name,
            itemName=item_name,
            steps=steps,
            screenshotPath=final_path,
        )
    selection_path = take_screenshot(WINDOW_TITLE)
    selection_image = _load_screenshot(selection_path)
    title_image = selection_image.crop((
        int(selection_image.width * 0.32), int(selection_image.height * 0.11),
        int(selection_image.width * 0.96), int(selection_image.height * 0.20),
    ))
    title_ocr = read_rapidocr_items(title_image)
    title_texts = [item["text"] for item in title_ocr.get("items", [])]
    title_names = [
        _normalize_ocr_match_text(re.sub(r"\s*[*×]\s*\d+\s*$", "", text))
        for text in title_texts
    ]
    if _normalize_ocr_match_text(item_name) not in title_names:
        return _result(
            "produce_station_item", success=False, reason="selected_item_mismatch",
            station=station_name, itemName=item_name, selectedTitleTexts=title_texts,
            steps=steps, screenshotPath=selection_path,
        )

    runtime_economics = {}
    tax_after = read_screen_metric("tax_after_price")
    tax_after["action"] = "read_tax_after_price"
    steps.append(tax_after)
    if tax_after.get("success"):
        runtime_economics["unitExpectedRevenue"] = tax_after.get("value")
        runtime_economics["outputQuantity"] = evaluation.get("outputQuantity", 1)
    else:
        runtime_economics["taxAfterPriceReadError"] = tax_after.get("reason")

    if dry_run:
        actions = inspect_production_actions(item_name)
        steps.append(actions)
        remaining_time = read_screen_metric("remaining_time")
        remaining_time["action"] = "read_remaining_time"
        steps.append(remaining_time)
        if remaining_time.get("success"):
            runtime_economics["durationSeconds"] = remaining_time.get("value")
        merged_evaluation = _merge_runtime_economics(evaluation, runtime_economics)
        final_path = take_screenshot(WINDOW_TITLE)
        started_at = datetime.now()
        return _result(
            "produce_station_item",
            success=True,
            dryRun=True,
            station=station_name,
            itemName=item_name,
            productionEvaluation=merged_evaluation,
            productionReport=_production_report(station_name, item_name, merged_evaluation, started_at),
            oneClickFillFound=actions.get("oneClickFillFound", False),
            produceButtonFound=actions.get("produceButtonFound", False),
            steps=steps,
            screenshotPath=final_path,
        )

    return _start_selected(station_name, item_name, evaluation, runtime_economics,
                           economic_overrides, background, profit_guard, steps)


def _start_selected(station_name, item_name, evaluation, runtime_economics, economic_overrides,
                    background, profit_guard, steps, *, pilot=None):
    material_step = prepare_materials_if_needed(
        background=background,
        expected_revenue=_merge_runtime_economics(evaluation, runtime_economics).get("expectedRevenue"),
        profit_guard=profit_guard,
        recipe_materials=(economic_overrides or {}).get('materials'),
        conservative_revenue=(economic_overrides or {}).get('conservativeRevenue'),
        item_name=item_name,
        **({'pilot': pilot} if pilot else {}),
    )
    steps.append(material_step)
    if material_step.get("estimatedCost") is not None:
        runtime_economics["estimatedCost"] = material_step.get("estimatedCost")
    if material_step.get("expectedRevenue") is not None:
        runtime_economics["expectedRevenue"] = material_step.get("expectedRevenue")
    merged_evaluation = _merge_runtime_economics(evaluation, runtime_economics)
    if material_step.get("skipped"):
        return _result(
            "produce_station_item",
            success=True,
            skipped=True,
            reason=material_step.get("reason"),
            station=station_name,
            itemName=item_name,
            productionEvaluation=merged_evaluation,
            steps=steps,
            screenshotPath=material_step.get("screenshotPath"),
        )
    if not material_step.get("success"):
        return _result(
            "produce_station_item",
            success=False,
            reason=material_step.get("reason", "materials_not_ready"),
            station=station_name,
            itemName=item_name,
            productionEvaluation=merged_evaluation,
            steps=steps,
            screenshotPath=material_step.get("screenshotPath"),
        )

    from scripts.round_runtime import require_transaction
    require_transaction()
    produce_click = click_produce_button(background=background)
    steps.append(produce_click)
    started_at = datetime.now()
    time.sleep(1)
    final_path = take_screenshot(WINDOW_TITLE)
    final_image = _load_screenshot(final_path)
    game_width = final_image.width
    production_in_progress = find_button(final_image, GAME_ID, "production_in_progress", game_width=game_width) is not None
    remaining_time = read_rapidocr_value(final_image, GAME_ID, "remaining_time")
    abort_visible = production_in_progress or "中止" in (remaining_time.get("text") or "")
    confirmed_started = bool(produce_click.get("clicked") and abort_visible)
    if remaining_time.get("success"):
        runtime_economics["durationSeconds"] = remaining_time.get("value")
        merged_evaluation = _merge_runtime_economics(evaluation, runtime_economics)
    production_report = _production_report(station_name, item_name, merged_evaluation, started_at)
    production_report.update(fullMaterialCost=material_step.get('fullMaterialCost'),
                             purchaseSpend=material_step.get('estimatedCost'),
                             costBasis=(economic_overrides or {}).get('costBasis') if material_step.get('fullMaterialCost') is not None else None)
    if confirmed_started:
        _record_station_production(production_report)

    summary = _result(
        "produce_station_item",
        success=confirmed_started,
        reason=None if confirmed_started else "production_start_not_verified",
        station=station_name,
        itemName=item_name,
        productionEvaluation=merged_evaluation,
        productionReport=production_report,
        materialsFilled=material_step.get("needed", False),
        productionInProgress=production_in_progress,
        abortVisible=abort_visible,
        remainingTimeRead=remaining_time,
        steps=steps,
        screenshotPath=final_path,
    )
    record_production(summary)
    return summary


def produce_station_items(
    item_specs: Dict[str, Union[str, List[str]]],
    background: bool = False,
    dry_run: bool = False,
    profit_guard: bool = True,
    economic_overrides: Optional[Dict[str, Dict]] = None,
    result: Optional[Dict] = None,
    overview: Optional[Dict] = None,
) -> Dict:
    capture_progress = result is not None
    summary = result if result is not None else {}
    steps = summary.setdefault('steps', [])
    produced = summary.setdefault('produced', [])
    skipped = summary.setdefault('skipped', [])
    skipped_reasons = summary.setdefault('skippedReasons', {})
    reports = summary.setdefault('productionReports', [])
    warehouse_full = summary.setdefault('warehouseFull', [])
    summary['success'] = False
    failures = []

    unknown = [station for station in item_specs if station not in STATIONS]
    if unknown:
        return _result(
            "produce_station_items",
            success=False,
            reason="unknown_station",
            unknownStations=unknown,
            knownStations=list(STATIONS),
            itemSpecs=item_specs,
            steps=steps,
        )

    current_overview = _reusable_overview(overview)
    if current_overview is not None:
        safe_check = _result("check_game_safe_for_automation", safe=True, detectedState="teqinchu_overview",
                             reason=None, overview=current_overview, screenshotPath=current_overview["screenshotPath"])
        steps.append(safe_check)
    else:
        window_ready = ensure_game_window_front()
        steps.append(window_ready)
        if not window_ready.get("success"):
            return _result(
                "produce_station_items",
                success=False,
                reason="game_window_not_ready",
                itemSpecs=item_specs,
                steps=steps,
            )

        safe_check = check_game_safe_for_automation()
        steps.append(safe_check)
        if not safe_check.get("safe"):
            return _result(
                "produce_station_items",
                success=False,
                reason="game_unsafe_for_automation",
                reasonDetail=safe_check.get("reason"),
                detectedState=safe_check.get("detectedState"),
                itemSpecs=item_specs,
                produced=produced,
                skipped=list(item_specs.values()),
                steps=steps,
                screenshotPath=safe_check.get("screenshotPath"),
            )
        current_overview = _reusable_overview(safe_check.get("overview"))

    verified_levels = dict((safe_check.get("overview") or {}).get("stationLevels") or {})

    for station in STATIONS:
        item_spec = item_specs.get(station)
        if not item_spec:
            continue
        item_names = item_spec if isinstance(item_spec, list) else [item_spec]
        item_names = [str(name).strip() for name in item_names if str(name).strip()]
        if not item_names:
            continue

        result = None
        candidate_results = []
        station_level = verified_levels.get(station)
        recipe_scan = {'stationLevel': station_level} if station_level in (1, 2) else {}
        station_overview = current_overview
        current_overview = None
        summary['currentStation'] = station
        station_progress = {'station': station, 'candidateAttempts': candidate_results}
        if capture_progress:
            steps.append(station_progress)
        for index, item_name in enumerate(item_names):
            from scripts.round_runtime import count
            count('candidateAttempts')
            print(f"制造检查 {STATION_LABELS[station]}：{item_name}", flush=True)
            candidate_progress = {}
            if capture_progress:
                candidate_results.append(candidate_progress)
            result = produce_station_item(
                station,
                item_name,
                background=background,
                dry_run=dry_run,
                ensure_window=False,
                profit_guard=profit_guard,
                economic_overrides=(economic_overrides or {}).get(item_name, (economic_overrides or {}).get(station)),
                recipe_scan=recipe_scan,
                **({'progress': candidate_progress} if capture_progress else {}),
                **({'overview': station_overview} if station_overview is not None else {}),
            )
            station_overview = None
            result["candidateIndex"] = index
            result["candidateItemName"] = item_name
            if capture_progress:
                candidate_progress.update(result)
            else:
                candidate_results.append(result)
            if result.get("reason") in {"item_not_selected", "recipe_not_found", "recipe_scan_incomplete", "selected_item_mismatch", "materials_not_purchasable", "expected_profit_negative_after_fill_cost", "round_budget_exceeded"} and index < len(item_names) - 1:
                continue
            break
        if result is None:
            continue
        if len(candidate_results) > 1:
            result = {**result, "candidateAttempts": candidate_results}
        if capture_progress:
            station_progress.update(result)
        else:
            steps.append(result)
        if result.get("reason") == "unsafe_not_in_lobby":
            summary.update(reason=result["reason"], screenshotPath=result["screenshotPath"],
                           finalOverviewReady=False)
            return summary
        if result.get("skipped"):
            skipped.append(station)
            skipped_reasons[station] = result.get("reason")
        elif result.get("success"):
            produced.append(station)
        else:
            skipped.append(station)
            skipped_reasons[station] = result.get("reason")
            failures.append(station)
        if result.get("productionReport"):
            reports.append(result["productionReport"])
        if result.get('reason') == 'warehouse_full':
            warehouse_full.append(station)
            summary.update(reason='warehouse_full', screenshotPath=result.get('screenshotPath'))
        time.sleep(0.5)

    final_idle, final_overview_steps = _ensure_teqinchu_overview(background=background)
    for step in final_overview_steps:
        step["action"] = f"final_return_to_overview_{step.get('action', 'step')}"
    steps.extend(final_overview_steps)
    if final_idle.get('reason') == 'unsafe_not_in_lobby':
        summary.update(reason=final_idle['reason'], screenshotPath=final_idle['screenshotPath'],
                       finalOverviewReady=False)
        return summary
    summary.update(_result(
        "produce_station_items",
        success=len(failures) == 0,
        dryRun=dry_run,
        profitGuard=profit_guard,
        itemSpecs=item_specs,
        produced=produced,
        skipped=skipped,
        skippedReasons=skipped_reasons,
        productionReports=reports,
        finalOverviewReady=True,
        finalOverview=final_idle,
        steps=steps,
        screenshotPath=final_idle.get('screenshotPath'),
    ))
    return summary


def produce_762x51mm_m62(
    background: bool = False,
    dry_run: bool = False,
    profit_guard: bool = True,
) -> Dict:
    result = produce_station_item(
        "workbench",
        ITEM_762X51MM_M62,
        background=background,
        dry_run=dry_run,
        profit_guard=profit_guard,
    )
    result["action"] = "produce_762x51mm_m62"
    result["selectedItem"] = ITEM_762X51MM_M62
    return result


def produce_762x51_example(
    background: bool = False,
    dry_run: bool = False,
    profit_guard: bool = True,
) -> Dict:
    return produce_762x51mm_m62(background=background, dry_run=dry_run, profit_guard=profit_guard)


def click_button(button_name: str, threshold: float = 0.8, background: bool = False,
                 *, transaction_guard: bool = False) -> Dict:
    path = take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(path)
    game_width = image.width
    button = find_button(image, GAME_ID, button_name, threshold=threshold, game_width=game_width)
    if not button:
        return _result("click_button", buttonName=button_name, found=False, screenshotPath=path)

    if transaction_guard:
        round_runtime.require_transaction()
    success = click(button["x"], button["y"], WINDOW_TITLE, background=background)
    time.sleep(0.3)
    after_path = take_screenshot(WINDOW_TITLE)
    return _result(
        "click_button",
        buttonName=button_name,
        found=True,
        clicked=success,
        x=button["x"],
        y=button["y"],
        confidence=button["confidence"],
        screenshotPath=path,
        afterScreenshotPath=after_path,
    )


def _parse_click_coordinates_from_content(content: str) -> Tuple[Optional[int], Optional[int], Optional[str]]:
    """从模型纯文本回复里解析一行 JSON：{{\"x\":..,\"y\":..}} 或 x/y 为 null。"""
    text = (content or "").strip()
    if not text:
        return None, None, "模型回复为空"
    if "```" in text:
        stripped = []
        in_fence = False
        for line in text.splitlines():
            if line.strip().startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence or (not stripped and "{" in line):
                stripped.append(line)
        if stripped:
            text = "\n".join(stripped)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None, None, "回复中未找到 JSON"
    try:
        obj = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None, None, "JSON 解析失败"
    x, y = obj.get("x"), obj.get("y")
    if x is None or y is None:
        reason = obj.get("reason")
        if isinstance(reason, str) and reason:
            return None, None, reason
        return None, None, "模型未给出可点击坐标"
    try:
        return int(x), int(y), None
    except (TypeError, ValueError):
        return None, None, "坐标不是有效整数"


def click_text(text: str, dry_run: bool = False) -> Dict:
    path = take_screenshot(WINDOW_TITLE)
    image = _load_screenshot(path)
    config = get_gui_agent_config()
    agent = AliyunGUIAgent(
        api_key=get_api_key(),
        base_url=config.get("base_url"),
        model=config.get("model"),
    )
    instruction = (
        f"用户要点击的界面元素（中文或英文描述均可）：{text}\n\n"
        "请根据当前截图判断该元素中心点在画面中的像素坐标（相对截图左上角）。\n"
        "请只输出一行 JSON，不要其它文字或 Markdown：\n"
        '{"x": 整数, "y": 整数}\n'
        "若无法可靠定位，请输出：\n"
        '{"x": null, "y": null, "reason": "简短中文原因"}'
    )
    result = agent.analyze(image, instruction)
    if not result.success:
        return _result("click_text", text=text, found=False, error=result.error, screenshotPath=path)

    cx, cy, parse_err = _parse_click_coordinates_from_content(result.content or "")
    if cx is None or cy is None:
        return _result(
            "click_text",
            text=text,
            found=False,
            error=parse_err or "无法解析坐标",
            modelReply=result.content,
            screenshotPath=path,
        )

    if (
        result.original_image_size
        and result.sent_image_size
        and result.original_image_size != result.sent_image_size
    ):
        ow, oh = result.original_image_size
        sw, sh = result.sent_image_size
        if sw > 0 and sh > 0:
            cx = int(round(cx * ow / sw))
            cy = int(round(cy * oh / sh))

    if dry_run:
        return _result(
            "click_text",
            text=text,
            found=True,
            dryRun=True,
            x=cx,
            y=cy,
            modelReply=result.content,
            screenshotPath=path,
        )

    success = click(cx, cy, WINDOW_TITLE)
    time.sleep(0.3)
    after_path = take_screenshot(WINDOW_TITLE)
    return _result(
        "click_text",
        text=text,
        found=True,
        clicked=success,
        x=cx,
        y=cy,
        modelReply=result.content,
        screenshotPath=path,
        afterScreenshotPath=after_path,
    )


def get_status() -> Dict:
    """
    Aggregated status for agent guardianship. Read-only, no screenshots.
    Combines production state, scheduler info, and last run summary.
    """
    now = datetime.now()

    # ── Production state ──
    action_plan = compute_next_action()
    prod_state = _load_production_state()

    # ── Game process check (lightweight) ──
    game_running = False
    window_visible = False
    try:
        import subprocess
        result = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq DeltaForceClient-Win64-Shipping.exe"],
            capture_output=True, text=True, timeout=5
        )
        game_running = "DeltaForceClient" in result.stdout
    except Exception:
        game_running = None

    if game_running:
        try:
            from scripts.window import get_window_handle
            hwnd = get_window_handle(WINDOW_TITLE)
            window_visible = hwnd is not None
        except Exception:
            window_visible = None

    # ── Recent log info ──
    recent_log = None
    log_entries = []
    log_dir = ROOT_DIR / "logs"
    if log_dir.exists():
        log_files = sorted(
            log_dir.glob("scheduled_collect_produce_*.log"),
            key=lambda p: p.stat().st_mtime,
            reverse=True
        )
        for lf in log_files[:5]:
            entry = {
                "logFile": lf.name,
                "sizeBytes": lf.stat().st_size,
                "modifiedAt": datetime.fromtimestamp(lf.stat().st_mtime).isoformat(),
            }
            log_entries.append(entry)
            if recent_log is None:
                recent_log = lf

    # ── Build summary text ──
    summary_parts = []
    if action_plan.get("needAction"):
        due = action_plan.get("dueStations", [])
        idle = action_plan.get("idleStations", [])
        if due:
            summary_parts.append(f"{', '.join(due)} 已完成待收取")
        if idle:
            summary_parts.append(f"{', '.join(idle)} 空闲无生产")
    else:
        producing_info = action_plan.get("producing", [])
        if producing_info:
            earliest = None
            for p in producing_info:
                nc = p.get("nextCollectAt")
                if nc:
                    try:
                        dt = datetime.fromisoformat(nc)
                        if earliest is None or dt < earliest:
                            earliest = dt
                            earliest_station = p.get("station", "?")
                    except ValueError:
                        pass
            if earliest:
                delta_min = int((earliest - now).total_seconds() / 60)
                summary_parts.append(f"全部生产中, 最早 {earliest_station} {earliest.strftime('%H:%M')} 到期 ({delta_min}分钟后)")
            else:
                summary_parts.append("全部生产中")
        else:
            summary_parts.append("无活跃生产")

    summary = "; ".join(summary_parts) if summary_parts else "状态未知"

    return _result(
        "status",
        checkedAt=now.isoformat(timespec="seconds"),
        summary=summary,
        actionPlan=action_plan,
        gameRunning=game_running,
        windowVisible=window_visible,
        productionState={
            station: prod_state.get("stations", {}).get(station)
            for station in STATIONS
        },
        recentLogs=log_entries,
        logsDir=str(log_dir),
    )
