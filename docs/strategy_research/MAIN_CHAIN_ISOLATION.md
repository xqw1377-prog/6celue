# 主交易链隔离声明（Module 05）

## 硬规则

1. **Live 进程不得 import** `strategy_research`（`engine/live/*`、`main_v5.py`、`scripts/start_live14.ps1` 保持零引用）。
2. **研究脚本只读** `state_live/`（及 `data/` 导出）；写入仅限 `research_state/iqta_maps/`。
3. **不恢复** 30d 优化写 `strategy_paths.json`；不挂 Dashboard 自动编排；不改 agent / trader / P0 / 资金层 / 启动脚本。
4. 研究员手动执行：
   - `python scripts/strategy_research_r0_inventory.py [--write]`
   - `python scripts/strategy_research_isolation_gate.py [--write]`
   - `python scripts/strategy_research_build_profit_ledger.py [--write]`
   - `python scripts/strategy_research_build_daily_profiles.py [--write]`
   - `python scripts/strategy_research_run_module05.py [--write]`  （一次跑完）

## 与主链关系

| 主链 | Module 05 |
|------|-----------|
| 下单、门控、状态热写 | 无 |
| `trades.jsonl` 生产 | 只读核对 |
| `exchange_trade_book` 由 heartbeat 追加 | 只读已实现毛盈亏 |

主链行为不因本目录存在而改变。
