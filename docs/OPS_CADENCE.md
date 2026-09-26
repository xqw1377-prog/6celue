# 运营固化：24币评估 → Top12交易区 → 组合止血门禁

## 核心原则

- 每天做“轻量评估/选币”，不要每天重搜参导致策略频繁变脸
- 风控决策前置到策略/离线链路产物（allowlist/bundle）；实盘只执行与落盘
- 交易层硬门禁始终生效：同时持仓上限、日损熔断、断线同步冷却

## 固化节奏（推荐）

### 每天（北京时间 08:05）

目标：用最新数据从 24 币里选 Top‑12 作为“交易区”，并叠加最近实盘表现 gate，写入 `state_live/open_allow_symbols.json`，立刻影响新开仓。

- 入口脚本：[refresh_daily_allowlist.py](file:///c:/Users/xqw13/6celue_v5/scripts/refresh_daily_allowlist.py)
- 产物
  - `state_live/open_allow_symbols.json`：实盘开仓白名单（即时生效）
  - `state_live/daily_universe.json`：当日 Top‑N 排名诊断

运行示例：

```powershell
python scripts/refresh_daily_allowlist.py --top-n 12 --lookback-days 5 --min-trades 2 --min-pnl 0.0
```

### 每周（周日 08:20）

目标：对 24 币做一次中等强度的参数刷新（fast + phase‑b），产出新的候选摘要供月度基线参考；默认不直接写入 `state_live`。

运行示例：

```powershell
python scripts/tune_last30d_24coins.py --days 30 --fast --phase-b --wide
```

### 每月（每月 1 日 08:30）

目标：跑全量 pipeline（wide + phase‑b + 组合回测口径），产出可上线 bundle（strategy_pack/strategy_paths/open_allow_symbols），验收通过后再写入 `state_live`。

- 入口脚本：[pipeline_monthly_pool12.py](file:///c:/Users/xqw13/6celue_v5/scripts/pipeline_monthly_pool12.py)

运行示例（仅产出 bundle，不写 state）：

```powershell
python scripts/pipeline_monthly_pool12.py --days 30 --phase-b --wide --allow-tiers SA
```

写入 `state_live` 需要显式开关：

```powershell
$env:V5_ALLOW_LIVE_STATE_WRITE="1"
python scripts/pipeline_monthly_pool12.py --days 30 --phase-b --wide --allow-tiers SA --write-state
```

## 实盘生效点（重要）

- 实盘开仓 gate 读取：`state_live/open_allow_symbols.json`（无需重启，实时生效）
- 同时持仓上限：`V5_MAX_CONCURRENT_POSITIONS`
- 日损熔断：`V5_DAILY_LOSS_LIMIT_PCT`（按 UTC 换日自动恢复）
- 断线同步冷却：`V5_SYNC_COOLDOWN_ENABLE / V5_SYNC_COOLDOWN_SEC`

