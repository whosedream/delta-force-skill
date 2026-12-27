"""Small Windows control panel; workers run in separate Python processes."""

import ctypes
import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

from scripts.app_paths import app_root, is_frozen
from scripts.config import load_config, save_config
from scripts.desktop_runtime import DEFAULTS, detect_game_paths, validate_paths
from scripts.device_activity import ActivityMonitor, format_takeover_event
from scripts.operation_control import RunControl, PanelAlreadyRunning, WorkMode, require_permission
from scripts.tray import TrayIcon
import win32gui
import win32process

ROOT = app_root()


def build_worker_command(args):
    if is_frozen():
        return [sys.executable, "--worker", *args]
    return [sys.executable, "-u", "-X", "utf8", *args]


STATIONS = {"tech_center": "技术中心", "workbench": "工作台",
            "pharmacy_station": "制药台", "armor_bench": "防具台"}


def read_dashboard_snapshot(root=None, now=None):
    """Read-only summary of the latest account's 4 stations and pending sales."""
    base = Path(root) if root is not None else ROOT
    now = now or datetime.now()
    path = base / "logs" / "production_state.json"
    stations_map = {}
    batches = {}
    account_id = ""
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            accounts = raw.get("accounts") or {}
            account_id = raw.get("lastCnuid") or (next(iter(accounts), "") if accounts else "")
            if account_id and account_id in accounts:
                acc = accounts[account_id] or {}
                stations_map = acc.get("stations") or {}
                batches = acc.get("saleBatches") or {}
            else:
                stations_map = raw.get("stations") or {}
                batches = raw.get("saleBatches") or {}
        except (OSError, json.JSONDecodeError, TypeError, AttributeError):
            pass

    station_lines = {}
    for key, label in STATIONS.items():
        info = stations_map.get(key)
        if not isinstance(info, dict) or not info.get("itemName"):
            station_lines[key] = f"{label}：空闲 / 待首次识别"
            continue
        item_name = info["itemName"]
        due_raw = info.get("nextCollectAt")
        if due_raw:
            try:
                due_dt = datetime.fromisoformat(due_raw)
                if due_dt <= now:
                    due_txt = "已到期，等待领取"
                elif due_dt.date() == now.date():
                    due_txt = f"预计今天 {due_dt:%H:%M} 到期"
                else:
                    due_txt = f"预计 {due_dt:%m-%d %H:%M} 到期"
            except ValueError:
                due_txt = f"预计 {due_raw} 到期"
        else:
            due_txt = "生产中"
        station_lines[key] = f"{label}：{item_name}（{due_txt}）"

    pending = sum(1 for b in batches.values() if isinstance(b, dict) and b.get("status") == "pending")
    review = sum(1 for b in batches.values() if isinstance(b, dict) and b.get("status") in ("submitting", "needs_review"))
    listed = sum(1 for b in batches.values() if isinstance(b, dict) and b.get("status") == "listed")
    sales_text = f"仓库待售：{pending} 批待售（历史已确认上架 {listed} 批，上架不代表成交）"
    if review:
        sales_text += f"  |  ⚠ {review} 批结果待核对"
    if account_id:
        sales_text += f"  |  账号尾号 {account_id[-4:]}"
    return {"stations": station_lines, "sales": sales_text, "pending": pending, "review": review}


class ControlPanel(tk.Tk):
    def __init__(self, start_automation=False, *, e2e_test=False, verify_at=None, reserve=False,
                 workbench_preview=False, workbench_trial=None):
        self.workbench_preview = workbench_preview
        self.workbench_trial = workbench_trial
        self.e2e_test = e2e_test
        self.verify_at = verify_at
        self.exit_after_verification = reserve and len(verify_at) == 1
        self.pending_checks = []
        self.permission = RunControl()
        super().__init__()
        self.title("三角洲 · 特勤处助手")
        width, height = min(1000, self.winfo_screenwidth() - 60), min(880, self.winfo_screenheight() - 100)
        self.geometry(f'{width}x{height}')
        self.minsize(min(900, width), min(760, height))
        self.option_add("*Font", ("Microsoft YaHei UI", 11))
        self.process = None
        self.events = queue.Queue()
        self.stop_file = None
        self.config_data = load_config()
        desktop = {**DEFAULTS, **self.config_data.get("desktop", {})}
        if not desktop.get("launcher_path") or not desktop.get("game_root"):
            detected = detect_game_paths()
            if not desktop.get("launcher_path") and detected.get("launcher_path"):
                desktop["launcher_path"] = detected["launcher_path"]
            if not desktop.get("game_root") and detected.get("game_root"):
                desktop["game_root"] = detected["game_root"]
        market = self.config_data.get("market_production", {})
        sale = self.config_data.get("sale_test", {})
        schedule = self.config_data.get("automation", {})
        self.interval = tk.StringVar(value=str(schedule.get("interval_minutes", 30)))
        self.start_delay = tk.StringVar(value=str(schedule.get("start_delay_minutes", 0)))
        self.idle_minutes = tk.StringVar(value=str(schedule.get("idle_minutes", 1)))
        self.defer_when_active = tk.BooleanVar(value=True)
        self.close_after_round = tk.BooleanVar(value=schedule.get("close_game_after_round", True))
        self.strategy_enabled = tk.BooleanVar(value=True)
        self.purchase_limit = tk.StringVar(value=str(schedule.get('round_purchase_limit', 1000000)))
        self.values = {key: tk.StringVar(value=str(value)) for key, value in desktop.items() if key != "auto_start"}
        saved_desktop = self.config_data.get("desktop") or {}
        self.auto_start = tk.BooleanVar(value=saved_desktop.get("auto_start", True))
        self.source = tk.StringVar(value=market.get("source", "kkrb"))
        self.metric = tk.StringVar(value=market.get("metric", "hour"))
        self.age = tk.StringVar(value=str(market.get("max_price_age_minutes", 120)))
        saved_levels = market.get("station_levels") or {}
        has_any_saved = any(isinstance(v, int) for v in saved_levels.values())
        self.levels = {
            key: tk.StringVar(value=str(saved_levels.get(key) if isinstance(saved_levels.get(key), int) else (0 if has_any_saved else 3)))
            for key in STATIONS
        }
        self.sale_name = tk.StringVar(value=sale.get("item_name", ""))
        self.sale_quantity = tk.StringVar(value=str(sale.get("quantity", 1)))
        self.sale_minimum = tk.StringVar(value=str(sale.get("minimum_unit_price", 1)))
        self.status = tk.StringVar(value="就绪 · 点击上方「开启自动收菜」即可开始")
        self.mode_text = tk.StringVar(value="工作模式 · 已暂停，不会启动游戏或操作键鼠")
        self.stage_text = tk.StringVar(value='当前阶段：未运行　｜　本轮耗时：0 / 300 秒　｜　补料：0 / 1,000,000')
        self.next_text = tk.StringVar(value='下次检查：等待点击「开启自动收菜」')
        self.station_vars = {key: tk.StringVar(value=f"{label}：读取中…") for key, label in STATIONS.items()}
        self.sales_summary_var = tk.StringVar(value="仓库待售：读取中…")
        self.round_started = None
        self.phase = '未运行'
        self.spent = 0
        self.last_elapsed = 0
        self.game_active = False
        self._last_dashboard_refresh = 0.0
        outer = ttk.Frame(self, padding=16)
        outer.pack(fill="both", expand=True)
        header = ttk.Frame(outer)
        header.pack(fill="x")
        ttk.Label(header, text="三角洲 · 一键收菜助手", font=("Microsoft YaHei UI", 18, "bold")).pack(side="left")
        admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
        ttk.Label(
            header,
            text="管理员权限" if admin else "⚠ 普通权限（请右键以管理员身份运行）",
            foreground="#0b6b3a" if admin else "#b00020",
        ).pack(side="right", pady=6)
        ttk.Label(outer, textvariable=self.mode_text, font=("Microsoft YaHei UI", 13, "bold"), wraplength=940).pack(anchor="w", pady=(8, 4))
        mode_actions = ttk.Frame(outer)
        mode_actions.pack(fill="x", pady=4)
        ttk.Button(mode_actions, text="预约到期验收" if self.verify_at else "开启自动收菜",
                   command=self.enable_auto).pack(side="left", padx=(0, 12))
        ttk.Button(mode_actions, text="取消预约并停止" if self.verify_at else "暂停（进入工作模式）",
                   command=self.stop).pack(side="left", padx=(0, 12))
        ttk.Button(mode_actions, text="检查环境",
                   command=lambda: self.run(["-m", "scripts.desktop_runtime", "check"])).pack(side="left")
        if self.e2e_test:
            ttk.Label(outer, text="临时实机测试：忽略键鼠活动，仅运行一轮；停止按钮仍有效。", foreground='#b00020').pack(anchor='w')
        elif self.verify_at:
            times = '、'.join(t.strftime('%m-%d %H:%M:%S') for t in self.verify_at)
            ending = '本次任务结束后退出助手。' if self.exit_after_verification else ''
            if self.workbench_preview:
                ending = '只核对工作台详情，不领取、补料、制造或上架。'
            elif self.workbench_trial:
                ending = '只试产工作台，可能补料，不领取或上架。'
            ttk.Label(outer, text=f'验收时间 {times}。等待时可正常使用电脑，提前 30 秒开始接管保护。{ending}').pack(anchor='w')
        ttk.Label(outer, textvariable=self.stage_text, wraplength=940).pack(anchor='w', pady=(4, 2))
        ttk.Label(outer, textvariable=self.next_text, wraplength=940).pack(anchor='w', pady=(0, 8))
        tabs = ttk.Notebook(outer)
        tabs.pack(fill="x")
        home_tab = ttk.Frame(tabs, padding=12)
        advanced_tab = ttk.Frame(tabs, padding=12)
        sale_tab = ttk.Frame(tabs, padding=12)
        tabs.add(home_tab, text="一键收菜")
        tabs.add(advanced_tab, text="高级设置")
        tabs.add(sale_tab, text="单次出售测试")

        # Tab 1: One-click harvest dashboard + minimal path confirmation
        board = ttk.LabelFrame(home_tab, text="当前特勤处与仓库状态", padding=10)
        board.pack(fill="x", pady=(0, 10))
        board.columnconfigure(0, weight=1)
        board.columnconfigure(1, weight=1)
        for idx, key in enumerate(STATIONS):
            ttk.Label(board, textvariable=self.station_vars[key]).grid(
                row=idx // 2, column=idx % 2, sticky="w", padx=(0, 18), pady=3
            )
        sales_row = ttk.Frame(board)
        sales_row.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        ttk.Label(sales_row, textvariable=self.sales_summary_var).pack(side="left")
        ttk.Button(sales_row, text="刷新状态", command=self.refresh_dashboard).pack(side="right")

        paths_box = ttk.LabelFrame(home_tab, text="游戏路径（已自动扫描，首次核对一次即可）", padding=10)
        paths_box.pack(fill="x")
        paths_box.columnconfigure(1, weight=1)
        for row_idx, (key, label) in enumerate((("launcher_path", "启动器程序"), ("game_root", "游戏目录"))):
            ttk.Label(paths_box, text=label).grid(row=row_idx, column=0, sticky="w", pady=4)
            ttk.Entry(paths_box, textvariable=self.values[key]).grid(row=row_idx, column=1, sticky="ew", padx=10)
            ttk.Button(paths_box, text="浏览…", command=lambda k=key: self.browse(k)).grid(row=row_idx, column=2)
        path_actions = ttk.Frame(paths_box)
        path_actions.grid(row=2, column=0, columnspan=3, sticky="w", pady=(6, 2))
        ttk.Button(path_actions, text="自动扫描路径", command=self.auto_fill_paths).pack(side="left", padx=(0, 10))
        ttk.Button(path_actions, text="保存配置", command=self.save).pack(side="left", padx=(0, 10))
        ttk.Label(
            path_actions,
            text="游戏请用 1920×1080 窗口模式并保持启动器已登录；后台守候期间可正常用电脑。",
        ).pack(side="left")

        # Tab 2: Advanced settings (pre-configured with sensible defaults)
        row = ttk.Frame(advanced_tab)
        row.pack(fill="x", pady=4)
        ttk.Checkbutton(row, text="游戏未运行时自动启动", variable=self.auto_start).pack(side="left", padx=(0, 16))
        for key, label in (("width", "游戏窗口宽"), ("height", "游戏窗口高"), ("wait_seconds", "启动等待(秒)")):
            ttk.Label(row, text=label).pack(side="left", padx=(8, 4))
            ttk.Entry(row, textvariable=self.values[key], width=6).pack(side="left")

        row = ttk.Frame(advanced_tab)
        row.pack(fill="x", pady=6)
        ttk.Label(row, text="制造台等级上限：").pack(side="left", padx=(0, 8))
        for key, label in STATIONS.items():
            ttk.Label(row, text=label).pack(side="left", padx=(0, 4))
            ttk.Combobox(row, textvariable=self.levels[key], values=(0, 1, 2, 3), state="readonly", width=3).pack(side="left", padx=(0, 12))
        ttk.Label(
            advanced_tab,
            text="提示：等级上限 0 = 跳过该台；设为 3 会按游戏内实际等级（Lv.1–3）自动选品，一般无需手动改。",
        ).pack(anchor="w", pady=(0, 6))

        row = ttk.Frame(advanced_tab)
        row.pack(fill="x", pady=4)
        for label, var, w in (("检查间隔(分)", self.interval, 5), ("首次延迟(分)", self.start_delay, 5),
                              ("开游戏前空闲等待(分,0立即)", self.idle_minutes, 4), ("每轮补料上限(哈夫币)", self.purchase_limit, 10)):
            ttk.Label(row, text=label).pack(side="left", padx=(0, 4))
            ttk.Entry(row, textvariable=var, width=w).pack(side="left", padx=(0, 12))

        row = ttk.Frame(advanced_tab)
        row.pack(fill="x", pady=4)
        for label, var, choices in (("行情来源", self.source, ("kkrb", "shallow")), ("利润排序", self.metric, ("hour", "total"))):
            ttk.Label(row, text=label).pack(side="left", padx=(0, 6))
            ttk.Combobox(row, textvariable=var, values=choices, state="readonly", width=8).pack(side="left", padx=(0, 16))
        ttk.Label(row, text="报价最长有效(分)").pack(side="left")
        ttk.Entry(row, textvariable=self.age, width=5).pack(side="left", padx=6)

        row = ttk.Frame(advanced_tab)
        row.pack(fill="x", pady=(8, 2))
        for label, args in (("预览近期行情策略", ["automation.py", "--preview-strategy"]),
                            ("查看待售批次", ["automation.py"]),
                            ("测试完整一轮", ["automation.py", "--run", "--once"]),
                            ("仅启动游戏", ["-m", "scripts.desktop_runtime", "launch"])):
            ttk.Button(row, text=label, command=lambda a=args: self.run(a)).pack(side="left", padx=(0, 8))

        # Tab 3: Single-item manual sale test
        ttk.Label(sale_tab, text="先在游戏打开待售物品的交易行上架窗口，再读取预览。", wraplength=730).pack(anchor="w")
        ttk.Label(sale_tab, text="窗口数量须与配置一致；不执行商人出售。低于最低税后单价时停止。", wraplength=730).pack(anchor="w", pady=(4, 10))
        for label, var in (("物品完整名称", self.sale_name), ("本次上架数量", self.sale_quantity), ("最低税后单价（哈夫币）", self.sale_minimum)):
            row = ttk.Frame(sale_tab)
            row.pack(fill="x", pady=4)
            ttk.Label(row, text=label, width=20).pack(side="left")
            ttk.Entry(row, textvariable=var, width=40).pack(side="left")
        row = ttk.Frame(sale_tab)
        row.pack(anchor="w", pady=10)
        ttk.Button(row, text="读取出售预览", command=lambda: self.run(["sale_test.py"])).pack(side="left", padx=(0, 10))
        ttk.Button(row, text="执行一次测试上架", command=self.submit_sale).pack(side="left")
        ttk.Label(sale_tab, text="这里仅执行一次测试；日常自动出售直接用首页「开启自动收菜」。上架不代表成交。", wraplength=730).pack(anchor="w")

        actions = ttk.Frame(outer)
        actions.pack(fill="x", pady=8)
        ttk.Button(actions, text="保存配置", command=self.save).pack(side="left")
        ttk.Button(actions, text="退出助手", command=self.quit_assistant).pack(side="left", padx=8)
        ttk.Label(actions, textvariable=self.status).pack(side="left", padx=6)
        self.output = scrolledtext.ScrolledText(outer, height=10, wrap="word", font=("Microsoft YaHei UI", 10))
        self.output.pack(fill="both", expand=True)
        self.output.insert("end", "已就绪：点击顶部「开启自动收菜」后可最小化到托盘；后台等待期间可正常使用电脑。\n")
        self.refresh_dashboard()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.tray = TrayIcon(lambda action: self.events.put(('control', action)))
        self.monitor = ActivityMonitor(
            2,
            on_external_input=self.on_external_input,
            is_own_input=self.is_own_input,
            on_ignored_event=self.on_ignored_input,
        )
        self.monitor.__enter__()
        self.after(150, self.poll)
        if self.e2e_test:
            self.after(500, self.enable_auto)
        # Legacy --start-automation may open the panel, never grant input permission.

    def browse(self, key):
        value = filedialog.askopenfilename(filetypes=[("程序", "*.exe")]) if key == "launcher_path" else filedialog.askdirectory()
        if value:
            self.values[key].set(value)

    def auto_fill_paths(self):
        detected = detect_game_paths()
        filled = []
        for key, label in (("launcher_path", "启动器"), ("game_root", "游戏目录")):
            if detected.get(key):
                self.values[key].set(detected[key])
                filled.append(label)
        if filled:
            self.status.set("已自动填充：" + "、".join(filled))
        else:
            self.status.set("未自动找到游戏路径，请点击「浏览…」手动选择")

    def refresh_dashboard(self):
        snap = read_dashboard_snapshot(ROOT)
        for key, text in snap["stations"].items():
            if key in getattr(self, "station_vars", {}):
                self.station_vars[key].set(text)
        if hasattr(self, "sales_summary_var"):
            self.sales_summary_var.set(snap["sales"])
        self._last_dashboard_refresh = time.monotonic()

    def save(self):
        try:
            desktop = {key: var.get().strip() for key, var in self.values.items()}
            for key in ("wait_seconds", "width", "height"):
                desktop[key] = int(desktop[key])
            desktop["auto_start"] = self.auto_start.get()
            validate_paths(desktop)
            age = int(self.age.get())
            quantity = int(self.sale_quantity.get())
            minimum = int(self.sale_minimum.get())
            purchase_limit = int(self.purchase_limit.get())
            if purchase_limit <= 0:
                raise ValueError('补料上限须为正整数')
            interval, start_delay = int(self.interval.get()), int(self.start_delay.get())
            idle_minutes = int(self.idle_minutes.get())
            if not 0 <= idle_minutes <= 120:
                raise ValueError("启动前空闲等待应为 0–120 分钟（0 表示不等待）。")
            if not 1 <= interval <= 1440 or not 0 <= start_delay <= 1440:
                raise ValueError("检查间隔应为 1–1440 分钟，首次延迟应为 0–1440 分钟。")
            if age <= 0 or quantity <= 0 or minimum <= 0:
                raise ValueError("有效分钟数、上架数量和最低单价必须大于 0。")
            levels = {key: int(var.get()) for key, var in self.levels.items()}
            if not any(levels.values()):
                raise ValueError("请至少启用一个制造台。")
            self.config_data.update(desktop=desktop, price_strategy={'enabled': self.strategy_enabled.get()}, market_production={
                "source": self.source.get(), "metric": self.metric.get(),
                "station_levels": levels, "max_price_age_minutes": age},
                sale_test={"item_name": self.sale_name.get().strip(), "quantity": quantity, "minimum_unit_price": minimum},
                automation={"interval_minutes": interval, "start_delay_minutes": start_delay,
                            "idle_minutes": idle_minutes, "close_game_after_round": self.close_after_round.get(),
                            "defer_when_active": True, 'round_purchase_limit': purchase_limit})
            save_config(self.config_data)
        except (ValueError, OSError) as exc:
            messagebox.showerror("配置未保存", str(exc))
            return False
        self.status.set("配置已保存")
        return True

    def run(self, args):
        if args[0] == 'production.py' and '--run' in args:
            args = ['automation.py', *args[1:]]
        if '--run' in args or '--submit' in args or 'launch' in args:
            try:
                require_permission()
            except WorkMode as exc:
                self.status.set(str(exc))
                return
        if self.process and self.process.poll() is None:
            messagebox.showinfo("任务运行中", "请等待当前任务结束，避免同时操作游戏。")
            return
        if not self.save():
            return
        logs = ROOT / "logs" / "control"
        logs.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        self.stop_file = logs / f"{stamp}.stop"
        if args[0] in ("production.py", "automation.py") and "--run" in args:
            args = [*args, "--stop-file", str(self.stop_file)]
        is_schedule = args[0] == "automation.py" and "--run" in args and "--verify-at" not in args
        self.game_active = bool(('--verify-at' in args) or ('launch' in args) or ('--submit' in args)
                                or (('--run' in args) and not is_schedule))
        try:
            self.process = subprocess.Popen(build_worker_command(args), cwd=ROOT,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                creationflags=subprocess.CREATE_NO_WINDOW)
        except OSError as exc:
            self.game_active = False
            messagebox.showerror("启动任务失败", str(exc))
            return
        self.status.set("运行中 · " + " ".join(args[:2]))
        self.output.insert("end", f"\n任务开始，日志：{logs / (stamp + '.log')}\n")
        exit_event = 'verification_exit' if '--verify-at' in args else 'exit'
        threading.Thread(target=self.read_output, args=(self.process, logs / f"{stamp}.log", exit_event), daemon=True).start()

    def read_output(self, process, path, exit_event):
        with path.open("w", encoding="utf-8") as log:
            for line in process.stdout:
                log.write(line)
                log.flush()
                if line.startswith('@STATUS '):
                    try:
                        payload = json.loads(line[len('@STATUS '):])
                        if 'gameActive' in payload:
                            self.game_active = bool(payload['gameActive'])
                        elif 'countdown' in payload or 'roundId' in payload:
                            self.game_active = True
                        elif 'spent' in payload:
                            self.game_active = False
                    except (ValueError, TypeError):
                        pass
                self.events.put(("text", line))
        self.game_active = False
        self.events.put((exit_event, process.wait()))

    def poll(self):
        win32gui.PumpWaitingMessages()
        if self.monitor.error is not None or not self.monitor.session_is_available():
            reason = (f'设备监听异常：{self.monitor.error}' if self.monitor.error is not None
                      else '桌面不可操作；需手动恢复')
            if self.permission.automatic and self.verify_at:
                self.pending_checks.clear()
            self.game_active = False
            self.permission.pause(reason)
        mode = '自动收菜中' if self.permission.automatic else '工作模式'
        if self.verify_at and self.pending_checks and not self.permission.automatic and self.monitor.error is None:
            mode = '等待预约验收'
            self.mode_text.set('等待预约验收 · 当前不操作游戏，可正常使用电脑')
        elif self.permission.automatic and not self.verify_at:
            if getattr(self, 'game_active', False):
                self.mode_text.set('自动收菜中 · 即将/正在操作游戏（动键鼠立即暂停让出控制权）')
            else:
                self.mode_text.set('自动收菜中 · 后台守候（等待期间可正常用电脑；开游戏前 30 秒提醒）')
        else:
            self.mode_text.set(mode + ' · ' + self.permission.reason)
        self.tray.update('特勤处助手：' + mode)
        while not self.events.empty():
            kind, value = self.events.get_nowait()
            if kind == "text":
                if value.startswith('@STATUS '):
                    status = json.loads(value[len('@STATUS '):])
                    self.phase = status['phase']
                    if 'gameActive' in status:
                        self.game_active = bool(status['gameActive'])
                    if 'warehouseFull' in status:
                        self.warehouse_full = status['warehouseFull']
                    if 'roundId' in status:
                        self.round_started = time.monotonic()
                        self.game_active = True
                        self.warehouse_full = status.get('warehouseFull', [])
                    if 'spent' in status:
                        self.spent = status['spent']
                        self.round_started = None
                        self.game_active = False
                        self.last_elapsed = status['elapsedSeconds']
                        if hasattr(self, 'refresh_dashboard'):
                            self.refresh_dashboard()
                    if 'countdown' in status:
                        self.game_active = True
                        self.tray.notify(status['phase'])
                elif value.startswith('@BUDGET '):
                    self.spent = json.loads(value[len('@BUDGET '):])['spent']
                elif value.startswith('下次运行：'):
                    self.next_text.set(value.strip())
                self.output.insert("end", value)
                self.output.see("end")
            elif kind == 'ignored_takeover':
                _append_takeover_log(value)
            elif kind == 'control':
                if value == 'show':
                    self.deiconify()
                    self.lift()
                elif value == 'pause':
                    self.stop()
                elif value == 'enable':
                    self.enable_auto()
                elif value == 'quit':
                    self.quit_assistant()
                    return
            else:
                self.game_active = False
                if self.e2e_test:
                    self.permission.pause('临时测试已结束；游戏输入许可已撤销')
                    self.after(500, self.quit_assistant)
                elif kind == 'verification_exit':
                    if value != 0:
                        self.pending_checks.clear()
                    if self.permission.automatic:
                        self.permission.pause('验收失败，已停止' if value else '本轮已结束，已撤销游戏输入许可')
                    self.show_reservation()
                    if self.exit_after_verification:
                        self.quit_assistant(worker_finished=True)
                        return
                self.status.set("任务进程已结束，完整结果见上方阶段" if value == 0 else f"任务失败（{value}），请查看日志")
                self.round_started = None
                if hasattr(self, 'refresh_dashboard'):
                    self.refresh_dashboard()
        if self.verify_at:
            self.check_reservation(datetime.now())
        if hasattr(self, 'refresh_dashboard') and time.monotonic() - getattr(self, '_last_dashboard_refresh', 0.0) >= 5.0:
            self.refresh_dashboard()
        elapsed = round(time.monotonic() - self.round_started, 1) if self.round_started is not None else self.last_elapsed
        phase = {'complete': '本轮完成', 'incomplete': '本轮未完成', 'paused': '已暂停', 'failed': '本轮失败'}.get(self.phase, self.phase)
        if getattr(self, 'warehouse_full', []):
            phase += ' · 仓库空间不足：' + '、'.join(STATIONS[station] for station in self.warehouse_full)
        self.stage_text.set(f'当前阶段：{phase}　｜　本轮耗时：{elapsed} / 300 秒　｜　补料：{self.spent:,} / {self.purchase_limit.get()}')
        self.after(150, self.poll)

    def submit_sale(self):
        if messagebox.askyesno("测试上架", f"将按游戏窗口当前价格，上架 {self.sale_name.get()} × {self.sale_quantity.get()}。\n最低税后单价：{self.sale_minimum.get()} 哈夫币。\n确认执行？"):
            self.run(["sale_test.py", "--submit"])

    def stop(self):
        self.game_active = False
        self.permission.pause()
        if self.verify_at:
            self.pending_checks.clear()
            self.show_reservation()
        if self.process and self.process.poll() is None and self.stop_file:
            self.stop_file.touch()
        self.status.set("已进入工作模式，禁止后续游戏输入；已发出交易的结果仍需核对")

    def enable_auto(self):
        if self.verify_at and self.process and self.process.poll() is None:
            self.status.set('任务正在执行，不能重复预约')
            return
        if not self.save():
            return
        if self.verify_at:
            now = datetime.now()
            self.pending_checks = sorted({t for t in self.verify_at if t > now})
            self.show_reservation('预约已更新' if self.pending_checks else '验收时间已过')
            return
        if self.process and self.process.poll() is None and self.stop_file and self.stop_file.exists():
            self.status.set('上次任务正在结束，请稍后重新开启')
            return
        self.monitor.last_activity = time.monotonic()
        self.permission.enable()
        if self.process is None or self.process.poll() is not None:
            self.run(['automation.py', '--run', '--once', '--assume-idle'] if self.e2e_test else ['automation.py', '--run'])

    def show_reservation(self, detail=''):
        times = '、'.join(t.strftime('%m-%d %H:%M:%S') for t in self.pending_checks)
        line = f'已预约：{times}' if times else '没有待执行的验收预约'
        self.next_text.set(line)
        logs = ROOT / 'logs' / 'control'
        logs.mkdir(parents=True, exist_ok=True)
        with (logs / 'verification-events.txt').open('a', encoding='utf-8') as log:
            print(datetime.now().isoformat(timespec='seconds'), detail or self.permission.reason, line, file=log)

    def check_reservation(self, now):
        if not self.pending_checks or now < self.pending_checks[0] - timedelta(seconds=30):
            return
        target = self.pending_checks.pop(0)
        if now >= target or self.monitor.error is not None or not self.monitor.session_is_available():
            reason = '错过验收时间' if now >= target else '桌面不可用或监听异常'
            self.status.set(reason + '，跳过本次预约')
            self.show_reservation(f'{target} 已跳过，{reason}')
            return
        if self.process and self.process.poll() is None:
            self.status.set('已有任务运行，跳过本次预约')
            self.show_reservation(f'{target} 已跳过，已有任务运行')
            return
        self.permission.enable()
        try:
            args = ['automation.py', '--run', '--verify-at', target.isoformat()]
            if self.workbench_preview:
                args.append('--workbench-preview')
            elif self.workbench_trial:
                args.extend(['--workbench-trial', self.workbench_trial])
            self.run(args)
        finally:
            if not self.process or self.process.poll() is not None:
                if self.permission.automatic:
                    self.permission.pause('验收任务未启动，已撤销游戏输入许可')
                self.show_reservation()

    def on_ignored_input(self, detail):
        if self.permission.automatic and not self.e2e_test and isinstance(detail, dict):
            if detail.get('ignoredReason') == 'zero_delta_injected_move':
                if not self.verify_at and not getattr(self, 'game_active', True):
                    return
                now = time.monotonic()
                if now - getattr(self, '_last_zero_delta_log', 0.0) < 30.0:
                    return
                self._last_zero_delta_log = now
            self.events.put(('ignored_takeover', detail))

    def on_external_input(self):
        if self.permission.automatic and not self.e2e_test:
            # During background sleep / HTTP market check (no game countdown or game action),
            # let the user freely use their PC without killing the recurring auto-harvest schedule.
            if not self.verify_at and not getattr(self, 'game_active', True):
                return
            monitor = getattr(self, 'monitor', None)
            detail = (monitor.describe_last_external_event()
                      if monitor is not None and hasattr(monitor, 'describe_last_external_event') else None)
            detail = detail if isinstance(detail, dict) else None
            summary = format_takeover_event(detail)
            reason = f'检测到你接手电脑；需要手动恢复（{summary}）' if summary else '检测到你接手电脑；需要手动恢复'
            self.game_active = False
            self.permission.pause(reason)
            if detail:
                try:
                    logs = ROOT / 'logs' / 'control'
                    logs.mkdir(parents=True, exist_ok=True)
                    with (logs / 'takeover-events.jsonl').open('a', encoding='utf-8') as log:
                        log.write(json.dumps(detail, ensure_ascii=False) + '\n')
                except OSError:
                    pass
            if self.verify_at:
                self.pending_checks.clear()

    def is_own_input(self, point):
        hwnd = win32gui.GetForegroundWindow() if point is None else win32gui.WindowFromPoint(point)
        if hwnd and win32process.GetWindowThreadProcessId(hwnd)[1] == os.getpid():
            return True
        return point is not None and self.tray.contains(point)

    def close(self):
        if self.tray.available:
            self.withdraw()
        else:
            self.iconify()

    def quit_assistant(self, *, worker_finished=False):
        from scripts.login_schedule import mark_exit
        if not worker_finished:
            self.stop()
        mark_exit()
        self.monitor.__exit__(None, None, None)
        self.tray.close()
        self.permission.close()
        self.destroy()


def _append_takeover_log(detail):
    if not detail:
        return
    try:
        logs = ROOT / 'logs' / 'control'
        logs.mkdir(parents=True, exist_ok=True)
        with (logs / 'takeover-events.jsonl').open('a', encoding='utf-8') as log:
            log.write(json.dumps(detail, ensure_ascii=False) + '\n')
    except OSError:
        pass


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--start-automation", action="store_true", help="兼容旧入口；仅打开面板，默认工作模式")
    parser.add_argument('--scheduled', action='store_true')
    parser.add_argument('--login', action='store_true')
    parser.add_argument('--minimized', action='store_true')
    parser.add_argument('--e2e-test', action='store_true', help='临时实机测试：视为持续空闲并自动执行一轮，结束撤销许可')
    parser.add_argument('--verify-at', nargs='+', type=datetime.fromisoformat, help='仅本次面板使用的本地验收时间')
    parser.add_argument('--reserve', action='store_true', help='按本次指定时间预约验收，不立即获取游戏输入许可')
    pilot = parser.add_mutually_exclusive_group()
    pilot.add_argument('--workbench-preview', action='store_true', help='单次预约只核对工作台详情')
    pilot.add_argument('--workbench-trial', help='按已核实预览记录文件名单独试产工作台')
    parser.add_argument('--ocr-provider', choices=('cpu', 'dml'), help='显式指定 RapidOCR 后端并透传给工作子进程')
    args = parser.parse_args(argv)
    if args.ocr_provider:
        os.environ['DELTA_OCR_PROVIDER'] = args.ocr_provider
    if (args.workbench_preview or args.workbench_trial) and (not args.reserve or len(args.verify_at or []) != 1):
        parser.error('工作台预览仅适用于单次预约')
    if args.reserve and (not args.verify_at or args.scheduled or args.login or args.minimized):
        parser.error('仅可为本次可见面板明确指定的验收时间预约')
    if args.verify_at and (args.e2e_test or any(t.tzinfo is not None for t in args.verify_at)):
        parser.error('到期验收使用本地时间且必须保留接管保护')
    from scripts.login_schedule import should_start
    if args.scheduled and not should_start():
        sys.exit(0)
    try:
        panel = ControlPanel(start_automation=args.start_automation, e2e_test=args.e2e_test,
                             verify_at=args.verify_at, reserve=args.reserve, workbench_preview=args.workbench_preview,
                             workbench_trial=args.workbench_trial)
        if args.login or not args.scheduled:
            should_start(login=True)
        if args.reserve:
            panel.enable_auto()
        if args.minimized:
            panel.close()
        panel.mainloop()
    except PanelAlreadyRunning:
        print('助手已运行，请从托盘打开。')


if __name__ == "__main__":
    main()
