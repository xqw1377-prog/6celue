# THREE EARLY — P3.8 完整特征覆盖与晚确认归因

> 日期：2026-09-11  
> 范围：诊断为何仅 6 个 Macro 可完整评价；DOWN 侧 `confirmed_after_move` 归因。  
> **不调 V0–V3 参数**；验证折已被 P3.7 消费，P3.8 仅描述性。

## 1. 裁定

```text
P3.7 ENGINEERING                  = PASS
V2                                = LEADING DEV CANDIDATE
STRENGTH MODEL                    = CONTINUE_RESEARCH
PERSISTENCE MODEL                 = CONTINUE_RESEARCH
P3.6B MACRO PRESSURE COVERAGE     = PASS
FULL THREE-EARLY CONTRACT COVERAGE = FAIL
P3.8 COVERAGE/LATENESS DIAGNOSIS  = 可开始 → 见运行结果
ARM / EXTENSION / OOS / PAPER     = HOLD
LIVE                              = DENIED
```

V2 的 0.490 仅表示**压力层评价**中相对领先，不能冻结为生产强度模型。

## 2. 选择器精度（P3.7 起冻结）

```text
comparison_operator = rounded_delta_gt_margin
selection_margin    = 0.050
decimal_precision   = 3
```

即 `round(raw_delta, 3) > 0.050` 才可选；本次 `0.050` 不选，裁定正确。

## 3. P3.8 任务

### 3.1 缺口矩阵（每 Macro）

| 维度 | 须说明 |
| --- | --- |
| core pool | 缺哪币、何时、上市不足 / 流动性 / 连续性 |
| dynamic breadth | 池空、数量不足、资格历史缺失 |
| structure | 结构位缺失或注册时间不合法 |
| propagation | 回放中 coverage_hold 从未通过 |
| behavior | 原始路径不足 vs 特征未生成 |
| freshness | 数据缺失 vs 到达假设导致不可见 |

数据修复**不得**用今日存活币、未来成交额或事后流动性排名回填。

完整 Macro 门（不降低）：

```text
eligible full evaluation
TREND_UP   ≥ 10
TREND_DOWN ≥ 10
```

### 3.2 DOWN 晚确认归因

每空头 Macro 记录时间轴与标签：

`PRESSURE_LATE` / `STRUCTURE_LATE` / `PROPAGATION_LATE` / `BEHAVIOR_LATE` / `PERSISTENCE_LATE` / `THRESHOLD_LATE` / `UPDATE_CADENCE_LATE`

仅当稳定归因 `PERSISTENCE_LATE` 且缩短 checkpoint 不显著增加假确认时，才考虑改 V2/V3。

### 3.3 V2 vs V3 分数分解

须展开 0.490 vs 0.440 组成：分侧召回、负类误确认、领先时间、`confirmed_after_move` 分布、翻转率、样本量与 Wilson 置信区间、各指标对总分贡献。

## 4. 首轮运行结果（2026-09-11）

### 4.1 为何只有 6 个完整 Macro？

52 个趋势 Macro 全部具备 BTC 日/4H 压力；完整三早合同仅 **6** 个（UP 3 / DOWN 3）。

阻断维度计数（可叠加）：

| 缺口 | Macro 数 |
| --- | ---: |
| core_pool | **46** |
| dynamic_breadth | **22** |

主因是 **as-of 时 core pool 未齐**（尤其早期 BTC/BNB 上市不足 90 天、BNB 流动性/连续性），以及 **动态广度 alt<4**。多数 Macro 在回放中 structure/propagation/behavior 可通过，但被 universe 资格挡在完整评价门外——不是单纯调阈值问题。

### 4.2 DOWN 晚确认归因（V2，21 个空头 Macro）

| 标签 | 次数 |
| --- | ---: |
| UPDATE_CADENCE_LATE | 10 |
| THRESHOLD_LATE | 10 |
| PERSISTENCE_LATE | 6 |

空头确认偏晚同时涉及 **30 分钟双 checkpoint 节奏** 与 **阈值/持续性门**，不能单改 Persistence。在完整特征覆盖不足前不改 V2/V3。

### 4.3 V2 vs V3 分数分解（验证折，描述性）

| | V2 | V3 |
| --- | ---: | ---: |
| 总分 | 0.490 | 0.440 |
| raw Δ | 0.0496 | rounded **0.050** → 不选 |

DOWN 侧 V2：`confirmed_after_move` 14.3%（CI 2.6–51.3%），`miss_at_breakout` 85.7%；晚确认惩罚贡献 −0.036。V3 DOWN 中位领先 270 分钟，实为**过晚**而非更早。

## 5. 运行

```text
python -m analysis.three_early.run_p38_coverage_diagnosis
python -m pytest tests/test_three_early_shadow_p38.py tests/test_three_early_shadow_p37.py -q
```
