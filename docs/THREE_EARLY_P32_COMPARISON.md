# THREE EARLY TREND ENGINE V1.1 — P3.2 Shadow 修订对比

> 日期：2026-09-11  
> 范围：Arm 同事务多步 + 强度拆分；Extension 模型**不替换**（HOLD）。  
> 事故样本：仅回归，不计入样本外。

## 1. 裁定

```text
P3.2 SHADOW修订         = COMPLETE
Extension替换           = HOLD
事故样本                = REGRESSION_ONLY
FORMAL OOS / PAPER      = HOLD
LIVE                    = DENIED
```

## 2. 路径时间口径澄清（诊断层，非新标准）

20:54 出现“持续 0 分钟”，是因为**决策时点**落在未收盘的 15m 桶内，而旧字段只用**最后一根已收盘 K 的 close** 做差。

BTC @ 20:54:04.466（UTC+8）：

| 字段 | 值 |
| --- | --- |
| 决策时点 `decision_as_of_ms` | 20:54:04.466 |
| 最后有效 15m 收盘 `last_market_bar_close_ms` | 20:45:00 |
| 释放起点登记 `release_origin_registered_at_ms` | 20:45:00 |
| 决策时钟经过 `elapsed_decision_minus_origin` | **9.07 分钟** |
| 行情收盘时钟经过 `elapsed_market_close_minus_origin` | **0 分钟**（同根 K 收盘） |
| 旧字段 `duration_field_legacy_minutes` | 0（误导性） |

RENDER：决策经过 **189 分钟**，行情收盘经过 **180 分钟**（17:45→20:45 的 15m 根数 × 15）。

**全局 Extension 66 vs 路径 22.1 不能互证。** 两者可能衡量不同对象；路径“最近一次破位”若无独立回撤/压缩确认，不能随意重置起点——本轮仅记录问题，不将路径模型设为新标准。

## 3. P3.2 改动摘要

| 改动 | 实现 |
| --- | --- |
| Arm 同事务多步 | `advance_arm_p32` 循环合法转移，每步记录原因 |
| 调用次数无关 | 同一 `as_of_ms` 重复评估不增 persistence、不重复消费、不新增候选 |
| 提前预武装 | BUILDING + 结构/分数门槛可 `DISARMED→PREARMED` 并登记失效位 |
| 持续性/加速度拆分 | 持续性轴定 `persistence_strength`；加速度轴开 `acceleration_gate` |
| 传播证据拆分 | `propagation_hold`（覆盖仍成立）与 `propagation_expanding`（覆盖扩大） |
| 候选门分离 | `ARMED` 只需 BUILDING+证据持久；`EARLY_ENTRY` 仍要 EARLY_CONFIRMED；`PROBE` 在 BUILDING+加速度门开时可用；`RELOAD` 不受加速度门约束 |

> 方向持续有效只保留趋势判断；新候选仍须通过阶段、位置、Arm 和品种 setup。

## 4. 实验对比（事故窗口回归）

| 实验 | 首次候选 | 20:54 Arm | 20:54 候选 | 备注 |
| --- | --- | --- | --- | --- |
| P3_BASELINE | 无 | PREARMED | 否 | 基线 |
| P32_ARM_ONLY | 20:45 EARLY_ENTRY | CONSUMED | 否 | 仅 Arm 修复；20:45 已消费 |
| P32_STRENGTH_ONLY | 无 | PREARMED | 否 | 仅强度拆分；Arm 仍单步 |
| P32_COMBINED | 20:45 **PROBE** | CONSUMED | 否 | Arm+强度；BUILDING 时不发 EARLY_ENTRY |

### 4.1 隔离 20:54 诊断（无历史 Arm 消费）

单独在 20:54 以 `DISARMED` 启动、不继承 20:45 消费链，用于查看 Extension/位置阻断，**不计入主回放成绩**：

- 需查看 `analysis/three_early_p32_20260911/p32_comparison_result.json` → `isolated_2054_diagnosis`
- 主回放中 20:54 无候选，若 Arm 已在 20:45 消费，只能归因于生命周期，**不能证明防追尾**

### 4.2 不可评价指标（不得记零）

以下在事故回归中均为 `NOT_EVALUATED` 或 `REQUIRES_OOS_SET`：

- 错误候选（false positives）
- 有效趋势漏报
- Arm 阻断后机会损失
- 误报成本

## 5. 工程不变量

- P3 基线封存未覆盖：`p3_archive_manifest.json`
- Extension 仍为 P3 全局公式（`extension_candidate_score=70`）
- 生产链零引用 shadow
- `46 passed`（含 P32）

```text
python -m pytest tests/test_three_early_shadow_p32.py -q
python -m analysis.three_early.run_p32_comparison
```

## 6. 下一步

1. 在控制窗口/假破位样本上填齐四项评价指标（非事故回归）
2. Extension：定义带回撤/压缩确认的起点重置规则后，再谈替换
3. 品种层 setup 与组合层门分别报告后，再评估 PAPER
