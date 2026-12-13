# 6celue 产品系统（2026-09-12 结构稿）

> **现行总入口已换到 [`STRATEGY_LIVE_20261030.md`](STRATEGY_LIVE_20261030.md)。**
> 本文保留三格结构与代码锚点。趋势开仓、资金 0% Reserve、日损 20%、`TREND_OPENS=1` 等数字均已过时，以 10-30 稿 + `scripts/start_live14.ps1` 为准。
> 相关冻结稿：`spes_v6_regime_router.md`、`spes_v6_capital_layer.md`、`PORTFOLIO_REGIME_BASELINE_20260823.md`、`TREND_CHAIN_RULES_20260822.md`。
> `STOP_LOSS_TAKE_PROFIT_AUDIT.md`（2026-06）行号与层序已过期。

---

## 1. 产品是什么

6celue（V5/V6 实盘）是一套 **多币独立 Agent + 组合级引擎选择 + 纯执行** 的合约交易系统。

- **24 个 golden 配置 = 24 个 Agent**：`engine/coin_registry.py` 的 `DEFAULT_SYMBOLS_ORDER` 含 BTC。BTC 在监控池里，但 `V5_ALLOW_BTC_TRADING=0`，只做观察者，不开 BTC 仓（23 个可交易 + 1 个观察）。
- **策略链出决策，交易链只成交**：`V5_PURE_EXECUTOR=1`，交易链不得改写入场规则。
- **重启领养、不平仓**：`V5_PARITY_CLOSE_EXCHANGE_POSITIONS=0`。币安有仓就必须本地领养并补保护单。
- **事实不过期才能开新仓**：组合体制、BTC K 线质量、判断引擎快照过期 → 全员禁止新开，已有仓继续管理。

行情：**3 分钟 K 线**，现行路径是 REST 轮询（`V5_LIVE_FEED_MODE=rest`、`V5_DISABLE_WS=1`），轮询间隔 **`V5_REST_KLINE_POLL_SEC=10`**，不是每 3 分钟才拉一次。Major Trend 另有 ticker 滚动窗，间隔 `V5_MAJOR_TREND_POLL_S=2`。

---

## 2. 三格引擎（总图）

「三格」不是三个互相抢单的策略，而是三层职责格子：

```
事实层（CoinTrend / MarketBreadth / BTCShock / PositionDirective）
        ↓
┌─────────────────────────────────────────────┐
│ 格 1  判断引擎                                  │
│ 谁有发言权：TREND / MR / NONE                    │
│ PortfolioRegime + DecisionEngine + Handover │
└──────────────────┬──────────────────────────┘
                   │ 只发一张许可证
        ┌──────────┴──────────┐
        ▼                     ▼
┌───────────────┐     ┌───────────────┐
│ 格 2  4H 反转  │     │ 格 3  趋势引擎    │
│ RANGE 世界     │     │ STRONG / 大趋势 │
│ 触边均值回归    │     │ 见 §5 两条链    │
│ 只管自己的仓    │     │ 只管自己的仓    │
└───────┬───────┘     └───────┬───────┘
        └──────────┬──────────┘
                   ▼
         资金层（用多少）→ 执行层（怎么成交）
```

**定铁律**

1. 先选世界，再允许信号。不是「先出信号再用趋势过滤」。
2. 同一 symbol 最多一仓。MR 已持仓（含确认中的 MR 预约）时 TREND 不加同币仓。
3. MIXED 多数 ≠ 趋势。弱偏向**不得抬成 TREND**。另有独立的 **P0 方向防守层**（不是新趋势判断器）：滚动 4H/8H 广度进入 `DIRECTIONAL_*` 后，只关闭逆向 MR 新开，**不授予趋势开仓、不给高杠杆**。`V5_P0_ALIGNED_MR=1` 时，RANGE 世界补一条**顺势回踩小仓 MR**（未触逆向 4H 沿、最多 2 笔、仓位乘数 0.5），填「禁逆势之后顺势腿为空」的死区；这不是 TREND 接管。快速反证进入 `TRANSITION_LOCK`，双侧禁新开。真震荡仍双向 4H 反转。
4. BTC 急转、数据 UNKNOWN、TRANSITION、P0 `STALE` / `TRANSITION_LOCK` 都不是 RANGE。覆盖不足或数据不新鲜 → 新开 fail-closed。BTC 横盘不否决组合方向；BTC 强烈反向在进入前暂缓 DIRECTIONAL，已进入则升 `TRANSITION_LOCK`。

---

## 3. 判断引擎

判断引擎 **不产 4H 反转信号、不改 MR 核**。它回答：此刻全组合允许哪个执行世界。  
它 **会**给出趋势档的资金乘数与同向上限（见 §3.3），选具体 TREND 标的的是趋势链，不是 DecisionEngine 本身。

### 3.1 输入（事实，不是观点）

正交四层 + 两个消费层：

| 层 | 状态 | 时间尺度 | 职责 |
|----|------|----------|------|
| CoinTrend | UP / DOWN / NONE / UNKNOWN | 已完成 4H | 单币结构，不直接选引擎 |
| MarketBreadth | RISK_ON / MIXED / RISK_OFF / UNKNOWN | 组合投票 | 共振，不是引擎选择器 |
| BTCShock | NORMAL / UP_SHOCK / DOWN_SHOCK / UNKNOWN | 已完成 3m | 冲击时 PROTECT：撤未成交开仓、禁止追单反手，**不砍仓** |
| PositionDirective | HOLD / PROTECT / REDUCE / EXIT | 单币侧 | 只收紧，分类变化不得自动 EXIT |
| MajorTrend | IDLE / MAJOR_UP/DOWN / SHOCK | 约 180s 窗口 | 大趋势中断：2% 只做候选，需同向共振+放量 |
| EngineHandover | MR_ELIGIBLE / TREND_* / CHOP_CONFIRMED / … | 组合 | 谁可以开新仓（消费快照，不是新检测器） |

`BTC_REVERSAL`、`BOOK_SPINE`、组合 regime **三维拆开**，禁止把「BTC 向下反转」直接等于「TREND_DOWN = 趋势引擎」。

### 3.2 组合级输出（PortfolioRegime）

全组合只判一次。`_regime_to_engine`：

| PortfolioRegime | PortfolioEngine | 新开 |
|-----------------|-----------------|------|
| TREND_UP / TREND_DOWN / MAJOR_TREND_UP / MAJOR_TREND_DOWN | TREND | 趋势链可找标的 |
| RANGE | MR | 只允许 4H 反转触边 |
| TRANSITION | NONE | 两世界都不许新开 |
| UNKNOWN | NONE | 全员禁新开 |

弱偏向（WEAK_BIAS_MR_HANDOVER_V1）：MIXED 且趋势参与不足 → `RANGE + WEAK_* + MR`，**不得抬成 TREND**。CLEAR/STRONG 才把 TREND **方向许可证**发出去。弱偏向是独立维度，不改 `portfolio_regime` 字段本身。P0 方向防守见 `docs/THREE_EARLY_P0_DIRECTIONAL_GUARD.md`：`DIRECTIONAL` 只停逆向 MR，不自动开趋势。

**两句权限必须拆开**（`docs/TREND_ENTRY_VALIDITY.md`）：

```text
明显普跌时先别做多  ≠  已经有能力及时顺势开空
方向判断成立        ≠  现在还有顺势开仓价值
EARLY DIRECTION     ≠  VALID ENTRY
```

P0 可以证明不该继续放任逆向；**不能**因此证明此刻 SHORT 仍有足够剩余趋势。`TEV LIVE=DENIED` 只表示 TEV 程序没有生产权限，**不是**整个 P0 实盘被关掉。现网 `V5_REGIME_ROUTER_TREND_OPENS=1` 是 **existing production behavior**，不是 TEV-approved。已知风险：TREND 仍可开仓，但没有证据证明开在有效剩余趋势窗口内。`TREND ENTRY VALIDITY` 尚未启动；若启动，第一刀只重建事实、不碰门。

**目标最高决策者**是 `MARKET JUDGMENT ROUTER V1`（`docs/MARKET_JUDGMENT_ROUTER_V1.md`）。判断是否准确由 `JUDGMENT QUALITY ENGINE V1`（`docs/JUDGMENT_QUALITY_ENGINE_V1.md`）评价。JQ2A 只证明 L3 是否早于第一笔有害逆向 MR；L4/L5/TREND 接管继续 HOLD。**现行现网仍由 P0 Guard 执行开仓防守**。

### 3.3 DecisionEngine v2（大趋势中断）

默认世界是 **MR_ACTIVE（4H 反转）**。确认的 Major Trend 是最高优先级打断：

| 档 | 状态 | 资金乘数 | 杠杆帽（相对 50x） | 同向最多标的 |
|----|------|----------|-------------------|--------------|
| LOW | TREND_LOW | 30% | 20x | 2 |
| MEDIUM | TREND_MEDIUM | 60% | 30x | 3 |
| HIGH | TREND_HIGH | 100% | 50x 比例 1.0 | 4 |

- 反向仓必须交易所确认打平（CloseBarrier）后，TREND 才允许开新仓。
- 孤立冲击 `SHOCK`：引擎 NONE。Decision 的 SHOCK 会把组合打成 TRANSITION（`decision_shock_protect`）。
- 2% 脉冲本身 **不是离场条件**，只做候选。已在 TREND_LIVE 时，脉冲消失不立刻退出。

### 3.4 Handover 回 MR 的节奏

进趋势可以快；回 MR 必须证明 chop：

`TREND_ACTIVE → TREND_DECAY（默认 720s）→ CHOP_CONFIRMED（默认 360s）→ MR_ELIGIBLE`

事实不新鲜（`facts_fresh=false`）时，handover 停在禁开，不把 UNKNOWN 当成 RANGE。

代码：`engine/orthogonal/decision_engine.py`、`engine/orthogonal/portfolio_regime.py`、`engine/engine_handover.py`。

---

## 4. 4H 反转引擎（MR）

内核：`engine/trader.py` 的 `V4LiveTrader`。只在 **组合 PortfolioEngine=MR**（RANGE 许可证）下开新仓；已有 MR 仓在任何 regime 下仍由本引擎管理离场。

### 4.1 入场

在 3 分钟 K 上计算，但边缘来自 **4 小时高低轨**（约 80 根 3m）：

1. 排除 RVR（entity 过大）。
2. Ω 落在 `(omega_low, omega_high)`；Ω 缺失 fail-closed，不编造。
3. 缩量：`vol_ratio < vol_max`。
4. 收盘价触及 4H 上轨 → 空；触及 4H 下轨 → 多（`edge_thr`）。
5. 可选 κ 方向过滤、Alpha Override（BTC 观察者可收紧 edge/risk，不能把禁开改成开仓）。
6. 确认 K（`confirm_bars`，live 帽 `V5_LIVE_CONFIRM_BARS_MAX=8`）后才下单。信号 id 形如 `SYMBOL|MR|<4h_ts>|SIDE|mr-4h-edge-v5`。

额外闸（执行前，不改内核公式）：开仓质量（弱偏向逆势要更高 Ω）、**P0 方向防守**（滚动 4H/8H 广度 + 中位收益 + 迟滞；`DIRECTIONAL` 只禁逆向 MR 新开，不授予 TREND；`TRANSITION_LOCK`/`STALE` 双侧禁新开）、MR 窗口风险簇（`V5_MR_WINDOW_S=720`）、资金槽、交易所仓位账本、保护单槽位。已有仓不因本闸被平。数据不足 16 票或未刷新 → 新开 fail-closed，不得默认 RANGE。

### 4.2 离场（本引擎仓，现行代码）

K 线路径 `_manage_position` 与心跳 mark 路径分开。**TREND 仓在函数开头就被分流，不走下面梯子。**

现行 MR K 线顺序：

1. 未 `confirmed` 的 live 仓：本函数直接 return（防幽灵平仓）
2. 保证金亏损帽（零清算；按杠杆回正，硬顶默认 60% 保证金）
3. 超时 `max_hold_bars`（**按币 golden**，不是统一 12h；现网约 960–3600 根 3m）
4. GHOST_GUARD：BTC 急反背离时收紧；浮亏全平交给 BTC_SHOCK_REVERSAL EXTREME
5. BTC_SHOCK_REVERSAL：急反 + 仓位冲突才减仓/平仓；标签对立不再全平
6. BTC 中短反转分级（有最短持仓：`V5_BTC_REVERSAL_MIN_HOLD_BARS=8`）
7. 逆势已盈仓拉保本（`V5_COUNTER_TREND_BE_MIN_R=0.3`）
8. 硬止损（ATR × `atr_sl`，与交易所 `STOP_MARKET` 独立）
9. Trailing 锁盈阶梯（stage0 trail / stage1 保本 / stage2–3）
10. MAX_RR：达到 `max_rr` 收割约 80%，剩余仓把止损锁在 `max_rr-1R`

心跳 mark（**不在** `_manage_position` 内）：Hermes 止损审计、Hermes 止盈审计、`profit_protect` 齿轮锁盈。

**已不在现行 `_manage_position` 中的层**（6 月审计稿仍在写，代码已无发射）：预期偏差 `exit_r`/`tighten_r`、LOGIC_KILL、TIME_DECAY、本金退出、Dream ATR。枚举和 agent 处理器还在，避免旧事件无法平。

参数按币来自 `config/strategies/<coin>02_golden.json`，经 `strategy_paths.json` 加载。

---

## 5. 趋势引擎（两条链）

格 3 在代码里是 **两条独立实现**。产品上仍是「趋势世界」，但开仓路径必须分开写。

### 5.1 链 A：4H 延续（现行真开仓）

内核：`engine/trend_continuation_engine.py`，由 `V4LiveTrader` 所在 Agent 的 `_advance_trend_continuation` 推进。`V5_REGIME_ROUTER_TREND_OPENS=1` 时可以真下单。

检测（RegimeRouter / HTF，不是 DecisionEngine）：

- 已完成 4H 的 HH/HL 或 4H EMA 斜率
- 同向 72h 收益达到门槛
- ADX 只做否决：太弱不能 STRONG，过强不能 RANGE

每个 STRONG 驻留 **最多开一笔**；离开 STRONG 或翻向才开始新驻留。山寨须与 BTC/组合方向同向（或组合桥接后的许可方向）。`V5_TREND_MIN_OMEGA=1.5` 缺失则 **fail-closed，不编造 2.0**。

入场状态机：

```
IDLE → BREAKOUT（只观察 4H 推力，不追价）
     → PULLBACK（回到 4H EMA20/50 或 4H ATR 回撤）
     → CONTINUATION / FIRED
```

`V5_TREND_LATE_BARS` **现行默认 0**（`start_live14` 钉死）：已知 late-bars 追单路径关闭。这不是「所有延伸位置都不会追」——回踩 CONTINUATION 与 FAST_PROBE 仍在，且必须过 P0 Guard。正式状态：`KNOWN LATE-BARS PATH = DISABLED`，`GENERAL CHASE BLOCK = NOT VALIDATED`。

另：正交权限 `entry_mode=FAST_PROBE` 时，延续机可走小仓 FAST_PROBE（不新开一轮 continuation episode）。

离场（本链仓）：离开 STRONG 或 4H 结构破坏（HHHL↔LHLL，EMA50 缓冲仍在则 ADX 闪烁不离场）。`V5_TREND_MAX_HOLD_BARS` 默认 0 = 不继承 MR 超时。`V5_TREND_BREAKOUT_LOST_ATR` 默认 0。初始延续止损是灾难硬止。

### 5.2 链 B：Decision v2 TrendEngine（默认影子）

内核：`engine/trend/`（`TrendEngine` + `live_runner.run_trend_engine_tick`）。每 2s 的 Major Trend 循环在 CloseBarrier=`PASSED` 后调用。

- **不**等 RegimeRouter 的 STRONG_*。
- 按档选篮子：FAST_ENTRY / FOLLOW_THROUGH / FIRST_PULLBACK；LOW/MEDIUM/HIGH 资金分批（HIGH 先用 50% 预算）。
- 信号 id：`SYMBOL|TREND|<event_id>|<stage>|SIDE`。
- `V5_TREND_SHADOW` **默认 1**（`start_live14` 未改）：会写 Intent / `trend_engine.json`，**开仓不入执行队列**。
- 三个早影子研究**不等于**生产趋势引擎已完成，也**不得**因此获得 `OPEN SHORT`。THREE EARLY 的角色是 `EARLY TREND OBSERVATION`：可以早看到方向，不证明入场窗口仍开。剩余趋势价值见独立程序 `docs/TREND_ENTRY_VALIDITY.md`。旧评分路线已关闭：P3.9 证明当前评分不能早确定；P3.10 证明冻结 BUILDING/PROBE 在真趋势里也普遍晚于突破，已退役为入场信号，封存为失败基线，禁止继续换权重/阈值搜索。`P4 STRUCTURAL EARLY-EVENT DISCOVERY` 仍是结构事件时间研究，不能跳过 TEV 直接变现网开仓。日线/4H 压力只作长周期背景，不能直接触发开仓。Arm/Extension/品种/杠杆反算/正式 OOS 均未完成。`PAPER=HOLD`，`LIVE=DENIED`。
- 离场 Intent（E4_EXIT 等）**仍会入队**。所以大趋势结束时，链 A 已开的 TREND 仓仍可能被 Decision 侧平掉。
- 此路径 persist 时把 omega 写成 `2.0`（影子记录），与链 A 的 Ω fail-closed 不是同一规则。

`agent.try_trend_engine_entry` 存在但 **live_runner 不调用**。`emit_fast_probes` **不在** `major_trend_loop` 里。

### 5.3 组合级离场（两条链共用）

CloseBarrier：切换趋势方向时，先平反向仓，交易所打平后才能开新趋势仓。

---

## 6. 资金使用策略

资金层 **不问方向**。策略层决定做什么，资金层只决定用多少效率。

### 6.1 现行实盘拓扑（start_live14）

冻结稿曾写 Reserve 50% / 单仓 7%。**现行启动脚本已改：**

| 项 | 现行值 | 说明 |
|----|--------|------|
| Reserve | 0% | `V5_CAPITAL_RESERVE_PCT=0` |
| Active | 100% 钱包 | `V5_CAPITAL_ACTIVE_PCT=1.0` |
| 单仓保证金额外帽 | 关闭 | `V5_CAPITAL_MAX_MARGIN_PCT=0`（槽位 = Active÷槽数） |
| MR 槽 | 7 | `V5_CAPITAL_MAX_POSITIONS` / `V5_MAX_CONCURRENT_POSITIONS` |
| TREND 槽 | 同向 4 | `V5_MAX_SAME_DIRECTION=4`；链 A 用满钱包，一槽约 25% |
| 固定 U 带宽 | 关闭 | MIN/MAX USD = 0 |
| BTC 开仓 | 关 | 观察者 |

MR 一槽保证金 ≈ 钱包 / 7。TREND 链 A 一槽 ≈ 钱包 / 4。随钱包涨跌重算。

GRM 钱包缩放：`V5_GRM_WALLET_SCALE_ENABLE=1`，参考权益 7000U，最小系数 0.12。

链 B 用独立 `engine/trend/capital.py` 风险预算（档位乘数 × 角色权重），**不是** Active÷N；且默认影子。

### 6.2 机会分 → 杠杆带

分数 0–100（BTC 趋势 30% + 广度 30% + 稳定性 20% + 波动扩张 20%）。档位阈值：

| 分 | 模式 | 目标杠杆（start_live14） |
|----|------|--------------------------|
| 0–30 | DEFENSE | 12x |
| 30–60 | NORMAL | 18x |
| 60–80 | ATTACK | 28x |
| 80+ | EXTREME | 30x |

体制硬顶（先砍分再分档）：

- RANGE / 空 regime → 分 ≤ 29 → **只能 DEFENSE**
- TRANSITION → 分 ≤ 35 → 最高 NORMAL
- 非 TREND 且非 STRONG → 分 ≤ 40 → 最高 NORMAL
- MR 误入 STRONG → 分 ≤ 55 → 最高 NORMAL
- **P0：TREND 在 `V5_TREND_ATTACK_LEV_ENABLE=0` 时，STRONG 分数砍到 59，且 `V5_P0_TREND_LEV_CAP=5` 封顶交易所杠杆（含 Decision explicit / `set_leverage`）。18x 不是风险解除。无明确失效位不得开趋势仓。**

所以「RANGE/TRANSITION 不得进 EXTREME」成立，但 RANGE 实际连 ATTACK 都进不去。

杠杆再取 `min(档位, V5_CAPITAL_LEV_MAX=30, V5_LEVERAGE_MAX=50)`。代码里 EXTREME 默认是 45，**live 被 env 钉成 30**。开仓后再按真实止损距离下调：`safe_lev = floor(0.6 / (stop_distance/entry))`。

sizing（链 A / MR）：

```
margin_cap = min(钱包×槽位比例, Active剩余, available×0.98)
notional   = margin_cap × 目标杠杆
qty        = notional / entry   （再经交易所 minQty / step / minNotional）
```

代码：`engine/capital_opportunity.py`，接线在 `engine/live/agent.py`。

---

## 7. 交易策略（从许可证到成交）

### 7.1 开仓漏斗（任一新开都必须过完）

```
事实新鲜？ → 判断引擎许可证 TREND/MR/NONE
  → 单币资格（CoinTrend / 覆盖 / Ω / 质量闸）
  → 资金槽与同向上限
  → 交易所权威仓位账本（不是本地幽灵仓）
  → 杠杆与保护单槽
  → 限价/市价 + 客户端订单号
  → 成交确认后才把本地仓标 confirmed
  → 立刻挂 STOP_MARKET
```

失败必须释放 reservation / 保护槽 / confirm_queue，且 **不得**在无平仓证据时把本地标成已平。

### 7.2 执行原则

- 权威仓位 = 币安 `positionRisk`，不是看板 snapshot。
- `confirmed=false` 且 qty=0 不是持仓。
- 领养失败禁止紧急全平（parity）。
- 保护单未挂上：心跳按 `V5_PROTECTION_DEADLINE_S=20` 重试；不得因为本地误标 LOCAL_CLOSED 而跳过恢复。

### 7.3 风控总闸（在策略之外）

- 日损熔断：`V5_DAILY_LOSS_BREAKER_ENABLE=1`，`V5_DAILY_LOSS_LIMIT_PCT=20.0` → REDUCE_ONLY
- KillSwitch：`V5_KILL_SWITCH_ENABLE=1`，回撤 25% / parity gap 15%
- 事件态 NORMAL / REDUCE_ONLY / 强制方向（Hermes 人工）
- 同币已有仓：禁止再开

---

## 8. 止损与止盈

分三层，不要混用。

### 8.1 交易所硬保护（所有引擎仓）

每笔确认开仓后必须有 reduce-only `STOP_MARKET`（对冲模式用 LONG/SHORT）。这是灾难硬止损，与策略梯子独立。心跳发现交易所有仓、本地无保护单，必须恢复，不得因错误的 LOCAL_CLOSED 跳过。

### 8.2 MR 仓：策略止盈止损

见第 4.2 节现行梯子。核心仍是 ATR 硬止损 + 浮盈后的 trail / max_rr。Hermes 走 mark price，由心跳调用，不替代硬止损。

### 8.3 TREND 仓

链 A：结构离场 + 灾难硬止。不套 MR 的 max_rr / max_hold。  
链 B / Decision：E4_EXIT 等 Intent 在 CLOSING/TRANSITION 时入队。FAST_PROBE 仓不走「离开 STRONG」那套旧 regime 离场。

### 8.4 组合级离场

- 大趋势反手：CloseBarrier 先平反向仓。
- 正交 BTCShock：PROTECT（收紧/撤未成交开仓），不砍仓、不反手、不追单。
- 仓内 BTC_SHOCK_REVERSAL 是 **另一条**急反事实源，可以减仓/平仓（与正交 BTCShock 的「不砍仓」并存）。
- 日损 / KillSwitch：最高优先级，与引擎无关。

---

## 9. 运行约束（现行 start_live14）

| 开关 | 值 | 含义 |
|------|----|------|
| `V5_LIVE_FEED_MODE` / `V5_DISABLE_WS` | rest / 1 | REST 3m K 线，10s 轮询 |
| Router shadow/enforce | 1 | 世界选择生效 |
| `V5_REGIME_ROUTER_TREND_OPENS` | 1 | 链 A CONTINUATION 可真下单 |
| Orthogonal + Portfolio enforce | 1 | 组合级许可证生效 |
| Engine handover | 1 | 开仓权交接 |
| Major trend | 1 | 180s / 2% 候选 |
| `V5_TREND_SHADOW` | 默认 1（脚本未改） | 链 B 开仓不入队 |
| Capital enforce | 1 | 动态杠杆 + 槽位 sizing |
| Conservative enforce | 1 | 短窗离散时禁新开 |
| BTC 开仓 | 0 | 只观察 |
| 最大并发 | 7 | MR 世界 |
| 同向上限 | 4 | TREND 世界 |
| 重启平仓 | 0 | 领养 |
| `BTC_MASTER_ONLY` | 启动时剥离且不回写 | 不再作为现行口径 |

---

## 10. 文档地图

| 文档 | 用途 |
|------|------|
| **`STRATEGY_LIVE_20261030.md`** | **现行策略总入口（2026-10-30）** |
| 本文 `PRODUCT_SYSTEM.md` | 2026-09-12 结构稿，数字以 10-30 稿为准 |
| `spes_v6_regime_router.md` | 四态权限矩阵（RANGE/STRONG/TRANSITION） |
| `PORTFOLIO_REGIME_BASELINE_20260823.md` | 组合级只判断一次 |
| `TREND_CHAIN_RULES_20260822.md` | 链 A 趋势检测与离场 |
| `spes_v6_capital_layer.md` | 资金层思想；**数字以 start_live14 为准** |
| `ORTHOGONAL_STATE_BASELINE_20260822.md` | 四层正交事实 |
| `STRATEGY_CHAIN_CONTRACT.md` | 策略链 vs 交易链 |
| `STOP_LOSS_TAKE_PROFIT_AUDIT.md` | 2026-06 稿，**层序过期** |
| `V6_PRODUCT_OVERVIEW.md` | 工程/parity 入口 |

代码锚点：`engine/orthogonal/decision_engine.py`、`engine/engine_handover.py`、`engine/trader.py`、`engine/trend_continuation_engine.py`、`engine/trend/live_runner.py`、`engine/capital_opportunity.py`、`engine/live/agent.py`、`scripts/start_live14.ps1`。

---

## 11. 本次对齐审计（2026-09-11）

对照 `start_live14.ps1` + 上表锚点后，上一版入口稿已修正：

1. 「REST 3 分钟轮询」→ 3m K 线 + 10s REST 轮询。
2. 判断引擎「不算张数」→ Decision 档位有 2/3/4 标的与资金乘数。
3. BTCShock 状态写成 NORMAL / UP_SHOCK / DOWN_SHOCK / UNKNOWN；补 PositionDirective。
4. 趋势引擎拆成链 A（真开仓）与链 B（默认影子）；写明 `V5_TREND_SHADOW` 默认 1。
5. RANGE 资金分硬顶 29=DEFENSE，不是只禁 EXTREME；live EXTREME=30 且 `CAPITAL_LEV_MAX=30`。
6. MR 离场按现行 `_manage_position` 重写；6 月审计的预期偏差 / LOGIC_KILL / TIME_DECAY / Dream 已不在 K 线路径。
7. 「MR 12h 超时」→ 按币 `max_hold_bars`。
8. `V6_PRODUCT_OVERVIEW.md`：「WS 为主」与「现行 BTC_MASTER_ONLY=1」已过时，见该文件修订。
