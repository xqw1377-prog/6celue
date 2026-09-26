# THREE EARLY TREND ENGINE V1.1 — P3.5 候选可达性诊断

> 日期：2026-09-11  
> 范围：解释开发集上每一个无候选；单门消融；暂停 Arm 与 Extension 选择。  
> 边界：BTC 方向候选 only；影子诊断；不进入正式 OOS。

## 1. 裁定

```text
P3.4 DEVELOPMENT EVALUATION = PASS
ARM SELECTION                = HOLD
EXTENSION SELECTION          = HOLD
P3.5 REACHABILITY DIAGNOSIS  = PASS
CURRENT DEV LABEL QUALITY   = FAIL
FORMAL OOS                   = HOLD
PAPER                        = HOLD
LIVE                         = DENIED
```

成功标准不是提高候选数量，而是把每个无候选解释清楚。本轮 12 个开发事件均有分类；**合同上仍只有空头可达**，多头只在放宽 Build 后出现一次 PROBE，因此 **不恢复** Arm / Extension 选择。

## 2. 术语修正（从 P3.4 立即生效）

P3.4 中的 `0.563%` 不是可实现净收益。后续只使用：

| 名称 | 含义 |
| --- | --- |
| `MAE` | 最大不利偏移 |
| `MFE` | 最大有利偏移 |
| `excursion_spread` | `MFE − MAE`；路径宽度，**不是**净收益 |
| `fixed_horizon_return` | 固定时点、费用前收益（事故 1h 为 +0.211%） |
| `rule_based_exit_return` | 共同失效点与退出规则冻结前 = `NOT_EVALUATED` |
| `fees_and_slippage` | 未评估；4bps 只作记录 |

比较 `EARLY_ENTRY` 与 `PROBE` 必须预先冻结：`PROBE` 风险倍数、`EARLY_ENTRY` 风险倍数、共同失效点、共同退出规则。否则只能证明标签不同。

下一版 Extension 拆成两层，本轮 **不替换公式**：

```text
macro_stretch            = 日线/4H 已走多远；约束风险上限与新趋势首仓资格
local_impulse_extension  = 最近一次因果确认的释放段；决定是否 CHASE_BLOCK
```

`macro_stretch=100` 不得永久禁止顺势。应等待有效回撤、压缩或新结构后走 `RELOAD`。局部起点只在回撤或压缩确认后建立；新低只更新极值。

## 3. 诊断合同

先冻结、后跑数。消融 **每次只放宽一道门**：

```text
CONTRACT
RELAX_BUILD          building_score 55 → 40
RELAX_PERSISTENCE    evidence_persistence_checkpoints 2 → 1
RELAX_STRUCTURE      强制结构证据通过
RELAX_PROPAGATION    强制 coverage_hold
RELAX_BEHAVIOR       强制行为证据通过
RELAX_TIME_ALIGN     窗口起点前移 24h，阈值不变
```

无候选分类：

```text
REACHABLE                  合同已发出标签方向候选
CORRECT_SILENCE            正确静默
RULE_TOO_STRICT             规则过严（只计标签同向新增）
DATA_INSUFFICIENT           数据不足
LABEL_INVALID              标签不成立（无同向运行时突破）
IMPLEMENTATION_UNREACHABLE 已到 EARLY_CONFIRMED 与证据交集，但 Arm 从未 ARMED
```

反向新增不计入“该标签可达”。例如放宽 Persistence 后出现空头 PROBE，不能证明多头标签可达。

## 4. 覆盖结论：不是数据预热问题

全部 12 个事件在窗口起点均 `warmup_complete=true`：

| 标志 | 最低观测 |
| --- | ---: |
| `confirmed_4h_bars_available` | 59 |
| `confirmed_1d_bars_available` | 9 |
| `confirmed_15m_bars_available` | 31（CHOP）～ 337（事故） |
| `cross_symbols_visible` | 24 |
| `developing_features_available` | 全部 true |
| `cross_market_history_complete` | 全部 true |

`RELAX_TIME_ALIGN` **零新增**。慢涨/慢跌无候选 **不是**因为只截了突破附近几小时。BTC 日线/4H 压力账本足够；瓶颈在规则漏斗。

本轮 **无** `DATA_INSUFFICIENT`，**无** `IMPLEMENTATION_UNREACHABLE`。

## 5. 完整漏斗（合同 COMBINED）

| 事件 | 分类 | 峰值↑ | 峰值↓ | BUILD分钟 | EARLY | PREARM到达 | ARMED到达 | 证据交集 | 首道失败门 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| INCIDENT_TRUE_TREND_DOWN | REACHABLE | 17.2 | **72.4** | 75 | 0 | 1 | 1 | 4 | — |
| UNTRIGGERED_FLAT | CORRECT_SILENCE | 53.3 | 46.1 | 30 | 0 | 2 | 1 | 6 | EARLY_CONFIRMED |
| FALSE_BREAK_DOWN | CORRECT_SILENCE | 45.7 | 57.1 | 0 | 0 | 0 | 0 | 2 | BUILD |
| TRUE_TREND_UP_WINDOW | RULE_TOO_STRICT | 43.6 | **56.9** | 60 | 0 | 2 | 0 | 5 | EARLY_CONFIRMED |
| SHARP_DROP | RULE_TOO_STRICT | 31.9 | 55.6 | 15 | 0 | 1 | 0 | 1 | EARLY_CONFIRMED |
| SLOW_DROP | RULE_TOO_STRICT | 37.2 | 56.9 | 60 | 0 | 2 | 0 | 2 | EARLY_CONFIRMED |
| SHARP_RALLY | LABEL_INVALID | 44.3 | **58.7** | 0 | 0 | 0 | 0 | 2 | BUILD |
| SLOW_RALLY | RULE_TOO_STRICT | **53.3** | 46.1 | 30 | 0 | 2 | 1 | 6 | EARLY_CONFIRMED |
| FALSE_BREAKOUT_UP | CORRECT_SILENCE | 62.4 | 49.3 | 75 | 0 | 3 | 1 | 3 | EARLY_CONFIRMED |
| CHOP | CORRECT_SILENCE | 36.0 | 44.5 | 0 | 0 | 0 | 0 | 1 | BUILD |
| BTC_SIPHON | CORRECT_SILENCE | 34.7 | 58.7 | 0 | 0 | 0 | 0 | 0 | BUILD |
| PULLBACK_CONTINUATION_DOWN | LABEL_INVALID | 44.3 | 44.6 | 0 | 0 | 0 | 0 | 2 | BUILD |

关键事实：**12 个事件没有任何一个 checkpoint 进入 `EARLY_CONFIRMED`。**  
事故窗口的唯一合同候选是 20:45 UTC+8 的 **DOWN / BUILDING / PROBE**，不是 EARLY_ENTRY。COMBINED 可以在 BUILDING+ARMED 发 PROBE，因此可达并不要求先到 EARLY_CONFIRMED。

## 6. 单门消融（标签同向才算新增）

| 事件 | 分类解释 | 同向新增 | 反向新增（不计可达） |
| --- | --- | --- | --- |
| INCIDENT | 合同已有 DOWN PROBE | — | — |
| UNTRIGGERED | 正确静默；放宽 Build 会冒出 UP PROBE | Build/Persistence 各 1（非交易窗） | — |
| FALSE_BREAK_DOWN | 正确静默；窗口内只有 UP 突破 | 0 | 0 |
| TRUE_TREND_UP | 标签是多头，分数峰值却是空头；同向仍无候选 | **0** | Persistence/Structure/Propagation 各 1 个 **DOWN PROBE** |
| SHARP_DROP | Persistence 或 Structure 可发出 DOWN | Persistence、Structure | — |
| SLOW_DROP | 同上 | Persistence、Structure、Propagation | — |
| SHARP_RALLY | 标签 UP，窗口内只有 DOWN 突破 | 0 | 0 |
| SLOW_RALLY | 放宽 Build 发出 UP PROBE | **Build、Persistence** | — |
| FALSE_BREAKOUT_UP | 正确静默；放宽 Build 会发出 UP PROBE | Build/Persistence（假突破窗） | — |
| CHOP / BTC_SIPHON | 正确静默，单门仍静默 | 0 | 0 |
| PULLBACK_CONTINUATION | 标签 DOWN，窗口内只有 UP 突破 | 0 | 0 |

`RELAX_BEHAVIOR` 与 `RELAX_TIME_ALIGN` 全程 0。行为门和时间对齐不是当前瓶颈。

绑定门：

```text
压力 → BUILDING：CHOP / 假突破空 / 急涨标签 / 吸血 / 回撤延续 停在这里
BUILDING → EARLY_CONFIRMED：开发集上从未跨过（含事故）
最小充分证据持续窗（2 个 15m）：急跌、慢跌的同向候选被这道门挡住
Build 分数 55：慢涨的同向 UP PROBE 被这道门挡住
```

## 7. 标签与窗口设计问题

1. **`TRUE_TREND_UP_WINDOW` 与 `SLOW_DROP` 重叠**（9-08 00:00–08:00 / 02:00–08:00）。合同分数峰值都是空头；放宽门后发出的是同一类 DOWN PROBE。多头标签在该窗不成立为“多头趋势样本”。
2. **`UNTRIGGERED_FLAT`、`SLOW_RALLY`、`FALSE_BREAKOUT_UP` 重叠**（9-09 上午）。同一 UP PROBE（约 07:45Z）在静默窗是假阳性、在慢涨窗是“规则过严”。不能用这三个窗同时当正负样本。
3. **`SHARP_RALLY` 只有 DOWN 突破**，分数峰值也是空头 → `LABEL_INVALID`。
4. **`PULLBACK_CONTINUATION_DOWN` 只有 UP 突破** → `LABEL_INVALID`。

因此“八类行情全部无候选”并不全是规则过严：至少两个标签窗没有同向运行时突破，另有多组窗口时间重叠。

## 8. 多空可达性

```text
合同可达          DOWN only（事故 20:45 PROBE）
消融后标签同向可达  DOWN：急跌、慢跌（放宽 Persistence）
                    UP：慢涨（放宽 Build）
恢复模型选择        否（合同上仍无独立多头候选）
```

多头在合同下不可达。慢涨在 `building_score=40` 时可以出现 UP PROBE，但那是消融结果，不是现行 COMBINED 合同。在合同两侧都有候选之前，比较 `ARM_ONLY` vs `COMBINED`、P3 vs 双层 Extension 仍然没有统计意义。

## 9. 下一轮（不是现在做）

只有在 **不重叠、标签与同向突破一致** 的样本上确认多空合同可达之后，才重新比较：

- 先冻结 PROBE / EARLY_ENTRY 风险倍数、共同失效点、共同退出规则；
- 再比较 `ARM_ONLY` 与 `COMBINED` 的风险调整结果（分别报 MAE、MFE、`excursion_spread`、`fixed_horizon_return`）；
- Extension 只比较 `macro_stretch` 与 `local_impulse_extension`，不以 20:54 单点定胜负。

若继续收紧漏斗诊断，优先单门研究 **EARLY_CONFIRMED 从未出现** 与 **Persistence=2**，不要同时改 Build、证据和行为。

## 11. 关闭本阶段：标签质量失败（2026-09-11 收紧）

P3.5 诊断记录保留，但下列结论 **不得再当作模型选择事实**：

1. **重叠窗口 → `LABEL_CONFLICTED`**  
   同一市场过程被拆成多个正负样本。状态覆盖：

   | 重叠组 | 事件 | 原 P3.5 分类（仅诊断） |
   | --- | --- | --- |
   | SEP09_AM | UNTRIGGERED_FLAT, SLOW_RALLY, FALSE_BREAKOUT_UP | CORRECT_SILENCE / RULE_TOO_STRICT / CORRECT_SILENCE |
   | SEP08_AM | TRUE_TREND_UP_WINDOW, SLOW_DROP | RULE_TOO_STRICT |
   | SEP08_EARLY_AFTERNOON | SHARP_RALLY, BTC_SIPHON, PULLBACK_CONTINUATION_DOWN | LABEL_INVALID / CORRECT_SILENCE / LABEL_INVALID |
   | SEP07_NOON | CHOP, FALSE_BREAK_DOWN | CORRECT_SILENCE |

   同一次约 07:45Z 的 UP PROBE 不能既当假阳性又当漏报。

2. **标签与同向突破相反 → `LABEL_QUALITY_FAIL`，退出模型评价**  
   - `TRUE_TREND_UP_WINDOW`：窗口内主要是空头结构，不能当多头漏报。  
   - `SHARP_RALLY`：标签 UP，只有 DOWN 突破。  
   - `PULLBACK_CONTINUATION_DOWN`：标签 DOWN，只有 UP 突破。

3. **20:45 强度差异已用同一输入闭合**（见 P3.6）：P3 用 `composite_legacy`，P3.2 COMBINED 用 `persistence_axis`。这是强度拆分合同的预期结果，不是未定义的语义漂移。

```text
P3.5 REACHABILITY DIAGNOSIS = PASS
CURRENT DEV LABEL QUALITY   = FAIL
ARM / EXTENSION / PARAMS    = HOLD
P3.6 CANONICAL CORPUS       = 下一阶段
```

## 10. 产物

- 冻结：`tests/fixtures/three_early/p35_preregistration.json`
- 结果：`analysis/three_early_p35_20260911/p35_reachability_result.json`

```text
python -m analysis.three_early.run_p35_reachability
python -m pytest tests/test_three_early_shadow_p35.py tests/test_three_early_shadow_isolation.py -q
```
