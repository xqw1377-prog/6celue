# 配置优先级

实盘与回测运行时，同一参数可能来自多处。解析逻辑集中在 `engine/config_resolver.py`。

## 优先级（高 → 低）

| 层级 | 来源 | 说明 |
|------|------|------|
| 1 | **CLI 参数** | `main_v5.py --leverage`、`--max-notional-usd`、`--risk-usd` |
| 2 | **环境变量** | `.env` / 进程 env，如 `LEVERAGE`、`MAX_NOTIONAL_USD_PER_TRADE` |
| 3 | **strategy_pack.json** | `state_live/strategy_pack.json` 或策略链产物 |
| 4 | **global_config.json** | `config/global_config.json` |
| 5 | **代码默认值** | `engine/config_resolver.py` 内建 default |

## 典型字段

| 字段 | env 键 | global_config 路径 | strategy_pack 字段 |
|------|--------|-------------------|---------------------|
| 杠杆 | `LEVERAGE` | `leverage.default_leverage` | `default_leverage` |
| 单笔名义上限 | `MAX_NOTIONAL_USD_PER_TRADE` | `margin.max_notional_usd` | `max_notional_usd_per_trade` |
| 单笔风险 USD | `RISK_USD_PER_TRADE` | `margin.risk_usd_per_trade` | — |
| GRM 开关 | `V5_ENABLE_GRM` | — | `enable_grm` |
| GRM 槽位 | `V5_GRM_TOTAL_SLOTS` | — | —（由并发上限/币数推导） |
| 档位准入 | `OPEN_ALLOW_TIERS` | — | `allow_tiers` |
| S/A 档 Ω | `SIGNAL_TIER_S_OMEGA` / `SIGNAL_TIER_A_OMEGA` | — | `signal_tier_s_omega` / `signal_tier_a_omega` |

## GRM 启用时

- `MAX_NOTIONAL_USD_PER_TRADE` 强制为 `0`（动态仓位由 GRM 分配）
- `LIVE_GRM_LEVERAGE_CAP` 默认 50，可通过 env 覆盖

## 代码入口

```python
from engine.config_resolver import load_global_config, resolve_live_runtime, apply_live_runtime

bootstrap = resolve_live_runtime(
    cli_leverage=leverage,
    cli_max_notional_usd=max_notional_usd,
    cli_risk_usd=risk_usd,
    strategy_pack=strategy_pack,
    symbols=symbols,
)
apply_live_runtime(bootstrap)
```

## 相关模块

- 币种列表：`engine/coin_registry.py`
- 策略包结构：`engine/strategy_pack.py`
- 运行 env 快照：`engine/run_env_snapshot.py`
