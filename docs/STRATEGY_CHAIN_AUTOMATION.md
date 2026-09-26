# 策略链四大自动化

策略链页覆盖四件事：回放验证、亏损复盘、30d 优化、24 币 K 线标签因子库。

## ④ 24 币 K 线标签因子库（上帝视角）

- **脚本**: `scripts/run_daily_kline_factor_library.py`
- **引擎**: `engine/kline_factor_library/`
- **产物**:
  - `data/factor_library/{coin}_3m_factor_library.parquet` — bar 级特征 + 标签
  - `outputs/kline_factor_library/latest.json` — 日更报告
- **无前瞻特征** (33 列): kappa, omega, VPE(v/k/e), vol_ratio, ADX/PDI/MDI, EMA, regime, ATR, signal_tier, trend_bias …
- **上帝视角标签** (4 窗口 × 14 列): 20/80/240/480 bars (3m ≈ 1h/4h/12h/24h)
  - fwd_ret, MFE/MAE long/short, oracle_side/edge, label_trend
  - long/short 路径上 1ATR 止损 / 2ATR 止盈是否先触发
- **依赖**: 先跑 K 线日更 `scripts/sync_backtest_data_daily.py`
- **手动**: 策略链 → Module 04 →「运行因子库日更」
- **自动**: 日编排默认在 ① 回放之前执行（`--skip-factor-library` 可跳过）

## ① 24 小时策略回放 + 交易=回放 + Hermes

- **脚本**: `scripts/strategy_chain_replay_24h_hermes.py`
- **产物**: `outputs/strategy_chain_replay_24h/latest.json`
- **流程**: UTC 日验证 → 24h parity → live/offline 诊断 →（可选）Hermes 优化建议
- **手动**: 策略链 → ① 24h回放 →「跑 24h 回放+Hermes」
- **自动**: 日编排 / 计划任务（见下）

## ② 每日亏损币种 Hermes 复盘

- **脚本**: `scripts/hermes_daily_loser_review.py`
- **产物**: `outputs/hermes_daily_loser_review/latest.json`
- **内容**: 当日亏损币列表、逐币事实表、Hermes 亏损原因/趋势/是否调参
- **手动**: 策略链 → ② 亏损复盘 →「跑亏损币复盘」

## ③ 30 天逐币优化 + 一键同步上链

- **脚本**: `scripts/run_coin_optimize_30d.py`（封装 `optimize_24coins_last30d.py`）
- **产物**: `outputs/coin_optimize_30d/latest.json` + `outputs/monthly_tuning/latest.json`
- **范围切换**:
  - `run24` — 24 币全池
  - `chain` — 当前交易链（`run_env.symbols` → `open_allow` → `state.agents`）
- **同步**: 写入 `state_live/strategy_paths.json`（需 `V5_ALLOW_LIVE_STATE_WRITE=1` 或停盘）
- **引擎加载**: 需 `V5_ALLOW_STATE_STRATEGY_PATHS=1`

## 日编排（①+② 默认每日）

```powershell
python scripts/run_strategy_chain_daily_pipeline.py --use-llm
```

- **产物**: `outputs/strategy_chain_pipeline/latest.json`
- **注册计划任务**（建议 00:35，在 K 线同步 / 0 点复盘之后）:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/register_strategy_chain_daily_pipeline_task.ps1 -UseLLM
```

## 环境变量

| 变量 | 默认 | 说明 |
|------|------|------|
| `V5_STRATEGY_CHAIN_PIPELINE_AUTO` | 1 | Dashboard 进程内每日自动跑编排 |
| `V5_STRATEGY_CHAIN_PIPELINE_HOUR` | 0 | 触发小时（本地） |
| `V5_STRATEGY_CHAIN_PIPELINE_MINUTE` | 35 | 触发分钟 |
| `V5_STRATEGY_CHAIN_PIPELINE_RUN_OPTIMIZE` | 0 | 日编排是否含 30d 优化（重，默认关） |
| `V5_HERMES_DASHBOARD_LLM` | — | 策略链 Hermes 是否调 LLM |
| `V5_ALLOW_STATE_STRATEGY_PATHS` | 0 | 引擎是否读 strategy_paths |
| `V5_ALLOW_LIVE_STATE_WRITE` | — | 实盘活跃时允许写 paths |

## Dashboard 自动触发

- `main()` 会调用 `_maybe_autolaunch_strategy_chain_daily_pipeline()`（与 0 点复盘独立，按日去重）。
- 计划任务状态在「运行状态」中显示 `StrategyChainDailyPipeline`。
