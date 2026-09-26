# engine/live 模块结构

`main_v5.py` 已拆为薄入口，实盘逻辑位于本目录。

## 模块

| 文件 | 职责 | 约行数 |
|------|------|--------|
| `constants.py` | 环境常量、DEFAULT_SYMBOLS、ROOT | ~80 |
| `helpers.py` | 风控/parity/回填等工具函数 | ~580 |
| `bootstrap.py` | 策略路径、build_v5_trader、strategy_pack | ~120 |
| `agent.py` | V5TradingAgent、V5AgentState | ~4000 |
| `event_state.py` | 看板 event_state 执行 | ~300 |
| `orchestrator.py` | run_v5_trading_system 主循环 | ~1400 |
| `heartbeat.py` | 心跳、WS fallback、账户同步 | ~1300 |
| `cli.py` | argparse、main() | ~350 |

## 入口

```powershell
python main_v5.py --live
```

等价于 `engine.live.cli.main()`。

## 备份

完整旧版 monolith 保留在 `main_v5.py.bak`（仅本地，已在 .gitignore 可考虑加入）。

## 相关

- 配置优先级：`docs/CONFIG_PRECEDENCE.md`
- 币种注册表：`engine/coin_registry.py`
- 根目录脚本归档：`docs/SCRIPT_ARCHIVE_GUIDE.md`（根目录仅保留 10 个入口 + 2 个 shim）
- 实验脚本目录：`scripts/lab/`
