# 每日制造与出售

当前只修复阻碍实机验收的问题。需求见 [规格](specs/daily-automation/spec.md)，下一步见 [任务](specs/daily-automation/tasks.md)，历史证据见 [验证记录](specs/daily-automation/verification.md)。`STRATEGY_PLAN.md` 是旧草案。

## 开发与验证

- Windows PowerShell 在仓库根目录执行。首次安装用 `./setup.ps1`，回归用 `uv run python -X utf8 -m unittest discover -s tests`。
- 先查最近失败轮的 `logs/daily/`、`logs/control/` 和截图。复现首个错误，最小修复，再复测同一路径。识别问题用 `uv run python -X utf8 -m tests.replay_navigation --help` 查看回放用法。
- 沿用四空格、现有 JSON 字段和 unittest。策略在 `scripts/daily_strategy.py`，调度在 `automation.py`，制造在 `production.py`，画面导航在 `scripts/games/delta_force.py`。
- 分开报告模拟测试、原图回放和真实操作。保留失败、暂停、跳过及耗时。按问题拆分提交，不混入无关改动。

## 实机边界

- `start-control.cmd` 默认工作模式。实机由面板授予本次会话许可。单轮 `start-e2e.cmd` 会忽略外部键鼠接管并可能实际补料、上架，仅用于已授权的空闲测试。
- 转场后重新取图。未知画面停止。保留账号、预算、完整品名、批次数量和税后收入校验。付款或上架不明时禁止重试，确认上架不代表成交。
- 不提交 `.env`、`config.json`、账号账本、截图或日志。测试使用隔离状态。
