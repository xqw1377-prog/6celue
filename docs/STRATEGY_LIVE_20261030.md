# 实盘策略总览（2026-10-30）

> 现行口径。以代码和 `scripts/start_live14.ps1` 为准。
> 旧稿 `PRODUCT_SYSTEM.md`（2026-09-12）、`ACTIVE_STRATEGY_PARAMS_20260607.md`、`STOP_LOSS_TAKE_PROFIT_AUDIT.md` 若与本文冲突，以本文为准。
> 不承诺收益。数字来自本地 `trades.jsonl` 与交易所钱包日账，不是回测。

---

## 0. 现在处于什么状态

| 项 | 现行 |
|----|------|
| 交易世界 | 只允许 **4H 均值回归（MR）** 新开 |
| 趋势新开 | **暂停**。`V5_FAST_TREND_ENTRY_ENABLE=0`，`V5_REGIME_ROUTER_TREND_OPENS=0`，`V5_TREND_SHADOW=1` |
| 账户模式 | **NORMAL**。KillSwitch 仍是相对峰值回撤 25%，2026-10-31 操作者把峰值改到当时权益 |
| 峰值 | **217.18 USDT**（2026-10-31 重锚；此前峰值 289.41） |
| 熔断线 | **162.88 USDT**（217.18 × 0.75） |
| 持仓 | 重启领养，不平仓。BTC 只观察，不开仓 |
| 行情 | 3 分钟 K，REST 10 秒轮询，`V5_DISABLE_WS=1` |

从峰值掉到熔断线，是实盘失败。失败点不是「MR 入场整体没有优势」，而是趋势试探、Hermes 干预、同向硬止损扎堆，外加手续费把毛利吃掉。

---

## 1. 系统是什么

币安 USDT-M 合约。24 个 Agent（23 个可交易 + BTC 观察者）。策略链出决策，交易链只成交（`V5_PURE_EXECUTOR=1`）。重启必须领养交易所已有仓并补保护单，不得因改代码或重启而平仓。

```
事实层（CoinTrend / 广度 / BTC冲击 / 仓位指令）
        ↓
判断层：此刻允许 TREND / MR / NONE
        ↓
        ┌──────────────┬──────────────┐
        │ MR 4H 触边   │ TREND 延续    │  ← 趋势新开已停
        └──────┬───────┴──────┬───────┘
               └──────┬───────┘
                      ↓
资金层（用多少）→ 执行层（怎么成交）→ 交易所硬止损
```

定铁律：

1. 先选世界，再允许信号。不是先出信号再用趋势过滤。
2. 同一品种最多一仓。
3. 多空同一套规则。24 小时收益、广度，不得单独决定方向、止损或反手。
4. 只有日志里的 `LIVE: Opening` 算开仓。
5. 数据 UNKNOWN、TRANSITION、覆盖不足：禁新开，已有仓继续管理。
6. 引擎改动不得平仓。

---

## 2. 币池

真源：`engine/coin_registry.py` 的 `DEFAULT_SYMBOLS_ORDER`。

可交易：HYPE、ENA、NEAR、TAO、LINK、AAVE、DOGE、ADA、XMR、SUI、FET、ORDI、SOL、ETH、XRP、LTC、AVAX、WLD、BNB、OP、TIA、RENDER、BCH。

观察：BTC。`V5_ALLOW_BTC_TRADING=0`。

参数按币来自 `config/strategies/<coin>02_golden.json`。6 月那张对照表只作历史，不以它覆盖现网。

---

## 3. 判断层（谁有发言权）

全组合只判一次。`PortfolioRegime` → 引擎：

| 组合状态 | 引擎 | 新开 |
|----------|------|------|
| TREND_UP / TREND_DOWN / MAJOR_TREND_* | TREND | 现网 **关掉** |
| RANGE | MR | 允许 4H 触边 |
| TRANSITION / UNKNOWN | NONE | 禁新开 |

弱偏向（MIXED、趋势参与不足）只能是 `RANGE + WEAK_* + MR`，不得抬成 TREND。

P0 方向防守：滚动 4H/8H 广度进入 `DIRECTIONAL_*` 后，只关逆向 MR 新开，**不授予趋势开仓**。快速反证进入 `TRANSITION_LOCK`，双侧禁新开。

正交四层：

| 层 | 作用 |
|----|------|
| CoinTrend | 单币 4H 结构：UP / DOWN / NONE / UNKNOWN |
| MarketBreadth | 组合投票：RISK_ON / MIXED / RISK_OFF / UNKNOWN |
| BTCShock | 冲击时 PROTECT：撤未成交开仓，**不砍仓** |
| PositionDirective | HOLD / PROTECT / REDUCE / EXIT。只收紧 |

**2026-10-26 收口：** 广度、区间、以及账上残留的反向 EXIT，不得再把已有持仓拉平。多空同一条门。失败的快探单（`fast_probe_rejected_exit`）仍可退出。硬止损和追踪止盈不走这条路径。实现：`engine/orthogonal/live_gate.py` 的 `existing_position_action`。

---

## 4. 均值回归（现行唯一可开的策略）

内核：`engine/trader.py` 的 `V4LiveTrader`。只在组合引擎 = MR 时开新仓。已有 MR 仓在任何体制下仍由本引擎管理离场。

### 4.1 入场

在 3 分钟 K 上算，边缘来自约 80 根 3m 合成的 **4 小时高低轨**：

1. 排除实体过大的 K。
2. Ω 落在币种 `(omega_low, omega_high)`。Ω 缺失则拒单，不编造。
3. 缩量：`vol_ratio < vol_max`。
4. 收盘触及 4H 上轨 → 空；触及下轨 → 多。
5. 可选 κ 方向过滤。BTC 观察者可收紧，不能把禁开改成开仓。
6. `confirm_bars` 根确认（live 帽 8）后才下单。

执行前还要过：开仓质量、P0 方向防守、MR 窗口风险簇（`V5_MR_WINDOW_S=720`）、相对 BTC 选币、资金槽、风险预算、交易所仓位账本、保护单槽。

### 4.2 相对 BTC 选币

动量排名：空只收 15m 和 1h 都弱于 BTC 的币；多只收两边都强于 BTC 的币。

这条门和 MR 触边经常打架。对照实验里，被推迟的单和被选中的单期望几乎一样。现网允许 **空槽补位**（`RS_SELECTION_FILL`），风险乘 `V5_RS_FILL_RISK_MULT`（默认 0.5）。趋势类不开补位。

### 4.3 离场（K 线梯子，多空对称）

`_manage_position` 对 TREND 仓在函数开头分流，不走下面梯子。未确认的 live 仓直接返回，防幽灵平仓。

现行顺序：

1. 保证金亏损帽（零清算）
2. 超时 `max_hold_bars`（按币，约 960–3600 根 3m）
3. GHOST_GUARD：BTC 急反时收紧
4. BTC 急反减仓/平仓（标签对立不再全平）
5. BTC 中短反转（最短持仓 8 根）。状态要到 CONFIRMED 才动。确认后的浮亏单直接平，不因当前 K 转回或更高周期还顺势而留到硬止损。盈利单仍减仓或把止损拉到成本。
6. 逆势已盈仓拉保本（`V5_COUNTER_TREND_BE_MIN_R=0.3`）
7. ATR 硬止损（与交易所 `STOP_MARKET` 独立）
8. 追踪锁盈阶梯
9. 达到 `max_rr` 收割约 80%，剩余把止损锁在 `max_rr-1R`

心跳另跑 Hermes 止损/止盈审计、齿轮锁盈。它们不替代交易所硬止损。

6 月稿里的预期偏差、LOGIC_KILL、TIME_DECAY、Dream ATR **已不在** K 线梯子里。枚举还在，是为了旧事件能平。`CLOSE_TURN_FOLLOW` 仍会发射，样本小、近期多为亏，不是主通道。

出场参数走步检验已经失败，会随行情阶段翻转。**不要再加大追踪距离，也不要加「开仓后撑过 N 根 4H」这种计时器。**

---

## 5. 趋势引擎（现网暂停新开）

产品上仍是「趋势世界」，代码里是两条链。10 月 20 日起新开关掉：快探 36 笔胜率 22%、亏 110U，常规趋势 3 笔亏 28U。

### 5.1 链 A：4H 延续（信号还在算，单不下）

内核：`engine/trend_continuation_engine.py`。日志会写 `Trend continuation signal held (FAST_TREND_ENTRY_ENABLE=0)`。

检测：已完成 4H 的 HH/HL 或 EMA 斜率、同向 72h 收益、ADX 只做否决。`V5_TREND_MIN_OMEGA=1.5`，缺失则拒单。每个 STRONG 驻留最多一笔。山寨须与 BTC/组合同向。`V5_TREND_LATE_BARS=0`，已知追单路径关闭。

状态机：`IDLE → BREAKOUT（只观察）→ PULLBACK → CONTINUATION`。现网 FIRED 不会进执行。

### 5.2 链 B：Decision TrendEngine（影子）

`V5_TREND_SHADOW=1`。写 Intent，开仓不入队。离场 Intent 仍可能入队，所以历史上链 A 已开的趋势仓仍可能被这边平掉。现网不应再有新的趋势仓。

### 5.3 不要重启趋势

趋势入场有效性（TEV）未完成。三个早影子研究不等于生产趋势引擎。没有证据证明能开在有效剩余趋势窗口内。

---

## 6. 资金与仓位

现行 `start_live14.ps1`（与 9 月产品稿不同）：

| 项 | 现行值 |
|----|--------|
| Active / Reserve | 各 50%（`V5_CAPITAL_ACTIVE_PCT=0.5`） |
| MR 槽 | 7 |
| 同向上限 | 4（趋势世界；趋势已停，此槽闲置） |
| 杠杆档 | DEFENSE 12 / NORMAL 18 / ATTACK 18 / EXTREME 18，硬顶 30 |
| 单仓保证金额外帽 | 关 |
| GRM 钱包缩放 | 开，参考 7000U，最小系数 0.12 |
| 日损熔断 | 开，**10%**（`V5_DAILY_LOSS_LIMIT_PCT=10.0`）→ REDUCE_ONLY |
| KillSwitch | 开，回撤 **25%** / parity gap 15% |

RANGE 世界分数会被压到 DEFENSE，实际杠杆靠近 12x，再按止损距离下调。

数量按止损 + 成本反算，向下取整；不足最小量拒单。风险预算：成交实际风险超过允许值记违约，拦全部新开；交易所确认的全量止损把风险重新框进允许值后，违约清除。

---

## 7. 开仓漏斗

任一新开必须过完：

```
事实新鲜？
  → 判断层许可证 = MR（TREND 现网过不了）
  → 单币资格（CoinTrend / 覆盖 / Ω / 质量）
  → 相对 BTC 选币或半风险补位
  → 资金槽、同向上限、风险预算
  → 日损 / KillSwitch / event_state 不是 REDUCE_ONLY
  → 交易所权威仓位账本
  → 杠杆与保护单槽
  → 下单，成交确认后才标 confirmed
  → 立刻挂 STOP_MARKET
```

失败必须释放预占。无平仓证据不得把本地标成已平。

---

## 8. 保护与组合离场

1. **交易所硬止损**：每笔确认开仓必须有 reduce-only `STOP_MARKET`。心跳在 `V5_PROTECTION_DEADLINE_S=20` 内重试。这是灾难硬止，与策略梯子独立。
2. **MR 策略梯子**：见 §4.3。
3. **BTC 急反**：正交 BTCShock 不砍仓；仓内 `BTC_SHOCK_REVERSAL` 是另一条事实源，可以减仓/平仓。
4. **日损 / KillSwitch**：最高优先级，与引擎无关。
5. **人工平仓**：`aos_` 订单是操作者手平，不计入策略胜率。

---

## 9. Hermes

启动脚本仍打开：`V5_HERMES_STOPLOSS_ENABLE=1`、`V5_HERMES_TAKEPROFIT_ENABLE=1`、`V5_HERMES_ENTRY_AUDIT_ENABLE=1`。LLM 调用关着（`USE_LLM=0`）。

本地账上 Hermes 标签 33 笔，胜率 3%，毛利约 **-152 U**。它不替代硬止损，但会主动砍仓。从熔断里出来之前，这是必须处理的口，不是入场公式。

---

## 10. 实盘账（到 2026-10-30）

本地已平仓 996 笔（约 9-05 至 10-30）：毛利 +129.5，本地费 136.8，净约 **-7**，胜率 56%。

按引擎：

| 引擎 | 笔数 | 胜率 | 毛利 | 净 |
|------|-----:|-----:|-----:|----:|
| MR | 777 | 60% | +266 | +174 |
| TREND | 39 | 21% | −117 | −138 |
| 对不上引擎 | 180 | 50% | −19 | −44 |

按出场：追踪止盈 445 笔约 **+1089**；硬止损 230 笔约 **-639**；Hermes 止损 29 笔约 **-135**。

按阶段（按开仓时间）：

| 阶段 | 笔数 | 毛利 | 说明 |
|------|-----:|-----:|------|
| 10-20 14:46 之前 | 763 | +104 | 含趋势与高换手；扣费后偏负 |
| 10-20 至 10-26 19:00 | 109 | +24 | 趋势已停，MR 为正；广度强平 −16 |
| 10-26 19:00 之后 | 36 | −27 | 追踪仍赚 +20；同向硬止损 −41 |

10-30 04:42，NEAR / ADA / LTC / XRP 四笔多单同一小时止损，合计约 **-17**。这是把账户打穿熔断线的一击。

钱包日账只完整覆盖 10-25 起：25 日 +5.2，26 日 −0.6，27 日 −5.3，28 日 +6.5，29 日 −7.0，30 日 −16.8。峰值 289.41 出现在 10-16 的快照之前。

---

## 11. 看板与进程

- 引擎：`scripts/_hold_live.ps1` → `start_live14.ps1` → `main_v5.py --live`
- 看板：`scripts/start_dashboard.ps1`，地址 `http://127.0.0.1:8501`
- 看板监控会在进程退出后拉起。Streamlit 源码监视已关（Python 3.14 上会致命退出）。`--server.headless true` 避免后台等输入邮箱。
- `dashboard/app.py` 冻结，不改。
- 钱包真源是交易所 income，不是 `trades.jsonl`。见 `docs/wallet_day_ledger.md`。

---

## 12. 冻结与不可改

受哈希保护、改完必须绑提交：`engine/trader.py`、`scripts/start_live14.ps1`、`engine/live/agent.py`、`orchestrator.py`、`order_worker.py`、`exec_submit.py`、`engine/capital_opportunity.py`、`dashboard/app.py`、`main_v5.py`。哈希在 `tests/test_iqta_maps_isolation.py`。

操作红线：

- 25% 熔断比例不放宽。峰值于 2026-10-31 按操作者指令重锚为当时权益 217.18，此前峰值 289.41。
- 不重启趋势新开。
- 不按最近几天停币或半仓。
- 不改追踪距离，不加 4H 硬撑计时器。
- 不改 `.env`，不用实盘 key 做验收。
- 不改 FlClash。不改冻结的看板源码。

若要从熔断里出来，先处理同向敞口和 Hermes 平仓，不是重做 MR 入场。

---

## 13. 文档地图

| 文档 | 用途 |
|------|------|
| **本文** | 现行策略总入口 |
| `PRODUCT_SYSTEM.md` | 2026-09-12 结构说明；数字以本文为准 |
| `MR_PREMISE_VALIDITY.md` | MR 前提是否成立 |
| `TREND_ENTRY_VALIDITY.md` | 趋势入场有效性（未完成，LIVE=DENIED） |
| `STRATEGY_CHAIN_CONTRACT.md` | 策略链 vs 交易链 |
| `wallet_day_ledger.md` | 钱包日账口径 |
| `LIVE_ENGINE_LAYOUT.md` | `engine/live` 模块 |
| `CONFIG_PRECEDENCE.md` | 配置优先级 |
| `V6_PRODUCT_OVERVIEW.md` | 工程 / parity |

代码锚点：`engine/trader.py`、`engine/live/agent.py`、`engine/orthogonal/live_gate.py`、`engine/orthogonal/portfolio_regime.py`、`engine/live/open_selection.py`、`engine/live/portfolio_risk_budget.py`、`engine/capital_opportunity.py`、`scripts/start_live14.ps1`、`scripts/start_dashboard.ps1`。
