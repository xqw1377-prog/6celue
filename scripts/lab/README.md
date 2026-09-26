# scripts/lab — 实验与一次性脚本

从仓库根目录迁入的历史优化、搜索、诊断脚本。**非 CI / 非日检 / 非实盘入口**。

## 仍在根目录的正式入口

| 文件 | 用途 |
|------|------|
| `main_v5.py` | 实盘 |
| `run_v5.py` | 回测 |
| `run_v5_dc.py` | Decision Chain 回测 |
| `fetch_coin_data.py` | K 线同步 |
| `run_24_dc_baseline_gate.py` | 24 币 DC baseline |

## 在 `scripts/` 的运维优化器

| 文件 | 用途 |
|------|------|
| `scripts/optimize_24coins_last30d.py` | 30d 逐币优化（策略链） |
| `scripts/optimize_per_coin_v5_table.py` | 逐币 v5 表优化（被多脚本 import） |

根目录保留 **同名 shim**（`python optimize_24coins_last30d.py` 仍可用）。

## 已弃用入口

- `trade_v5.py` — 已废弃，禁止作为运行入口
- `start_trading_chain_15coins.ps1` — 已废弃
- `start_trading_watchdog.ps1` — 已废弃

## 运行 lab 脚本

```powershell
cd C:\Users\xqw13\6celue_v5
python scripts/lab/search_all.py
```

多数脚本顶部有 `sys.path.insert(0, ROOT)`；若报 import 错误，从仓库根目录执行。
