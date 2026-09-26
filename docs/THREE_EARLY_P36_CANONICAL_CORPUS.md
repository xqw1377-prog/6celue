# THREE EARLY TREND ENGINE V1.1 — P3.6 权威事件集

> 日期：2026-09-11  
> 范围：只修事件、标签与数据边界；不改 Build、Persistence、Arm、Extension。  
> 边界：开发/验证材料，不是正式 OOS。

## 1. 裁定

```text
P3.5 REACHABILITY DIAGNOSIS = PASS
CURRENT DEV LABEL QUALITY   = FAIL
ARM SELECTION               = HOLD
EXTENSION SELECTION         = HOLD
PARAMETER CHANGES           = HOLD
P3.6 CANONICAL CORPUS       = PASS（原始覆盖门达到；标签合同成立）
P3.6 INDEPENDENCE CLAIM     = NOT YET VALIDATED（见 P3.6A）
FORMAL OOS                  = HOLD
PAPER                       = HOLD
LIVE                        = DENIED
```

覆盖门按**原始触发**已达到。独立事件簇与评价窗泄漏见 `docs/THREE_EARLY_P36A_INDEPENDENCE.md`。`HOLD_OOS` 已废止，改称 `EXCLUDED_DEV_OVERLAP`。合同回放只是每类样本，不恢复模型选择。P3.7 强度/Persistence 校准在独立性门通过前不得开始。

## 2. 已关闭：20:45 EARLY_CONFIRMED vs BUILDING

同一输入、同一阈值、合同可唯一推出。**不是语义漂移。**

| 版本 | 分数定义 | 20:45 分数 | ≥70 | 证据齐 | Persistence≥2 | 强度 | 动作 |
| --- | --- | ---: | --- | --- | --- | --- | --- |
| P3 | `composite_legacy` | **72.423** | 是 | 是 | 是 | **EARLY_CONFIRMED** | 无候选（Arm 只到 PREARMED） |
| P3.2 ARM_ONLY | `composite_legacy` | **72.423** | 是 | 是 | 是 | **EARLY_CONFIRMED** | EARLY_ENTRY |
| P3.2/P3.5 COMBINED | `persistence_axis` | **68.527** | **否** | 是 | 是 | **BUILDING** | PROBE |

旧规则（P3 / ARM_ONLY）：

```text
score = 100 × (0.15 daily + 0.25 4h + 0.15 structure + 0.15 breadth
              + 0.10 core + 0.10 behavior + 0.10 participation)
if score≥70 and evidence_complete and persistence≥2 → EARLY_CONFIRMED
```

新规则（COMBINED，强度拆分合同）：

```text
persistence_axis = 100 × (0.20 daily + 0.30 4h + 0.25 structure + 0.25 behavior)
acceleration     = 100 × (0.45 breadth + 0.30 core + 0.25 participation)
if persistence_axis≥70 and evidence_complete and persistence≥2 → EARLY_CONFIRMED
否则若 persistence_axis≥55 → BUILDING
PROBE 允许 BUILDING + ARMED，不要求 EARLY_CONFIRMED
```

20:45 分量（DOWN）：

```text
daily=0.175  4h=0.508  structure=0.991
breadth=0.815 core=1.000 behavior=1.000 participation=0.999
acceleration_axis = 91.67   ← 把 composite 抬到 72.42
persistence_axis  = 68.53   ← 不含加速族，低于 70
```

因此 P3.5 全开发集 `EARLY_CONFIRMED=0` 是 COMBINED 换轴后的预期结果。评价 EARLY_CONFIRMED 门槛，必须明确是在评价 `persistence_axis`，不能继续引用 P3 的 72 分。

## 3. P3.5 标签覆盖（诊断保留，模型评价退出）

| 覆盖状态 | 含义 | 原 P3.5 分类不得再当事实 |
| --- | --- | --- |
| `LABEL_CONFLICTED` | 窗口重叠，同一次过程被拆成正负样本 | CORRECT_SILENCE / RULE_TOO_STRICT |
| `LABEL_QUALITY_FAIL` | 标签方向与同向运行时突破相反 | 不得当漏报证据 |

重叠组：SEP09_AM（未触发/慢涨/假突破）、SEP08_AM（所谓多头趋势/慢跌）、SEP08 午后（急涨/吸血/回撤延续）、SEP07_NOON（震荡/假跌破）。

退出模型评价：`TRUE_TREND_UP_WINDOW`、`SHARP_RALLY`、`PULLBACK_CONTINUATION_DOWN`。

事故窗口仅作 `REGRESSION`。

## 4. 唯一事件注册表

每个时间段只有一个权威身份。字段：

```text
event_id, observation_start/end, warmup_start,
operational_side, registered_level, breakout_time,
invalidation_time, evaluation_end, event_label,
source_hash, overlap_group, model_usage
```

`warmup_start` 只用于特征预热，不构成第二个事件。  
P3.6 当时规定 `evaluation_end` 不参与重叠判定。P3.6A 已证明这会造成评价标签共享未来行情；独立性改按观察区间 **加** 评价区间判定，见 P3.6A。  
重叠只看观察区间的规则保留为标签权威，不再当作独立样本规则。

标签顺序冻结：

```text
先登记结构位（16 根完整 15m）
→ 再判断是否出现同向运行时突破（0.15 ATR）
→ 再用未来 4h 标注 FALSE_BREAK / SIPHON / PULLBACK_CONTINUATION / TREND
```

没有同向运行时突破，不能标该方向 TREND。

## 5. 覆盖门（不降）

24 币 3m 交集：2025-06-15 → 2026-09-10（约 452 天）。横截面已从 4 天扩展为该交集上的扫描，不另建巨型 jsonl。

| 门 | 门槛 | 本轮独立 DEV |
| --- | ---: | ---: |
| UP TREND | 10 | **18** |
| DOWN TREND | 10 | **14** |
| FALSE_BREAK | 10 | **549** |
| CHOP/UNTRIGGERED | 10 | **244** |
| SIPHON | 5 | **13** |
| PULLBACK UP | 5 | **172** |
| PULLBACK DOWN | 5 | **150** |

覆盖门按原始 DEV 事件 **PASS**。另有 3006 个观察窗重叠样本标为 `EXCLUDED_DEV_OVERLAP` / `LABEL_CONFLICTED`，不进入模型评价。独立簇覆盖不足，见 P3.6A。

假突破远多于真趋势，说明 0.15 ATR 突破在 15m 上很常见，多数 60 分钟内收回。这是标签器事实，不是把门槛降到“多出趋势”。

## 6. 原合同回放（不调参）

60 个 DEV 样本（每类最多 12 个；TREND 多空共用标签桶）。COMBINED 原合同：

| 阶段可达率 | DOWN | UP | NONE（CHOP） |
| --- | ---: | ---: | ---: |
| BUILDING | 77% | 81% | 75% |
| EARLY_CONFIRMED | **9%** | **4%** | 0% |
| PREARMED | 77% | 77% | 58% |
| ARMED | 36% | 38% | 8% |
| 候选 | 27% | 31% | 8% |

- `EARLY_CONFIRMED` **在扩展语料上真实可达**，只是稀少。P3.5 的 0 是 4 天窗口+COMBINED 换轴，不是“永远不可达”。
- 样本中 15 笔候选 **全部是 BUILDING / PROBE**，没有 EARLY_ENTRY。
- 震荡/假突破/吸血：正确静默 32，泄漏 4。
- 阻断次数：最小证据不全 1650，ARM_NOT_ARMED 226，ARM_CONSUMED 29，EXTENSION_HIGH 21，加速度门 2。

Persistence 时钟已按事件写入结果（高周期压力路径、三类证据首次同时、最长连续分钟、Persistence=2 时刻、突破时刻）。规则未改。P3.7 再用这些对照 15m×2 是否与日线/4H 重复。

覆盖已够，但仍 **不恢复 Arm/Extension 选择**：还没有冻结风险倍数与退出规则，且回放只是每类 12 个样本。

## 7. 产物

- 冻结：`tests/fixtures/three_early/p36_preregistration.json`
- 结果：`analysis/three_early_p36_20260911/p36_corpus_result.json`

```text
python -m analysis.three_early.run_p36_corpus
python -m pytest tests/test_three_early_shadow_p36.py tests/test_three_early_shadow_isolation.py -q
```
