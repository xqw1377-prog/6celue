# MR PREMISE VALIDITY PROGRAM

```text
NAME                         = MR PREMISE VALIDITY PROGRAM
STEP                         = CLOSED
STATUS                       = CLOSED

MP0  真值合同            = PASS
MP1  PIT证据重建         = PASS
MP1-C 真实corpus         = PASS
MP1R 真实诊断            = COMPLETE

EARLY PREMISE INFORMATION = NO-EVIDENCE
MP EARLY PREMISE GATE     = NO-EVIDENCE / CLOSED
MP2                       = STOP
CONTINUE MP2              = FORBIDDEN
MR PRE-ORDER GATE          = DO NOT CONNECT

JQ L3                    = REJECTED
P0 PRODUCTION AUTHORITY  = RETAINED
MP/JQ ENTRY AUTHORITY     = NONE
LIVE                     = DENIED
PID 54060                = UNCHANGED BY MP1R
```

两层不得混写。本轮能够成立的结论只有：MP/JQ 本次研究改动没有进入实盘 import / 下单路径，因此本轮 MP 落地没有新增交易权限。

```text
MP DIFF AUDITED SAFE
≠
CURRENT LIVE WORKTREE FULLY AUDITED

MP/JQ SHADOW ISOLATION = VERIFIED
FULL LIVE TREE          = OUT-OF-SCOPE FOR THIS AUDIT
```

运行记录（PID `54060`）：`state_live/audit_mp_shadow_isolation_20260912.md`

## 收口裁定

这不是「没找到好阈值」，而是：

> 基于当前冻结的五类 PIT premise evidence，在第一笔 native MR 核信号产生时，没有足够稳定、足够早的证据支持生产阻断门。

主标签是 `PREMISE_BROKEN` vs `REVERSION_VALID`，不是简单赚/亏。

`t0` 附近有方向正确的弱信息（reclaim 更弱、boundary 更倾向迁移、市场更同向），效应量约 `0.17–0.25`，分布大量重叠，没有任何字段达到预注册 `|δ| ≥ 0.33`。

```text
我们知道飞刀平均「看起来稍微更差」，但不知道这一笔到底是不是飞刀。
弱均值差异 ≠ 生产权限
if reclaim_fraction < x: block trade   = FORBIDDEN
```

禁止扩大成：

```text
MR 没有价值
MR 策略无效
市场无法判断飞刀
Macro / Structure / Phase 都无效
以后永远不可能识别
```

失败的假设是：「错误 MR 在第一笔核信号出现前应该已经长得明显不同」。当前证据空间里，这个假设不成立。因此 **MP2 = STOP，不是 HOLD 再优化**。继续堆 score / 权重 / 模型 / cutoff，是在高度重叠的样本里制造虚假确定性。

关闭状态由 `mp_close_seal.json` 钉死：改 `mp_program.json` 的 status、把 `mp2` 改成 GO、删掉 `continue_mp2`，或重跑 MP1R，都会被加载器拒绝。不能改名复活。

若以后还研究 MR，必须新开合同（例如 `MR POST-SIGNAL RESOLUTION`），问的是 `t0` 之后信息何时可分，以及 `Information Gain(t)` 是否覆盖 `Opportunity Cost(t)`。不得借 MP1R 继续 MP2。该新合同 = `NOT-STARTED`，需要重新预注册。

冻结件：`tests/fixtures/mr_premise/mp_close_seal.json`、`mp1r_seal.json``

> 不再问「全市场是否已经进入 L3」。每一笔 4H 反转下单前，只问：这笔触边是否仍具备向均值回归的条件。

## 已证明 / 尚未证明

```text
已证明：
当前可重建的 FLOW 证据没有稳定早期信息

尚未证明：
Macro / Structure / Phase 永远没有早期信息
```

后三域在 JQ2A 时间线中是 `NOT_IN_JQ2A_REPLAY`，不能扩大成所有证据都无价值。这不影响 `L3 MODEL REJECTED`，也不影响转向本程序。

## 输出

Shadow 状态，不是开仓方向：

```text
mr_premise_status = VALID | WEAK | BROKEN | UNKNOWN
```

| 前提状态 | 含义 | 候选动作（未授权） |
|---------|------|-------------------|
| VALID | 具备均值回归条件 | 保留原 MR |
| WEAK | 仍可反转，环境不利 | 抬 Ω、降低风险 |
| BROKEN | 正在重新定价，不是正常触边 | 禁止本笔 MR |
| UNKNOWN | 数据或结构不足 | fail-closed |

## MP0 真值

评价单位：

```text
symbol_premise_episode     同一币、同一方向、同一4H边缘过程
portfolio_premise_burst    同一时间段多个币同步触边
```

每个 episode 只取 **第一笔** 满足旧 MR 核条件的信号。后续重复信号记录，不扩大样本量。禁止用 707005 条原始信号当统计单位。

冻结：

```text
回归目标 = 信号当时的 4H 中轨（高低点中点）
失效位   = 冻结的触边 ± 1.0 ATR
评价窗   = 4 小时
```

路径标签：

```text
REVERSION_VALID  先到回归目标，再触及失效
PREMISE_BROKEN   先触及失效，或沿边扩张从未回到中轨
MIXED            两边都明显，顺序不稳定
NOT_EVALUABLE    数据、目标或失效位不足
```

必须并列：

```text
premise_path_outcome
native_strategy_outcome
```

退出梯子把亏损做成盈利，不能把最初错误的交易前提改成有效。

做多 / 做空独立。LONG 与 SHORT 不得合并过门。

## MP1 PIT 证据包

不是分类器、不是分数、不是门。每个 episode 在 `t0 = first_native_mr_signal` 重建五域可见证据。

```text
t_touch = 该 4H 边缘过程第一次进入触边
t0      = 第一笔 native MR 核信号
t_eval  = t0 + 4h

evidence  <= t0
outcome   >  t0
二者物理隔离：build_evidence 不能生成 outcome
```

收复只看 `t_touch → t0`，禁止把 t0 之后有没有收回当成证据。

五域保存原始连续量 + 描述状态，不压成强/弱，不打总分。描述标签不是门。

`portfolio_premise_burst` 的 ≥2 只是事件索引，不是 premise 失效阈值。

MP1 PASS（工程合同，不是上线）：

```text
1. episode reconstruction deterministic
2. all evidence strictly PIT-safe
3. five domains materially reconstructed
4. LONG/SHORT symmetry verified
5. missingness explicit（缺数据不是 0）
6. outcome generation isolated from evidence
7. corpus can be reproduced from frozen inputs
```

MP1 不回答「有没有早期前提信息」。那是 **MP1R**。

```text
MP1  →  MP1R separation / earliness / stability
有信息 → MP2 A/B/C
无信息 → MR PREMISE GATING = NO-EVIDENCE STOP
```

本轮已做：真实 707k 宇宙回放（MP1-C 已封存）、MP1R 三层诊断（已封存）。MP2 门与 MR 下单前接入按合同 STOP，不实现。

## MP1R

问题：第一笔 native MR 核信号 `t0` 时，五域 PIT 证据能否区分 `PREMISE_BROKEN` 与 `REVERSION_VALID`。

```text
PRIMARY N                 = 15,986 BROKEN / 18,689 VALID
BOUNDARY MOTION           = WEAK
PRE-SIGNAL RECLAIM         = WEAK
LOCAL STRUCTURE           = NO STABLE SEPARATION
MARKET SYNCHRONY          = WEAK
RELATIVE STRENGTH         = NO STABLE SEPARATION

STRONGEST CLIFFS δ
  reclaim_fraction         = -0.25  SMALL
  signed_market_ret_60m   = -0.19  SMALL
  mid_move_60m_atr         = -0.17  SMALL
REPEATABLE (|δ|>=0.33)    = NONE
IQR OVERLAP               = HIGH

EARLINESS
  t0-60m / t0-30m         = all NEGLIGIBLE
  t0-15m                  = only signed_market_ret_60m SMALL
  t0                      = several SMALL, none MEDIUM

EARLY PREMISE INFORMATION   = NO-EVIDENCE
MP2                       = STOP
```

这是成功的失败答案：历史上在第一笔 MR 信号时，没有足够信息让系统可靠地区分飞刀。禁止据此造门。

代码：`engine/mr_premise_shadow/`（含 `mp1_diagnose.py`）
测试：`tests/test_mp0_truth.py`、`tests/test_mp1_evidence.py`、`tests/test_mp1c_contracts.py`、`tests/test_mp1r_diagnose.py`
冻结件：`tests/fixtures/mr_premise/mp0_preregistration.json`、`mp1_preregistration.json`、`mp1c_seal.json`、`mp1r_seal.json`、`mp_close_seal.json`
现网交易权仍是 P0。程序已 CLOSED。`MP2 = STOP / FORBIDDEN`，`MR PRE-ORDER = DO NOT CONNECT`。
