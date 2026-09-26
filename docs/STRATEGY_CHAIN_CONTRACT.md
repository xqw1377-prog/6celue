# 策略链 / 交易链 分层契约 + 4 年回跑规则

> **生效日期**：2026-04-26
> **状态**：唯一权威。任何新规则、新阈值、新 gate 必须在本文档框架内落地。

---

## 0. 一句话总纲

**策略链做决策，交易链做执行。决策只在策略链改；交易链不再加风控。**

**对齐验收 = 两条 track 并行**：

- **Track A（Forward Strict Parity）**：从今天起开启实盘输入录制，未来任意窗口可做 100% strict 1:1 对账
- **Track B（Historical 4-Year）**：用 parquet snapshot 做策略统计有效性回测，**不主张** byte-equal 还原历史实盘交易（因 WS/REST/迟到 bar/fill 时序不可重建）

> **关键认知**（2026-04-26 验收发现）：parquet snapshot 与实盘 WS 消费的 K 线**不可能 byte-equal**。
> 任何"无录制历史窗口"无法做 strict 1:1 对账——这不是策略链 bug，而是数据物理限制。

---

## 1. 分层职责契约（Single Source of Truth）

### 1.1 策略链 — `engine/strategy_chain.py`

> **决策与风控的唯一真理来源。**

负责：

- 信号生成（通过 `V4LiveTrader.on_bar` 自动复用，含 Ω / vol_ratio / 4H 边 / κ / bar-cooldown / VPE / DirectionFuse / 内部 ZERO_LIQUIDATION）
- 全部预执行 gate（按实盘顺序）：
  1. `TierGate`
  2. `TradingZoneGate`（Top-N）
  3. `TrendGate`（含 BTC）
  4. `DirectionLock`（含 BTC，2× 反趋势 SL 锁到 UTC 0 点）
  5. `BTC_MASTER_NOT_READY`（仅非 BTC）
  6. `BTCMasterGate` + `very_strong_countertrend` 豁免（仅非 BTC）
  7. `BTCTurnoverExhaustion`（仅非 BTC）
  8. `BTCBurstGate`（仅非 BTC）
  9. `effective_omega` 计算（borderline-S + ADX<20 降级）
  10. `grm.check_risk(trend_overlay=overlay)` + 末位淘汰
- 状态机（内存版）：`streak_state` / `BTCDirectionManager` / `GlobalRiskManager` / `DirectionFuse`
- ATR / trend_overlay 计算与喂入 GRM
- 后处理：`ZERO_LIQUIDATION` bar 内 high/low 穿透检测、CLOSE 后喂 streak、可选 `wallet_rolling`

### 1.2 交易链 — `main_v5.py`

> **仅做执行，不做新决策。**

负责：

- 订阅 `V4LiveTrader.on_bar` 的 OPEN/CLOSE 事件（这些事件已包含策略链全部决策）
- 与 Binance 通信：下单 / 撤单 / 查询余额 / 同步持仓
- 写 `STATE_DIR/state.json` 热状态，并追加 `trades.jsonl` / `signals.jsonl` / `execution_events.jsonl`
- WebSocket 重连、orphan position 处理、event_mode（PANIC_EXIT / REDUCE_ONLY）
- rollout / survival 保护：baseline allowlist、BTC master only 配置、组合仓位上限、日损熔断、保守 regime 冻结

**不再加**：

- 任何新的策略侧 signal gate / 方向 gate / 参数微调 / reason 分叉
- 任何 reason 字符串或参数微调（必须先在策略链验证后同步）

### 1.3 共享内核 — `engine/trader.py` (V4LiveTrader)

信号层 + 持仓管理 + 内部止损（ZERO_LIQUIDATION / ATR SL / trailing / max_rr / time_decay）。**双方共享。任何修改必须先在策略链回测验证。**

### 1.4 单向同步规则

| 方向 | 内容 | 触发条件 |
|---|---|---|
| **策略链 → 交易链** | 策略 / 阈值 / gate 顺序 | 策略链 4 年回跑 + 6h 实盘 strict parity 双双 PASS 后 |
| **交易链 → 策略链** | 真实交易数据（state.json + replay snapshot） | 持续，作为 reverse validation 输入 |

任何在交易链发现的"逻辑 bug"，**第一动作是在策略链复现并修复**，绝不直接 patch 交易链。

---

## 2. Track A — Forward Strict Parity（从录制时刻起）

### 2.1 前提：必须先开启**实盘输入录制**

实盘启动时，`main_v5._handle_kline` 收到 closed kline → **同步**写入：

```text
outputs/live_input_recording/<DATE_UTC>/<SYMBOL>.jsonl
  每行 JSON：
    {
      "received_ts": <epoch_ms 实际收到时间>,
      "kline_start_ms": <bar 开始时间，等于 _last_closed_kline_start_ms>,
      "kline_close_ms": <bar 关闭时间>,
      "open": <float>, "high": <float>, "low": <float>, "close": <float>,
      "volume": <float>, "turnover": <float>,
      "is_closed": true,
      "raw_payload": <Binance WS 原始 dict>
    }
```

- 路径：`outputs/live_input_recording/YYYY-MM-DD/{SYMBOL}USDT.jsonl`（按 UTC 日期分目录）
- 写入策略：append-only，每根 closed kline 落 1 行
- **不允许重写**：录制是 audit trail，永远只追加
- 保留：90 天（90 天前可压缩存档到 `outputs/live_input_recording_archive/`）
- 关闭开关：默认开。如需关闭，环境变量 `V5_LIVE_INPUT_RECORDING=0`

> **录制不是新风控、新决策——它是观测**。允许加进 `main_v5._handle_kline`，但不允许影响任何下单/撤单/状态机逻辑。如果录制写入失败，记 warn，**不阻塞** kline 处理。

### 2.2 Reverse Optimization Loop（用录制 feed 跑）

```text
Step 1  Capture
        - STATE_DIR/state.json + trades.jsonl + signals.jsonl + execution_events.jsonl
        - outputs/live_input_recording/<日期>/<symbol>.jsonl 同窗口剪取
        - 把 jsonl 转成 strategy_chain 兼容格式（脚本：build_replay_from_recording.py）

Step 2  Run strategy_chain(strict_live_parity=True)
        - replay_feed_dir 指向上一步产出的 recording-derived snapshot
        - 所有 env / config 与实盘当时完全一致

Step 3  Acceptance（scripts/run_consistency_acceptance.py）
        必须全部为真：
        - input_hash_match_rate_pct == 100%
            （此时是 trivially 100%，因为输入就是录制本身）
        - strict_linked_matched_total == strict_comparable_exchange_total
        - strict_unmatched_exchange_total == 0
        - strict_unmatched_offline_total == 0
        - mismatch_outcome_total == 0
        - exchange_trades_missing_strict_link_total == 0

Step 4  Diff > 0 → 桶化定位
        - 比对 compare.json 的 reason_counter 与 state.signals[].reason
        - (a) gate 顺序差   → 调整 strategy_chain gate 链
        - (b) gate 阈值差   → 同步 env / config
        - (c) 状态机差     → streak / BTCDirectionManager / GRM 初始化
        - (d) bar 时间戳差  → _last_closed_kline_start_ms 一致性
        - (e) fill 差      → 滑点 / 部分成交 / fees（残差容忍）
        - (f) live 特有事件 → V5_SYNC_*, V5_HIST_SYNC, V5_REVERSE
                            排除出 strict 比对，进诊断桶

Step 5  Fix——只在 strategy_chain.py + 共享内核 trader.py 改

Step 6  回到 Step 2 复跑直到 Step 3 全 PASS

Step 7  反向同步到 main_v5.py（如需要 reason 字面或顺序对齐；
        绝不在 main_v5 加策略链没有的新 gate）

Step 8  归档 baseline JSON 到 docs/baselines/
```

### 2.3 不变量（每次 Track A verification 必须满足）

1. **录制完整**：窗口内每个 symbol 每 3 分钟 1 行 jsonl，无空洞
2. **strict link key 重合**：每笔 exchange truth 的 `(open|close)_client_order_id` / `position_lifecycle_id` 必须能在 offline OfflineTrade 里找到
3. **bar 时间戳零漂移**：offline `entry_ts` == live `trade.opened_at * 1000`（毫秒级）
4. **录制时间窗口完全覆盖对账窗口**：不允许部分覆盖

### 2.4 例外处理：录制空洞

如果 jsonl 在某个窗口缺行（WS 断流 / 进程重启 / 写盘失败）：

- **该窗口标记为 NON_VERIFIABLE**，写入 `docs/baselines/non_verifiable_windows.json`
- 仅做诊断对账，**不计入** acceptance 通过率
- 触发改进：检查 WS 断流原因 / 加录制健康度告警

---

## 3. Track B — Historical 4-Year Backtest（无录制，统计有效性回测）

### 3.1 定位

> **不主张 byte-equal 还原历史实盘交易**。Track B 的目的是**验证策略规则的统计有效性**：4 年长期是否赚钱、最大回撤多少、各 symbol PnL 分布、各 reason 桶占比。

### 3.2 窗口

- **起点**：2022-04-26 00:00:00 UTC（或数据可用性允许的最早时间）
- **终点**：T-3 天 00:00:00 UTC（T = 当前 UTC 日期；预留 3 天避免与正在跑的 solo 重叠）
- **粒度**：3 分钟 bar，warmup 480 bar（24 小时）

### 3.3 数据源

- **replay feed**：`outputs/live_feed_snapshots/4y_replay/`（由 4 年 parquet 转 jsonl，按 bar.timestamp 升序）
- **input_hash 抽检**：4 段（每年一段）= 100%（与 `run_v5.load_data` 字节一致即可，不要求与历史实盘一致）
- **承认局限**：parquet bar OHLCV 可能与历史实盘 WS 消费的 bar 微差（fill 时序、迟到 bar 修正等），导致信号触发与历史实盘不严格相同。

### 3.4 引擎参数

```python
run_strategy_chain(
    replay_feed_dir="<4y_replay path>",
    window_start_utc="2022-04-26T00:00:00+00:00",
    window_end_utc="<T-3>T00:00:00+00:00",
    warmup_bars=480,
    allow_tiers=os.environ.get("OPEN_ALLOW_TIERS", "SAB"),
    daily_top_n=int(os.environ.get("V5_DAILY_UNIVERSE_TOP_N", "0")),
    enable_btc_master_gate=True,
    enable_grm=True,
    wallet_balance_usd=<起点真实初始资金, 默认 2000>,
    wallet_rolling=True,                    # 4 年尺度必开
    default_leverage=50,
    max_notional_usd_per_trade=10.0,
    signal_tier_s_omega=2.0,
    signal_tier_a_omega=1.0,
    emit_events=True,
    strict_live_parity=True,                # 必开（用同一套 gate 链）
    symbols=<14 个 coin 列表>,
)
```

环境变量（与 solo 完全一致）：

| 变量 | 用途 |
|---|---|
| `OPEN_ALLOW_TIERS` | tier 准入 |
| `V5_DAILY_UNIVERSE_TOP_N` | Top-N 选币 |
| `BTC_BURST_NOTIONAL_SCALE`, `BTC_BURST_LEV_CAP_SCALE` | BTC 暴动折扣 |
| `ZERO_LIQUIDATION_ENABLE`, `ZERO_LIQUIDATION_PCT` | 硬止损穿透 |
| `STRATEGY_CHAIN_WARMUP_BARS` | warmup 长度（4 年用 480） |

### 3.5 输出（落到 `outputs/4y_backtest/<run_id>/`）

| 文件 | 内容 |
|---|---|
| `report.json` | run_strategy_chain 完整 report（含 events / by_symbol / reason_counter） |
| `summary_per_year.json` | 按年聚合：trades, wins, losses, wr, pf, dd_pct, ann_pct, max_consecutive_losses |
| `summary_per_month.json` | 按月聚合（同上字段） |
| `summary_per_symbol.json` | 按币聚合 |
| `reason_counter_global.json` | 4 年累计的 gate 触发次数（事后分析） |
| `trades.parquet` | 全部 trade 行级数据：ts/symbol/side/notional/lev/entry/exit/realized/reason |
| `wallet_curve.parquet` | 钱包资金曲线（每笔 close 后） |

### 3.6 Acceptance（统计阈值，**不**做 strict 1:1）

```text
必须全部满足，否则视为 INVALID：
1. 进程零异常退出
2. 全部 14 个 symbol 至少各产出 1 笔 trade（warmup 数据可达性）
3. wallet_curve 全程 > 0（如触底应为 ZERO_LIQ 累计；触底则降级 wallet 重跑）
4. ZERO_LIQUIDATION close 占比 < 5%（> 5% 表示杠杆/止损参数异常）
5. BTCDirectionManager 状态机无 NaN / inf
6. reason_counter 中 'TraderError:*' 总数 == 0

策略层信号检查：
7. 整体 wr > 50% 且 pf > 1.2（最低盈利能力门槛）
8. 任何 symbol PnL 不应 < -50% 起始资金（单币爆雷）
9. max_dd < 30%
10. ann_return > 50%（与历史实盘量级匹配；如严重偏低，表示 parquet 与历史实盘信号集偏差大）

⚠️ 4 年 strict 1:1 与历史实盘交易不再是 acceptance 的一部分（数据物理限制）。
```

### 3.7 执行命令

```powershell
# 1) 准备 snapshot（一次性，~30 min）
python scripts/build_4y_replay_snapshot.py `
    --start 2022-04-26 --end <T-3> --out outputs/live_feed_snapshots/4y_replay

# 2) input_hash 抽检（与 run_v5.load_data 一致即可）
python scripts/check_input_hash_match.py `
    --window-start-utc 2022-04-26T00:00:00+00:00 `
    --window-end-utc   2022-12-31T23:59:59+00:00 `
    --replay-feed outputs/live_feed_snapshots/4y_replay `
    --out outputs/4y_backtest/input_hash_2022.json
# (重复 2023, 2024, 2025, 2026 各一段)

# 3) 主回跑（~数小时）
python scripts/run_strategy_chain_4y.py `
    --replay-feed outputs/live_feed_snapshots/4y_replay `
    --window-start-utc 2022-04-26T00:00:00+00:00 `
    --window-end-utc   <T-3>T00:00:00+00:00 `
    --wallet-balance-usd 2000 `
    --wallet-rolling `
    --out-dir outputs/4y_backtest/run_<timestamp>
```

> **不再做 4 年 monthly strict parity 抽样**——该机制只对 Track A 录制窗口适用。
> `scripts/run_strategy_chain_4y.py` 与 `scripts/build_4y_replay_snapshot.py` 是新脚本，按 3.4/3.5 规范实现。两者均**只读** parquet → 写 jsonl + 调 `run_strategy_chain`，不触碰 live state。

### 3.8 反向同步规则

跑完后产出 `reason_counter_global.json`，按 reason 桶排序：

- **Top-3 触发桶**：手工审视是否合理（例如 `BTCMasterGate:LONG` 被打太多次 → 主趋势模型可能过度收紧）
- **任何 reason 中 `TraderError:*` > 0**：必须修，回到 Step 1 复跑
- **如果 ann_return 远低于历史实盘量级**：parquet feed 与历史实盘信号偏差大；该结论不应作为策略否决依据，但应在 §5 责任矩阵里登记"未来需录制 → Track A 验证"

---

## 4. Daily Verification — 每日策略链 vs 实盘 反向验证

> **必须每天跑一次**。这是检测策略链漂移的"心跳"。

### 4.1 时间 / 窗口

- **触发时刻**：每天 **UTC 00:30**（= 北京 08:30）
- **覆盖窗口**：**前一个完整 UTC 日** [yesterday_00:00, today_00:00)（24 小时）
- **窗口移动方式**：滚动；每跑一次只覆盖一天

### 4.2 调度方式（Windows 任务计划程序）

```text
触发器：每日 UTC 00:30 (= 北京 08:30)
程序：  powershell.exe
参数：  -ExecutionPolicy Bypass -File <repo>\scripts\run_daily_strategy_chain_verification.ps1
```

如已开启录制，加 `-RequireTrackA` 强制 strict acceptance；否则默认会自动 fallback 到 Track B 诊断模式。

### 4.3 自动模式选择

| 条件 | 模式 | Acceptance |
|---|---|---|
| `outputs/live_input_recording/<yesterday>/` 至少 8 个非空 jsonl | **Track A** | 必须 strict 全绿（§2.2） |
| 录制缺失 / 不完整，且未指定 `--require-track-a` | **Track B** | 仅诊断；strict mismatch 视为数据物理限制 |
| 录制缺失，且指定 `--require-track-a` | 强制 Track A | exit code 2 + 写 summary，**不**降级 |

### 4.4 输出结构（每日固定路径）

```text
docs/baselines/daily_verify/
  daily_<YYYY-MM-DD>_<A|B>_compare.json       # compare 全量 + per-symbol rows
  daily_<YYYY-MM-DD>_<A|B>_precision.json     # precision diff 全量
  daily_<YYYY-MM-DD>_<A|B>_input_hash.json    # input hash 校验
  daily_<YYYY-MM-DD>_<A|B>_summary.json       # 当日汇总（passed / 关键计数）
  latest.json                                  # 总是最新一次（仪表盘读这个）

outputs/alerts/
  strategy_chain_drift_<YYYY-MM-DD>.json      # 仅 Track A FAIL 时写
  daily_verify_runs.log                       # 每次运行 1 行（时间 / exit / track）
```

### 4.5 退出码 → 行动

| Exit | 含义 | 行动 |
|---|---|---|
| **0** | PASS | 不做任何事 |
| **1** | Track A FAIL（strict 不满足）| 必须排查（按 §2.2 Step 4 的 6 个桶定位）|
| **2** | Track A 录制缺失（强制要求时）| 检查 `_handle_kline` 录制写入是否健康 / 磁盘 / 权限 |
| **3** | 管线异常 | 检查脚本依赖、replay feed 是否损坏 |

### 4.6 保留策略

- daily JSON 保留 **90 天**（脚本 `--retention-days` 控制；超期自动删）
- alerts 保留 **永久**（手工归档）
- `daily_verify_runs.log` 永久 append-only

### 4.7 仪表盘读取约定（dashboard 集成）

`docs/baselines/daily_verify/latest.json` 字段：

```json
{
  "date": "2026-04-25",
  "track": "A",
  "passed": true,
  "exit_code": 0,
  "input_hash_match_rate_pct": 100.0,
  "strict_linked_matched_total": 16,
  "strict_unmatched_exchange_total": 0,
  "strict_unmatched_offline_total": 0,
  "mismatch_outcome_total": 0,
  "offline_trades_total": 16,
  "live_exchange_trades_total": 16
}
```

仪表盘应在首页显示：`{date} {track} {PASS|FAIL}`，FAIL 时高亮红色 + 链接到 alert json。

### 4.8 与 Track A / Track B / 4 年回跑的关系

- **Daily verification（§4）= Track A 的日常体检**：每天一小窗口，确认策略链未偏离实盘
- **4 年回跑（§3 Track B）= 偶发的策略评估**：发版前 / 大修后跑一次，用统计指标验证规则
- **Daily 是高频低成本（< 5 min/day），4 年回跑是低频高成本（数小时）**

> 任何 daily Track A FAIL 必须在 24h 内定位，否则触发 §5 禁止动作 #3："不允许跳过 strict parity 上线策略改动"。

---

## 5. 禁止动作（Forbidden）

1. ❌ 在 `main_v5.py` 加新的 `if reject:` 分支或 reason 字符串
2. ❌ 在 `engine/trader.py` 加新的 `_check_signal` 过滤条件而不同步到策略链
3. ❌ 跳过 strict parity verification 直接上线策略改动
4. ❌ 跳过 `wallet_rolling=True` 跑 4 年（会让仓位规模与现实严重背离）
5. ❌ 在策略链以外创建第二个 GlobalRiskManager / BTCDirectionManager 实例

---

## 6. 责任矩阵

| 操作 | 在哪改 | 验证方式 |
|---|---|---|
| 新增/调整 gate | `engine/strategy_chain.py` | 6h strict parity + 4 年回跑 |
| 调整信号阈值（Ω, edge_thr...） | `config/strategies/*.json` + `engine/trader.py` | 同上 |
| 调整 GRM 参数（OMEGA_S, leverage cap...） | `engine/global_risk_manager.py` | 同上 |
| 调整 BTC master 逻辑 | `engine/alpha_override.py` | 同上 |
| 修 fill / 滑点近似 | `engine/strategy_chain.py` 的 entry_price 处理 | 6h strict parity |
| 加 dashboard 显示 | `dashboard/` | 不影响策略链 |

---

## 附录 A：当前已对齐 gate 顺序（截至 2026-04-26）

| # | Gate | 适用 | 实盘对照 |
|---|---|---|---|
| 1 | `TierGate:{tier}` | 全 | `main_v5:2154-2163` |
| 2 | `TradingZoneGate:NOT_IN_TOPN` | 全 | `main_v5:2200-2217` |
| 3 | `TrendGate: {SIDE} blocked by {bias}` | **全（含 BTC）** | `main_v5:2218-2231` |
| 4 | `TrendLock: {SIDE} locked after 2 SL vs {bias} until UTC 00:00` | **全（含 BTC）** | `main_v5:2232-2239` |
| 5 | `BTC_MASTER_NOT_READY` | 仅非 BTC | `main_v5:2440-2451` |
| 6 | `BTCMasterGate:{SIDE}` + very_strong_countertrend 豁免 | 仅非 BTC | `main_v5:2452-2476` |
| 7 | `BTCTurnoverExhaustion:{side} peak/live/decay` | 仅非 BTC | `main_v5:2478-2496` |
| 8 | `BTCBurstGate:{SIDE} blocked` | 仅非 BTC | `main_v5:2497-2506` |
| 9 | `effective_omega` borderline-S 降级 | 全 | `main_v5:2545-2555` |
| 10 | `grm.check_risk(trend_overlay=overlay)` + 末位淘汰 | 全 | `main_v5:2572-2625` |

## 7. 交易链同步规则（Strategy → Trading Chain）

### 7.1 同步流程

策略链验证 → 基准锁定 → 白名单发布 → 交易链激活

```
engine/strategy_chain.py (回测验证)
         ↓
docs/baselines/4y_per_coin_baseline_vX.json (锁定)
         ↓
docs/TRADING_CHAIN_SYNC_vX.md (白名单发布)
         ↓
main_v5.py --symbols <whitelist> (交易链激活)
```

### 7.2 币种分级标准

| 分级 | 条件 | 交易链处理 |
|------|------|------------|
| **Tier A** | 6 项指标全对齐 | 立即同步，全功能开启 |
| **Tier B** | 5/6 项对齐，1 项小偏差 | 同步，标记观察 |
| **Tier C** | 实测优于旧目标 | 同步，更新目标基线 |
| **Tier D** | 2+ 项劣化或配置问题 | **暂缓**，修复后重测 |
| **Tier E** | config 缺失或损坏 | 禁止同步 |

### 7.3 当前白名单（v1，规则化分桶）

> 分桶基于 `scripts/summarize_4y_baseline_grading.py`，方向性定义：PF/Ann/R/DD/WR 更高更好；DD/max_cl 更低更好。

**保守白名单 12 币**（Tier A 严格 PASS + Tier B 方向全好）：
DOGE, ADA, FET, ETH, XRP, LTC, SOL, XMR, SUI, WLD, RENDER, TIA

**灰色地带 9 币**（失败方向混合，需单独审视）：
AVAX, BCH, BTC, ENA, LINK, NEAR, OP, ORDI, TAO

**真正劣化 3 币**（失败方向全部更差）：
AAVE, HYPE, BNB

详见：`docs/TRADING_CHAIN_SYNC_v1.md`

### 7.4 环境变量控制

```bash
# 保守模式（推荐）：12 币严格规则化
V5_ACTIVE_SYMBOLS="DOGE,ADA,FET,ETH,XRP,LTC,SOL,XMR,SUI,WLD,RENDER,TIA"

# 宽松模式：21 币（含灰色地带，接受风险结构变化）
V5_ACTIVE_SYMBOLS="DOGE,ADA,FET,ETH,XRP,LTC,SOL,XMR,SUI,WLD,RENDER,TIA,AVAX,BCH,BTC,ENA,LINK,NEAR,OP,ORDI,TAO"

# 黑名单模式：仅排除 3 币真正劣化
V5_DISABLED_SYMBOLS="AAVE,HYPE,BNB"
```

### 7.5 同步后监控

- **Daily Verification**（§4）持续运行，确保策略链未漂移
- **Track A Strict Parity**：录制开启后，每日验证必须 PASS
- **月度审查**：每月 26 日审查白名单，修复 Tier D 币可重新申请同步

---

## 附录 B：常用命令速查

```powershell
# 策略链 import smoke
python -c "import engine.strategy_chain as sc; print('OK', sc.run_strategy_chain.__name__)"

# 单 6h 窗口对账
python scripts/run_consistency_acceptance.py `
    --window-start-utc <ISO> --window-end-utc <ISO> `
    --out-prefix <tag>

# 4 年 15 币基线验证
python scripts/run_4y_baseline_12coins.py --tier ALL

# 交易链启动（15 币白名单）
python main_v5.py --symbols DOGEUSDT,ADAUSDT,FETUSDT,ETHUSDT,XRPUSDT,LTCUSDT,SOLUSDT,XMRUSDT,SUIUSDT,NEARUSDT,AVAXUSDT,WLDUSDT,OPUSDT,RENDERUSDT,BCHUSDT --live

# 实盘紧急停（不 kill 进程，只下发事件）
# 修改 outputs/event_state.json 为 {"status":"requested","mode":"PANIC_EXIT"}
```

---

## 6. Strict Comparable 附录（并入原 `strategy_rules_final_v1_1.md` 的保留要点）

以下条目用于补齐 strict comparable、唯一键与“交易链只执行”的硬约束；若与本文前文有冲突，以“策略链做决策、交易链只做执行”的总纲为准。

### 6.1 必须可追溯的唯一键

为保证 strict comparable 样本可逐笔回放，建议并优先保持以下链路键可落盘、可回放、可对账：

- `decision_id`：策略链对某一根 reference bar 的某个 symbol / action 产出的唯一决策 ID
- `attempt_id`：交易链对某个 `decision_id` 的执行尝试 ID（重试时变化）
- `position_lifecycle_id`：从开仓到完全平仓的生命周期 ID
- `open_client_order_id` / `close_client_order_id`：交易所 client order id
- `reference_bar_hash`：决策依据 bar 或窗口快照的哈希

### 6.2 strict comparable 样本约束

纳入 strict comparable 的样本，应尽量同时满足：

- 属于固定验收窗口
- live 与 replay 均存在可对应 lifecycle
- 非手工单、非强平、非外部干预
- 能由 `position_lifecycle_id` 或 client order id 串起完整链路

缺关键 link key 的样本不应混入 strict comparable 统计，但必须进入单独报告桶。

### 6.3 交易链的工程职责边界

交易链允许处理工程问题，但不得把工程治理演变成新决策层：

- 允许：幂等去重、部分成交归并、撤改单、保护单治理、交易所最小下单量/步长校验
- 禁止：新增 BTC master / Top-N / GRM / 趋势锁 / 重复持仓等策略性 gate
- 若因 reference bar 过期而拒绝执行，应明确标记为 `invalid_instruction` 或等价工程拒绝桶，而非策略拒绝

### 6.4 strategy_only_execution 原则

当系统处于 strategy-only execution 模式时：

- 交易链只消费策略链给出的决策事件流
- 任何会改变开不开仓、怎么平仓、是否减仓的逻辑，都必须回到策略链或共享内核修改
- 若交易链额外引入会改变回放结果的 gate，应视为 parity 违规
