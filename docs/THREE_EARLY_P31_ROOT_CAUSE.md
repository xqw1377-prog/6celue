# THREE EARLY TREND ENGINE V1.1 — P3.1 根因诊断

> 日期：2026-09-11  
> 范围：解释 P3 为何“确认了却不能行动”，以及为何“停止加速就开始降级”。  
> 边界：离线诊断与修订实验；不推进生产接入。

## 1. 裁定

```text
P3 ENGINEERING                    = PASS
P3 THREE EARLY CAPABILITY         = FAIL IN CURRENT DIAGNOSTIC
P3.1 ROOT CAUSE DIAGNOSTIC        = COMPLETE
P3.1 RULE CHANGES                 = NOT APPLIED (experiments only)
FORMAL OOS                        = HOLD
PAPER                             = HOLD
LIVE                              = DENIED
```

P3 基线已封存：`analysis/three_early_p3_20260911/p3_archive_manifest.json`（结果 SHA256 不可覆盖）。本事故窗口仅作**回归案例**，不计入样本外证据。

## 2. 问题一：为什么 20:45 已早确定，却不能行动？

### 2.1 根因 A — 人为一拍延迟（已证实）

P3 Arm 逻辑使用 `elif` 链，每个 checkpoint **只允许前进一步**：

```text
DISARMED → PREARMED   （第一个 elif）
PREARMED → ARMED      （第二个 elif，本轮不会执行）
```

20:45 当时状态：

| 条件 | 实际值 | 是否满足 |
| --- | --- | --- |
| side | DOWN | ✓ |
| strength | EARLY_CONFIRMED | ✓ |
| evidence_complete | 3/3 | ✓ |
| evidence_persistence | 2 | ✓ |

**全部满足 PREARMED→ARMED**，但因为 `arm_before=DISARMED`，代码先执行 `DISARMED→PREARMED`，同一次决策事务内无法继续到 ARMED。

**同事务多步实验（EXP_A）**：若允许合法链在同一事务内连续推进，20:45 可直接到 `ARMED`，并产生 1 个影子候选。这证明：**结果依赖调用次数，而非仅依赖证据**——属于实现缺陷，不是市场事实。

### 2.2 根因 B — 20:54 分数回落阻断武装（已证实）

20:54 时 Arm 已是 PREARMED，但 `PREARMED→ARMED` 被 **`strength_tier`** 阻断：

| 条件 | 要求 | 20:54 实际 |
| --- | --- | --- |
| strength_tier | EARLY_CONFIRMED / CLEAR / STRONG | **BUILDING**（64.00 < 70） |
| minimum_evidence | 3/3 | ✓ |
| evidence_persistence | ≥2 | ✓（=3） |

证据仍完整，但综合分数跌破 70，strength 从 EARLY_CONFIRMED 降为 BUILDING，武装被挡在门外。

### 2.3 预武装语义缺口（设计层）

P3 不允许在早确定前登记候选方向、结构位、失效位。`PREARMED` 只在 strength 非 WEAK 时才出现，且**不携带**独立的准备登记。建议修订：

- `PREARMED` = 方向 + 结构位 + 失效位已登记，**不授予入场资格**；
- 允许在 BUILDING 阶段（证据积累中）进入 PREARMED；
- 同事务内可记录 `DISARMED→PREARMED→ARMED` 多条合法转移。

## 3. 问题二：为什么 72.42 降到 64.00？

### 3.1 分项归因（20:45 → 20:54）

| 分量 | 20:45 贡献 | 20:54 贡献 | Δ |
| --- | ---: | ---: | ---: |
| participation | 10.00 | 4.76 | **-5.24** |
| core_confirmation | 10.00 | 8.38 | -1.62 |
| medium_structure | 14.86 | 13.47 | -1.39 |
| breadth_propagation | 11.76 | 11.76 | -0.46 |
| four_hour_pressure | 12.71 | 13.00 | +0.29 |
| behavior | 10.00 | 10.00 | 0 |
| daily_pressure | 2.63 | 2.63 | 0 |

**总分 Δ = -8.42**，其中：

- **加速度轴**（participation + core + breadth_propagation）: **-7.33**
- **持续性轴**（daily + 4H + structure + behavior）: **-1.10**

主因是 **participation**（15 分钟 BTC 回报减速），不是结构失效。分数把“方向仍有效”和“方向继续加速”混在同一个 strength 档位里，导致 20:54 误降级。

### 3.2 三轴拆分建议（尚未改权重）

| 轴 | 20:45 | 20:54 | 含义 |
| --- | ---: | ---: | --- |
| 方向持续性 | 40.5 | 39.1 | 结构/压力/行为仍偏空 |
| 形成加速度 | 31.9 | 24.9 | 参与度和核心币确认减弱 |
| 衰竭证据 | 8.6 | 14.2 | 加速度低于持续性（滞后信号） |

20:54 广度仍 100% 偏空，传播证据仍通过；**广度停止加速不应自动否定方向**，应只影响“是否值得新增机会”。

### 3.3 21:15 降级链

21:15 出现 `breadth_not_accelerating_down`，传播证据失败 → `evidence_complete=false` → strength=WEAK → `PREARMED→DISARMED`。这是**证据族硬门槛**触发，与 20:54 的分数降级是两条独立路径。

## 4. 问题三：Extension 与品种位置

路径诊断使用**最近一轮**释放起点（非数据集内首次破位），记录当时可见的：

| 品种 | 20:54 释放起点 (UTC+8) | 持续 | 位移(ATR) | 距失效位(ATR) | 路径阶段 | Extension |
| --- | --- | ---: | ---: | ---: | --- | ---: |
| BTC | 20:45 | 0 min | 0.0 | 2.95 | **RELEASE** | 22.1 |
| RENDER | 17:45 | 180 min | 0.89 | 4.09 | EXPANSION | 44.6 |
| LTC | 15:45 | 300 min | 0.56 | 2.71 | EXPANSION | 35.9 |
| OP | 15:45 | 300 min | 0.05 | 2.11 | EXPANSION | 29.5 |

要点：

1. **BTC 处于本轮 RELEASE 起点**，P3 全局 Extension 66 主要来自旧公式（8 根 K 内累积），与路径诊断 22.1 不一致——说明 Extension 需要统一到路径模型。
2. **三币已走在更前位置**，组合层不应因 BTC=RELEASE 就对 RENDER/LTC/OP 放行追空。
3. `evaluation_only_future_move_pct` 仅作事后标签（如 RENDER 后续 -1.0%），**不进入实时 Extension**。

不能预设 20:54 一定是尾部：BTC 路径阶段是 RELEASE，三币是 EXPANSION，但均未达路径 Extension 阻断门槛 70。

## 5. 独立修订实验（回归案例）

| 实验 | 描述 | 20:45 ARMED? | 20:54 候选? | 备注 |
| --- | --- | --- | --- | --- |
| P3_BASELINE | 冻结 P3 | 否 | 否 | 基线 |
| EXP_A | 同事务多步 Arm | **是** | 否（已 CONSUMED） | 证明一拍延迟是主因之一 |
| EXP_B | 持续性轴定 strength | 否 | 否 | 需配合 EXP_A 才有候选 |
| EXP_C | 品种路径 Extension | — | — | 占位，未接入 timeline |

**不能只看“更早产生候选”**：EXP_A 在 20:45 产生候选，但须在控制窗口、假破位样本上报告误报率、漏报率、拦截后机会损失，方可评价。

## 6. 下一步修订顺序（建议）

1. **Arm 状态机**：同事务多步合法转移 + PREARMED 提前登记方向/失效位（不授入场权）。
2. **Strength 拆分**：持续性定方向强度；加速度只影响“新机会”门；传播减速不自动降级 persistence。
3. **Extension 统一**：组合层用 BTC 路径；品种层分别检查 RENDER/LTC/OP；禁止用全局 BTC RELEASE 替品种放行。
4. **评价集**：事故=回归；另建训练/验证/OOS 分割，报告误报、漏报、机会损失四项指标。

## 7. 产物

- 根因 JSON：`analysis/three_early_p31_20260911/p31_root_cause_result.json`
- P3 封存：`analysis/three_early_p3_20260911/p3_archive_manifest.json`
- 代码：`engine/three_early_shadow/p31_*.py`
- 运行：`python -m analysis.three_early.run_p31_diagnostic`

```text
python -m pytest tests/test_three_early_shadow_p31.py -q
```
