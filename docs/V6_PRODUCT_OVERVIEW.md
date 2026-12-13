# V6 产品文档（Code-Aligned Overview）

> **产品叙事请先读 [`STRATEGY_LIVE_20261030.md`](STRATEGY_LIVE_20261030.md)**。
> [`PRODUCT_SYSTEM.md`](PRODUCT_SYSTEM.md) 是 2026-09-12 结构稿，数字以 10-30 稿为准。
> 本文件只对齐工程分层、parity 与状态产物，不再承担产品总入口。

## 1. 产品定义

V6 的产品定位（从代码视角落地）是：

- Multi-Agent Strategy Factory：24 个固定币种 = 24 个独立策略/Agent（按 symbol 拆分状态、信号、持仓与绩效统计）。
- Deterministic Execution Engine：同一份输入（录制的 K 线）在离线回放中应复现同一决策结果（Strict Parity）。
- Survival Layer：不参与策略决策，只保障“数据可信 + 交易通道可用 + 状态可落盘 + 可回放”。

## 2. 分层职责（对齐 STRATEGY_CHAIN_CONTRACT）

- 策略链（Decision Truth）
  - 入口：engine/strategy_chain.py 的 run_strategy_chain（离线/回放）。
  - 核心引擎：engine/trader.py 的 V4LiveTrader（策略与持仓管理共享内核）。
- 交易链（Execution Only）
  - 入口：main_v5.py（当前是薄入口壳，真实实现已拆到 `engine/live/`）。
  - 真实实现：`engine/live/agent.py`、`engine/live/bootstrap.py`、`engine/live/orchestrator.py`、`engine/live/helpers.py`。
- 生存层（Survival Layer）
  - 位置：`engine/live/*` + `exchange/*` + state writer（`main_v5.py` 仅保留入口壳）。
  - 只做：行情健康、订单/仓位同步可靠性、熔断/降级、状态写入可靠性、观测与告警。

## 3. 输入与可回放（Strict Parity 基础）

- Live 输入：Binance **3 分钟 K 线**。现行 `start_live14` 为 REST 轮询（`V5_LIVE_FEED_MODE=rest`、`V5_DISABLE_WS=1`、`V5_REST_KLINE_POLL_SEC=10`），不是 WS 为主。
- 输入录制（默认开启，观测用途，不阻塞交易）：
  - 实现位置：[agent.py:_record_live_feed_bar](file:///c:/Users/xqw13/6celue_v5/engine/live/agent.py#L1741-L1752)
  - 输出目录：`outputs/live_input_recording/<UTC_DATE>/<SYMBOL>.jsonl`
  - 开关：`V5_LIVE_INPUT_RECORDING=0` 可关闭；`V5_LIVE_INPUT_RECORDING_DIR` 可改目录。

## 4. 关键运行态产物（验收与诊断真相源）

- 状态目录：默认 `state_live/`（由 `V5_STATE_DIR` 控制；见 [start_live14.ps1](file:///c:/Users/xqw13/6celue_v5/scripts/start_live14.ps1)）
- 核心文件：
  - `state.json`：split_v1 的热状态快照与各 agent 指标。
  - `trades.jsonl` / `signals.jsonl` / `execution_events.jsonl`：append-only 审计 sidecar。
  - `run_env.json`：启动时环境变量快照（用于 parity 与复现）。
  - `open_allow_symbols.json`：baseline allowlist（决定“上架可开仓”的币；加载实现见 [helpers.py:_load_open_allow_symbols](file:///c:/Users/xqw13/6celue_v5/engine/live/helpers.py#L186-L220)）。
  - `strategy_paths.json`：每币策略路径映射（若 `V5_ALLOW_STATE_STRATEGY_PATHS=1` 生效；加载实现见 [bootstrap.py:_load_strategy_paths](file:///c:/Users/xqw13/6celue_v5/engine/live/bootstrap.py#L20-L40)）。
  - `parameter_history.json`：逐币参数演化历史，用于 Parameter Drift Score。
  - `outputs/optimizer_drift/<run_id>/drift_report.json`：参数稳定性报告。
  - `outputs/survival_guard/<run_id>/survival_guard.json`：180d / 4y 生存门禁报告。
- 关键健康指标（用于判断“系统是否活着/是否有新 bar”）：
  - 每币 `bar_ts_ms` 是否持续推进（闭合 K 线是否进入策略链）。
  - `outputs/live_input_recording/` 是否按 3m 粒度持续追加。

## 5. 币池与策略配置（单一真源）

- 币池真源：engine/coin_registry.py（DEFAULT_SYMBOLS_ORDER）。
- Golden 策略：`config/strategies/<coin>02_golden.json`。
- Live 启动 symbols：`start_live14.ps1` 在启动时动态调用 `engine.coin_registry.default_symbols_usdt(only_with_config=True)`。
- 当前 live 运行规则：24 币进入监控 universe，但可开仓范围仍受 `open_allow_symbols.json`、`BTC_MASTER_ONLY`、`V5_ALLOW_BTC_TRADING` 与运行时生存保护共同约束。`OPEN_ALLOW_TIERS` 与 BTC master 方向门控已收回策略链；交易链当前保留的是 rollout/survival 型保护，如 baseline allowlist、event_mode、组合仓位上限与日损熔断。[agent.py:_pre_open_checks](file:///c:/Users/xqw13/6celue_v5/engine/live/agent.py#L2321-L2427)
- 当前运行态口径：`start_live14` 会从环境剥离 `BTC_MASTER_ONLY` 且不回写。`V5_ALLOW_BTC_TRADING=0`：BTC 仍在监控 universe，只观察、不开仓。

## 6. Parity 验收入口（文档与代码的连接点）

- 产品放行制度：docs/STRICT_PARITY_RELEASE_STANDARD.md
- 分层契约与录制规范：docs/STRATEGY_CHAIN_CONTRACT.md
- 关键脚本：
  - scripts/compare_live_vs_offline_last24h.py
  - scripts/run_consistency_acceptance.py

建议的最小验收闭环（不跑大回测也可做）：

- 录制窗口完整（每币每 3 分钟至少 1 行 jsonl，无空洞）。
- 离线回放 strict acceptance 通过（匹配数/未匹配数/结果不一致均为 0）。

## 7. 参数进化门禁（Adaptive Guardrails）

- 30d 优化负责适应当前市场，但不直接等于可上链。
- 新参数写入 `parameter_history.json`，并计算 Parameter Drift Score。
- 若某币参数在最近多次优化中出现高频反向跳变、跨度异常或综合漂移分数过高，则标记为 `UNSTABLE_AGENT`。
- 新参数还必须通过：
  - 180d 中期验证：避免只适配最近少量行情。
  - 4y 生存验证：只检查“是否能活”，不再用长期收益最大化做择优。
- 只有同时满足 `Strict Parity + Drift Guard + Survival Guard`，参数才允许同步进交易池。


