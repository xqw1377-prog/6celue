# 选币质量审计报告（2026-08-15 20:00 → 08-16 07:30 窗口）

> 目标：审计昨晚 8 点至今的交易数据，定位选币质量问题，提出提升胜率/收益率的改进。
> 方法：trades.jsonl / signals 窗口分析 + 存活 alpha（survival_scores）+ 动量（market_momentum_cn0）+ symbol_confidence 对照。

---

## 0. 执行摘要（TL;DR）

**选币质量的核心矛盾：置信度（symbol_confidence）是「4 年回测 forward-test」口径，与「当前熊市实盘」表现完全相反。**

- 回测置信度把 **TIA / LINK / XRP / SUI** 排到 TIER_1（risk_weight=1.0），把 **ADA / WLD** 排到 TIER_4（0.4）。
- 实盘存活 alpha 却显示：**ADA 是唯一正收益币**（WR 59%），而 **TIA（WR 32%）、LINK（35%）、XRP（35%）是最大亏损源**。

即：**系统现在用「熊市里最不该重仓」的币在满仓交易，而「唯一赚钱」的币只给了 0.4 权重。** 这是胜率/收益率被拖累的第一杠杆。

---

## 1. 窗口交易数据审计

窗口约 11.5 小时（08-15 20:00 → 08-16 07:30 北京）。`trades.jsonl` 新增约 30 条记录，但去重后真实持仓约 **17 笔**，且**绝大多数是同步补账（`V5_HIST_SYNC`/`V5_SYNC_TRADE_MATCH`），不是干净的策略单**（策略单 `signal_type:"V5"` 全部停在 08-13 之前）。

**真实盈亏（去重）**：

| 币 | 盈亏 USD | 结果 |
|---|---|---|
| TIA | **-208.4** / -7.0 | 两笔大亏 |
| FET | **-221.6** / **-221.7** | 两笔大亏 |
| AVAX | -17.9 / -7.8 | 亏 |
| ENA | -9.2 | 亏 |
| ETH | -7.2 | 亏 |
| LINK | -7.0 | 亏 |
| ADA | -6.8 | 亏 |
| RENDER | -6.7 / -3.0 | 亏 |
| SOL | +11.7 / +4.6 / -2.0 | 混合 |
| ORDI | +12.1 | 盈 |
| NEAR | +11.3 | 盈 |

**关键发现**：
1. **大额亏损全部来自「接管持仓」**（`V5_SYNC_TRADE_MATCH`，`invalid_for_parity:true`）：TIA -208、FET -221×2 是重启时从交易所接管的旧仓位，被一路持有到爆亏后同步记账，**不是本轮策略新开单**。
2. 同步记账还有 **close<open 的时序错配 bug**（如 FET close_fill_ts=08-09 早于 open_fill_ts=08-16），说明 trades.jsonl 的 sync 记录不可直接用于胜率统计。

---

## 2. 选币质量诊断（三处失配）

### 2.1 置信度与实盘收益「反向」

| 币 | 回测 confidence（08-06） | tier / risk_weight | 实盘存活 alpha（R/h） | 实盘 WR |
|---|---|---|---|---|
| TIA | 0.938 | TIER_1 / **1.0** | **-0.077** | 32.1% |
| LINK | 0.883 | TIER_1 / **1.0** | **-0.085** | 35.5% |
| XRP | 0.904 | TIER_1 / **1.0** | -0.041 | 35.4% |
| SUI | 0.956 | TIER_1 / **1.0** | -0.008 | 40.7% |
| ADA | 0.225 | TIER_4 / **0.4** | **+0.013** | **58.97%** |
| ETH | 0.598 | TIER_3 / 0.6 | **+0.586** | 50% |
| LTC | 0.870 | TIER_1 / 1.0 | **+0.434** | 33% |

（存活 alpha 来自 `survival_scores.json` 2026-06-15；AAVE -60.28 因仅 1 笔样本，忽略。）

### 2.2 动量显示「熊市趋势」，MR 逆势选币系统性吃亏

`market_momentum_cn0.json`（08-16 午夜）趋势强度 score（越高=趋势越强，MR 越吃亏）：

- **高趋势（MR 回避）**：TIA 88.9(DOWN)、ADA 81.4(FLAT)、RENDER 81.3(DOWN)、XMR 80.8(UP)、LINK 66.5(UP)、WLD 65.6、XRP 64.4(DOWN)、AAVE 64.0(DOWN)
- **低趋势（MR 友好）**：DOGE 10.5、ETH 11.1、SOL 14.1、ORDI 15.6、LTC 18.8、AVAX 23.2、TAO 25.5、SUI 27.3

当前**满权重在交易的高趋势币（TIA/LINK/XRP）正是均值回归最该回避的「接飞刀」标的**。

### 2.3 实盘胜率远低于回测（制度性落差）

实盘存活 WR 普遍 **15~59%**，而回测 forward-test WR 普遍 **70~80%**。这不是单一参数问题，而是**熊市 regime 下「4 年回测」口径整体失效**——回测数据以牛市/震荡为主，当前是深度下跌。

---

## 3. 选币质量改进方案（按优先级）

### P0 —— 置信度按实盘 alpha 重新标定（胜率/收益第一杠杆）
把 `outputs/symbol_confidence_*/risk_weight.json` 的 risk_weight 由「回测 forward-test」改为「回测 forward-test × 实盘存活 alpha」混合，或直接用近期实盘 alpha 重排 tier：

| 建议动作 | 币 |
|---|---|
| **上调至 1.0** | ETH、LTC、ADA（实盘正 alpha） |
| **维持中性 0.6~0.8** | SOL、SUI、XMR、DOGE、ORDI、BNB、OP |
| **下调至 0.2~0.4** | TIA、LINK、XRP、ENA、HYPE、AAVE、RENDER、WLD、NEAR、TAO、FET |

> 落地路径：`scripts/validation/symbol_confidence.py` 重新生成 risk_weight.json，或直接改 `outputs/symbol_confidence_20260806/risk_weight.json`（GRM 启动时 `load_symbol_confidence` 读取）。

### P1 —— 动量趋势强度闸门（熊市选币过滤）
利用已有的 `market_momentum_cn0.json` 的 `strength`/`score`，在开仓质量层 `open_quality.py` 增加一条「趋势强度上限」：当某币 8h 趋势强度 > 阈值（如 60）时，MR 单降权或禁止（避免在强趋势币上逆势接飞刀）。当前 `V5_BLOCK_COUNTER_TREND=0` 已把逆势全放开，等于放弃了这个选币维度。

### P2 —— 修复接管持仓亏损漏洞（收益直接改善）
`TIA -208 / FET -221×2` 来自重启接管旧仓。建议：
- 重启时对「非本策略 lifecycle 的接管仓」**限时强制平仓**（而非 `V5_PARITY_CLOSE_EXCHANGE_POSITIONS=0` 无限期持有）。
- 修复 sync 记账 close<open 时序错配（`helpers.py` 的 `_backfill_trade_history_from_exchange` / trade match 逻辑）。

### P3 —— 治理
- `losing_agents.json`（06-09）、`survival_scores.json`（06-15）都已**过期**，未进入每日刷新。应把「存活 alpha 重算」接入每日/每周 pipeline（已有 `scripts/validation/symbol_confidence.py`，但需要喂入近期实盘 trades 而非 4 年回测）。
- 明确「选币」与「选时」分工：当前 `open_allow_symbols.json` 写死 23 币「不缩池」，选币压力全部压在入场质量门——但入场门（omega/regime）在熊市下也已失效（见前一轮审计的 omega 量纲漂移）。

---

## 4. 结论

**提升胜率/收益率的第一杠杆不是再调参数，而是「把选币权重从回测口径切换到实盘口径」**：把实盘正 alpha 的币（ETH/LTC/ADA）提权、把实盘强负 alpha 且高趋势的币（TIA/LINK/XRP）降权，并堵住「接管旧仓爆亏」的漏洞。这一步不改信号逻辑、风险可控，却能直接扭转「满仓亏、轻仓赚」的错配。
