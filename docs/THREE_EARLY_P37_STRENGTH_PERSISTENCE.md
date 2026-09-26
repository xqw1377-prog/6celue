# THREE EARLY TREND ENGINE V1.1 — P3.7 Strength and Persistence Selection

> 日期：2026-09-11  
> 范围：仅校准趋势强度轴与 Persistence；Arm 生命周期固定；Extension 固定观察。  
> 统计单位：**Macro Trend Regime**（非 P3.6A Entry Event 簇）。

## 1. 裁定

```text
P3.7 ENGINEERING                  = PASS
V2                                = LEADING DEV CANDIDATE
STRENGTH MODEL                    = CONTINUE_RESEARCH
PERSISTENCE MODEL                 = CONTINUE_RESEARCH
P3.6B MACRO PRESSURE COVERAGE     = PASS
FULL THREE-EARLY CONTRACT COVERAGE = FAIL
P3.8 COVERAGE/LATENESS DIAGNOSIS  = 可开始
ARM / EXTENSION / OOS / PAPER     = HOLD
LIVE                              = DENIED
```

选择器：`round(raw_delta, 3) > 0.050` 才可选；本次 0.050 边界 **不冻结**，裁定正确。

P3.6A（局部突破独立簇）与 P3.6B（长期趋势过程）衡量不同维度，**不冲突**。P3.7 只解决强度与 Persistence 上游样本问题。

## 2. Macro 有效特征覆盖表

每个 `macro_regime_id` 标记：

| 字段 | 含义 |
| --- | --- |
| `btc_daily_4h_complete` | BTC 日线/4H 压力可用 |
| `core_pool_complete` | BTC/ETH/SOL/BNB 在 as-of 合格 |
| `dynamic_breadth_available` | 动态广度池足够 |
| `behavior_features_complete` | 回放中 behavior 证据曾通过 |
| `eligible_for_strength_calibration` | 可做压力/持续时间研究 |
| `eligible_for_full_candidate_evaluation` | 可做含传播证据的完整候选评价 |

P3.7 必须分别报告：Macro 总数、具压力特征数、具完整结构/传播/行为特征数、进入各项评价的有效 Macro 数。

## 3. 冻结版本（V0–V3）

| 版本 | 强度轴 | Persistence |
| --- | --- | --- |
| V0 | composite legacy | 原 2×15m 检查点 |
| V1 | persistence axis @70 | 原 2×15m 检查点 |
| V2 | persistence axis 训练折重标定 | 实际持续分钟 |
| V3 | persistence axis 训练折重标定 | HTF 积累 + 短周期确认 |

Arm：`P32_COMBINED` 固定。Extension：P3 公式固定观察，不参与选择。

## 4. 选择与防 late-confirmation

验证折指标（UP/DOWN 分列）：方向识别率、BUILDING/EARLY_CONFIRMED 领先分钟、突破时漏报率、负类误确认、翻转率、确认时行情已走完比例、EARLY_CONFIRMED→ARMED→candidate 漏斗。

**禁止**为提高 EARLY_CONFIRMED 覆盖率把确认点调到趋势释放之后；验证折对 `confirmed_after_move` 施加惩罚。

## 5. 数据边界

```text
P3.6B 全部 730 天 = 已查看开发语料 = DEV / VALIDATION ONLY
```

按 `macro_regime_id` 时间顺序分折；同 Macro 下所有 Entry Episode 同折；purge + embargo 保留。

## 6. 允许裁定

```text
STRENGTH_MODEL    = SELECTED / CONTINUE_RESEARCH
PERSISTENCE_MODEL = SELECTED / CONTINUE_RESEARCH
```

不得宣称 Arm、Extension 或整体三个早通过。

## 7. 首轮运行结果（2026-09-11）

| 覆盖层 | 数量 |
| --- | ---: |
| Macro Regime 总数（趋势） | 52 |
| 具 BTC 日/4H 压力特征 | 52 |
| 具完整结构/传播/行为特征 | **6** |
| 进入强度标定 | 52 |
| 进入完整候选评价 | 6 |

训练折标定 `early_confirmed_threshold = 44.68`。验证折得分最高 **V2**（0.490），但与 V3 分差 0.050 未达预注册 margin 0.05 →

```text
STRENGTH_MODEL    = CONTINUE_RESEARCH
PERSISTENCE_MODEL = CONTINUE_RESEARCH
```

V2 在验证折上 EARLY_CONFIRMED 漏斗优于 V0/V1，但 DOWN 侧 `confirmed_after_move_rate` 仍偏高，不宜冻结。完整候选评价仅 6 个 Macro 可用，Arm/Extension 选择仍 HOLD。

```text
python -m analysis.three_early.run_p37_strength_persistence
python -m pytest tests/test_three_early_shadow_p37.py -q
```
