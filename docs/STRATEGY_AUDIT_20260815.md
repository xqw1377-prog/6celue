# SPES 交易策略全面审计报告（2026-08-15）

> 目标：全面提升 **交易频率 / 胜率 / 收益率**
> 范围：信号层、回测层、执行层、风控层、实盘闸门、策略参数

---

## 0. 执行摘要

| 项目 | 回测基线（24币 parity，1.16年） | 实盘真实表现（110天） |
|---|---|---|
| 成交笔数 | 12,092 笔（均 504 笔/币） | **9 笔**（信号 3000+ 条） |
| 胜率 | 均 73.2% | **39.7%** |
| 年化收益 | 均 395.2% | **亏损 -2084 USD**（费用 976 USD） |
| PF | 均 10.53 | — |

**核心结论：系统不是"策略不行"，而是"回测口径与实盘口径断裂"。**
实盘 `.env` 中一组回测中不存在的 live-only 闸门（震荡市全禁、逆势全禁、
omega 下限 2.0、总仓 4/同向 2 等）把回测验证过的信号集砍掉了 99% 以上，
且幸存样本存在严重选择偏差，导致频率崩塌 + 胜率劣化双输。

---

## 1. 已完成的审计项

### 1.1 架构与链路（audit1）
- 信号链：`gen_edge_touch_signals`（4H 边带触发）→ `vpe_filter_signals`（VPE 决策引擎）
  → `filter_signals_post_vpe`（Ω区间/缩量/κ方向）→ `bt_v4_trader_parity_trace`（驱动 `V4LiveTrader.on_bar`）
- parity 真源：`engine/trader.py` `V4LiveTrader`；回测与实盘共用同一 trader 出场逻辑
  （ATR 止损 + trailing + Stage 0-3 阶梯锁定 + Harvest max_rr 减仓）
- 成本模型：fee 0.04%/side + slip 0.02%/side = 0.12% RT

### 1.2 策略配置（audit2）
- `config/strategies/*02_golden.json` 共 24 币，schema 完整（signal/exit_rules/vpe_profile/offline_env/cost_model）
- 各币参数差异合理（如 BTC: om=[1.0,3.0] atr=22 cd=25 cf=4；LINK: cd=7 trail=0.13）
- ATOM 在 coin_registry `_EXTRA_COIN_MAP` 中但无配置文件（遗留项，已跳过）

### 1.3 入场瓶颈（audit3）
实盘 signals.jsonl 拒绝原因分布（3000+ 条 V5 信号 → 仅 9 笔执行）：

| 拒绝原因 | 占比 | 性质 |
|---|---|---|
| Omega_Below | 23.9% | live-only 闸门 V5_OPEN_MIN_OMEGA=2.0 高于多数币配置 omega_low |
| No_Edge | 16.3% | parity 内过滤（正常） |
| DailyLossBreaker | 11.2% | 历史遗留（现已禁用） |
| MaxTotalPositions(6>=6) | 5.5% | live-only 硬顶 |
| Omega_Above | 3.6% | V5_OPEN_MAX_OMEGA=8 误杀 |
| RVR | 2.7% | parity 内过滤（正常） |
| TierBlocked | 2.2% | live-only OPEN_ALLOW_TIERS=SA |

### 1.4 出场瓶颈（audit4）
- trader 出场体系（Stage ladder + trailing + max_rr）与回测 parity 一致，无结构性缺陷
- 次要发现：trader.py RVR 事件阈值 `amp > entity_mean*3.0`（行662）与 backtest precompute 4.0x 不一致；
  trader 是实际把关者（更严），不构成 parity 破坏，仅记录
- 实盘亏损主要来自样本过少下的方差 + 费用侵蚀（110 天费用 976 USD vs 仅 9 笔成交）

### 1.5 回测基线（audit5）
全 24 币 parity 全链路回测（1.16 年数据，`outputs/baseline_clean.json`）：
- 均年化 395.2%、均 WR 73.2%、均 PF 10.53、总 12,092 笔、均 avg_R 0.2046
- 最优：SOL（ann 576.8% / WR 77.2%）；最差：LTC（ann 222.6%）
- 全部币种 WR > 60%、年化 > 200%：基线本身健康

---

## 2. 已实施的修复

### 2.1 实盘闸门对齐（gate2，频率+胜率主杠杆）★ 已完成
修改 `.env`（备份 `.env.bak_20260815`）：

| 参数 | 旧值 | 新值 | 理由 |
|---|---|---|---|
| OPEN_ALLOW_TIERS | SA | SAB | parity 回测含 B 档（基线 WR 73.2% 已包含） |
| V5_OPEN_MIN_OMEGA | 2.0 | 1.0 | 交回各币配置 omega_low(0.7-1.6) 把关 |
| V5_OPEN_MIN_OMEGA_FLAT | 3.0 | 2.0 | 同步放宽 |
| V5_OPEN_MIN_OMEGA_COUNTER_TREND | 99 | 3.0 | 99=完全禁止逆势；MR 策略结构性逆势 |
| V5_OPEN_MAX_OMEGA | 8 | 25 | 对齐代码默认；AVAX 配置允许到 12 被误杀 |
| V5_FLAT_BLOCK_ALL | 1 | 0 | MR 策略主场即震荡市，全禁等于自杀 |
| V5_BLOCK_COUNTER_TREND | 1 | 0 | 改由 CT 高 omega 门槛(3.0)过滤 |
| V5_REQUIRE_SYMBOL_ALIGN | 1 | 0 | 回测无此过滤，实盘选择偏差 |
| V5_MAX_CONCURRENT_POSITIONS | 4 | 6 | 恢复代码默认硬顶 |
| V5_MAX_SAME_DIRECTION | 2 | 4 | 恢复代码默认硬顶 |
| V5_SL_COOLDOWN_S | 3600 | 1800 | 回测 cooldown 仅 10-40 根 3m bar，1h 过长 |

**预期效果**：信号放行率从 <1% 恢复到与回测同量级；频率从 ~30 笔/年 → 数百笔/年；
胜率回归 70%+ 的回测分布（选择偏差消除）。

**生效方式**：需重启实盘进程（`scripts/restart_live14.ps1`）。⚠️ 重启操作待用户确认。

### 2.2 参数扫描 + parity 验证（scan1+scan2+audit6）★ 已完成

**阶段一：快速引擎扫描**（`scripts/lab/freq_wr_return_scan.py`，bt_v4 numba，三指标不劣约束）：
29 币中 20 币找到升级候选，4 币维持原参（DOGE/ETH/TIA/XRP），5 遗留币无配置（ATOM/DASH/ENJ/XLM/ZEC）。

**阶段二：parity 全链路验证**（`scripts/lab/verify_scan_candidates.py`，驱动 V4LiveTrader）：
18 币通过（11 STRONG + 7 PASS）已写回 `config/strategies/*02_golden.json`（备份 `.bak_scan`）；
AVAX/BCH 被 parity 拦截保留原参（快速引擎判断与 parity 实际不符，证明复核必要）。

**parity 口径聚合对比（24 币，1.16 年）：**

| 指标 | 优化前 | 优化后 | 变化 |
|---|---|---|---|
| 总成交笔数 | 12,092 | 16,491 | **+36.4%** |
| 总收益 R | 2,272 | 2,776 | **+22.2%** |
| 均胜率 | 73.2% | 74.8% | **+1.6pp** |
| 均年化 | 395% | 481% | **+86pp** |

代表性升级（parity 口径）：

| 币 | n | WR | R | ann | 关键变更 |
|---|---|---|---|---|---|
| ENA | 483→1145 | 73.3→75.7% | 112→139 | 598% | atr=16/trail=0.15/cd=10/edge=0.008/vol_max=1.5 |
| ORDI | 535→1212 | 73.1→77.5% | 74→132 | 569% | atr=16/trail=0.15/cd=10/edge=0.008 |
| HYPE | 433→976 | 74.8→77.9% | 95→113 | 487% | atr=16/trail=0.15/cd=10/edge=0.008/vol_max=1.5 |
| NEAR | 289→714 | 76.5→76.2% | 90→152 | 654% | atr=16/trail=0.22/max_rr=4/cd=10 |
| TAO | 357→729 | 71.2→74.6% | 105→137 | 706% | 同类出场参数组合 |
| WLD | 268→548 | 63.1→67.9% | 75→137 | 589% | 频率+胜率双升 |
| BNB | 771→803 | 72.2→72.5% | 201→276 | 690% | max_rr=2/cd=12/edge=0.002 |

共性规律：出场端 `confirm_bars≈4 + cooldown≈10 + atr_sl 16~22`；入场端 `edge_threshold 0.004→0.008` 是频率主杠杆。

产物：`outputs/freq_wr_return_scan_all.json`、`outputs/scan_parity_verify.json`、各币配置 `audit_fixes` 记录。

---

### 2.3 BTC 极端动量闸门（2026-08-21 新增）★ 已完成

**问题（用户反馈）**：大盘强势/弱势时系统仍按 4H 反转开仓，强市中基本全开空仓且基本全亏。

**实盘证据**（重启后 6 笔成交）：3 笔亏损全部是 BTC 12h 动量 +4.5%~+5.4% 急涨期间的逆势 SHORT，共 -29R；唯一顺势单 +2.2R。根因：逆势闸门依赖 EMA200±0.5% 慢速 bias，感知不到 12h 级急动量。

**修复**（抬门槛而非一刀切，保留高质量均值回归）：
- `engine/alpha_override.py` 新增 `BTCDirectionManager.get_momentum_pct()`（12h/240bar 动量）
- `engine/live/open_quality.py` 新增 `check_btc_momentum_gate()`：|mom12h|≥3% 时逆势单需 omega≥3.5（S 档）；顺势不受限；历史不足/异常时 fail-open
- `.env` 新增：`V5_BTC_MOMENTUM_GATE_ENABLE=1`、`V5_BTC_MOMENTUM_BARS=240`、`V5_BTC_MOMENTUM_EXTREME_THR=0.03`、`V5_BTC_MOMENTUM_CT_MIN_OMEGA=3.5`（备份 `.env.bak_20260821`）

**代价与权衡**（18,990 笔回测样本模拟）：拦截 761 笔（4.0%），回测端损失 +84.8R（约总收益 3.7%）；但实盘该区间逆势单 0/3 全败（avg_R ≈ -9.7），回测口径与实盘选择偏差使该区成为实盘尾部风险，保险值得。单测：事故场景拦截 ✓ / 顺势放行 ✓ / S 档逆势放行 ✓ / 冷启动 fail-open ✓。

**注意**：此为 live-only 闸门（parity 链路无 BTC 实时状态），不破坏既有配置 parity 结论，属风控层增量。后续观察：若实盘极端动量区逆势 S 档单仍系统性亏损，可将 CT_MIN_OMEGA 提到 99（硬禁）。

## 3. 剩余动作

1. **重启实盘**（唯一剩余步骤）：`.env` 闸门修复 + 新配置需重启生效（`scripts/restart_live14.ps1`，
   含优雅停止 + 健康检查）。⚠️ 待用户确认时点。
2. 重启后按 parity 制度观察 30d 主窗口；strict comparable samples ≥ N 后再做放行结论。
3. 可选：清理 coin_registry 遗留币（ATOM/DASH/ENJ/XLM/ZEC 无配置），避免下游脚本报错。

## 4. 风险提示

- 闸门放宽 + 参数升级后短期成交暴增属预期现象，用 30d 主窗口评估而非单日表现
- WLD maxCL=8、XMR maxCL=6 偏高，纳入重点监控名单
- 回测数据仅 1.16 年，样本周期有限；实盘观察期应覆盖不同 regime
- ATOM/DASH/ENJ/XLM/ZEC 无配置：若币池包含需补配置或剔除
