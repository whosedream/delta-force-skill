"""Stateful virtual Delta Force client for fast, deterministic end-to-end tests.

Drives real ``automation.run_daily_cycle``, ``production.run_round``,
``desktop_runtime.ensure_game`` / ``close_game``, ``auto_trade``, and
``scripts.games.delta_force`` through ``GameBackend`` with zero monkey-patching
of business logic and zero real desktop I/O.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
import types
from typing import Any, Callable, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw

from scripts.game_backend import GameBackend
from scripts.price_trends import CHINA


WIDTH = 1920
HEIGHT = 1080

STATION_POSITIONS = {
    "tech_center": (210, 250, "技术中心"),
    "workbench": (620, 250, "工作台"),
    "pharmacy_station": (210, 680, "制药台"),
    "armor_bench": (620, 680, "防具台"),
}


def make_item(text: str, x: int, y: int, width: int = 120, height: int = 28, score: float = 0.99) -> Dict[str, Any]:
    left = int(x - width / 2)
    top = int(y - height / 2)
    right = left + int(width)
    bottom = top + int(height)
    return {
        "text": text,
        "score": score,
        "box": {
            "left": left,
            "top": top,
            "right": right,
            "bottom": bottom,
            "x": int(x),
            "y": int(y),
            "width": int(width),
            "height": int(height),
        },
    }


def _attach_roi_tracking(
    image: Image.Image,
    items: List[Dict[str, Any]],
    *,
    crop_box: Optional[Tuple[int, int, int, int]] = None,
    screen_tag: str = "",
) -> Image.Image:
    """Attach ROI-aware OCR projection onto a real ``PIL.Image.Image`` instance."""
    image._vg_items = list(items)
    image._vg_screen_tag = screen_tag
    orig_crop = image.crop
    orig_convert = image.convert
    orig_resize = image.resize

    def tracked_crop(self, box):
        x0, y0, x1, y1 = [int(round(v)) for v in box]
        cropped = orig_crop(box)
        projected = []
        for item in self._vg_items:
            b = item["box"]
            cx, cy = b["x"], b["y"]
            if x0 <= cx <= x1 and y0 <= cy <= y1:
                projected.append({
                    "text": item["text"],
                    "score": item.get("score", 0.99),
                    "box": {
                        "left": b["left"] - x0,
                        "top": b["top"] - y0,
                        "right": b["right"] - x0,
                        "bottom": b["bottom"] - y0,
                        "x": cx - x0,
                        "y": cy - y0,
                        "width": b["width"],
                        "height": b["height"],
                    },
                })
        return _attach_roi_tracking(cropped, projected, crop_box=(x0, y0, x1, y1), screen_tag=self._vg_screen_tag)

    def tracked_convert(self, mode=None, *args, **kwargs):
        converted = orig_convert(mode, *args, **kwargs)
        return _attach_roi_tracking(converted, self._vg_items, crop_box=crop_box, screen_tag=self._vg_screen_tag)

    def tracked_resize(self, size, *args, **kwargs):
        rw, rh = size
        sx = rw / max(1, self.width)
        sy = rh / max(1, self.height)
        resized = orig_resize(size, *args, **kwargs)
        scaled = []
        for item in self._vg_items:
            b = item["box"]
            left = int(round(b["left"] * sx))
            top = int(round(b["top"] * sy))
            right = int(round(b["right"] * sx))
            bottom = int(round(b["bottom"] * sy))
            scaled.append({
                "text": item["text"],
                "score": item.get("score", 0.99),
                "box": {
                    "left": left,
                    "top": top,
                    "right": right,
                    "bottom": bottom,
                    "x": int(round(b["x"] * sx)),
                    "y": int(round(b["y"] * sy)),
                    "width": max(1, right - left),
                    "height": max(1, bottom - top),
                },
            })
        return _attach_roi_tracking(resized, scaled, crop_box=crop_box, screen_tag=self._vg_screen_tag)

    image.crop = types.MethodType(tracked_crop, image)
    image.convert = types.MethodType(tracked_convert, image)
    image.resize = types.MethodType(tracked_resize, image)
    return image


@dataclass
class VirtualRecipe:
    station: str
    item_name: str
    output_quantity: int = 1
    duration_seconds: int = 3600
    tax_after_unit_price: int = 50000
    materials: List[Dict[str, Any]] = field(default_factory=list)
    missing_materials: Dict[str, int] = field(default_factory=dict)
    fill_cost: int = 10000
    required_level: int = 1
    page: int = 0


@dataclass
class VirtualStation:
    station: str
    level: int = 1
    state: str = "idle"  # idle | producing | complete
    item_name: Optional[str] = None
    output_quantity: int = 1
    remaining_seconds: int = 0
    warehouse_full: bool = False
    reward_spaces_needed: int = 1
    obscured_level: bool = False


@dataclass
class VirtualInventoryItem:
    item_name: str
    quantity: int
    lowest_unit_price: int
    expected_income_per_unit: int
    single_item: bool = False


class VirtualGameBackend(GameBackend):
    """In-memory stateful Delta Force client implementing realistic UI transitions."""

    def __init__(
        self,
        *,
        cnuid: str = "100000000001",
        initial_screen: str = "overview",
        stations: Optional[Dict[str, VirtualStation]] = None,
        recipes: Optional[List[VirtualRecipe]] = None,
        inventory: Optional[List[VirtualInventoryItem]] = None,
        used_sale_slots: int = 0,
        max_sale_slots: int = 10,
        preparation_guide: bool = False,
        guide_sticky: bool = False,
        start_on_warfare_mode: bool = False,
        popup_tier: Optional[int] = None,  # 1, 2, or 3
        network_disconnect_once: bool = False,
        reconnect_fails: bool = False,
        launcher_open: bool = False,
        takeover_on_action: Optional[int] = None,
        window_loss_on_capture: Optional[int] = None,
        price_jump_before_confirm: Optional[int] = None,
        ambiguous_payment: bool = False,
        step_cost_seconds: float = 0.0,
    ):
        super().__init__(width=WIDTH, height=HEIGHT)
        self.cnuid = cnuid
        self.screen = initial_screen
        self.window_open = initial_screen not in ("launcher_closed", "launcher_open")
        self.launcher_hwnd = 0x20001 if (launcher_open or initial_screen == "launcher_open") else None

        self.stations: Dict[str, VirtualStation] = stations or {
            s: VirtualStation(station=s, level=1, state="idle") for s in STATION_POSITIONS
        }
        self.recipes: List[VirtualRecipe] = list(recipes or [])
        self.inventory: List[VirtualInventoryItem] = list(inventory or [])
        self.used_sale_slots = used_sale_slots
        self.max_sale_slots = max_sale_slots

        self.preparation_guide = preparation_guide
        self.guide_sticky = guide_sticky
        self.mode_selected = "全面战场" if start_on_warfare_mode else "烽火地带"
        self.popup_tier = popup_tier
        self.network_disconnect = network_disconnect_once
        self.reconnect_fails = reconnect_fails

        self.takeover_on_action = takeover_on_action
        self.window_loss_on_capture = window_loss_on_capture
        self.price_jump_before_confirm = price_jump_before_confirm
        self.ambiguous_payment = ambiguous_payment
        self.step_cost_seconds = step_cost_seconds

        # Active screen sub-state
        self.active_station: Optional[str] = None
        self.recipe_page: int = 0
        self.selected_recipe: Optional[VirtualRecipe] = None
        self.materials_filled: bool = False
        self.fill_reads: int = 0
        self.reward_station: Optional[str] = None
        self.reward_spaces_left: int = 0
        self.warehouse_full_notice: bool = False
        self.selected_sale_item: Optional[VirtualInventoryItem] = None
        self.sale_quantity: int = 1
        self.sale_success_notice: Optional[str] = None
        self.inventory_scroll_page: int = 0

        # Telemetry / accounting
        self._capture_count = 0
        self._input_count = 0
        self._frames: Dict[str, Image.Image] = {}
        self.total_fill_spent = 0
        self.listed_sales: List[Dict[str, Any]] = []
        self.wm_close_count = 0

    # --- Fault injection & helpers ---
    def _tick_step(self) -> None:
        if self.step_cost_seconds > 0:
            self.now_monotonic += self.step_cost_seconds

    def assert_input_allowed(self) -> None:
        super().assert_input_allowed()
        if self.takeover_on_action is not None and self._input_count >= self.takeover_on_action:
            from scripts.device_activity import UserActive
            raise UserActive("虚拟游戏模拟外部接管")

    def missing_game_window(self, game_info: Dict[str, Any]) -> Dict[str, Any]:
        return {**game_info, "closed": False, "reason": "game_process_exited_before_close", "exitCode": 3221225477}

    # --- Launcher hooks ---
    def find_launcher_window(self, process_name: str) -> Optional[int]:
        return self.launcher_hwnd

    def launch_process(self, executable: str, cwd: str) -> None:
        super().launch_process(executable, cwd)
        self.launcher_hwnd = 0x20001
        self.screen = "launcher_open"

    def capture_launcher_hwnd(self, hwnd: int):
        img = Image.new("RGB", (1280, 720), (24, 28, 36))
        items = [make_item("三角洲行动", 200, 80), make_item("开始游戏", 1040, 640, width=180, height=50)]
        return _attach_roi_tracking(img, items, screen_tag="launcher"), (0, 0, 1280, 720)

    def click_launcher_client(self, hwnd: int, x: int, y: int) -> bool:
        self._input_count += 1
        super().click_launcher_client(hwnd, x, y)
        if abs(x - 1040) <= 120 and abs(y - 640) <= 45:
            self.window_open = True
            if self.network_disconnect:
                self.screen = "network_disconnect"
            elif self.popup_tier is not None:
                self.screen = "popup"
            else:
                self.screen = "mode_select"
        return True

    def post_wm_close(self, hwnd: int) -> Dict[str, Any]:
        self.wm_close_count += 1
        return super().post_wm_close(hwnd)

    # --- Screen rendering ---
    def _base_image(self) -> Image.Image:
        # Non-black backdrop so brightness check (>=1% pixels >=25) passes.
        return Image.new("RGB", (self.width, self.height), (36, 40, 48))

    def _station_recipes(self, station: str) -> List[VirtualRecipe]:
        return [r for r in self.recipes if r.station == station]

    def _render_screen(self) -> Tuple[Image.Image, List[Dict[str, Any]]]:
        img = self._base_image()
        draw = ImageDraw.Draw(img)
        items: List[Dict[str, Any]] = []

        if self.screen == "network_disconnect":
            items.append(make_item("与三角洲行动网络断开", 960, 460, width=380, height=40))
            items.append(make_item("确认重连", 960, 600, width=180, height=46))
            return img, items

        if self.screen == "popup":
            items.append(make_item("限时活动公告", 960, 220, width=280, height=44))
            if self.popup_tier == 1:
                items.append(make_item("按空格继续", 960, 1000, width=180, height=34))
            elif self.popup_tier == 2:
                items.append(make_item("Esc", 120, 1010, width=60, height=28))
                items.append(make_item("关闭", 180, 1010, width=70, height=28))
            else:
                items.append(make_item("我知道了", 960, 820, width=160, height=44))
            return img, items

        if self.screen == "mode_select":
            items.extend([
                make_item("常驻", 420, 55, width=90, height=28),
                make_item("精选", 620, 55, width=90, height=28),
                make_item("战役", 820, 55, width=90, height=28),
                make_item(self.mode_selected, 260, 230, width=240, height=56),
                make_item("烽火地带", 216, 946, width=160, height=36),
                make_item("全面战场", 720, 946, width=160, height=36),
                make_item("前往游玩", 186 if self.mode_selected == "烽火地带" else 720, 990, width=180, height=42),
                make_item("选择", 180, 1050, width=80, height=28),
            ])
            return img, items

        if self.screen == "combat":
            items.extend([
                make_item("继续游戏", 960, 420, width=180, height=40),
                make_item("退出战局", 960, 520, width=180, height=40),
            ])
            return img, items

        if self.screen == "lobby":
            items.extend([
                make_item(f"CN UID: {self.cnuid}", 220, 38, width=280, height=24),
                make_item("仓库", 520, 62, width=90, height=30),
                make_item("特勤处", 980, 62, width=110, height=30),
                make_item("交易行", 1220, 62, width=110, height=30),
            ])
            return img, items

        if self.screen == "overview":
            items.extend([
                make_item(f"CN UID: {self.cnuid}", 220, 38, width=280, height=24),
                make_item("仓库", 520, 62, width=90, height=30),
                make_item("特勤处", 980, 62, width=110, height=30),
                make_item("交易行", 1220, 62, width=110, height=30),
            ])
            for key, (sx, sy, label) in STATION_POSITIONS.items():
                st = self.stations[key]
                items.append(make_item(label, sx, sy, width=130, height=32))
                if not st.obscured_level and not (self.preparation_guide and key == "pharmacy_station"):
                    items.append(make_item(f"Lv.{st.level}", sx, sy + 42, width=70, height=24))
                if st.state == "idle":
                    if not (self.preparation_guide and key == "tech_center"):
                        items.append(make_item("空闲中", sx, sy + 185, width=100, height=28))
                elif st.state == "producing":
                    h, rem = divmod(max(1, int(st.remaining_seconds)), 3600)
                    m, sec = divmod(rem, 60)
                    items.append(make_item(f"{h:02d}:{m:02d}:{sec:02d}", sx, sy + 170, width=110, height=26))
                elif st.state == "complete":
                    # Yellow highlight band inside _station_slot_highlight_roi (HSV ~ [28, 210, 240])
                    draw.rectangle([sx - 55, sy + 120, sx + 55, sy + 210], fill=(245, 215, 35))
                    if st.item_name:
                        # Title sits in _collection_card_matches ROI: y + 0.06h..0.10h -> y + 65..108
                        items.append(make_item(st.item_name, sx + 20, sy + 85, width=180, height=26))
            if self.preparation_guide:
                items.extend([
                    make_item("战前准备", int(WIDTH * 0.054), int(HEIGHT * 0.377), width=110, height=28),
                    make_item("已为您选择了适合的地图，并配置了标准制式装备券，开",
                              int(WIDTH * 0.142), int(HEIGHT * 0.412), width=360, height=26),
                    make_item("了解", int(WIDTH * 0.068), int(HEIGHT * 0.595), width=80, height=30),
                ])
            if self.warehouse_full_notice:
                items.append(make_item("仓库空间不足，无法领取", 960, 165, width=320, height=34))
            return img, items

        if self.screen == "reward_popup":
            items.extend([
                make_item("获得奖励", 960, 260, width=220, height=48),
                make_item("继续", 960, 995, width=120, height=36),
            ])
            return img, items

        if self.screen in ("station_recipes", "recipe_detail", "recipe_producing", "fill_confirm"):
            items.extend([
                make_item(f"CN UID: {self.cnuid}", 220, 38, width=280, height=24),
                make_item("价格", 113, 119, width=70, height=24),
                make_item("品质", 247, 120, width=70, height=24),
                make_item("全部类型", 407, 119, width=100, height=24),
                make_item("Esc", 113, 1053, width=50, height=24),
                make_item("返回", 148, 1050, width=60, height=24),
            ])
            st_recipes = self._station_recipes(self.active_station or "tech_center")
            page_recipes = [r for r in st_recipes if r.page == self.recipe_page]
            if self.recipe_page == 0:
                items.append(make_item("已解锁", 120, 150, width=80, height=22))
            for idx, r in enumerate(page_recipes):
                # Inside recipe scan bounds: x in [0.095w..0.28w]=[182..537], y in [0.15h..0.91h]=[162..982]
                items.append(make_item(r.item_name, 310, 220 + idx * 92, width=220, height=30))
            if self.screen in ("recipe_detail", "recipe_producing", "fill_confirm") and self.selected_recipe is not None:
                r = self.selected_recipe
                items.extend([
                    make_item(f"{r.item_name}*{r.output_quantity}", 900, 175, width=280, height=32),
                    make_item("参考价格", 689, 219, width=110, height=24),
                    make_item("交易行税后价", 700, 265, width=140, height=24),
                    make_item(f"{r.tax_after_unit_price:,}", 910, 265, width=110, height=24),
                ])
                if self.screen == "recipe_detail":
                    if r.missing_materials and not self.materials_filled:
                        items.append(make_item("一键补齐", 1640, 955, width=180, height=46))
                    else:
                        items.append(make_item("生产", 1640, 955, width=180, height=46))
                elif self.screen == "recipe_producing":
                    h, rem = divmod(max(1, int(r.duration_seconds)), 3600)
                    m, sec = divmod(rem, 60)
                    # Inside remaining_time ROI: x in [1305..1862], y in [885..993]
                    items.append(make_item(f"剩余时间 {h:02d}:{m:02d}:{sec:02d}", 1560, 920, width=240, height=28))
                    items.append(make_item("中止", 1640, 960, width=140, height=36))
                elif self.screen == "fill_confirm":
                    items.append(make_item("一键补齐清单", 960, 152, width=220, height=32))
                    cost = self._current_fill_cost()
                    row_y = 330
                    missing_items = list(r.missing_materials.items())
                    # Distribute total cost accurately across missing rows
                    per_row = self._split_fill_costs(r, cost)
                    for mat_name, qty in missing_items:
                        row_amt = per_row[mat_name]
                        # Material crop is x in [576..1536], y in [237..691] (width=960)
                        # parse_fill_rows expects money at local x > 0.7 * 960 = 672 -> global x > 1248
                        items.append(make_item(f"{mat_name}x{qty}", 760, row_y, width=220, height=28))
                        items.append(make_item("交易行", 760, row_y + 34, width=90, height=22))
                        items.append(make_item(f"{row_amt:,}", 1380, row_y + 8, width=130, height=26))
                        row_y += 90
                    # Green fill-confirm button inside FILL_CONFIRM_ROI (x: 768..1152, y: 594..896)
                    # AND fill_confirm_cost ROI (x: 825..1094, y: 594..896).
                    # OpenCV HSV [55..100, 70..255, 50..255] -> RGB (20, 190, 95) has H~73, S~228, V~190!
                    draw.rectangle([860, 720, 1060, 790], fill=(20, 190, 95))
                    items.append(make_item(f"{cost:,}", 960, 755, width=140, height=32))
                    items.append(make_item("Esc", 1375, 943, width=50, height=24))
                    items.append(make_item("返回", 1419, 942, width=60, height=24))
            return img, items

        if self.screen == "market_buy":
            items.extend([
                make_item("购买", 420, 120, width=90, height=30),
                make_item("出售", 640, 120, width=90, height=30),
                make_item("交易记录", 860, 120, width=120, height=30),
                make_item("Esc 返回", 140, 1040, width=120, height=28),
            ])
            return img, items

        if self.screen == "market_sell_overview":
            items.extend([
                make_item("购买", 420, 120, width=90, height=30),
                make_item("出售", 640, 120, width=90, height=30),
                make_item("交易记录", 860, 120, width=120, height=30),
                make_item("请选择要上架的道具", 1450, 120, width=260, height=30),
                make_item(f"上架数量 {self.used_sale_slots}/{self.max_sale_slots}", 1740, 120, width=160, height=28),
                make_item("查看", 420, 420, width=80, height=28),
                make_item("下架", 520, 420, width=80, height=28),
                make_item("Esc 返回", 140, 1040, width=120, height=28),
            ])
            if self.sale_success_notice:
                items.append(make_item(f"{self.sale_success_notice}已成功上架", 960, 180, width=360, height=34))
            # Draw white scrollbar thumb at x=round(1920*0.9492)=1822 within y in [162..990]
            thumb_top = 180 + self.inventory_scroll_page * 90
            draw.rectangle([1818, thumb_top, 1828, min(980, thumb_top + 120)], fill=(220, 220, 220))
            # Inventory grid region: x in [1234..1818], y in [162..990]
            for idx, inv in enumerate(self.inventory):
                if inv.quantity <= 0:
                    continue
                col = idx % 3
                row = idx // 3
                cx = 1310 + col * 170
                cy = 220 + row * 120
                items.append(make_item(inv.item_name, cx, cy, width=140, height=26))
            return img, items

        if self.screen == "market_sell_detail" and self.selected_sale_item is not None:
            inv = self.selected_sale_item
            qty = self.sale_quantity
            total_income = inv.expected_income_per_unit * qty
            avail_slots = max(0, self.max_sale_slots - self.used_sale_slots)
            items.extend([
                make_item("出售", 640, 120, width=90, height=30),
                # TRADING_HOUSE_SELL_TITLE_ROI: x in [1110..1520], y in [300..340]
                make_item(inv.item_name, 1300, 320, width=260, height=28),
                # TRADING_HOUSE_SELL_LOWEST_PRICE_ROI: x in [440..765], y in [315..370]
                make_item(f"{inv.lowest_unit_price:,}", 580, 340, width=130, height=28),
                # TRADING_HOUSE_SELL_QUANTITY_ROI: x in [1100..1280], y in [495..550]
                make_item(f"{qty}/{inv.quantity}", 1180, 520, width=90, height=26),
                # TRADING_HOUSE_SELL_SLOT_ROI: x in [1380..1560], y in [495..550]
                make_item(f"1/{avail_slots}" if not inv.single_item else "1", 1450, 520, width=90, height=26),
                # TRADING_HOUSE_SELL_EXPECTED_INCOME_ROI: x in [1160..1380], y in [670..730]
                make_item(f"{total_income:,}", 1260, 700, width=140, height=28),
                # Unique 上架 button inside TRADING_HOUSE_SELL_BUTTON_SEARCH_ROI (x: 1100..1590, y: 690..820)
                make_item("上架", 1310, 760, width=160, height=44),
                make_item("Esc 返回", 140, 1040, width=120, height=28),
            ])
            return img, items

        return img, items

    def _current_fill_cost(self) -> int:
        assert self.selected_recipe is not None
        if self.price_jump_before_confirm is not None and self.fill_reads >= 1:
            return self.selected_recipe.fill_cost + self.price_jump_before_confirm
        return self.selected_recipe.fill_cost

    def _split_fill_costs(self, recipe: VirtualRecipe, total: int) -> Dict[str, int]:
        names = list(recipe.missing_materials.keys())
        if not names:
            return {}
        base = total // len(names)
        result = {n: base for n in names}
        result[names[-1]] += total - base * len(names)
        return result

    # --- Screen capture & OCR ---
    def take_screenshot(self, window_title: str = "三角洲行动") -> str:
        self._tick_step()
        if self.window_loss_on_capture is not None and self._capture_count >= self.window_loss_on_capture:
            self.window_open = False
            raise RuntimeError(f'Unable to capture window: "{window_title}"')
        if not self.window_open:
            raise RuntimeError(f'Unable to capture window: "{window_title}"')
        self._capture_count += 1
        img, items = self._render_screen()
        tracked = _attach_roi_tracking(img, items, screen_tag=self.screen)
        key = f"virtual://frame_{self._capture_count:04d}_{self.screen}"
        self._frames[key] = tracked
        self.record("capture", frame=key, screen=self.screen)
        return key

    def load_screenshot(self, path: str) -> Image.Image:
        return self._frames[path]

    def read_rapidocr_items(self, screenshot: Image.Image) -> Dict[str, Any]:
        # Handle green-filtered binary mask created inside read_rapidocr_value("fill_confirm_cost").
        if not hasattr(screenshot, "_vg_items"):
            if self.screen == "fill_confirm" and self.selected_recipe is not None:
                cost = self._current_fill_cost()
                self.fill_reads += 1
                items = [make_item(f"{cost:,}", screenshot.width // 2, screenshot.height // 2, width=100, height=28)]
                self.record("ocr", screen=self.screen, synthetic_mask=True, count=len(items))
                return {"success": True, "items": items, "engine": "virtual"}
            if self.screen == "market_sell_detail" and self.selected_sale_item is not None:
                # Matches read_market_sale_detail_state() vertical ROI strip layout on 1920x1080.
                inv = self.selected_sale_item
                qty = self.sale_quantity
                total_income = inv.expected_income_per_unit * qty
                avail_slots = max(0, self.max_sale_slots - self.used_sale_slots)
                items = [
                    make_item(inv.item_name, 140, 36, width=200, height=24),
                    make_item(f"{inv.lowest_unit_price:,}", 140, 115, width=120, height=24),
                    make_item(f"{qty}/{inv.quantity}", 140, 202, width=90, height=24),
                    make_item(f"1/{avail_slots}" if not inv.single_item else "1", 140, 289, width=90, height=24),
                    make_item(f"{total_income:,}", 140, 379, width=120, height=24),
                    make_item("上架物品", 140, 481, width=120, height=24),
                ]
                self.record("ocr", screen=self.screen, synthetic_strip=True, count=len(items))
                return {"success": True, "items": items, "engine": "virtual"}
            return {"success": False, "items": [], "engine": "virtual"}
        items = list(screenshot._vg_items)
        self.record("ocr", screen=getattr(screenshot, "_vg_screen_tag", self.screen), size=list(screenshot.size), count=len(items))
        return {"success": bool(items), "items": items, "engine": "virtual"}

    # --- Input transitions ---
    def click(self, x: int, y: int, window_title: str, background: bool = False) -> bool:
        self._input_count += 1
        self._tick_step()
        super().click(x, y, window_title, background=background)
        self._handle_click(int(x), int(y))
        return True

    def scroll(self, x: int, y: int, window_title: str, wheel_delta: int = -720, background: bool = False) -> bool:
        self._input_count += 1
        self._tick_step()
        super().scroll(x, y, window_title, wheel_delta=wheel_delta, background=background)
        if self.screen == "station_recipes":
            st_recipes = self._station_recipes(self.active_station or "")
            max_page = max((r.page for r in st_recipes), default=0)
            if wheel_delta >= 10000:
                self.recipe_page = 0
            elif wheel_delta < 0:
                self.recipe_page = min(max_page, self.recipe_page + 1)
            else:
                self.recipe_page = max(0, self.recipe_page - 1)
        elif self.screen == "market_sell_overview":
            if wheel_delta <= -10000:
                self.inventory_scroll_page = 0
            elif wheel_delta > 0:
                self.inventory_scroll_page = min(2, self.inventory_scroll_page + 1)
            else:
                self.inventory_scroll_page = max(0, self.inventory_scroll_page - 1)
        return True

    def press_key(self, key_name: str, delay_ms: int = 100, hwnd: Optional[int] = None) -> bool:
        self._input_count += 1
        self._tick_step()
        super().press_key(key_name, delay_ms=delay_ms, hwnd=hwnd)
        k = key_name.lower()
        if k == "space":
            if self.screen == "popup" and self.popup_tier == 1:
                self.popup_tier = None
                self.screen = "mode_select"
            elif self.screen == "overview" and self.preparation_guide and not self.guide_sticky:
                self.preparation_guide = False
            elif self.screen == "reward_popup":
                self.reward_spaces_left -= 1
                if self.reward_spaces_left <= 0:
                    st = self.stations[self.reward_station]
                    if st.item_name:
                        self._add_inventory(st.item_name, st.output_quantity)
                    st.state = "idle"
                    st.item_name = None
                    st.remaining_seconds = 0
                    st.obscured_level = False
                    self.reward_station = None
                    self.screen = "overview"
        elif k in ("esc", "escape"):
            if self.screen == "popup" and self.popup_tier == 2:
                self.popup_tier = None
                self.screen = "mode_select"
            elif self.screen == "fill_confirm":
                self.screen = "recipe_detail"
            elif self.screen in ("recipe_detail", "station_recipes", "recipe_producing"):
                self.selected_recipe = None
                self.active_station = None
                self.materials_filled = False
                self.fill_reads = 0
                self.screen = "overview"
            elif self.screen == "market_sell_detail":
                self.selected_sale_item = None
                self.screen = "market_sell_overview"
            elif self.screen in ("market_buy", "market_sell_overview"):
                self.sale_success_notice = None
                self.screen = "lobby"
        return True

    def _add_inventory(self, item_name: str, quantity: int) -> None:
        for inv in self.inventory:
            if inv.item_name == item_name:
                inv.quantity += quantity
                return
        # Default fallback quote if not pre-configured
        self.inventory.append(
            VirtualInventoryItem(
                item_name=item_name,
                quantity=quantity,
                lowest_unit_price=55000,
                expected_income_per_unit=50000,
            )
        )

    def _handle_click(self, x: int, y: int) -> None:
        if self.screen == "network_disconnect":
            if abs(x - 960) <= 130 and abs(y - 600) <= 45:
                if not self.reconnect_fails:
                    self.network_disconnect = False
                    self.screen = "lobby"
            return

        if self.screen == "popup" and self.popup_tier == 3:
            if abs(x - 960) <= 120 and abs(y - 820) <= 40:
                self.popup_tier = None
                self.screen = "mode_select"
            return

        if self.screen == "mode_select":
            if abs(x - 216) <= 100 and 860 <= y <= 975:
                self.mode_selected = "烽火地带"
            elif self.mode_selected == "烽火地带" and abs(x - 186) <= 120 and abs(y - 990) <= 40:
                self.screen = "lobby"
            return

        if self.screen == "lobby":
            if abs(x - 980) <= 90 and y < 130:
                self.screen = "overview"
            elif abs(x - 1220) <= 90 and y < 130:
                self.screen = "market_buy"
            return

        if self.screen == "overview":
            if abs(x - 1220) <= 90 and y < 130:
                self.warehouse_full_notice = False
                self.screen = "market_buy"
                return
            for key, (sx, sy, _) in STATION_POSITIONS.items():
                if abs(x - sx) <= 140 and sy - 40 <= y <= sy + 260:
                    st = self.stations[key]
                    if st.state == "complete":
                        if st.warehouse_full:
                            self.warehouse_full_notice = True
                        else:
                            self.warehouse_full_notice = False
                            self.reward_station = key
                            self.reward_spaces_left = max(1, st.reward_spaces_needed)
                            self.screen = "reward_popup"
                    elif st.state == "idle":
                        self.warehouse_full_notice = False
                        self.active_station = key
                        self.recipe_page = 0
                        self.selected_recipe = None
                        self.materials_filled = False
                        self.fill_reads = 0
                        self.screen = "station_recipes"
                    return
            return

        if self.screen in ("station_recipes", "recipe_detail"):
            st_recipes = [r for r in self._station_recipes(self.active_station or "") if r.page == self.recipe_page]
            for idx, r in enumerate(st_recipes):
                ry = 220 + idx * 92
                if 180 <= x <= 530 and abs(y - ry) <= 35:
                    self.selected_recipe = r
                    self.materials_filled = False
                    self.fill_reads = 0
                    self.screen = "recipe_detail"
                    return
            if self.screen == "recipe_detail" and self.selected_recipe is not None:
                if abs(x - 1640) <= 130 and abs(y - 955) <= 45:
                    if self.selected_recipe.missing_materials and not self.materials_filled:
                        self.fill_reads = 0
                        self.screen = "fill_confirm"
                    else:
                        st = self.stations[self.active_station]
                        st.state = "producing"
                        st.item_name = self.selected_recipe.item_name
                        st.output_quantity = self.selected_recipe.output_quantity
                        st.remaining_seconds = self.selected_recipe.duration_seconds
                        self.screen = "recipe_producing"
            return

        if self.screen == "fill_confirm" and self.selected_recipe is not None:
            if 840 <= x <= 1080 and 700 <= y <= 810:
                cost = self._current_fill_cost()
                self.total_fill_spent += cost
                if self.ambiguous_payment:
                    # Leave popup / hide produce button to trigger ambiguous payment stop
                    self.screen = "station_recipes"
                else:
                    self.materials_filled = True
                    self.screen = "recipe_detail"
            return

        if self.screen == "market_buy":
            if abs(x - 640) <= 90 and y < 180:
                self.sale_success_notice = None
                self.inventory_scroll_page = 0
                self.screen = "market_sell_overview"
            return

        if self.screen == "market_sell_overview":
            for idx, inv in enumerate(self.inventory):
                if inv.quantity <= 0:
                    continue
                col = idx % 3
                row = idx // 3
                cx = 1310 + col * 170
                cy = 220 + row * 120
                if abs(x - cx) <= 80 and cy - 30 <= y <= cy + 80:
                    self.selected_sale_item = inv
                    self.sale_quantity = inv.quantity
                    self.sale_success_notice = None
                    self.screen = "market_sell_detail"
                    return
            return

        if self.screen == "market_sell_detail" and self.selected_sale_item is not None:
            if abs(x - 1310) <= 120 and abs(y - 760) <= 45:
                inv = self.selected_sale_item
                qty = self.sale_quantity
                inv.quantity -= qty
                self.used_sale_slots += 1
                self.listed_sales.append({"itemName": inv.item_name, "quantity": qty})
                self.sale_success_notice = inv.item_name
                # Listing frees warehouse space for any warehouse-full station!
                for st in self.stations.values():
                    if st.warehouse_full:
                        st.warehouse_full = False
                self.selected_sale_item = None
                self.screen = "market_sell_overview"
            return


def make_prepared_market(
    recipes: List[VirtualRecipe],
    *,
    extra_curves: Optional[Dict[str, Dict[str, Any]]] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Build a valid ``prepared`` dict matching ``daily_strategy.prepare()`` output."""
    now = now or datetime.now(CHINA)
    ts = (now - timedelta(minutes=5)).isoformat()
    selected = []
    curves: Dict[str, Dict[str, Any]] = {}
    by_station: Dict[str, List[Dict[str, Any]]] = {}

    for r in recipes:
        gross_unit = int(round(r.tax_after_unit_price / 0.87))
        expected_rev = r.tax_after_unit_price * r.output_quantity
        est_cost = sum(m["count"] * m["perPrice"] for m in r.materials) if r.materials else r.fill_cost
        profit = expected_rev - est_cost
        hour_profit = profit * 3600 / max(1, r.duration_seconds)
        entry = {
            "station": r.station,
            "itemName": r.item_name,
            "objectID": f"obj_{r.item_name}",
            "materials": r.materials,
            "marketUnitPrice": gross_unit,
            "requiredLevel": r.required_level,
            "profit": profit,
            "hourProfit": hour_profit,
            "timestamp": ts,
            "conservativeRevenue": expected_rev,
            "conservativeHourProfit": hour_profit,
            "economics": {
                "expectedRevenue": expected_rev,
                "estimatedCost": est_cost,
                "unitExpectedRevenue": r.tax_after_unit_price,
                "outputQuantity": r.output_quantity,
                "durationSeconds": r.duration_seconds,
                "source": "market_api",
            },
        }
        by_station.setdefault(r.station, []).append(entry)
        curves[r.item_name] = {
            "current": gross_unit,
            "median": gross_unit,
            "sellFloor": gross_unit,
            "sell": True,
            "timestamp": ts,
        }

    if extra_curves:
        for name, c in extra_curves.items():
            curves[name] = {**c, "timestamp": c.get("timestamp", ts)}

    for station, items in by_station.items():
        selected.append({**items[0], "alternatives": items[1:]})

    base_plan = {
        "createdAt": ts,
        "source": "virtual",
        "metric": "hour",
        "sourceVersion": "202612142300",
        "selected": selected,
        "skipped": [],
    }
    plan = {**base_plan, "plansByLevel": {"1": base_plan, "2": base_plan, "3": base_plan}}
    return {
        "plan": plan,
        "curves": curves,
        "unavailable": {},
        "sales": {},
        "dueStations": [],
        "idleStations": list(by_station.keys()),
        "gameRequired": True,
    }
