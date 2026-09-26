# SPES v6 Adaptive Strategy Router（冻结版）

> 状态：冻结  
> 落地阶段：三引擎闭环 — Router 选世界；MR / TREND 各管各的进出场  
> 日期：2026-08-22

## 定调

这不是「增加一个趋势策略」。

把错误链路：

```
信号生成 → 再用趋势过滤
```

改成：

```
市场状态 → 决定允许哪个交易世界存在
```

过滤器只能减少错误，不能创造正确方向。

## 三层

```
Market Intelligence Layer
        ↓
Strategy Router（权限矩阵）
        ↓
Execution Engine
```

命名：**Adaptive Strategy Router**（不要叫 Dual Engine 竞争）。

## 四态（禁止再扩展）

| Regime | MR | Trend |
|--------|----|-------|
| `RANGE` | ON | OFF |
| `STRONG_UP` | OFF | ON |
| `STRONG_DOWN` | OFF | ON |
| `TRANSITION` | OFF | OFF |

Router **先**决定谁有发言权；不是两个引擎产信号再选。

## 与现有代码

| 组件 | 角色 |
|------|------|
| `engine/regime_router.py` | **Engine 0**：唯一世界选择器。ENFORCE=1 时缺失决策 fail-closed |
| `engine/market_regime_engine.py` | `trend_strength = |EMA50-EMA200|/ATR` |
| `engine/trader.py` `V4LiveTrader` | **Engine 1**：4H 均值回归；只在 RANGE 开仓；只管理 MR 仓 |
| `engine/trend_continuation_engine.py` | **Engine 2**：IDLE→BREAKOUT→PULLBACK→CONTINUATION |
| `engine/live/agent.py` | 实盘：指标后先分类，再 MR / TREND；TREND 先走原生离场 |
| `engine/backtest.py` `bt_triple_engine` | 回测三引擎路径（`run_v5.py --triple-engine`） |

**Live 路径：** `main_v5.py` → `engine/live/agent.py` → Router + V4LiveTrader + TrendContinuationEngine。

**`strategy_chain` 旧 Dual Engine 只用于离线实验，不是实盘选择器，不要当 live selector 复活。**

## 开关

| Env | 含义 |
|-----|------|
| `V5_REGIME_ROUTER_SHADOW=1` | `regime_router_shadow.jsonl` + `trend_continuation_shadow.jsonl` |
| `V5_REGIME_ROUTER_ENFORCE=1` | 非 RANGE 禁止 MR **新开**（已有 MR 仓仍 `_manage_position`）。缺失决策 fail-closed |
| `V5_REGIME_ROUTER_TREND_OPENS=1` | CONTINUATION 可真下单（`engine_source=TREND`） |
| `V5_TREND_MIN_OMEGA` | TREND 最低 omega；缺失/非法 omega **禁止编造**，fail-closed |
| `V5_REGIME_CONSERVATIVE_ENFORCE` | 短窗离散 conservative 时禁一切新开 |

`scripts/start_live14.ps1` 冻结上述键；`cli.py` 在 dotenv 之后强制恢复，避免 `.env override=True` 把开关吃掉。

TRANSITION：两世界都不许新开。同一 symbol 最多一仓；MR 已持仓或 pending 将开时 TREND 不加仓。

## 趋势入场 / 离场

```
IDLE → BREAKOUT（只观察）→ PULLBACK → CONTINUATION（入场）→ cooldown
```

TREND 离场优先：穿回 EMA200（ATR buffer）、突破点丢失、或 max hold。然后才叠加 Ghost/Hermes。

## 回测

```
python run_v5.py --coin BTC --triple-engine --skip-sync
# 或 V5_BT_TRIPLE_ENGINE=1
```

默认 golden 路径仍是纯 MR，便于对照。
