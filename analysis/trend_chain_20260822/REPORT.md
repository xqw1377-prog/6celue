# TREND 全链诊断（2026-08-22）

只读核验。输出仅写在 `analysis/trend_chain_20260822/`。未改策略/实盘代码，未重启 live，未读 `.env`，未 commit。

窗口：2026-06-01 → 2026-08-21（3m K，parquet 收到 **2026-08-22 00:00 CST**）。放大：2026-08-19 00:00 → 08-22 00:00 CST（约 3 日单边）。实盘影子到 **2026-08-22 14:42 CST**。指标与 trader 一致：EMA50/200 按 **3m 根**、ATR60、ADX14。Router 默认：`STRONG_TS=1.5` `TRANSITION_TS=0.8` `SCORE_STRONG=0.6` `symbol_weight=0.7` `btc_weight=0.3`（`engine/regime_router.py:152-166`）。

外部「单边」标签（**不是** router）：72h 收益 ≥4% 且 24h 同向、收盘在 72h 区间上/下 65%、从极值回撤 ≤40% 区间。记为 UP/DOWN，否则 CHOP。

---

## 一、对用户三条判断

### 1）4H MR 在震荡里基本对；出场可以，以后再磨 — **成立**

`bt_triple_engine` 2026-06-01～08-22（`btc_bias` 固定 FLAT，与现回测路径相同，`engine/backtest.py:2937`）：

| 币 | MR 笔数 | MR 总 R | MR 均 R | MR 胜率 | MR 均持仓（3m 根） |
|---|---|---|---|---|---|
| BTC | 81 | **+14.87** | +0.184 | **69.1%** | 281（~14h） |
| ETH | 84 | **+15.92** | +0.190 | **73.8%** | 182 |
| SOL | 118 | **+22.00** | +0.186 | **79.7%** | 162 |
| HYPE | 138 | **+16.69** | +0.121 | **76.8%** | 110 |
| ENA | 165 | **+22.12** | +0.134 | **77.0%** | 97 |

同一窗口 TREND 把账打穿（见下）。**不要动 MR 4H 触边/omega/成本核。**

### 2）单边里 MR 亏幅爆、又吃不到趋势；现在是在放大亏损 — **部分成立**

- **吃不到趋势：成立。** 3 日现货：BTC **+19.1%**（64847→77233）、ETH **+24.9%**、SOL **+18.4%**、HYPE **+29.2%**、ENA **+77.7%**。三引擎合计却是负 R。
- **放大亏损的主因是 TREND 链，不是 MR 核：成立。** 3 日三引擎：

| 币 | TREND n | TREND 总 R | TREND 均 R | 胜率 | 均持仓 | MR n / 总 R |
|---|---|---|---|---|---|---|
| BTC | 20 | **-8.00** | -0.40 | 15% | **4.0 根（12 分钟）** | 1 / +2.75 |
| ETH | 17 | **-6.47** | -0.38 | 24% | 2.6 | 1 / +0.28 |
| SOL | 16 | **-4.74** | -0.30 | 6% | 1.8 | 3 / -0.06（含 2 笔空） |
| HYPE | 11 | **-2.65** | -0.24 | 27% | 2.2 | 2 / -0.02（2 笔空） |
| ENA | 15 | **-2.25** | -0.15 | 40% | 2.6 | 2 / +0.13 |

  6–8 月全窗：TREND 总 R BTC **-63.0** / ETH **-55.9** / SOL **-49.9** / HYPE **-13.9** / ENA **-40.8**，均持仓 **2.7–3.4 根**；MR 同期全正。
- **「MR 在单边里爆亏」：部分。** 诊断窗里 MR 仍正期望。但外部单边 bar 上 router 仍 `mr_allowed` 的比例：BTC 20.4%、ETH 17.2%、SOL 17.1%、HYPE 21.1%、ENA 17.2%（RANGE 假阳性）。实盘 08-19 起 `market_open`：**125 多 / 52 空**，SOL/ETH/HYPE/ENA 都有开仓；三引擎 3 日 SOL/HYPE 的 MR 空单就是在涨势里做回归。实盘 08-09 当日审计（旧文件）64 开、16 负、pnl -76.9，不能直接当 3 日单边证据。

### 3）大趋势不该频翻，该拿住并放大；旧三引擎「别做趋势」是误判 — **成立**

旧三引擎把 TREND+MR 捆在一起看，TREND 用 3 分钟、0.4ATR 小段、`breakout_lost` 出场，均持仓约 **9 分钟**，自然得到「趋势没 alpha」。拆开后 MR 赚钱、TREND 亏钱。同一套 3m 信号上「拿到离开 STRONG」：BTC 诊断 816 次触发，原生出场均 **+0.044R / 23.5 根**（747/816=`breakout_lost`），拿到离开 STRONG 均 **+0.886R / 167 根**；ETH +0.088 → +1.43R。MFE 很大（BTC 均 20.9R）是因为 TREND 止损极窄（回撤极值 -0.35ATR），R 分母小，但方向清楚：**出场在切肉。**

---

## 二、近 3 日时间线（市场 vs router vs 引擎）

价格（parquet 到 08-22 00:00 CST）：

| | 08-19 00:00 | 08-22 00:00 | 3 日 |
|---|---|---|---|
| BTC | 64847 | 77233 | +19.1% |
| ETH | — | — | +24.9% |
| SOL | — | — | +18.4% |
| HYPE | — | — | +29.2% |
| ENA | — | — | +77.7% |

**午间 12:00 CST router（FLAT btc，与现回测一致）**

- **08-19（启动日，72h 还不够 4%）**  
  BTC：ext CHOP，router **STRONG_DOWN**（ts=4.00）— 方向反了。  
  ETH/SOL：RANGE，`mr_allowed=True`。  
  HYPE：STRONG_DOWN。ENA：STRONG_UP。
- **08-20（单边已成立，72h BTC +9.1% ETH +18.4%）**  
  五币均为 ext **UP** + router **STRONG_UP**。btc_bias 若用 BTC 3m 价距 EMA200 则为 LONG（实盘没有，见下）。
- **08-21**  
  BTC/ETH/SOL/ENA：UP + STRONG_UP。  
  **HYPE：ext UP（72h +22.2%）但 router RANGE（ts=0.73），ADX 36.9，MR 仍允许** — 3m EMA 贴上去以后 `|EMA50-EMA200|/ATR` 塌了。
- **08-22 14:42 实盘影子（parquet 已停）**  
  `btc_bias` **369/369 = FLAT**，`adx` **369/369 = 0**，列表 **无 BTCUSDT**。  
  当时：SOL **RANGE**（MR 开）；ETH **STRONG_DOWN**（score=-0.60，ts=1.29，`score_route base=TRANSITION` 被抬成强空）；ENA/HYPE STRONG_UP；一堆弱山寨 RANGE。

**引擎实际做了什么**

- 三引擎回放 08-19～08-22：TREND 每币 **11–20 笔**、几乎全多、持仓 2–4 根，出场 `CLOSE_TREND_INVALIDATE` 为主，**叠加 MR 的 `CLOSE_TRAIL`**。HYPE TREND **4 空 + 7 多**。合计五币 TREND 约 **-24.1R**，行情 +19%～+78%。
- 实盘 08-19 起 execution：`ORDER_FILLED` 开仓侧 177 笔（125L/52S），日志里 **0 次「TREND」字符串**；`RegimeRouter_MR_Denied` 156 次（多在 STRONG_UP）。TREND 影子 08-21 18:02 起：continuation **FIRED 330 次唯一 (symbol,bar)**（ETH14/SOL15/HYPE13/ENA16），但没看到对应成交标签 — 要么没过 `V5_TREND_MIN_OMEGA=1.5`/质量门，要么下单日志不打 engine。无论哪种，**近 3 日实盘成交形态是一堆短线开平，不是一笔趋势单。**

---

## 三、TREND 链上 4 个具体故障（最小改法）

### 故障 1 — 检测：3m `|EMA50-EMA200|/ATR` 不是「大单边」（Layer 1）

- 公式：`market_regime_engine.py:59-93`。ADX 入参只写入 dataclass，**分类分支完全不用 ADX**。
- 3m EMA200 ≈ **10 小时**，不是 4H/1D。平滑单边里两根 EMA 贴住 → ts 掉到 <0.8 → RANGE（HYPE 08-21 午：72h +22%、ts=0.73、ADX=36.9 仍 RANGE）。
- 局部 3m 发散又会 **假 STRONG**：6–8 月 BTC `false_strong`（router STRONG 且 ext CHOP）= **57.8%** 的 bar；ADX<20 仍标 STRONG：BTC 8706 bar。
- score 可把 TRANSITION **抬成** STRONG：`|score|=0.7*min(1,ts/1.5)≥0.6` ⇒ ts≥**1.286** 即可。实盘 ORDI 08-22：base=TRANSITION ts=1.35 → `STRONG_DOWN`（`regime_router.py:234-272`）。ETH 14:42 同理 STRONG_DOWN。
- **BTC 权重失效：** `open_allow_symbols.json` 明确 **23 币排除 BTC**。`BTCDirectionManager` 只在 BTC agent 走 bar 时 update（`agent.py:352-365`）。实盘影子 btc_bias 全 FLAT。`bt_triple_engine(..., btc_bias="FLAT")` 写死。FLAT 时 `btc_score=0`，弱币无法被大盘拽进 STRONG，强币仍各自为政。
- Router **按币独立**，没有 breadth/RS。`trend_regime_gate.py` 的 breadth 不在这条 classify 链上。

**最小改法：** 大单边用 **4H/1D** 结构（72h 收益 + HHHL/4H EMA 斜率），ADX 只做否决（例如 STRONG 要求 ADX≥25，RANGE 若 ADX≥30 不得标 RANGE）。即使 BTC 不交易，也要单独喂 4H BTC bias。3m ts 最多当确认，禁止 score 把 TRANSITION 抬成 STRONG。

### 故障 2 — 选币+触发：0.4ATR/24 根小段 + 每币独立 STRONG（Layer 2）

- 状态机：`trend_continuation_engine.py:115-241`。`V5_TREND_PB_ATR=0.40`、`MAX_PB_BARS=24`、`COOLDOWN_BARS=16`（48 分钟），**一 episode 一笔后立刻 `post_fire_idle`**，同一 STRONG 里可连开。
- 3 日 BTC 诊断触发 **43 次**；三引擎成交 20 笔。这不是「一波趋势」，是刮头皮。
- 实盘 FIRED 后 16 根冷却再来：影子 `cooldown` 330、`wait_vol` 924。
- 无相对强度：弱山寨 ts≥1.5 就能 STRONG 并自己刮。

**最小改法：** 一次 STRONG 驻留 = 最多一笔（或加仓同一方向），冷却跟 regime 走而不是 16 根。触发改成 4H 回踩（例如 4H EMA20/50），不要 3m 0.4ATR。加「BTC/ETH 4H 同向 + 广度」才允许 alt TREND。

### 故障 3 — 出场：`breakout_lost` + 残留 MR 梯（Layer 3）

- TREND 先走 `_maybe_trend_native_exit`（`trader.py:1222-1225, 2355-2405`）：EMA200 buffer `0.35 ATR`、`close` 跌破突破点 -0.35ATR、`max_hold`。`V5_TREND_MAX_HOLD_BARS` 默认 0 ⇒ **回落到 MR 的 max_hold**（SOL 1440 根=3 日，HYPE 960=2 日，ETH 2880）。
- 未 invalidate 则继续 MR 的 trail / max_rr / stop（`trader.py:1227+`）。3 日三引擎 TREND 出场：`CLOSE_TREND_INVALIDATE` + **`CLOSE_TRAIL`**。6–8 月 BTC TREND 106 invalidate + 39 trail。
- 突破点就在入场旁，0.4ATR 回踩后再用 0.35ATR「丢突破」= 下一根很容易刮掉。故均持仓 **~3 根**。
- 「拿到离开 STRONG」在 BTC 诊断上把均 R 从 0.044 拉到 0.89。3 日若从 08-20 正午 STRONG_UP 拿到 08-22，BTC 约 64847→77233 的一段在 TREND 账上是 **-8R / 20 笔**。

**最小改法：** TREND 仓禁用 MR trail/max_rr/max_hold。删或极大放宽 `breakout_lost`。主出场 = 4H 结构破坏或 router 离开 STRONG_*（可加 4H EMA 缓冲）。`max_hold` 至少按 4H 计（数日），不要 3m×1440。

### 故障 4 — 实盘 BTC 不在列表 → 整条链当震荡

- 证据：`open_allow` 注释 "23 coins excluding BTC"；影子无 BTCUSDT；`btc_bias=FLAT` 100%。
- 08-20/21 若用 BTC 价距 3m EMA200，bias 已是 LONG，但 live 仍 FLAT。Router 不能用大盘一票。
- 最小改法：BTC 只做 **observer**（不开仓也更新 `BTCDirectionManager`），或用公共 BTC 4H K。不要依赖「交易列表含 BTC」。

---

## 四、不要改什么（MR 核）

- 不要改 4H 触边、omega 窗、成本模型、MR 的 trail/max_rr（只对 **MR 仓**）。
- 不要因为三引擎合计为负就关 MR，或在 RANGE 里加大趋势过滤。
- 6–8 月 MR：五币合计约 **+91.6R**，胜率 69–80%。用户说「以后再磨」与数据一致。
- 不要在这次任务里重做趋势策略；先修检测时间框架、一波一单、TREND 专用出场、BTC observer。

---

## 五、代码锚点

| 点 | 文件:行 |
|---|---|
| 四态权限 | `engine/regime_router.py:4-7, 168-173, 234-272` |
| ts 公式、ADX 未用 | `engine/market_regime_engine.py:9-12, 59-93` |
| 3m EMA50/200 | `engine/trader.py:406-574` |
| TREND 状态机 | `engine/trend_continuation_engine.py:83-246` |
| TREND 原生出场 + 回落 max_hold | `engine/trader.py:2355-2388` |
| MR 梯仍管理 TREND 仓 | `engine/trader.py:1221-1227` 之后 |
| 三引擎 `btc_bias=FLAT` | `engine/backtest.py:2937-2960` |
| live BTC 才 update bias | `engine/live/agent.py:352-365, 2832-2834` |
| 实盘排除 BTC | `state_live/open_allow_symbols.json` |
| TREND omega 门 | `engine/live/open_quality.py:349-364`；live pin `V5_TREND_MIN_OMEGA=1.5` |

---

## 六、产物

- `regime_summary.json` `daily_noon.csv` `zoom_hourly.csv` `trend_events.csv`
- `triple_zoom_summary.json` `triple_full_summary.json` 及 trades json
- `live_parse.json` `live_exec_last3d.json` `live_fills_last3d.json`
- 脚本：`diag_trend_chain.py` `run_triple_diag.py`（只写本目录）
