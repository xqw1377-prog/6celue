## 目标

让 opencode 批量补齐“剩余 11 个币”的可回放数据与同口径回跑产物，确保：

- 同一份数据下：V5 回测（run_v5/run_coin）与 V8 StrategyChain 在同窗口可对齐对比
- 实盘侧只执行策略/策略包输出，避免额外门控导致回放口径漂移

---

## 一、数据规范（市场数据）

### 1) 标的与周期

- 合约：USDT 永续（Perpetual/SWAP），逐仓口径为主
- K 线周期：3m（180 秒），使用“已收盘 bar”（closed bars）
- 时区：UTC（timestamp 使用 UTC 毫秒）

### 2) 文件落盘规范

**文件路径（仓库内）**

- `data/{coin}_futures_3m_4y.parquet`
  - `{coin}` 为小写基础币种：`eth` / `xrp` / `tia` …
  - 仓库为了减压，允许文件名保持 `3m_4y` 但实际只保存最近 1 年；全量历史可存放在仓库外部归档

**Schema（列名必须一致）**

- `timestamp` (int64): bar close 对应的毫秒时间戳
- `open`/`high`/`low`/`close` (float64)
- `volume` (float64)

### 3) 数据质量约束（必须满足）

- `timestamp` 严格递增（去重后）
- 理论步长：相邻 `timestamp` 差值应为 `180000` ms
  - 允许出现缺口，但必须统计缺口数量、最大缺口、缺口区间并写入 coverage 文件
- 不允许出现 NaN/Inf 的 OHLCV
- `high >= max(open, close)` 且 `low <= min(open, close)`
- `volume >= 0`

### 4) Coverage 输出（每币一份）

建议在生成 parquet 后，同时生成：

- `docs/baselines/parity_daily/coverage_{yyyymmdd_hhmmss}.json`

至少包含字段：

- `symbol`（如 `TIAUSDT`）
- `bars`（总 bar 数）
- `start_ts_ms` / `end_ts_ms`
- `missing_step_count`（diff!=180000 的次数）
- `max_gap_ms`
- `duplicates_removed`
- `rows_with_nan`

---

## 二、回跑规范（窗口/口径）

### 1) 评价窗口口径

- 30d 为主窗口（入池/上线/优化主依据）
- 1y 仅作异常参考（不主导参数）

### 2) StrategyChain（V8）统一参数

同窗口对齐时，必须固定：

- `window_start_utc` / `window_end_utc`：窗口边界按 UTC 日切
- `warmup_bars=480`（3m 约 24h warmup）
- `allow_tiers="SAB"`
- `daily_top_n=0`（不启用 topN 切换，先做纯口径对齐）
- `enable_btc_master_gate=true`
- `enable_grm=true`
- `wallet_balance_usd=2000`
- `wallet_rolling=true`
- `default_leverage=50`
- `max_notional_usd_per_trade=10`
- `strict_live_parity=true`
- `emit_events=false`（对比阶段不需要输出交易事件流）
- `symbols=["BTCUSDT", "{COIN}USDT"]`

仓库已有对齐脚本可直接用：

- `scripts/v5_vs_v8_window_compare.py`

### 3) V5 回测（run_coin）统一参数

- 使用同一份 parquet 数据源（避免“同币不同数据”）
- 窗口边界与 StrategyChain 保持一致（同 start/end）
- 输出字段至少包含：`trades / wr_pct / pf / dd_pct / max_cl`

---

## 三、策略规则（对齐要求）

### 1) 风控/开平仓决策前置

- 止盈止损、时间收敛、风控与门禁，应以“策略链/离线回跑”作为唯一来源
- 实盘交易链以“纯执行 + 存证”为主，避免实盘多重门控导致回放无法对齐

### 2) 策略包（StrategyPack）作为实盘唯一参数入口

实盘启动时需提供：

- `V5_STRATEGY_PACK_PATH=state_live/strategy_pack.json`

并确保 pack 内字段与回跑一致：

- `enable_grm` / `wallet_balance_usd` / `default_leverage` / `signal_tier_*` / `allow_tiers`

---

## 四、opencode 交付清单（每个币）

- parquet：`data/{coin}_futures_3m_4y.parquet`
- coverage：包含缺口/范围/行数统计的 json（见上文）
- 回跑对齐结果：
  - `outputs/v5_vs_v8_window_compare.json`（包含该币的窗口对比）
  - 或独立按币输出的对比 json（字段需兼容上面的脚本输出）

