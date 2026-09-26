# JUDGMENT QUALITY ENGINE V1

```text
NAME                         = JUDGMENT QUALITY ENGINE V1
STEP                         = JQ PRODUCTION PROMOTION ENDED → MP1
JQ0 TRUTH CONTRACT            = FROZEN
JQ0 AMENDMENT 1              = PATH vs REGIME (does not overwrite JQ0)
JQ1 EVIDENCE MATRIX           = SHADOW
JQ2A ACCOUNTING CONTRACT      = PASS
JQ2A REAL REPLAY               = SEALED
JQ2A L3 CAPABILITY            = L3 MODEL REJECTED
J1 L3 CLASSIFIER             = REJECTED
CURRENT EVIDENCE MAPPING     = LACKS SEPARATION
THRESHOLD TUNING             = PROHIBITED
JQ2B FIVE-LEVEL OUTPUT        = DESCRIPTIVE ONLY
L3 CAPABILITY                 = NOT DEMONSTRATED
JQ3 ACTION VALUE              = HOLD
J1 LIVE PROMOTION            = DENIED
P0 LIVE AUTHORITY            = RETAIN
JQ4 LIVE SHADOW               = HOLD
JQ5 L3 AUTHORITY               = HOLD
LIVE TRADING AUTHORITY        = P0 ONLY
COMPOSITE SCORE               = FORBIDDEN
RETUNE L3 ON JQ2 FAILURE     = FORBIDDEN
JQ2R DIAGNOSIS               = EVIDENCE_HAS_NO_EARLY_INFORMATION
PROVEN                       = RECONSTRUCTED_FLOW_HAS_NO_STABLE_EARLY_INFORMATION
NOT PROVEN                   = MACRO_STRUCTURE_PHASE_NEVER_HAVE_EARLY_INFORMATION
MR PREMISE VALIDITY PROGRAM   = CLOSED / NO-EVIDENCE / MP2 STOP
JQ PRODUCTION PROMOTION     = ENDED
```

> 判断引擎的准确，不是事后方向说对，而是在正确时间识别正确方向、正确级别和正确阶段，并给出能够减少真实亏损的 MR、TREND 或 NONE 决策。

方向对 + 阶段错，仍然可能重大亏损。前天晚上的强空就是这个情况。

---

## 1. 「准确」拆成五套独立指标

| 能力 | 判断对象 | 错误后果 |
|------|----------|----------|
| 方向准确 | UP / DOWN / NONE | 多空做反 |
| 级别准确 | L1–L5 | 选错 MR 或 TREND |
| 阶段准确 | FRESH / EXTENDED / PULLBACK 等 | 追在尾部 |
| 时间准确 | 是否早于风险/机会 | 对了但太晚 |
| 动作准确 | MR / TREND / NONE 及退出覆盖 | 判断正确但执行错误 |

禁止一个总准确率。

---

## 2. 三个时间窗，各司其职

| 窗 | 回答 | 对应 |
|----|------|------|
| 未来 30 分钟–2 小时 | 现在是否已经足以禁止逆向 MR？ | `L3_DIRECTIONAL` |
| 未来 2–8 小时 | 方向是否有持续性，足以让趋势引擎接管？ | `L4_TREND` |
| 4 小时–1 日（JQ0 用 8h 近似） | 是否处于强趋势背景？ | `L5_STRONG`，不负责当前开仓 |

不能让同一标签同时负责 15 分钟、4 小时和日线。

---

## 3. JQ0 真值合同

事后标签：

```text
FORWARD_UP / FORWARD_DOWN / FORWARD_RANGE / FORWARD_MIXED
```

每个 15 秒快照只在事后评价。未来数据不得进入当时判断。现网 dump 写：

```text
forward_labels = NOT_IN_LIVE_SNAPSHOT
```

路径优先于收盘：

```text
MFE / MAE
先向哪边走
是否先触及结构失效
趋势持续时间
最大同向空间
最大反向空间
```

先向下 1.2%、再反弹并收在原点附近，标 `FORWARD_DOWN`，不能标震荡。

历史若只有 3 分钟 K 线：

```text
INTRABAR_TIMING_NOT_HISTORICALLY_VALIDATED
```

只能证明「每 15 秒重复审计同一份 3 分钟事实」，不能证明盘中 15 秒到达能力。

---

## 4. JQ1 四个证据域

不合总分。每域输出 `side / status / supporting / contradicting / hard_veto / facts`。

| 域 | 负责 |
|----|------|
| A 长周期压力 | 趋势背景，不单独开仓 |
| B 市场整体流 | 普涨普跌，L3 主证据 |
| C 市场结构 | L3→L4 |
| D 当前阶段 | FRESH / EXTENDED / PULLBACK / RELOAD |

证据矩阵（提示，不夺权）：

| 等级 | 要求 |
|------|------|
| L1 | 流无方向，结构冲突或中性，压力中性 |
| L2 | 一个主域持续偏向，其他未同步 |
| L3 | 市场流明确同向，核心池支持或 BTC 不强反向 |
| L4 | 压力、流、结构至少三类一致，结构未失效 |
| L5 | L4 持续且广泛同步并扩张；仍过阶段门 |

反证有降级权。硬否决（数据过期、BTC+核心池强反向、结构被收复、广度急转、回撤失效）→ `TRANSITION` + `suggested_action=NONE`。

---

## 5. JQ2A：只证明 L3 防守时机

本轮不问 L4/L5 会不会赚钱。只问：

> 当市场从震荡转入缓涨或缓跌时，J1 提交 L3 方向防守，是否稳定发生在第一笔真正有害的逆向 MR 之前？

四个时间点（每个 `market_episode_id`）：

```text
T_FLOW
T_L3_OBSERVED
T_L3_COMMITTED
T_FIRST_HARMFUL_COUNTER_MR
guard_lead_minutes = T_FIRST_HARMFUL_COUNTER_MR - T_L3_COMMITTED
```

Lead：`>0` 早；`=0` 同时；`<0` 晚；`MISS` 未到 L3。MISS 进入分母，不能从领先率里删掉。

有害逆向 MR 必须沿用原信号与原生退出：`HARMFUL / BENEFICIAL / MIXED / NOT_EVALUABLE`。`NOT_EVALUABLE` 不能记成零亏损。

统计单位是 episode，不是 15 秒快照。失败只做归因（FLOW_LATE / PERSISTENCE_LATE / …），禁止降 L3 门槛重跑。P0 是基线不是真值。动作表在 JQ2 只能叫 `ACTION_COUNTERFACTUAL_DESCRIPTION`。

裁定：两侧都提前且准确 → 才进 JQ3；只有一侧 → `SIDE_ASYMMETRIC`，不得整体接管。

JQ2B 只描述 L1–L5 可达性与「首次 L5 的 phase」。多数 L5 首次已是 EXTENDED，只证明 L5 能描述趋势，不能产生开仓权。

## 6. 晋级顺序

```text
JQ0 真值合同                 FROZEN
JQ0-AMENDMENT-1              PATH vs REGIME（不覆盖原JQ0，不改写JQ2A）
JQ1 证据矩阵
JQ2A L3 时机                  SEALED = L3 MODEL REJECTED
JQ2R L3 失败解剖             SEALED = EVIDENCE_HAS_NO_EARLY_INFORMATION
JQ2B 五级描述                DESCRIPTIVE ONLY
JQ3 动作价值                 HOLD
JQ5 只开放 L3 防守           DENIED
JQ 生产晋级                  ENDED
MR PREMISE VALIDITY PROGRAM  MP1 SHADOW
```

## 7. JQ2R：失败解剖（冻结，不调门槛）

结果：`analysis/market_judgment_jq2r_20260912/jq2r_result.json`  
封存：`tests/fixtures/market_judgment/jq2r_seal.json`

### A. 观察晚，不是提交晚

| | UP (n=330) | DOWN (n=303) |
|--|------------|--------------|
| 中位 observed lead | **-6 min** | **-9 min** |
| 中位 committed lead | **-9 min** | **-15 min** |
| observed 也晚 | 51.2% | 55.8% |
| observed 早、committed 晚 | 1.8% | 1.7% |
| 两侧都早 | 76 | 67 |
| observed 缺失 | 74 | 59 |

裁定：`EVIDENCE_HAS_NO_EARLY_INFORMATION`。迟滞几乎不是主因。禁止把 70 改成 65。

```text
已证明：当前可重建的 FLOW 证据没有稳定早期信息
尚未证明：Macro / Structure / Phase 永远没有早期信息
```

后三域 = `NOT_IN_JQ2A_REPLAY`，不能扩大成所有证据都无价值。这不影响 L3 否决，也不影响转向 MR 前提门。

### B. 第一笔有害 MR 时四域知道什么

截面 = `T_FIRST_HARMFUL_MR`，n=633。L3 级证据 **只计 FLOW ALIGNED**；BIASED 单列弱偏。

| 证据域 | 方向 | 是否有效 | 出现时间 | 是否反向 |
|-------|------|----------|----------|----------|
| Macro 压力 | UNKNOWN | 否 | — | — |
| 市场流 ALIGNED | 287/633 | 45.3% | 该截面 | 93 条反向 / 194 条同真值 |
| 市场流 仅 BIASED | 346/633 | 弱，非 L3 | 该截面 | 弱偏同真值 183 |
| 结构 | UNKNOWN | 否 | — | — |
| 阶段 | UNKNOWN | 否 | — | — |

压力 / 结构 / 阶段 = `NOT_IN_JQ2A_REPLAY`。

```text
无 ALIGNED 流 = 54.7%
组合级 L3 救不了这些第一笔错误仓
```

有弱偏几乎总是有，但弱偏不够当 L3，也解释不了早期有害 MR。

### C. 98 个 FALSE_DIRECTION 的第一错误来源

在 episode 窗内找 **第一次 committed 反方向 L3**，再归因。可重建域：

```text
FLOW_WRONG = 98 / 98
```

不是 `STALE_CARRY_FORWARD`，不是 BTC / 核心池单独带偏。L3 的错误方向是流域先提交的。压力 / 结构 / 阶段未重建，不能据此宣布它们无辜。

### D. MIXED 为何约 102 分钟才释放

n=1050 误封 episode（相对 JQ2A 的 102 min 释放延迟）：

```text
正流（ALIGNED 或 BIASED 同侧）消失中位 = 96 min
observed 降级中位                     = 69 min
committed 降级中位                    = 72 min
迟滞本身增加                          = 3 min
stale_carry_forward                    = 0
```

粘滞来自证据自己占着，不是状态机把过期状态续命。取消迟滞几乎减不了 102 分钟，只会更早误封。

### 判断对象

JQ2R-B 已过门（无 ALIGNED ≥ 50%）：继续预测「全市场是否已进入 L3」救不了第一笔错误 MR。

JQ 生产晋级结束。判断对象改为：这笔 4H 反转的均值回归前提还在不在。见 `docs/MR_PREMISE_VALIDITY.md`。

```text
MR PREMISE VALIDITY PROGRAM = MP1
LIVE                       = DENIED
```

五级市场状态仍保留。L3 不再假定为唯一 MR 防守来源。不进入 JQ3，不接 L4/L5，不恢复高杠杆。

代码：`engine/market_judgment_shadow/`
测试：`tests/test_jq2_l3_timing.py`、`tests/test_jq2r_decompose.py`
冻结件：`tests/fixtures/market_judgment/jq2_preregistration.json`
JQ0 修订：`tests/fixtures/market_judgment/jq0_amendment_1.json`
J1 快照不含未来窗真值。现网交易权仍是 P0。
