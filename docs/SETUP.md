# 环境配置指南（SETUP）

本文介绍如何在 Windows 10/11 上完成 **Delta Force Helper v1.1** 的部署、游戏画面配置、配置文件填写、可选定时任务注册以及本地 EXE 打包。

---

## 1. 系统与游戏环境要求

| 项目 | 要求 / 建议 | 说明 |
|---|---|---|
| 操作系统 | Windows 10 / 11（64 位） | 依赖 Win32 API、桌面窗口捕获与 DirectML |
| 运行权限 | **管理员权限（UAC）** | 游戏反作弊以管理员权限运行，普通权限无法可靠发送键鼠输入 |
| 游戏分辨率 | **16:9 窗口模式，推荐 `1920×1080`** | 亦适配 `2560×1440`、`3840×2160`；窗口含边框须能完整放入当前屏幕工作区 |
| 游戏语言 | 简体中文 | 模板与 OCR 锚点基于中文界面 |
| OCR 加速 | DirectML GPU（默认开启） | 启动时自动探测 DirectML，不支持时安全回退 CPU；可传 `--ocr-provider cpu` 强制 CPU |
| 桌面状态 | 保持用户登录、未锁屏 | 锁屏或断开远程桌面时助手会自动暂停 |

> **注意**：请勿同时在电脑上运行两份助手副本（程序自带进程互斥锁 `logs/desktop.lock` 与全局事件锁）。

---

## 2. 安装方式

### 方式 A：绿色免安装可执行文件（推荐普通用户）

1. 从 GitHub [Releases](https://github.com/whosedream/delta-force-skill/releases) 下载 `DeltaForceHelper-v1.1.0-win64.zip`（以及可选的 `.sha256` 校验文件）。
2. （可选）在 PowerShell 中核对压缩包完整性：
   ```powershell
   Get-FileHash .\DeltaForceHelper-v1.1.0-win64.zip -Algorithm SHA256
   ```
3. 将压缩包完整解压到**可写目录**（例如 `D:\DeltaForceHelper\`），不要放进 `C:\Program Files` 等系统只读目录，也不要只把 `.exe` 单独拖出来（需与同级 `_internal\` 目录保持在一起）。
4. 目录结构如下：
   ```text
   DeltaForceHelper\
   ├─ DeltaForceHelper.exe          # 主程序（双击启动，自动申请 UAC 管理员权限）
   ├─ _internal\                    # 内置 Python 3.12、DirectML、RapidOCR 模型与模板
   ├─ config.production.example.json
   ├─ .env.example
   ├─ install-schedule.ps1          # 可选：注册开机工作模式面板任务
   ├─ README.md
   └─ docs\
   ```
5. **双击 `DeltaForceHelper.exe`**：
   - 首次启动若同目录不存在 `config.json`，会自动复制 `config.production.example.json` 生成 `config.json`。
   - 所有配置、账本和日志均写入程序所在目录（`config.json`、`logs/`、`screenshots/`），便于备份与清理。

> **关于 Windows SmartScreen / 杀毒软件提示**：由于 PyInstaller 打包的未签名开源程序可能触发 Windows Defender / SmartScreen 提示，可核对 Release 页 SHA256 后放行，或使用下方「方式 B」或 `./build-release.ps1` 本地自行构建。

---

### 方式 B：源码部署与一键启动（适合开发者）

1. 安装 **uv**（Windows PowerShell）：
   ```powershell
   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
   ```
   安装完成后重新打开终端，确认 `uv --version` 可用。
2. 克隆仓库：
   ```powershell
   git clone https://github.com/whosedream/delta-force-skill.git
   cd delta-force-skill
   ```
3. 初始化环境（二选一）：
   - **一键方式**：直接双击 `start-control.cmd`（若未检测到 `.venv`，会自动运行 `setup.ps1` 安装 Python 3.12 与全部锁定依赖，随后拉起面板）。
   - **命令行方式**：
     ```powershell
     ./setup.ps1
     ```
     `setup.ps1` 会自动执行：
     - `uv venv --python 3.12 .venv`
     - `uv pip sync --python .venv\Scripts\python.exe requirements.production.lock`
     - 若无 `config.json`，自动从 `config.production.example.json` 复制一份模板。
4. 验证环境：
   ```powershell
   uv run python -X utf8 -m unittest discover -s tests
   ```

---

## 3. 游戏与启动器前置准备

1. **登录启动器**：提前打开官方启动器（`delta_force_launcher.exe`）或 WeGame 并登录账号，勾选记住登录态。若登录失效停在扫码/密码页，助手会主动报错停止，不会尝试自动输密码。
2. **游戏显示设置**：
   - 进入《三角洲行动》→ 设置 → 视频：选择 **窗口模式**，分辨率 **`1920×1080`**（确保整个窗口位于主屏工作区内，不被任务栏截断）。
   - 建议关闭系统 HDR 或第三方覆盖层（如遮挡画面文字的悬浮窗），避免干扰 OCR。
3. **关于反作弊预启动模式试运营弹窗**：
   - 若游戏启动后弹出可选的「安装反作弊预启动模式（试运营阶段）」窗口，助手会自动点击 **「取消」** 跳过，**绝不会**替你点击「安装」或修改系统安全配置。
   - 若系统弹出强制「安全功能提示」（例如 VBS / CPU 虚拟化环境异常），助手会立即停止，请对照 [腾讯游戏安全官方指引](https://gamesafe.qq.com/article/1181.shtml) 手动处理并通过 Windows **“重启”**（非关机再开机，避免快速启动残留旧内核状态）生效。

---

## 4. 配置文件说明（`config.json` 与 `.env`）

推荐直接在控制面板图形界面中修改并点击 **保存配置**；如需手动编辑 `config.json`，字段含义如下：

```json
{
  "market_production": {
    "source": "kkrb",
    "station_levels": {
      "tech_center": 3,
      "workbench": 3,
      "pharmacy_station": 3,
      "armor_bench": 3
    },
    "metric": "hour",
    "max_price_age_minutes": 120
  },
  "desktop": {
    "launcher_path": "D:\\Delta Force\\launcher\\delta_force_launcher.exe",
    "game_root": "D:\\Delta Force\\Delta Force",
    "auto_start": true,
    "wait_seconds": 240,
    "width": 1920,
    "height": 1080
  },
  "automation": {
    "interval_minutes": 30,
    "start_delay_minutes": 0,
    "idle_minutes": 1,
    "defer_when_active": true,
    "close_game_after_round": true,
    "round_purchase_limit": 1000000
  },
  "price_strategy": {
    "enabled": true
  },
  "sale_test": {
    "item_name": "",
    "quantity": 1,
    "minimum_unit_price": 1
  }
}
```

### 关键字段详解

- **`market_production.source`**：
  - `"kkrb"`（默认）：免费读取公开行情接口，**不需要 API Key**。
  - `"shallow"`（可选）：需在 `.env` 中填入 `DELTA_FORCE_API_KEY=<你的密钥>`（参考 `.env.example`，绝不提交到 Git）。
- **`market_production.station_levels`**：四个制造台配置上限等级（`0–3`，`0` 表示跳过该台；实机运行时仍会以总览画面实际识别到的等级为准）。
- **`market_production.metric`**：`"hour"` 按每小时保守利润排序，`"total"` 按单轮利润排序。
- **`desktop.launcher_path`**：官方启动器 `delta_force_launcher.exe` 或 `wegame.exe` 的完整路径。
- **`desktop.game_root`**：包含 `DeltaForce` 子目录的游戏根目录路径。
- **`desktop.auto_start`**：勾选后，游戏未运行时由助手自动拉起启动器进入大厅；关闭则要求游戏已手动打开。
- **`desktop.width` / `height`**：期望游戏客户区宽高（强烈推荐 `1920` × `1080`）。
- **`automation.interval_minutes`**：常规行情检查间隔（默认 `30` 分钟；当有工位到期时会在到期后 `+2` 分钟自动触发检查）。
- **`automation.idle_minutes`**：到点准备启动游戏前等待键鼠连续空闲的分钟数（默认 `1`；设为 `0` 表示不额外等待空闲，仍保留启动前 30 秒倒计时与接管保护）。后台守候等待期间正常使用电脑不会取消自动收菜。
- **`automation.round_purchase_limit`**：单轮补料总支出上限（哈夫币，默认 `1000000`）。
- **`automation.close_game_after_round`**：本轮结束后在安全大厅画面发送 `WM_CLOSE` 正常退出游戏（默认 `true`）。

---

## 5. 可选：注册 Windows 登录自启任务（仅工作模式）

如需开机自动在托盘常驻工作模式面板（**不会**自动开启自动模式或操作游戏）：

以 **管理员身份** 打开 PowerShell，在程序目录执行：

```powershell
# 注册 DeltaAssistant-Logon（登录自启）与 DeltaAssistant-Watchdog（每 30 分钟保活检查）
./install-schedule.ps1

# 卸载上述两个计划任务
./install-schedule.ps1 -Remove
```

- 脚本自动识别当前目录是否存在 `DeltaForceHelper.exe`（绿色版）或 `.venv\Scripts\pythonw.exe`（源码版）。
- 从托盘点击 **退出助手** 后，本次 Windows 登录会话内 Watchdog 不会再强行拉起面板。

---

## 6. 迁移到新电脑与本地自行打包 EXE

- **迁移原则**：新电脑直接解压新版绿色包或重新运行 `setup.ps1`，**不要复制 `.venv/`**，也不要把其他游戏账号的 `logs/production_state.json` 混入新环境。
- **本地打包独立 EXE 绿色包**（在源码目录执行）：
  ```powershell
  ./build-release.ps1 -Version v1.0.0
  ```
  脚本会在隔离环境 `.venv-build` 中运行全量离线测试、预下载 RapidOCR 模型、通过 `DeltaForceHelper.spec` 打包、校验零本机数据泄漏，并输出 `dist/DeltaForceHelper-v1.0.0-win64.zip` 与 `.sha256`。
