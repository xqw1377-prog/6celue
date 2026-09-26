# 钱包对齐日账（Wallet Day Ledger）

## 真源

币安 USDT-M 当日钱包变化应对齐：

```
Δwallet ≈ Σ(income) = REALIZED_PNL + COMMISSION + FUNDING_FEE + TRANSFER + …
```

本地 `trades.jsonl`（含 HIST_SYNC）**不是**钱包真源；策略汇总只作对照。

## 产物

| 文件 | 说明 |
|------|------|
| `state_live/wallet_day_ledger.json` | 当日对账快照（看板读取） |
| `state_live/wallet_day_ledger.jsonl` | 历史摘要追加 |

## 刷新

1. **Heartbeat** 每 `WALLET_LEDGER_INTERVAL_S`（默认 300s）拉 `/fapi/v1/income` 写 ledger  
2. 手动：`python scripts/reconcile_wallet_daily.py`（可加 `--with-fills` 逐笔匹配）

## 看板口径

- **今日盈亏(钱包)** = `Σ(income)`  
- 副栏展示：已实现 / 手续费 / 资金费 / 快照Δ钱包 / 残差  
- `残差 ≈ 0` → 对齐✓  
- 按币表优先用交易所 `REALIZED_PNL`；下方另附策略本地净盈亏对照

## 本地 fee

V5 平仓会从 `userTrades.commission` 回填 `fee_usd`；缺 fee 的旧行由 backfill 补齐。
