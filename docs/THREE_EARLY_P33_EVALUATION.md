# THREE EARLY TREND ENGINE V1.1 — P3.3 评价补齐与 Extension 候选模型

> 日期：2026-09-11  
> 范围：四组实验评价指标、20:54 双轨独立诊断、Extension 起点候选模型（并行，不替换 P3 公式）。

## 1. 裁定

```text
P3.2 工程改动              = COMPLETE
三个早能力价值              = 待评价（本报告补齐 DEV 回归指标，非 OOS）
P3.3 评价补齐              = COMPLETE
Extension 公式替换          = HOLD
Extension 起点候选模型      = PARALLEL_ONLY
FORMAL OOS / PAPER         = HOLD
LIVE                       = DENIED
```

**收紧表述：**

- `ARM_ONLY` 20:45 候选 → 支持一拍延迟已修复。
- `COMBINED` 仅 PROBE → 证明**分层规则按设计运行**，尚不证明强度拆分更有预测价值；需看比较结果。

## 2. 评价设计（已冻结）

| 标签 | 规则 | 未发生则 |
| --- | --- | --- |
| 错误候选 | 候选后 1h 内逆向 ≥0.3% 且未先达成 0.5% 顺向 | `NOT_EVALUATED` |
| 有效趋势漏报 | TRUE_TREND 场景在 legacy 参考前无候选 | `NOT_EVALUATED` |
| 阻断后机会损失 | 显式阻断后 1h 内顺向 ≥0.5% | `NOT_EVALUATED` |

场景集（DEV/回归，非 OOS）：

| 场景 | 类型 | 方向 |
| --- | --- | --- |
| INCIDENT_TRUE_TREND_DOWN | TRUE_TREND | DOWN |
| UNTRIGGERED_FLAT | UNTRIGGERED | NONE |
| FALSE_BREAK_DOWN | FALSE_BREAK | DOWN |
| TRUE_TREND_UP_WINDOW | TRUE_TREND | UP |

品种选择未实现 → **仅评价方向候选**，不假设买入 RENDER/LTC/OP。

## 3. 四组实验 × 事故场景（INCIDENT）

| 实验 | 新候选 | 错误候选 | 漏报 | 阻断后损失 |
| --- | --- | --- | --- | --- |
| P3_BASELINE | 0 | 不可评价 | **1**（20:54 前无候选） | 已评价 |
| P32_ARM_ONLY | 1 @20:45 EARLY_ENTRY | 已评价（见 JSON） | **0** | 已评价 |
| P32_STRENGTH_ONLY | 0 | 不可评价 | **1** | 已评价 |
| P32_COMBINED | 1 @20:45 **PROBE** | 已评价 | **0** | 已评价 |

解读：

- **ARM_ONLY** 修复漏报，但候选类型为 `EARLY_ENTRY`。
- **COMBINED** 同样不漏报，但降级为 `PROBE`——分层生效，价值待 OOS 比较。
- **STRENGTH_ONLY** 单独不足：仍漏报（Arm 仍单步）。

完整 16 格矩阵见 `analysis/three_early_p33_20260911/p33_evaluation_result.json`。

## 4. 20:54 独立诊断（双轨）

### 4.1 完整冷启动（DISARMED）

| 门 | 结果 |
| --- | --- |
| 起始 Arm | DISARMED |
| 结束 Arm | PREARMED（非 ARMED） |
| evidence_persistence | **1**（缺 ≥2 历史） |
| minimum_evidence | 通过 |
| 候选 | 无 |
| 阻断 | `ARM_NOT_ARMED` |

缺失历史条件：

1. `evidence_persistence=1`，需要 ≥2 个检查点历史。
2. 冷启动无法继承 PREARMED→ARMED 路径。

→ 评价**启动行为**；不能单独检验位置门。

### 4.2 位置门独立诊断（Arm 旁路）

Arm **不参与**；不产生候选；不授权开仓。

| 门 | P3 全局 Extension | 起点候选模型 | 通过？ |
| --- | --- | --- | --- |
| Extension 阻断 | 66.01 | 100.00（累计路径） | P3 **否** / 候选模型 **是** |
| BTC 组合阶段 | — | EXTENDED | **否** |

要点：

- P3 公式 66 < 70 → **不会因 Extension 单独阻断**。
- 并行起点模型因**保留累计路径、新低不重置起点** → 延伸分 100，会阻断。
- **两者衡量不同对象**；候选模型更严，但尚未证明更正确，不能替换。

品种层（仅参考，非入场选择）：

- RENDER/LTC/OP 各有独立 `SYMBOL_REFERENCE_ONLY` 位置报告，见 JSON `symbol_reference_positions`。

### 4.3 时间口径（BTC @ 20:54）

| 字段 | 值 |
| --- | --- |
| 决策时点 | 20:54:04.466 |
| 最后 15m 收盘 | 20:45:00 |
| 决策时钟经过 | 9.07 分钟 |
| 行情收盘经过 | 0 分钟 |

## 5. Extension 起点候选模型（并行）

已冻结规则：

- 新高/新低 → 只更新 `wave_extreme`，**不重置** `registered_at_ms`。
- 回撤/压缩 → 分别记录 `occurrence_ms` 与 `confirmed_ms`。
- 局部推进段 → `local_segments` 挂在父 origin 下，累计路径保留。
- BTC `PORTFOLIO` 与品种 `SYMBOL_REFERENCE_ONLY` 分层。
- 追加未来 K 线 → `input_hash` 不变（不重绘测试 **PASS**）。

`RELOAD` 政策（未在本轮实现候选，仅冻结）：

> 绕过加速度门，但仍须：回撤完成、延续结构、位置 OK、重新武装。

## 6. 产物与验证

```text
python -m analysis.three_early.run_p33_evaluation
python -m pytest tests/test_three_early_shadow_p33.py -q
```

- 结果：`analysis/three_early_p33_20260911/p33_evaluation_result.json`
- 参数：`tests/fixtures/three_early/p33_preregistration.json`

## 7. 下一步

1. 在 OOS 集上填齐误报/漏报/损失四项（非事故回归）
2. 校准起点候选模型阈值，或加入回撤确认后才重置起点
3. 实现品种 setup 选择后，再评价三币位置门
