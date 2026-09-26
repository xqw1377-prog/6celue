> HTF **triple-engine** baseline (not this file): see TRIPLE_README.md, latest_triple.json, 	riple_engine_20260822.json. This README and latest.json remain the strategy_chain archive.

# 24 币组合约束联回测归档

`strategy_chain` 在 live 约束下对 **24 USDT 永续** 做窗口回放（非单币 bt_v4）。

## 约束

| 项 | 值 |
|----|-----|
| 最大并发仓 | 7 (`V5_MAX_CONCURRENT_POSITIONS`) |
| 最大同向 | 4 (`V5_MAX_SAME_DIRECTION`) |
| Tier | SAB (`OPEN_ALLOW_TIERS`) |
| 资金费 | 8h / 0.01% (`V5_BACKTEST_FUNDING_*`) |
| 成本 | 各币 golden `cost_per_side`（约 4bps 量级） |
| Parity | `V5_STRATEGY_PARITY_MODE=1` |

## 最新一次（30 天）

- **文件**: `latest.json`（时间戳副本 `combined_portfolio_20260822_151727.json` 等为历史）
- **窗口**: 2026-07-23 → 2026-08-22 UTC（720h）
- **币数**: 24

| 指标 | 值 |
|------|-----|
| executed_opens | 6281 |
| rejected_opens | 6239 |
| close_events | 6546 |
| realized_pnl_usd_total | **-1320.12** |
| portfolio_gate MaxSameDirection | 2852 |
| portfolio_gate MaxTotalPositions | 2632 |

## 解读

- 组合闸门在工作：同向/总仓拒绝合计 **5484** 次。
- 30 天 MR 世界仍高频（6000+ 开仓）；**总 realized 为负**，说明要在 trend 链校准之外继续看 MR 频率与成本。
- `max_positions_open=0` 来自 `portfolio_mtm` 采样字段，待 strategy_chain 曲线采样修复后再信；gate 计数与成交数可用。
- 趋势链近 3 天对照见 `analysis/trend_chain_20260822/POSTFIX.md`（+15.3R / 每币 1 笔），与本 30 天 MR 主导联回测是不同切片。

## 复跑

```powershell
python scripts/validation/combined_portfolio_backtest.py `
  --hours 720 `
  --allow-tiers SAB `
  --out docs/baselines/combined_portfolio/latest.json
```
