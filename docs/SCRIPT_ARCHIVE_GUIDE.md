# 根目录脚本归档（已完成）

2026-06-08 已将 **196 个** 根目录实验/诊断脚本迁入 `scripts/lab/`。

## 保留在根目录

| 文件 | 用途 |
|------|------|
| `main_v5.py` | 实盘入口 |
| `run_v5.py` | 回测入口 |
| `run_v5_dc.py` | DC 回测 |
| `fetch_coin_data.py` | K 线同步 |
| `run_24_dc_baseline_gate.py` | 24 币 baseline |
| `sitecustomize.py` | Python 启动钩子 |
| `optimize_24coins_last30d.py` | **shim** → `scripts/optimize_24coins_last30d.py` |
| `optimize_per_coin_v5_table.py` | **shim** → `scripts/optimize_per_coin_v5_table.py` |

## 运维脚本位置

- `scripts/compare_live_vs_offline_last24h.py` — 每日 strict parity 对齐
- `scripts/run_consistency_acceptance.py` — 一致性验收
- `scripts/optimize_24coins_last30d.py` — 策略链 30d 优化（`run_coin_optimize_30d.py` 调用）
- `scripts/optimize_per_coin_v5_table.py` — 被 `scripts/optimize_8coin_2y_native.py` 等 import

## 已弃用入口

- `trade_v5.py` — 已废弃，禁止作为实盘/验证入口
- `start_trading_chain_15coins.ps1` — 已废弃，正式实盘入口仅保留 `scripts/start_live14.ps1`
- `start_trading_watchdog.ps1` — 已废弃

## 实验脚本

见 `scripts/lab/README.md`。

## 再次归档

```powershell
python scripts/archive_root_to_lab.py
```

（已迁移文件不会重复移动。）
