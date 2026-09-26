# SPES v6 Capital Layer（冻结版）

> 状态：冻结  
> 落地：影子 + 灰度 enforce  
> 日期：2026-08-21

## 定调

这不是选币，也不是方向判断。

```
Strategy Layer  → 做什么（谁有发言权、开哪边）
Capital Layer   → 用多少效率（保证金拓扑 + 动态杠杆）
Execution Layer → 怎么成交
```

收益放大只来自 **资本效率**，不来自放开 Reserve、不加仓位数、不抬单仓保证金上限。

## Capital Topology（硬约束，禁止改）

```
Wallet 100%
  Reserve 50%
  Active  50%

Active 最多 7 仓
单仓保证金 ≤ Wallet × 7%   （≈ Active / 7）
```

| 约束 | 值 | Env |
|------|-----|-----|
| Reserve | 50% | `V5_CAPITAL_RESERVE_PCT` |
| Active | 50% | `V5_CAPITAL_ACTIVE_PCT` |
| 最大仓位 | 7 | `V5_MAX_CONCURRENT_POSITIONS` / `V5_CAPITAL_MAX_POSITIONS` |
| 单仓保证金帽 | 7% wallet | `V5_CAPITAL_MAX_MARGIN_PCT` |
| 杠杆硬帽 | 50x | `V5_LEVERAGE_MAX` |

## Market Opportunity Score（0–100）

资金层只问：**当前市场是否值得提高资本效率？**

| 因子 | 权重 | 来源 |
|------|------|------|
| BTC 趋势强度 | 30% | BTC EMA 结构 / bias |
| 市场广度 | 30% | `BreadthManager.up_ratio` |
| 趋势稳定性 | 20% | Regime 连续 STRONG_* |
| 波动扩张 | 20% | `vol_ratio` |

档位 → 目标杠杆：

| Score | 模式 | 杠杆 |
|------:|------|------|
| 0–30 | DEFENSE | 10–15x（默认 12） |
| 30–60 | NORMAL | 15–20x（默认 18） |
| 60–80 | ATTACK | 20–30x（默认 28） |
| 80+ | EXTREME | 35–50x（默认 45，硬帽 50） |

闸门：

- `RANGE` / `TRANSITION`：分数封顶，不得进 EXTREME
- 仅 `STRONG_*` + 顺势引擎世界可吃 ATTACK/EXTREME
- 开仓杠杆再经 **真实止损距离** 安全下调：`safe_lev ≈ 0.6 / (stop_distance/entry)`

## 开仓 sizing（enforce 时）

```
# 每一笔（跟踪当前钱包，禁止固定 U 金额）：
margin_cap = min(wallet×7%, Active剩余, available×0.98)
notional   = margin_cap × target_leverage
qty        = notional / entry
```

单仓保证金随钱包涨跌按 7% / Active÷7 重算。不要用 200–400U 这类按某时点钱包拍出来的固定带。

## 两态

- **防守**：Reserve/Active 不动，杠杆低档  
- **攻击**：拓扑不动，只升杠杆  

## 开关

| Env | 含义 |
|-----|------|
| `V5_CAPITAL_LAYER_SHADOW=1` | 写 `capital_opportunity_shadow.jsonl` |
| `V5_CAPITAL_LAYER_ENFORCE=1` | 动态杠杆 + 保证金拓扑 sizing |

与 Router 解耦：`V5_REGIME_ROUTER_*` 管权限；本层只管效率。

## 代码

| 文件 | 角色 |
|------|------|
| `engine/capital_opportunity.py` | Score + 杠杆带 + margin 预算 |
| `engine/live/agent.py` | 开仓杠杆 / sizing 接线 |
| `docs/spes_v6_capital_layer.md` | 本冻结文档 |
