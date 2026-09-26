# 组合级引擎选择冻结基线（PortfolioRegime）

状态：正式冻结  
日期：2026-08-23  
前置：[ORTHOGONAL_STATE_BASELINE_20260822.md](ORTHOGONAL_STATE_BASELINE_20260822.md)、[ORTHOGONAL_STATE_P1P2_20260822.md](ORTHOGONAL_STATE_P1P2_20260822.md)  
范围：在四层正交状态与执行层之间，增加组合级唯一引擎决策；修订 Router 职责边界。

---

## 一、产品边界修正（定调）

四层正交状态（CoinTrend、MarketBreadth、BTCShock、PositionDirective）**继续保留**。

修订点：

> **「选择趋势引擎还是 MR 引擎」必须提升到组合级，全组合只判断一次；单币只能决定自己是否具备交易资格，不得自行选择引擎。**

当前实盘缺口（待本基线落地后消除）：

- RegimeRouter 逐币输出 `STRONG_UP` / `TRANSITION` / `RANGE`，导致 23 币引擎权限分裂；
- MarketBreadth 为全局状态，但被当作逐币 permission 的软叠加输入，而非组合级引擎主开关；
- `MIXED` 若直接映射为「全组合 MR」，会把逐币抖动升级为全组合抖动。

---

## 二、三层派生（不是第五个正交状态）

```text
四层正交状态（事实层）
        ↓
PortfolioRegime（组合级判断结果）
        ↓
PortfolioEngine（最终执行权限：TREND | MR | NONE）
        ↓
单币 EligibilityFilter（标的过滤，非引擎选择）
```

### PortfolioRegime（组合级，全局唯一）

```text
TREND_UP
TREND_DOWN
RANGE
TRANSITION
UNKNOWN
```

可选元数据：`confirmation_source` = `SLOW` | `FAST`；`confirmation_phase` 沿用正交快/慢路径语义。

### PortfolioEngine（组合级，全局唯一）

```text
TREND   — 全组合只允许趋势引擎产生新开仓
MR      — 全组合只允许 4H MR 触边产生新开仓
NONE    — 全组合禁止两个引擎新开
```

映射关系（概念）：

| PortfolioRegime | PortfolioEngine（典型） |
|-----------------|-------------------------|
| TREND_UP / TREND_DOWN | TREND |
| RANGE | MR |
| TRANSITION / UNKNOWN | NONE |

---

## 三、MarketBreadth 不能直接选择引擎

`RISK_ON` / `RISK_OFF` / `MIXED` 表达的是**市场方向与情绪共振**，不完全等于趋势或震荡：

| 现象 | 说明 |
|------|------|
| RISK_ON | 可能是普遍反弹，不一定形成可交易趋势 |
| MIXED | 可能是板块轮动，不一定是震荡 |
| 少数强趋势 + 多数横盘 | 仍可能得到 MIXED |
| MIXED → 立即全 MR | MR 可能逆向抄入正在独立趋势中的币 |

因此：**Breadth 是 PortfolioRegimeClassifier 的重要输入，不是单独的引擎选择器。**

组合级派生决策 `PortfolioRegimeClassifier` 置于四层状态之上（派生层，非第五正交状态）。

---

## 四、MIXED 进入 RANGE / MR 的确认条件（全部满足）

全组合进入 MR **不得**仅因 `Breadth=MIXED`。至少同时确认：

1. MarketBreadth **持续**为 MIXED（达到 RANGE 确认时长要求）；
2. 24 币**没有**持续的同向扩散；
3. 大部分 CoinTrend 为 NONE，或趋势参与度明显不足；
4. 市场波动**未**处于快速扩张；
5. BTCShock = NORMAL；
6. 当前**不在** FAST_TRANSITION；
7. RANGE 状态持续达到确认要求。

```text
MIXED + 全组合缺乏趋势 + 无冲击 + 持续确认
  → PortfolioRegime = RANGE
  → PortfolioEngine = MR
```

反例（保持观望）：

```text
MIXED + 仍有明显趋势扩散或状态不稳定
  → PortfolioRegime = TRANSITION
  → PortfolioEngine = NONE
```

---

## 五、冻结后的组合级决策表

| 全市场证据 | PortfolioRegime | PortfolioEngine | 新开权限 |
|------------|-----------------|-----------------|----------|
| Breadth=RISK_ON，慢路径确认，组合趋势共识向上 | TREND_UP | TREND | 只允许趋势引擎找标的 |
| Breadth=RISK_OFF，慢路径确认，组合趋势共识向下 | TREND_DOWN | TREND | 只允许趋势引擎找标的 |
| 快路径确认向上 | TREND_UP（source=FAST） | TREND | 只允许 FAST_PROBE，等待 4H 后升级 NORMAL_TREND |
| 快路径确认向下 | TREND_DOWN（source=FAST） | TREND | 只允许 FAST_PROBE |
| Breadth=MIXED，多数 CoinTrend=NONE，持续无趋势（§四全满足） | RANGE | MR | 全组合只开放 4H MR 触边 |
| Breadth=MIXED，但仍有明显趋势扩散或状态不稳定 | TRANSITION | NONE | 全组合不新开 |
| Breadth 与 CoinTrend 组合共识冲突 | TRANSITION | NONE | 全组合不新开 |
| BTCShock 尚未完成确认 | TRANSITION | NONE | 两个引擎都不新开 |
| 任一核心数据 UNKNOWN | UNKNOWN | NONE | 全组合不新开 |

日亏熔断、KillSwitch 仍为系统级最高优先级，不并入 PortfolioRegime。

---

## 六、NONE 过桥（禁止引擎直切）

组合引擎**不得**直接切换：

```text
TREND ⇄ MR   （禁止）
```

必须经过：

```text
TREND → NONE → MR
MR    → NONE → TREND
```

快路径可缩短过桥时间，但逻辑不变，例如：

```text
MR / TREND_DOWN
  → FAST_TRANSITION（PortfolioEngine=NONE）
  → TREND_UP + FAST_PROBE
```

目的：防止趋势刚减弱 MR 立即抄底；防止震荡刚突破趋势引擎追假突破。

**实现要求：** `PortfolioRegimeClassifier` 维护上一有效 `PortfolioEngine` 与过桥计时/阶段；切换生效时刻写入 `effective_at`。

---

## 七、单币层：EligibilityFilter（标的过滤器）

全局 `PortfolioEngine` 确定后，单币**不得**再输出 `allowed_engine=TREND|MR`；只输出资格与系数。

### 当 PortfolioEngine = TREND

每币判断（示例维度）：

- CoinTrend 是否与组合方向一致；
- 是否允许逆市场独立趋势（若策略启用，须单独严格规则）；
- 4H 结构是否成立；
- 回踩 / omega / 短周期入场条件；
- FAST_PROBE 资格；
- 输出：`eligible`（ELIGIBLE / BLOCKED）、`allowed_direction`、`entry_mode`、`position_multiplier`、`block_reasons`。

全局 `TREND_UP` 时单币动作：

| 单币 CoinTrend | 动作 |
|----------------|------|
| UP | 正常进入趋势候选池 |
| NONE + FAST 确认 | 仅极小 FAST_PROBE |
| DOWN | 默认拒绝做多；独立做空须另设严格策略 |
| UNKNOWN | 禁止新开 |

### 当 PortfolioEngine = MR

全币仅进入 MR 候选池；逐币仍须满足：

- 4H 触边；
- omega；
- MR 反转阶梯；
- 数据完整；
- 无单币事件级趋势或异常波动。

> **「全组合同一引擎」≠「23 币同时下单」** — 只是新开权限统一，标的仍逐币过滤。

---

## 八、两级 Router 调用关系（冻结）

```mermaid
flowchart TD
    A["四层正交状态"] --> B["PortfolioRegimeClassifier"]
    B --> C["全局唯一 PortfolioEngine"]
    C --> D["单币 EligibilityFilter"]
    D --> E["统一开仓权限"]
    E --> F["趋势引擎 或 4H MR"]
```

### 第一级输出（组合级，快照内全局相同）

```text
portfolio_regime
portfolio_engine
portfolio_direction          # LONG | SHORT | NONE（与 TREND_UP/DOWN 对齐）
confirmation_source          # SLOW | FAST
confirmation_phase
effective_at
reason_codes[]
state_version
```

### 第二级输出（逐币）

```text
symbol
eligible                     # ELIGIBLE | BLOCKED
allowed_direction            # LONG | SHORT | NONE
entry_mode                   # NORMAL_TREND | FAST_PROBE | MR_EDGE | BLOCKED | ...
position_multiplier
block_reasons[]
```

### 不变量

> 同一份状态快照下，23 个币的 `portfolio_engine` **必须完全相同**；逐币结果只能是允许或拒绝，**不能**改成另一套引擎。

---

## 九、引擎切换只控制「新开仓」

组合从 TREND → NONE → MR 时：

| 规则 | 行为 |
|------|------|
| 切换时刻起 | 禁止趋势引擎**新增**开仓 |
| 已有趋势仓 | 仍由原趋势退出逻辑管理 |
| 禁止 | 把已有趋势仓交给 MR 阶梯 |
| MR 开放后 | 只管理**新产生**的 MR 仓 |
| 跨引擎 | 快速反转、保护止损、KillSwitch 仍可处理旧仓 |

允许暂时共存：**当前新开引擎 = MR**，组合内仍有未平的历史趋势仓 — 这是旧仓生命周期未结束，**不是**两套引擎并行新开。

---

## 十、对原冻结基线的修订（Router 职责）

| 原冻结内容 | 修订后 |
|------------|--------|
| Router 按全局状态 + 单币 CoinTrend 输出每币引擎 | **先**输出一个全组合唯一 `PortfolioEngine` |
| CoinTrend 参与决定该币用 TREND 还是 MR | CoinTrend 只决定该币在**当前**引擎下是否合格 |
| 每币 `allowed_engine` 可能不同 | 每币继承同一 `portfolio_engine` |
| MIXED 时部分币趋势、部分币观望 | RANGE 确认后全组合 MR；未确认则全组合 NONE |
| RegimeRouter 是引擎选择器 | 降级为单币 EligibilityFilter（或并入正交二级输出） |
| breadth 软叠加 | breadth 为 PortfolioRegime 重要输入，**非**单独选择器 |

四层正交状态**不推翻**；仅修订 Router / 执行门职责边界。

---

## 十一、与现有代码的映射（落地指引，非本阶段实现）

| 现有组件 | 修订后角色 |
|----------|------------|
| `engine/orthogonal/*` 四层 | 事实层，继续产出 CoinTrend / Breadth / Shock / Directive |
| **新增** `PortfolioRegimeClassifier` | 组合级 `PortfolioRegime` + `PortfolioEngine` + NONE 过桥 |
| `engine/regime_router.py` | 不再逐币决定 MR vs TREND；改为读取全局 `portfolio_engine` + 单币 eligibility |
| `engine/orthogonal/permission.py` | `combine_permission` 改为二级：先读全局引擎，再算逐币 eligible |
| `engine/live/agent.py` `_pre_open_checks` | fail-closed：`evt.engine_source` 必须匹配全局 `portfolio_engine` |
| Shadow | 新增 `portfolio_regime_shadow.jsonl`；`orthogonal_shadow.jsonl` 增加 `portfolio_engine` 字段 |

实施顺序建议：Shadow 对照 → ENFORCE 接入 → 替换逐币 RegimeRouter 引擎位。

**2026-08-23 落地：** `engine/orthogonal/portfolio_regime.py`（`PortfolioRegimeClassifier` + `EligibilityFilter` + NONE 过桥）；`runtime.py` 写入 `portfolio_regime_shadow.jsonl`；`V5_PORTFOLIO_REGIME_SHADOW` / `V5_PORTFOLIO_REGIME_ENFORCE`；`trader._mr_open_permitted` / `agent._advance_trend_continuation` 在 ENFORCE=1 时服从全局 `portfolio_engine`。

---

## 十二、冻结验收不变量（组合级增补）

在 [ORTHOGONAL_STATE_BASELINE §十](ORTHOGONAL_STATE_BASELINE_20260822.md) 基础上增加：

11. 同一 `state_version` 快照内，所有 symbol 的 `portfolio_engine` 必须一致。  
12. `PortfolioEngine` 从 TREND 到 MR（或反向）必须经过 `NONE` 过桥，不得单步直切。  
13. `Breadth=MIXED`  alone 不得产生 `PortfolioEngine=MR`。  
14. 单币 `eligible` 输出不得包含与全局 `portfolio_engine` 矛盾的引擎字段。  
15. 引擎切换不得改变已有仓位的引擎归属与退出链。  
16. `PortfolioRegimeClassifier` 每次输出必须带 `reason_codes` 与 `state_version`，可追溯到四层事实输入。

---

## 十三、最终结论（冻结表述）

准确实现不是：

> MarketBreadth 直接切换全部引擎。

而是：

> **MarketBreadth + 24 币 CoinTrend 分布 + 快慢确认**，共同生成唯一的 `PortfolioRegime`；`PortfolioRegime` 全局只选择一次 TREND、MR 或 NONE；单币只负责找标的，**永远无权另选引擎**。

下一版代码：`PortfolioRegimeClassifier` 正式插入四层正交状态与 Router / live_gate 之间。
