# 6celue_v5

多币种均值回归量化交易系统（SPES）：23 币种可交易 + BTC 观察，4H 边缘触发 + Ω 物理层 + 阶梯追踪退出。

**现行策略总览：** [`docs/STRATEGY_LIVE_20261030.md`](docs/STRATEGY_LIVE_20261030.md)。旧稿 `docs/PRODUCT_SYSTEM.md` 只保留结构，数字以 10-30 稿为准。

## 启动入口（唯一）

```bash
# 启动交易（demo 模式，当前 .env 配置：V5_DEMO=1 LIVE_TRADING=true）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/start_live14.ps1

# 重启（停后端+dashboard 再启动）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/restart_live14.ps1

# 单独启动 dashboard
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/start_dashboard.ps1
```

**模式由 `.env` 控制：**
- `V5_DEMO=1` + `LIVE_TRADING=true` → demo-fapi.binance.com（真实行情 + 虚拟资金）
- `V5_TESTNET=1` + `LIVE_TRADING=true` → testnet.binancefuture.com（假行情）
- 都不设 + `LIVE_TRADING=true` → 主网实盘（需主网 key）
- `LIVE_TRADING=false` → dry_run（不发单）

## 三引擎（实盘真路径）

| 引擎 | 模块 | 何时说话 |
|------|------|----------|
| 0 智能路由 | `engine/regime_router.py` | 先分类：RANGE→MR；STRONG_*→TREND；TRANSITION→都不开 |
| 1 4H 反转 | `engine/trader.py` `V4LiveTrader` | 只在 RANGE 开仓，MR 仓走 MR 出场 |
| 2 趋势续航 | `engine/trend_continuation_engine.py` | 只在 STRONG 开仓，TREND 原生离场优先 |

启动：`scripts/start_live14.ps1`。现网趋势新开已停（`FAST_TREND_ENTRY_ENABLE=0`，`TREND_OPENS=0`，`TREND_SHADOW=1`），只开 MR。`V5_TREND_MIN_OMEGA=1.5`。  
回测三引擎：`python run_v5.py --coin BTC --triple-engine --skip-sync`。  
旧 `strategy_chain` Dual Engine **仅离线**，不是 live 选择器。详见 `docs/STRATEGY_LIVE_20261030.md`。

## 核心架构

| 层 | 模块 | 职责 |
|---|---|---|
| 信号层 | `engine/trader.py` `engine/physics.py` | 4H边缘触发 + κ/Ω物理指标 |
| 回测层 | `engine/backtest.py` | bt_v4（纯MR）/ bt_v4_ladder（阶梯追踪） |
| 执行层 | `engine/live/agent.py` `engine/live/orchestrator.py` | 信号→下单→持仓→止损 |
| 风控层 | `engine/global_risk_manager.py` | 保证金池分配 + confidence 缩放 |
| 方向层 | `engine/alpha_override.py` | BTC 方向 advisory |

## 常用工具

| 用途 | 命令 |
|---|---|
| 回测单币 | `python run_v5.py --coin BTC` |
| 数据同步 | `python fetch_coin_data.py --years 2` |
| 健康检查 | `python scripts/health_check_live.py` |
| 验证脚本 | `scripts/validation/` 目录 |

## 策略配置

- 生效配置：`config/strategies/*02_golden.json`（23 币）
- demo 备份：`config/strategies_demo_backup/`（原始 omega/vol 参数，还原用）
- 币种真源：`engine/coin_registry.py`

## 运行态产物（state_live/）

- `state.json` — 热状态快照
- `trades.jsonl` / `signals.jsonl` — 交易与信号审计
- `logs/live_*.out.log` — 实时日志
- `open_allow_symbols.json` — 交易白名单（控制哪些币可开仓）
