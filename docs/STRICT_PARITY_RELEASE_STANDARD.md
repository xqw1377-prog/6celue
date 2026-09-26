# STRICT PARITY 上线放行标准（真实交易 = 回放）

本文件把“真实交易 = 回放”从口头要求，固化为**唯一可执行、可审计、不可歪的放行制度**。

## 0. 结论

可以做到。

仓库当前已经具备实现 strict parity 的必要基础能力：
- Live 真相源：`STATE_DIR/state.json` + `STATE_DIR/trades.jsonl` + `STATE_DIR/execution_events.jsonl`（以及同步成交 `V5_SYNC_*`/`V5_HIST_SYNC` 口径）
- Replay 输入固化：`outputs/live_input_recording/<UTC_DATE>/<SYMBOL>.jsonl`
- Replay 引擎：`engine.strategy_chain.run_strategy_chain(strict_live_parity=True)`
- 对账工具：`scripts/compare_live_vs_offline_last24h.py` / `scripts/strict_linked_parity_report.py` / `scripts/strict_linked_parity_diff.py`

剩下的工作是把“口径 / 输入 / 窗口 / 样本 / 放行三态 / 产物”规范锁死，并让上线流程完全受 parity gate 管控。

## 1. 名词与范围

### 1.1 四层一致性（从上到下）
- 输入一致：同一时间窗、同一 bars、同一 symbols、同一 strategy config、同一 runtime env
- 信号一致：entry 条件 / side / tier / reject reason（拒绝原因必须可解释）
- 执行一致：open/close lifecycle、entry/exit ts、outcome、执行事件序列
- 结果一致：trade count、WR、PnL、PF、逐笔 strict linkage

严格放行的第一性目标是**逐笔 strict linkage 与执行一致**；统计指标是最后一层。

### 1.2 唯一主窗口
- 主窗口：最近 30 天（30d），用于“入候选池/入交易池”
- 参考窗口：1 年（1y），仅用于发现明显异常，不得压过 30d 主结论

## 2. 真相源（单一事实来源）

### 2.1 Live（真实交易）真相源
Live 的“真实成交”只认：
- `STATE_DIR/trades.jsonl`
- 且 `signal_type` 属于真实成交同步口径（例如 `V5_HIST_SYNC`、`V5_SYNC_TRADE_MATCH`、`V5_SYNC_ORDER_MATCH`）

禁止用 dashboard 展示或手工汇总表作为真相源。

### 2.2 Replay（回放）真相源
Replay 的真相源只认：
- `engine.strategy_chain.run_strategy_chain(strict_live_parity=True)` 的回放结果
- 且必须使用固定的 replay feed（见第 3 节）

禁止用多套 backtest 口径混用来宣告 parity。

## 3. 输入冻结（没有冻结输入就不可能 strict）

每次正式 parity 复核必须同时冻结：
- `window_start` / `window_end`（固定窗口，见第 4 节）
- `replay_feed_dir`（live 输入录制快照目录）
- `strategy_paths.json`（每个 symbol 的策略配置路径）
- `run_env.json`（关键开关、成本、交易模式等）
- `symbols`（包含 BTC master-only / allow tiers / top-N 等运行参数）

默认录制目录为 `outputs/live_input_recording/<UTC_DATE>/<SYMBOL>.jsonl`；旧 `V5_LIVE_FEED_RECORD_DIR` 仅作为兼容覆盖路径，不再作为默认制度口径。

没有 “snapshot + run_env + strategy_paths” 的复核，一律判为**非正式 parity 复核**。

## 4. 观察窗口必须从“清零后”开始

### 4.1 为什么必须清零
如果窗口开始前已有持仓，那么窗口内平仓天然不满足 strict-comparable-only（开仓在窗口外），会导致：
- `exchange_truth_total_in_window > 0`
- 但 `exchange_trades_opened_before_window > 0`
- 且 `exchange_trades_filtered_non_comparable == exchange_truth_total_in_window`
最终 strict 可比样本为 0，无法放行。

### 4.2 规范要求
strict parity 放行窗口默认从 `parity_window_start_ts` 开始：
- 触发方式 A：`PANIC_EXIT` 后自动写入 `parity_window_start_ts`
- 触发方式 B：手动执行 `MARK_PARITY_WINDOW`（用于确认“已清零/已平仓”后的起点）

若 `parity_window_start_ts` 为空，则只能产出“参考报告”，不得作为放行证据。

## 5. 放行结果三态（必须固定）

每次放行只允许输出三种状态：
- `launch_ready`：可上线
- `blocked`：阻断上线
- `insufficient_evidence`：证据不足（不判通过也不判失败）

禁止出现“没对上也没对不上”的口头结论；证据不足必须显式标注。

## 6. 样本充足度（N 门槛）

### 6.1 strict comparable samples 定义
strict comparable sample 指：同一窗口内同时满足
- Live：窗口内开仓 AND 窗口内平仓（strict-comparable-only）
- Replay：同窗口同输入下能生成对应 lifecycle 的可比交易

### 6.2 N 门槛
- 若 strict comparable samples < N：一律 `insufficient_evidence`
- 推荐 N：3 或 5（按币种逐个判断）

## 7. 允许误差（容忍范围必须锁死）

严格字节级相等通常不现实，但业务一致必须做到。放行至少要求：
- side 必须一致
- outcome 必须一致
- lifecycle 必须 strict link（通过 `signal_id` / `position_lifecycle_id` / open/close clientOrderId 形成链路）
- entry/exit ts 在容忍范围内（建议 120s）
- pnl / pnl_r 偏差在容忍范围内（建议以百分位或绝对值阈值固定）

并输出：
- `strict_linked_match_rate`（建议 100% 或由制度固定阈值）
- `input_hash_match_rate`（必须 100%）

## 8. 上线制度（必须由 parity gate 接管）

### 8.1 候选池 vs 上线放行
- 30d 指标：决定“值不值得观察/入候选池”
- strict parity：决定“能不能上线”

### 8.2 放行条件（建议模板）
满足全部才允许 `launch_ready`：
- 30d gate pass（由运营规则决定）
- strict parity pass（本规范第 5–7 节）
- input hash pass（100%）
- duplicate lifecycle = 0
- strict comparable samples ≥ N

否则：
- 若 samples < N：`insufficient_evidence`
- 若有样本但不一致：`blocked`

## 9. 必须产物（审计包）

每次 parity 放行/阻断，必须留存：
- `state_snapshot_*.json`（state.json 快照）
- `run_env.json`（与当次快照一致）
- `strategy_paths.json`（与当次快照一致）
- `coverage_*.json`
- `strict_linked_*.json`
- `live_vs_offline_*.json`
- `decision_summary.json`（包含三态结论与原因）

建议统一落盘在：`docs/baselines/parity_daily/`（仓库已有惯例）。

## 10. 操作顺序（Runbook）

1) 30d 筛选入候选池（不等于上线）
2) 清零仓位（PANIC_EXIT / 手动平仓）
3) 标记 parity 窗口起点（MARK_PARITY_WINDOW）
4) 让系统自然产生“窗口内开仓→窗口内平仓”的样本
5) 用 strict-comparable-only 跑 parity 复核
6) 根据三态输出做上线/继续观察/阻断

## 11. 代码对齐（关键实现点）

- `parity_window_start_ts` 存储在 `state_live/state.json`（字段在 `dashboard/state.py` 的 `DashboardState`）
- `PANIC_EXIT` 在 `main_v5._apply_event_state` 中会自动写入 parity_window_start_ts
- `MARK_PARITY_WINDOW` 事件用于手动标记窗口起点
- parity 复核工具会优先读取 `parity_window_start_ts` 作为窗口起点：`scripts/compare_live_vs_offline_last24h.py`


---

## 12. 短周期运营附录（并入原 `SHORT_HORIZON_PARITY_OPS.md` 的保留要点）

本附录定义 parity-first 的日常运营口径，属于“运营与筛选流程”；若与 strict parity 放行制度冲突，以本文前文的放行制度为准。

### 12.1 窗口优先级

- 主窗口：最近 1 个月（1m），用于判断当前是否值得继续观察、优化或保留在交易池
- 参考窗口：1 年（1y），仅用于发现显著异常，不得压过 1m 主结论
- 4 年窗口仍用于长期统计验证，但不替代 daily strict parity

### 12.2 日常顺序

建议日常运营顺序固定为：

1. 同步最新数据与录制输入
2. 先跑每日 replay/live 对齐
3. 再跑最近 1 个月窗口评估
4. 仅在必要时做单币优化
5. 优化后回跑验证，再决定是否保留/加入当前交易池

### 12.3 交易池筛选原则

若做 24 -> 12 或其它动态收缩，优先级建议固定为：

- 先看 1m 策略质量（WR / PF / DD / CL / trades）
- 再看 strict parity 稳定性
- 再看 live-only 污染、invalid bucket、样本数是否足够
- 最后再看 1y 是否存在明显异常

### 12.4 输出目录建议

若采用短周期运营线，建议统一输出到：

- `outputs/short_horizon/daily_alignment/`
- `outputs/short_horizon/monthly_screen/`
- `outputs/short_horizon/universe_selection/`
- `outputs/short_horizon/coin_optimization/`
- `outputs/short_horizon/post_opt_verify/`
- `outputs/short_horizon/decision_logs/`

### 12.5 关系说明

- 30d / 1m 口径回答的是“值不值得继续观察或纳入候选池”
- strict parity 回答的是“能不能上线/能不能放行”
- 运营筛选结论不得绕过本文第 5–10 节定义的放行三态与样本门槛
