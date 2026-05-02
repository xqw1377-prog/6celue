## Hermes 固定字段映射（state_live）

Hermes 只需要按以下固定字段读取即可，不需要推断：

### state_live/run_env.json

- exchange: 交易所标识（当前固定为 binance）
- testnet: 是否 testnet
- margin_mode: 保证金模式（当前固定为 isolated）
- fee_rate: 每边手续费率（小数）
- slippage: 每边滑点假设（小数）
- catalog_id: 策略包/目录标识（StrategyPack.pack_id）
- param_hash: 本次运行参数哈希（由 symbols + strategy_paths + 各策略文件内容哈希综合得到）
- last_opt: 参数最后更新时间（epoch seconds，来自本次运行实际加载的策略文件 mtime 的 max）
- runtime_version: 运行版本（StrategyPack.git_sha）
- symbols: 本次启动的交易对列表

### state_live/state.json

- exchange: 同 run_env.exchange
- fee_rate: 同 run_env.fee_rate
- slippage: 同 run_env.slippage
- margin_mode: 同 run_env.margin_mode
- catalog_id: 同 run_env.catalog_id
- param_hash: 同 run_env.param_hash
- last_opt: 同 run_env.last_opt
- runtime_version: 同 run_env.runtime_version
