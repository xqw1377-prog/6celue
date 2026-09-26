# THREE EARLY TREND ENGINE V1.1 — P3.6A 事件独立性与泄漏修复

> 日期：2026-09-11  
> 范围：只修事件独立性、评价窗泄漏与命名；不改 Build、Persistence、Arm、Extension、阈值。  
> 边界：开发/验证材料。`HOLD_OOS` 已废止，不能再把已扫描冲突窗叫做正式 OOS。

## 1. 裁定

```text
P3.6 LABEL CONTRACT          = PASS
P3.6A CLUSTERING ENGINEERING = PASS
P3.6A CROSS SPLIT LEAKAGE    = PASS
P3.6A INDEPENDENT COVERAGE   = FAIL
ARM LIFECYCLE FIX            = RETAIN
STRENGTH / PERSISTENCE       = HOLD
EXTENSION                    = HOLD
FORMAL OOS                   = HOLD
PAPER                        = HOLD
LIVE                         = DENIED
```

事件标签合同仍然成立。覆盖门若按**原始触发**计数也仍然够。独立化已完成，独立趋势簇不足是**已定位清楚的事实**，不是“尚未验证独立性”。因此 **不能开始 P3.7 参数校准**。下一步见 `docs/THREE_EARLY_P36B_HIERARCHY.md`。

## 2. 命名

| 旧名 | 现名 | 原因 |
| --- | --- | --- |
| `HOLD_OOS` | `EXCLUDED_DEV_OVERLAP` | 3006 个观察窗重叠样本已被扫描、计数、标为冲突，不能再当正式 OOS |

真正 OOS 只能是：模型、阈值和选择规则冻结之后，从未查看结果的时间区间。

P3.6 把 `evaluation_end` 排除在重叠判定之外。两个观察窗可以不相交，但后续 4h 评价区间共享同一段涨跌，标签不独立。P3.6A 把评价区间纳入独立性。

## 3. 独立事件判定

保留全部原始事件。模型选择、置信区间和覆盖门以 `event_cluster_id` 为单位。

新增字段：`parent_market_move_id`、`event_cluster_id`、`overlap_with_evaluation_window`、`embargo_end`。

| 情况 | 处理 |
| --- | --- |
| 观察区间重叠 | 同簇 |
| 任一事件观察区间落入另一事件评价区间 | 同簇 |
| 两个评价区间重叠且共用同一段行情决定标签 | 同簇 |
| 同一结构位反复穿越且中间没有确认重置 | 同簇 |
| 同一 4H 方向释放中的多个 15m 突破 | 同一父级市场过程，且计入同一独立簇 |
| 已确认回撤、压缩/CHOP 或新结构注册 | 才允许新父事件 |

组级拆分（仍是开发证据，不是 OOS）：

```text
同一 event_cluster_id → 只能进入一个 split
训练结束时间 + 最大评价窗 4h = purge
验证开始前 = embargo
```

本轮 `cross_split_leakage = 0`。

## 4. 覆盖：原始够，独立不够

扫描区间仍是 2025-06-15 → 2026-09-10。原始 4166 条。独立簇 **270**。中位每簇 10 条，最大簇 99 条。4117 条事件的观察窗落入其他事件的评价窗。

| 指标 | 原始触发 | 独立簇 | 覆盖门 | 独立门 |
| --- | ---: | ---: | ---: | --- |
| TREND_UP | 18 | **2** | 10 | FAIL |
| TREND_DOWN | 14 | **4** | 10 | FAIL |
| FALSE_BREAK | 549 | 131 | 10 | PASS |
| CHOP / UNTRIGGERED | 244 | 47 | 10 | PASS |
| SIPHON | 13 | **4** | 5 | FAIL |
| PULLBACK_CONTINUATION_UP | 172 | 44 | 5 | PASS |
| PULLBACK_CONTINUATION_DOWN | 150 | 38 | 5 | PASS |

独立门 **INDEPENDENCE_GATE_FAIL**。假突破和回撤延续的“很多”主要是同一市场过程的重复穿越，不能用高频重复补足趋势样本。

签名桶（簇）：

| 桶 | 原始 | 独立簇 |
| --- | ---: | ---: |
| TREND_UP | 18 | 2 |
| TREND_DOWN | 14 | 4 |
| FALSE_BREAK_UP | 277 | 65 |
| FALSE_BREAK_DOWN | 272 | 66 |
| PULLBACK_CONTINUATION_UP | 172 | 44 |
| PULLBACK_CONTINUATION_DOWN | 150 | 38 |
| CHOP | 244 | 47 |
| SIPHON | 13 | 4 |

侧向：原始 DOWN 1987 / UP 1935 / NONE 244；簇 DOWN 110 / UP 113 / NONE 47。

拆分：DEV_TRAIN 182 簇、DEV_VAL 87 簇、DEV_PURGED 1 簇。切点 2026-04-28。

## 5. 重抽 50 个簇代表（目标 60，趋势/吸血簇不够）

算法 `stratified_one_per_cluster_v1`，种子 `20260911`，同一簇最多一条。输入哈希：

```text
c626715a7c94c7c0e659884e85117898516d743cd99b146ac6d965e476b73730
```

最终样本 ID 冻结于 `analysis/three_early_p36a_20260911/p36a_independence_result.json`。

COMBINED 原合同回放（描述性，**不是**模型选择）：

| 指标 | 独立簇样本 |
| --- | --- |
| EARLY_CONFIRMED DOWN | 9.1%（22 个 DOWN 簇里 2 个） |
| EARLY_CONFIRMED UP | **0%** |
| EARLY_ENTRY | 0 |
| EARLY_CONFIRMED → EARLY_ENTRY | 0 / 2 |
| 负类正确静默 | 25 |
| 负类泄漏簇 | 3 |
| 候选精度 | 0.80 |
| 每日假候选率 | 0.0066 |
| 假突破激活簇 | 1 |
| 震荡激活簇 | 0 |
| 候选动作 | 全部 PROBE，无 EARLY_ENTRY |

P3.6 写的“空头 9%、多头 4%”是原始混合标签桶上的可达性，**不能**当作独立趋势事件的 EARLY_CONFIRMED 率。本轮独立样本上，两个 TREND_UP 簇和四个 TREND_DOWN 簇的 EARLY_CONFIRMED 均为 0；仅有的两次 EARLY_CONFIRMED 落在假突破/回撤延续簇，且都没有变成 EARLY_ENTRY。

因此提高 EARLY_CONFIRMED 出现率之前，必须先确认它出现在未延伸、Arm 未消费、结构位仍有效的独立过程上。P3.6A 不调 Persistence 或强度轴。

## 6. 下一步（P3.6B，不调参）

**禁止**通过放宽结构登记凑趋势簇。

P3.6B 顺序：先判断 Macro 聚类是否过度合并 → 再扩展历史（动态合格池 + BTC 最长切片）。

P3.6A 50 条代表样本仅作回归集（独立趋势 6 簇），不能用于强度模型；`false_candidate_rate` 分母为完整连续监测天数。

```text
python -m analysis.three_early.run_p36a_independence
python -m pytest tests/test_three_early_shadow_p36a.py tests/test_three_early_shadow_p36.py tests/test_three_early_shadow_isolation.py -q
```
