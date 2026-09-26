# 运行态对齐矩阵

Generated: 2026-06-09

## 1. 结论摘要

- 当前代码口径已经对齐到单一真源：
  - 币池真源：`engine/coin_registry.py`
  - live 启动脚本：`scripts/start_live14.ps1` 启动时动态解析币池
  - 产品文档：`docs/V6_PRODUCT_OVERVIEW.md`、`docs/24coin_manifest.md`
- 当前运行态已对齐到最新 launcher 口径：
  - `run_env.json.symbols` 与 registry 顺序一致
  - `open_allow_symbols.json` 为 23 币可开仓，不含 `BTCUSDT`
  - `strategy_paths.json` 保留 24 币路径映射，含 `BTCUSDT` master 路径
- 当前剩余尾差不在 symbols，而在 `run_env.json` 尚未覆盖 `V5_ALLOW_STATE_STRATEGY_PATHS` 这类白名单外 env 字段。

## 2. 真相源与当前状态

| 项目 | 真相源 | 当前状态 | 结论 |
|---|---|---|---|
| 监控 universe | `engine.coin_registry.default_symbols_usdt()` | 代码已改为由 `start_live14.ps1` 动态解析 | 代码已对齐 |
| 当前 live 实际 symbols | `state_live/run_env.json` + 当前进程命令行 | 已与 registry 顺序一致 | 运行态已对齐 |
| 可开仓 universe | `state_live/open_allow_symbols.json` | 当前 23 币，不含 `BTCUSDT` | 运行态清晰 |
| BTC 开仓权限 | `engine/live/agent.py::_pre_open_checks` + `BTC_MASTER_ONLY=1` + `V5_ALLOW_BTC_TRADING=0` | BTC 在监控池，但不能新开仓 | 代码/运行态一致 |
| state 策略映射 | `state_live/strategy_paths.json` + `V5_ALLOW_STATE_STRATEGY_PATHS=1` | 当前应启用 state 策略路径 | 代码/运行态一致 |
| run_env 白名单覆盖 | `engine/live/orchestrator.py` | 尚未写入 `V5_ALLOW_STATE_STRATEGY_PATHS` | 需要补 env 快照键 |

## 3. 关键证据

### 3.1 当前 live 进程

- 当前 live 口径应以 `run_env.json.symbols` + launcher 为准
- 当前目标顺序是 registry 顺序：

```text
HYPEUSDT ENAUSDT NEARUSDT TAOUSDT LINKUSDT AAVEUSDT DOGEUSDT ADAUSDT XMRUSDT SUIUSDT FETUSDT ORDIUSDT SOLUSDT ETHUSDT XRPUSDT LTCUSDT AVAXUSDT WLDUSDT BNBUSDT OPUSDT TIAUSDT RENDERUSDT BTCUSDT BCHUSDT
```

### 3.2 最新启动脚本

- `scripts/start_live14.ps1` 最新修改时间：`2026-06-09 00:21:26`
- 当前逻辑：
  - 设置 `BTC_MASTER_ONLY=1`
  - 设置 `V5_ALLOW_BTC_TRADING=0`
  - 设置 `V5_ALLOW_STATE_STRATEGY_PATHS=1`
  - 启动时动态调用 `engine.coin_registry.default_symbols_usdt(only_with_config=True)`

### 3.3 run_env 快照

- 当前记录的 `symbols` 应与 registry 顺序一致
- 关键门控字段与当前脚本一致：
  - `BTC_MASTER_ONLY = "1"`
  - `V5_ALLOW_BTC_TRADING = "0"`
  - `OPEN_ALLOW_TIERS = "SAB"`
- 当前已知缺口：
  - `V5_ALLOW_STATE_STRATEGY_PATHS = "1"` 已由 launcher 设置，但若未进入 run_env 白名单则不会被快照写出

结论：`run_env.json` 的核心门控已对齐，剩余差异是 env 快照覆盖范围。

### 3.4 open_allow_symbols

- 文件：`state_live/open_allow_symbols.json`
- 当前规则摘要：
  - `top_n = 24`
  - `pool_size = 23`
- 当前 symbols 共 23 个，不包含 `BTCUSDT`

结论：当前系统处于 24 币监控 + 23 币可开仓 模式。

### 3.5 strategy_paths

- 文件：`state_live/strategy_paths.json`
- 当前包含 24 币路径映射，含 `BTCUSDT`
- 代码加载条件：
  - `engine/live/bootstrap.py::_load_strategy_paths`
  - 需 `V5_ALLOW_STATE_STRATEGY_PATHS=1`

结论：当前 live 应按 state 路径映射加载策略，而不是退回全部 golden。

## 4. 代码锚点

- 币池真源：[coin_registry.py](file:///c:/Users/xqw13/6celue_v5/engine/coin_registry.py)
- live launcher：[start_live14.ps1](file:///c:/Users/xqw13/6celue_v5/scripts/start_live14.ps1)
- BTC / allowlist 开仓前门控：[agent.py:_pre_open_checks](file:///c:/Users/xqw13/6celue_v5/engine/live/agent.py#L2318-L2340)
- allowlist 加载：[helpers.py:_load_open_allow_symbols](file:///c:/Users/xqw13/6celue_v5/engine/live/helpers.py#L186-L220)
- strategy paths 加载：[bootstrap.py:_load_strategy_paths](file:///c:/Users/xqw13/6celue_v5/engine/live/bootstrap.py#L20-L40)
- live 输入录制：[agent.py:_record_live_feed_bar](file:///c:/Users/xqw13/6celue_v5/engine/live/agent.py#L1741-L1752)

## 5. 当前建议

- 运行态口径已收口为：24 币监控 + 23 币可开仓 + BTC 只做 master
- 继续对齐的重点应转到：
  - `run_env.json` 白名单键覆盖
  - `coin_optimize_30d/latest.json` 与最新 23 币优化产物同步
  - docs 与 split_v1 状态结构完全一致

## 6. 重启后的验收点

- `run_env.json.symbols` 应改为 registry 顺序：
  - `HYPE, ENA, NEAR, TAO, LINK, AAVE, DOGE, ADA, XMR, SUI, FET, ORDI, SOL, ETH, XRP, LTC, AVAX, WLD, BNB, OP, TIA, RENDER, BTC, BCH`
- `run_env.json` 中以下字段应保持：
  - `BTC_MASTER_ONLY = "1"`
  - `V5_ALLOW_BTC_TRADING = "0"`
  - `OPEN_ALLOW_TIERS = "SAB"`
  - `V5_ALLOW_STATE_STRATEGY_PATHS = "1"`
- `open_allow_symbols.json` 仍应维持 23 币，不含 BTC
- `strategy_paths.json` 应继续包含 24 币路径映射，含 `BTCUSDT`
