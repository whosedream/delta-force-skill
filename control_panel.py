"""Small Windows control panel; workers run in separate Python processes."""

import ctypes
import json
import queue
import subprocess
import sys
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

from scripts.config import load_config, save_config
from scripts.desktop_runtime import DEFAULTS, validate_paths

ROOT = Path(__file__).resolve().parent
STATIONS = {"tech_center": "技术中心", "workbench": "工作台",
            "pharmacy_station": "制药台", "armor_bench": "防具台"}


class ControlPanel(tk.Tk):
    def __init__(self, start_automation=False):
        super().__init__()
        self.title("三角洲 · 特勤处助手")
        self.geometry("900x790")
        self.minsize(820, 720)
        self.option_add("*Font", ("Microsoft YaHei UI", 10))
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
        self.idle_minutes = tk.StringVar(value=str(schedule.get("idle_minutes", 5)))
        self.defer_when_active = tk.BooleanVar(value=schedule.get("defer_when_active", True))
        self.close_after_round = tk.BooleanVar(value=schedule.get("close_game_after_round", True))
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
        outer = ttk.Frame(self, padding=18)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="特勤处助手", font=("Microsoft YaHei UI", 20, "bold")).pack(anchor="w")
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
        ttk.Label(auto_tab, text="只上架助手制造并确认领取的产物；税后收入达到生产时预计收入才出售。", wraplength=730).pack(anchor="w")
        for label, var in (("检查间隔（分钟）", self.interval), ("首次启动延迟（分钟）", self.start_delay),
                           ("连续无键鼠操作（分钟）", self.idle_minutes)):
            row = ttk.Frame(auto_tab)
            row.pack(fill="x", pady=8)
            ttk.Label(row, text=label, width=23).pack(side="left")
            ttk.Entry(row, textvariable=var, width=8).pack(side="left")
        ttk.Checkbutton(auto_tab, text="本轮收取、续产和条件上架结束后退出游戏", variable=self.close_after_round).pack(anchor="w", pady=5)
        ttk.Checkbutton(auto_tab, text="使用电脑时延后操作（开发调试时可关闭）", variable=self.defer_when_active).pack(anchor="w", pady=5)
        ttk.Label(auto_tab, text="开启避让时，键鼠输入会暂停后续操作；关闭后直接执行。桌面锁定时仍等待。\n退出游戏后，服务器生产倒计时继续。\n配置更改在重新启动任务后生效。上架结果不明会停止，需人工核对。", wraplength=730).pack(anchor="w", pady=8)
        row = ttk.Frame(auto_tab)
        row.pack(anchor="w", pady=8)
        for label, args in (("查看待售批次", ["automation.py"]),
                            ("测试完整一轮", ["automation.py", "--run", "--once"]),
                            ("启动定时制造与出售", ["automation.py", "--run"])):
            ttk.Button(row, text=label, command=lambda a=args: self.run(a)).pack(side="left", padx=(0, 10))
        actions = ttk.Frame(outer)
        actions.pack(fill="x", pady=10)
        ttk.Button(actions, text="保存配置", command=self.save).pack(side="left")
        ttk.Button(actions, text="本轮结束后停止", command=self.stop).pack(side="left", padx=8)
        ttk.Label(actions, textvariable=self.status).pack(side="left", padx=6)
        self.output = scrolledtext.ScrolledText(outer, height=13, wrap="word", font=("Microsoft YaHei UI", 9))
        self.output.pack(fill="both", expand=True)
        self.output.insert("end", "配置保存在本项目 config.json，日志保存在 logs/control/。\n新电脑请运行 setup.cmd 重建环境，再重新选择路径、核对画面尺寸。\n")
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(150, self.poll)
        if start_automation:
            tabs.select(auto_tab)
            self.after(300, lambda: self.run(["automation.py", "--run"]))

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
            interval, start_delay = int(self.interval.get()), int(self.start_delay.get())
            idle_minutes = int(self.idle_minutes.get())
            if not 1 <= idle_minutes <= 120:
                raise ValueError("连续空闲时间应为 1–120 分钟。")
            if not 1 <= interval <= 1440 or not 0 <= start_delay <= 1440:
                raise ValueError("检查间隔应为 1–1440 分钟，首次延迟应为 0–1440 分钟。")
            if age <= 0 or quantity <= 0 or minimum <= 0:
                raise ValueError("有效分钟数、上架数量和最低单价必须大于 0。")
            levels = {key: int(var.get()) for key, var in self.levels.items()}
            if not any(levels.values()):
                raise ValueError("请至少启用一个制造台。")
            self.config_data.update(desktop=desktop, market_production={
                "source": self.source.get(), "metric": self.metric.get(),
                "station_levels": levels, "max_price_age_minutes": age},
                sale_test={"item_name": self.sale_name.get().strip(), "quantity": quantity, "minimum_unit_price": minimum},
                automation={"interval_minutes": interval, "start_delay_minutes": start_delay,
                            "idle_minutes": idle_minutes, "close_game_after_round": self.close_after_round.get(),
                            "defer_when_active": self.defer_when_active.get()})
            save_config(self.config_data)
        except (ValueError, OSError) as exc:
            messagebox.showerror("配置未保存", str(exc))
            return False
        self.status.set("配置已保存")
        return True

    def run(self, args):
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
            self.process = subprocess.Popen([sys.executable, "-u", "-X", "utf8", *args], cwd=ROOT,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                creationflags=subprocess.CREATE_NO_WINDOW)
        except OSError as exc:
            messagebox.showerror("启动任务失败", str(exc))
            return
        self.status.set("运行中 · " + " ".join(args[:2]))
        self.output.insert("end", f"\n任务开始，日志：{logs / (stamp + '.log')}\n")
        threading.Thread(target=self.read_output, args=(self.process, logs / f"{stamp}.log"), daemon=True).start()

    def read_output(self, process, path):
        with path.open("w", encoding="utf-8") as log:
            for line in process.stdout:
                log.write(line)
                log.flush()
                self.events.put(("text", line))
        self.events.put(("exit", process.wait()))

    def poll(self):
        while not self.events.empty():
            kind, value = self.events.get_nowait()
            if kind == "text":
                self.output.insert("end", value)
                self.output.see("end")
            else:
                self.status.set("任务完成" if value == 0 else f"任务失败（{value}），请查看日志")
        self.after(150, self.poll)

    def submit_sale(self):
        if messagebox.askyesno("测试上架", f"将按游戏窗口当前价格，上架 {self.sale_name.get()} × {self.sale_quantity.get()}。\n最低税后单价：{self.sale_minimum.get()} 哈夫币。\n确认执行？"):
            self.run(["sale_test.py", "--submit"])

    def stop(self):
        if self.process and self.process.poll() is None and self.stop_file:
            self.stop_file.touch()
            self.status.set("停止已请求：等待当前操作结束")

    def close(self):
        if self.process and self.process.poll() is None:
            self.stop()
            messagebox.showinfo("等待任务结束", "已请求停止。为避免购买或上架中断，请在任务结束后关闭界面。")
            return
        self.destroy()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--start-automation", action="store_true", help="打开界面并启动已配置的定时制造与出售")
    args = parser.parse_args()
    ControlPanel(start_automation=args.start_automation).mainloop()
