# THREE EARLY TREND ENGINE V1.1 — P3.4 开发集扩展与模型选择

> 日期：2026-09-11  
> 范围：冻结 P3–P3.3 开发材料；扩展开发事件；比较 Arm 与 Extension。  
> 边界：BTC 方向候选 only；不进入正式 OOS。

## 1. 裁定

```text
P3.3 ENGINEERING          = PASS
P3.3 CAPABILITY VALUE      = DEV EVIDENCE ONLY
P3.4 MODEL SELECTION      = COMPLETE (NO WINNER)
Arm规则                   = CONTINUE_RESEARCH（ARM_ONLY 与 COMBINED 未分出）
Extension                 = CONTINUE_RESEARCH（拒绝以 20:54 单点定胜负）
参数冻结候选版本           = NOT_FROZEN
EXTENSION REPLACEMENT     = HOLD
FORMAL OOS                = HOLD
PAPER                     = HOLD
LIVE                      = DENIED
```

开发材料哈希校验 **PASS**。P3 事故、控制窗口、假突破及 16 格结果已锁定，不得计入 OOS。

## 2. 选择规则（先冻结，后跑数）

**Arm（ARM_SELECTION_RULE_V1）**

- 仅 `ARM_ONLY` 与 `COMBINED` 可当选。
- 主指标：多空分别的候选 `median(MFE% − MAE%)`；无候选记 `NOT_EVALUATED`，不记零。
- 一侧更好、另一侧更差 → 继续研究。
- 仅动作档不同（EARLY vs PROBE）且净收益差 < 0.15 个百分点 → 继续研究。

**Extension（EXT_SELECTION_RULE_V1）**

- 标签：`TRUE_BLOCK` / `FALSE_BLOCK` / `MISSED_BLOCK` / `CORRECT_ALLOW`。
- **禁止**以“是否阻断 20:54”为唯一目标。
- 仅当一侧净分领先 ≥2 **且两方向同时成立**才可选用。

## 3. 20:54 三层时间口径

| 层 | 分数 | 含义 |
| --- | ---: | --- |
| `confirmed_15m_extension` | 100 | 最后完整 15m 收于 **20:45** |
| `developing_15m_extension_as_of_20_54` | 100 | 当前 15m 桶内 **3 根 3m**（截断 20:54:04.466） |
| `lower_timeframe_path_extension` | 100 | 3m 相对登记起点的路径 |
| P3 全局公式 | **66.01** | **不阻断**（<70） |
| 起点模型 | **100** | **阻断** |

`developing − confirmed = 0`。起点登记在 **2026-09-07 07:45Z**，累计位移 **15.42 ATR**，分数在 20:45 已饱和。  
**这 9 分钟实时路径对起点模型 100 分没有贡献**；100 分来自“新低不重置起点”的长段累计，不是 20:45–20:54 的实时延伸。

因此：P3=66 与路径=100 的相反结论，不能用 20:54 单点裁定。

## 4. 候选结果（BTC only）

开发集上 **唯一被发出的方向候选** 仍是事故窗口 20:45 空头：

| 模型 | 动作 | MAE% | MFE% | 净 | 首段捕获 | 费用前 1h | 结构失效 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| ARM_ONLY | EARLY_ENTRY | 0.084 | 0.647 | **0.563** | 1.0 | +0.211 | 无 |
| COMBINED | PROBE | 0.084 | 0.647 | **0.563** | 1.0 | +0.211 | 无 |

急涨/慢涨/急跌/慢跌/假突破/震荡/吸血/回撤延续窗口：**两模型均未再产生候选**。UP 侧净收益 **NOT_EVALUATED**。

按预注册规则：DOWN 净收益差 = 0（<0.15pp），UP 不可评价 → **不能在 ARM_ONLY 与 COMBINED 之间选择**。PROBE 与 EARLY_ENTRY 的风险差异在本开发集上没有额外观测窗证据。

## 5. Extension 标签（多空分报）

| 模型 | 方向 | TRUE_BLOCK | FALSE_BLOCK | MISSED_BLOCK | CORRECT_ALLOW | 净分 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| P3 全局 | UP | 0 | 0 | 2 | 19 | 17 |
| P3 全局 | DOWN | 0 | 0 | 5 | 17 | 12 |
| 起点路径 | UP | 0 | 0 | 2 | 19 | 17 |
| 起点路径 | DOWN | 17 | 11 | 3 | 6 | 9 |

起点模型在空头上多出大量阻断：TRUE_BLOCK 与 FALSE_BLOCK 同时升高。UP 两侧相同。净分未达到“两方向均领先 ≥2”。

## 6. 参数敏感

在 `SHARP_DROP` / `SHARP_RALLY` 上，`early_confirmed_score` ∈ {68,70,72} 与 `acceleration_gate` ∈ {19,22,25} **均未改变候选计数（仍为 0）**，没有翻转 Arm 选择。结论不依赖这两档阈值的小扰动。

## 7. 明确选择（本轮）

```text
Arm规则：CONTINUE_RESEARCH
  需要：独立 UP 候选样本，比较 EARLY_ENTRY vs PROBE 的 MAE 路径而非“有没有候选”

Extension：CONTINUE_RESEARCH
  P3 偏允许（20:54 不阻断）；起点模型因长段累计过严（20:54=100 与 9 分钟无关）
  拒绝现在替换任一方

参数：NOT_FROZEN
正式样本外事件集：尚未建立
```

`RELOAD` 仍须回撤完成、延续结构、位置、重新武装；只绕过加速度门。

## 8. 产物

- 冻结：`tests/fixtures/three_early/p34_preregistration.json`
- 结果：`analysis/three_early_p34_20260911/p34_selection_result.json`

```text
python -m analysis.three_early.run_p34_selection
python -m pytest tests/test_three_early_shadow_p34.py -q
```
