# Delta Force Helper（三角洲行动特勤处一键收菜助手 v1.1）

面向《三角洲行动》国服 Windows 客户端的本地桌面自动化工具：自动完成特勤处四台（技术中心、工作台、制药台、防具台）的**行情选品、到期领取、缺料补齐、续产开工、交易行条件上架**与**正常退出**。

> **免责声明**
>
> 本项目及其自动化能力仅用于个人场景下减少重复性游戏负担：希望让使用者在游戏时间之外更专注生活、工作和学习，在游戏时间之内降低重复操作成本、提升正常游戏体验。
>
> 本项目不支持、不鼓励、也不应被用于影响游戏经济平衡、破坏公平性、批量牟利、规避游戏规则或对其他玩家体验产生负面影响的操作。使用者应自行遵守游戏服务条款、社区规则和所在地区的相关规定，并自行承担使用自动化工具带来的账号、数据和合规风险。

---

## 一键运行（两种方式）

### 方式一：绿色免安装可执行文件（推荐）

无需安装 Python 或 `uv`，已内置全部依赖、RapidOCR PP-OCRv6 离线模型与界面模板：

1. 前往本仓库 [Releases](https://github.com/whosedream/delta-force-skill/releases) 下载最新版 `DeltaForceHelper-v1.1.1-win64.zip`。
2. 解压到本地普通目录（例如 `D:\DeltaForceHelper\`，不要放在只读目录如 `C:\Program Files`）。
3. **双击 `DeltaForceHelper.exe`**（自动申请 UAC 管理员权限，默认启用 DirectML GPU 加速并在不支持时自动回退 CPU）。
4. **开箱即用**：首次打开自动扫描启动器与游戏目录，默认已配好 `1920×1080`、自动启动、四台等级上限 `3`（自动按游戏内 `Lv.1–3` 适配）及空闲避让 `1` 分钟；确认路径无误后直接点 **「开启自动收菜」** 即可。

### 方式二：源码一键启动

适合开发者或需要自定义脚本的用户（需先安装 [uv](https://docs.astral.sh/uv/getting-started/installation/)）：

1. 克隆仓库并进入目录。
2. **双击 `start-control.cmd`**：首次运行会自动调用 `setup.ps1` 创建 Python 3.12 虚拟环境 `.venv` 并安装锁定依赖，随后以管理员权限打开面板（默认启用 DirectML）。

---

## 核心文档

- **[环境配置指南（docs/SETUP.md）](docs/SETUP.md)**：系统与游戏画面要求、绿色版/源码版部署、`config.json` 与 `.env` 字段说明、Windows 计划任务注册与本地 EXE 打包。
- **[日常操作手册（docs/USER_MANUAL.md）](docs/USER_MANUAL.md)**：首次上手流程、面板各页功能、定价与 24 小时出售规则、安全红线、日志定位与常见故障排查。
- **[需求规格（specs/daily-automation/spec.md）](specs/daily-automation/spec.md)** 与 **[实机验收记录（specs/daily-automation/verification.md）](specs/daily-automation/verification.md)**：S1–S5 规格及实机验收全量日志（含 6 轮 `<= 300s` 完整闭环与单轮四台全领全产上架 `172.44s` 记录）。

---

## 安全与交易边界（内置不可绕过）

- **默认工作模式**：程序启动后默认禁止游戏操作，必须由用户在面板手动开启自动模式。
- **后台不打扰、操作即让权**：后台守候等待下一轮期间可正常使用电脑，不会误杀挂机；到点需要启动游戏前先检查空闲并提前 30 秒提示，**倒计时或操作游戏期间**动键鼠、锁屏或桌面不可用时立即切回工作模式并停止后续操作，必须手动恢复。
- **独立账号账本**：每轮基于游戏画面实时识别 `CNUID` 与四台等级，多账号数据严格隔离。
- **严格核验与限额**：每轮补料默认上限 `1,000,000` 哈夫币；逐项核对完整品名、数量、总价、税后净收入与唯一按钮。
- **结果不明绝不重试**：付款或上架结果无法确认时标记 `needs_review` 并停机等待人工核对；**确认上架（`listed`）不代表已成交**，当前不自动领取成交款。
- **时限与正常退出**：启动前 30 秒托盘提示；游戏操作达 `240s` 停止发起新交易，单轮目标 `<= 300s`；仅在确认安全大厅/总览画面时发送 `WM_CLOSE` 正常退出，绝不强杀游戏进程。

---

## 开发者回归与本地打包

在 Windows PowerShell 仓库根目录执行：

```powershell
# 初始化 Python 3.12 环境
./setup.ps1

# 完整离线开发门禁（静态卫生 + 单元测试 + 虚拟游戏 E2E + 真实原图回放 + 实时文件 SHA256 保护）
uv run python -X utf8 scripts/dev_gate.py

# 标准 unittest 回归
uv run python -X utf8 -m unittest discover -s tests

# 本地构建独立绿色 EXE 压缩包（输出至 dist/DeltaForceHelper-v1.1.1-win64.zip）
./build-release.ps1 -Version v1.1.1
```

> 本地运行产生的 `config.json`、`.env`、`logs/`、`screenshots/`、`build/`、`dist/` 均在 `.gitignore` 中排除，绝不随源码或绿色包分发。
