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
from scripts.desktop_runtime import DEFAULTS, validate_paths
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
        market = self.config_data.get("market_production", {})
        sale = self.config_data.get("sale_test", {})
        schedule = self.config_data.get("automation", {})
        self.interval = tk.StringVar(value=str(schedule.get("interval_minutes", 30)))
        self.start_delay = tk.StringVar(value=str(schedule.get("start_delay_minutes", 0)))
        self.idle_minutes = tk.StringVar(value=str(schedule.get("idle_minutes", 2)))
        self.defer_when_active = tk.BooleanVar(value=True)
        self.close_after_round = tk.BooleanVar(value=schedule.get("close_game_after_round", True))
        self.strategy_enabled = tk.BooleanVar(value=True)
        self.purchase_limit = tk.StringVar(value=str(schedule.get('round_purchase_limit', 1000000)))
        self.values = {key: tk.StringVar(value=str(value)) for key, value in desktop.items() if key != "auto_start"}
        self.auto_start = tk.BooleanVar(value=desktop["auto_start"])
        self.source = tk.StringVar(value=market.get("source", "kkrb"))
        self.metric = tk.StringVar(value=market.get("metric", "hour"))
        self.age = tk.StringVar(value=str(market.get("max_price_age_minutes", 120)))
        self.levels = {key: tk.StringVar(value=str(market.get("station_levels", {}).get(key) or 0)) for key in STATIONS}
        self.sale_name = tk.StringVar(value=sale.get("item_name", ""))
        self.sale_quantity = tk.StringVar(value=str(sale.get("quantity", 1)))
        self.sale_minimum = tk.StringVar(value=str(sale.get("minimum_unit_price", 1)))
        self.status = tk.StringVar(value="就绪 · 定时制造出售需点击启动")
        self.mode_text = tk.StringVar(value="工作模式 · 已禁止自动启动游戏和游戏输入")
        self.stage_text = tk.StringVar(value='当前阶段：未运行　｜　本轮耗时：0 / 300 秒　｜　补料：0 / 1,000,000')
        self.next_text = tk.StringVar(value='下次检查：等待手动开启自动模式')
        self.round_started = None
        self.phase = '未运行'
        self.spent = 0
        self.last_elapsed = 0
        outer = ttk.Frame(self, padding=18)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="特勤处助手", font=("Microsoft YaHei UI", 20, "bold")).pack(anchor="w")
        ttk.Label(outer, textvariable=self.mode_text, font=("Microsoft YaHei UI", 15, "bold"), wraplength=940).pack(anchor="w", pady=8)
        mode_actions = ttk.Frame(outer)
        mode_actions.pack(fill="x", pady=6)
        ttk.Button(mode_actions, text="预约到期验收" if self.verify_at else "开启自动模式",
                   command=self.enable_auto).pack(side="left", padx=(0, 12))
        ttk.Button(mode_actions, text="取消预约并停止" if self.verify_at else "立即进入工作模式",
                   command=self.stop).pack(side="left")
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
        ttk.Label(outer, text="你接手电脑后需要手动恢复。关闭窗口仅隐藏到托盘；阅读、视频或会议前请切换工作模式。", wraplength=940).pack(anchor="w", pady=4)
        ttk.Label(outer, textvariable=self.stage_text, wraplength=940).pack(anchor='w', pady=4)
        ttk.Label(outer, textvariable=self.next_text).pack(anchor='w')
        admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
        ttk.Label(outer, text="按行情生产 · 定时启动 · 条件出售" + ("  |  管理员" if admin else "  |  普通权限：游戏若以管理员运行，请以管理员重开助手")).pack(anchor="w", pady=(3, 12))
        tabs = ttk.Notebook(outer)
        tabs.pack(fill="x")
        config_tab = ttk.Frame(tabs, padding=14)
        sale_tab = ttk.Frame(tabs, padding=14)
        auto_tab = ttk.Frame(tabs, padding=14)
        tabs.add(config_tab, text="启动与生产")
        tabs.add(sale_tab, text="出售测试")
        tabs.add(auto_tab, text="定时制造与出售")
        config_tab.columnconfigure(1, weight=1)
        for row, (key, label) in enumerate((("launcher_path", "启动器程序"), ("game_root", "游戏目录"))):
            ttk.Label(config_tab, text=label).grid(row=row, column=0, sticky="w", pady=5)
            ttk.Entry(config_tab, textvariable=self.values[key]).grid(row=row, column=1, sticky="ew", padx=10)
            ttk.Button(config_tab, text="浏览…", command=lambda k=key: self.browse(k)).grid(row=row, column=2)
        ttk.Label(config_tab, text="启动器选官方启动器或 WeGame；游戏目录应包含 DeltaForce 文件夹。").grid(row=2, column=0, columnspan=3, sticky="w", pady=4)
        row = ttk.Frame(config_tab)
        row.grid(row=3, column=0, columnspan=3, sticky="w", pady=7)
        ttk.Checkbutton(row, text="游戏未运行时自动启动", variable=self.auto_start).pack(side="left", padx=(0, 20))
        for key, label in (("wait_seconds", "等待秒数"), ("width", "画面宽"), ("height", "画面高")):
            ttk.Label(row, text=label).pack(side="left", padx=(10, 4))
            ttk.Entry(row, textvariable=self.values[key], width=6).pack(side="left")
        row = ttk.Frame(config_tab)
        row.grid(row=4, column=0, columnspan=3, sticky="w", pady=7)
        for key, label in STATIONS.items():
            ttk.Label(row, text=label).pack(side="left", padx=(0, 6))
            ttk.Combobox(row, textvariable=self.levels[key], values=(0, 1, 2, 3), state="readonly", width=3).pack(side="left", padx=(0, 16))
        row = ttk.Frame(config_tab)
        row.grid(row=5, column=0, columnspan=3, sticky="w", pady=7)
        for label, var, choices in (("行情来源", self.source, ("kkrb", "shallow")), ("利润排序", self.metric, ("hour", "total"))):
            ttk.Label(row, text=label).pack(side="left", padx=(0, 6))
            ttk.Combobox(row, textvariable=var, values=choices, state="readonly", width=8).pack(side="left", padx=(0, 16))
        ttk.Label(row, text="报价最长有效（分）").pack(side="left")
        ttk.Entry(row, textvariable=self.age, width=5).pack(side="left", padx=6)
        ttk.Label(config_tab, text="0 级跳过；hour 按小时利润，total 按单轮利润。运行期间请勿同时操作游戏。").grid(row=6, column=0, columnspan=3, sticky="w", pady=6)
        row = ttk.Frame(config_tab)
        row.grid(row=7, column=0, columnspan=3, sticky="w", pady=7)
        for label, args in (("检查环境", ["-m", "scripts.desktop_runtime", "check"]),
                            ("启动游戏", ["-m", "scripts.desktop_runtime", "launch"]),
                            ("查看行情", ["production.py"]),
                            ("生产一轮", ["production.py", "--run", "--once"]),
                            ("持续生产", ["production.py", "--run"])):
            ttk.Button(row, text=label, command=lambda a=args: self.run(a)).pack(side="left", padx=(0, 6))
        ttk.Label(sale_tab, text="先在游戏打开待售物品的交易行上架窗口，再读取预览。", wraplength=730).pack(anchor="w")
        ttk.Label(sale_tab, text="窗口数量须与配置一致；不执行商人出售。低于最低税后单价时停止。", wraplength=730).pack(anchor="w", pady=(4, 14))
        for label, var in (("物品完整名称", self.sale_name), ("本次上架数量", self.sale_quantity), ("最低税后单价（哈夫币）", self.sale_minimum)):
            row = ttk.Frame(sale_tab)
            row.pack(fill="x", pady=5)
            ttk.Label(row, text=label, width=20).pack(side="left")
            ttk.Entry(row, textvariable=var, width=40).pack(side="left")
        row = ttk.Frame(sale_tab)
        row.pack(anchor="w", pady=14)
        ttk.Button(row, text="读取出售预览", command=lambda: self.run(["sale_test.py"])).pack(side="left", padx=(0, 10))
        ttk.Button(row, text="执行一次测试上架", command=self.submit_sale).pack(side="left")
        ttk.Label(sale_tab, text="这里仅执行一次测试；定时出售请使用“定时制造与出售”页。上架不代表成交。", wraplength=730).pack(anchor="w")
        ttk.Label(auto_tab, text="只上架助手制造并确认领取的产物。优先高价出售；满24小时后按完整成本判断正利润。", wraplength=850).pack(anchor="w")
        for label, var in (("检查间隔（分钟）", self.interval), ("首次启动延迟（分钟）", self.start_delay),
                           ("空闲等待（分钟，0立即）", self.idle_minutes)):
            row = ttk.Frame(auto_tab)
            row.pack(fill="x", pady=8)
            ttk.Label(row, text=label, width=23).pack(side="left")
            ttk.Entry(row, textvariable=var, width=8).pack(side="left")
        ttk.Label(auto_tab, text="完整轮次结束后正常退出游戏；你接手时立即停止输入，不强行退出游戏。").pack(anchor="w", pady=5)
        ttk.Label(auto_tab, text='近期行情策略已接入；旧批次缺少完整成本时不自动降低出售底线。', wraplength=850).pack(anchor='w', pady=5)
        budget_row = ttk.Frame(auto_tab)
        budget_row.pack(anchor='w', pady=5)
        ttk.Label(budget_row, text='每轮补料上限（哈夫币）').pack(side='left')
        ttk.Entry(budget_row, textvariable=self.purchase_limit, width=12).pack(side='left', padx=8)
        ttk.Button(budget_row, text='预览近期行情策略', command=lambda: self.run(['automation.py', '--preview-strategy'])).pack(side='left')
        ttk.Label(auto_tab, text="设备避让始终开启。其他应用键鼠输入会切回工作模式，不会在空闲后自行恢复。\n已发出的交易不能撤回；结果不明时需人工核对。", wraplength=850).pack(anchor="w", pady=8)
        row = ttk.Frame(auto_tab)
        row.pack(anchor="w", pady=8)
        for label, args in (("查看待售批次", ["automation.py"]),
                            ("测试完整一轮", ["automation.py", "--run", "--once"]),
                            ("启动定时制造与出售", ["automation.py", "--run"])):
            ttk.Button(row, text=label, command=lambda a=args: self.run(a)).pack(side="left", padx=(0, 10))
        actions = ttk.Frame(outer)
        actions.pack(fill="x", pady=10)
        ttk.Button(actions, text="保存配置", command=self.save).pack(side="left")
        ttk.Button(actions, text="退出助手", command=self.quit_assistant).pack(side="left", padx=8)
        ttk.Label(actions, textvariable=self.status).pack(side="left", padx=6)
        self.output = scrolledtext.ScrolledText(outer, height=10, wrap="word", font=("Microsoft YaHei UI", 11))
        self.output.pack(fill="both", expand=True)
        self.output.insert("end", "配置保存在本项目 config.json，日志保存在 logs/control/。\n新电脑请运行 setup.cmd 重建环境，再重新选择路径、核对画面尺寸。\n")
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
        try:
            self.process = subprocess.Popen(build_worker_command(args), cwd=ROOT,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                creationflags=subprocess.CREATE_NO_WINDOW)
        except OSError as exc:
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
                self.events.put(("text", line))
        self.events.put((exit_event, process.wait()))

    def poll(self):
        win32gui.PumpWaitingMessages()
        if self.monitor.error is not None or not self.monitor.session_is_available():
            reason = (f'设备监听异常：{self.monitor.error}' if self.monitor.error is not None
                      else '桌面不可操作；需手动恢复')
            if self.permission.automatic and self.verify_at:
                self.pending_checks.clear()
            self.permission.pause(reason)
        mode = '自动模式' if self.permission.automatic else '工作模式'
        if self.verify_at and self.pending_checks and not self.permission.automatic and self.monitor.error is None:
            mode = '等待预约验收'
            self.mode_text.set('等待预约验收 · 当前不操作游戏，可正常使用电脑')
        else:
            self.mode_text.set(mode + ' · ' + self.permission.reason)
        self.tray.update('特勤处助手：' + mode)
        while not self.events.empty():
            kind, value = self.events.get_nowait()
            if kind == "text":
                if value.startswith('@STATUS '):
                    status = json.loads(value[len('@STATUS '):])
                    self.phase = status['phase']
                    if 'warehouseFull' in status:
                        self.warehouse_full = status['warehouseFull']
                    if 'roundId' in status:
                        self.round_started = time.monotonic()
                        self.warehouse_full = status.get('warehouseFull', [])
                    if 'spent' in status:
                        self.spent = status['spent']
                        self.round_started = None
                        self.last_elapsed = status['elapsedSeconds']
                    if 'countdown' in status:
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
        if self.verify_at:
            self.check_reservation(datetime.now())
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
        self.permission.pause()
        if self.verify_at:
            self.pending_checks.clear()
            self.show_reservation()
        if self.process and self.process.poll() is None and self.stop_file:
            self.stop_file.touch()
        self.status.set("已禁止后续游戏输入；已发出交易的结果仍需核对")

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
            self.events.put(('ignored_takeover', detail))

    def on_external_input(self):
        if self.permission.automatic and not self.e2e_test:
            monitor = getattr(self, 'monitor', None)
            detail = (monitor.describe_last_external_event()
                      if monitor is not None and hasattr(monitor, 'describe_last_external_event') else None)
            detail = detail if isinstance(detail, dict) else None
            summary = format_takeover_event(detail)
            reason = f'检测到你接手电脑；需要手动恢复（{summary}）' if summary else '检测到你接手电脑；需要手动恢复'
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
