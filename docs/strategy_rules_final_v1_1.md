# 策略规则（最终定稿 v1.1）
本文件定义“策略链（决策）”与“交易链（执行）”的最终边界、策略规则全集、复跑/对账闭环与发布门禁。目标是：**实盘=策略 100% 执行**，且**成交后复跑=同窗口同输入同状态机输出严格一致**（strict comparable 集合内），否则视为失败。

---

## 1. 不可违背的硬约束
1) **输入一致性硬锁**  
实盘窗口输入必须落盘成 replay feed；复跑只读该 replay feed；输入哈希校验必须 100%。  

2) **决策与执行彻底解耦**  
- 策略链：产出“可执行决策包 + 决策事件流”，包含所有风控/止盈止损/反转/降频等决策。  
- 交易链：只执行策略链决策，不得引入任何“会导致回测口径漂移”的 gate/过滤/风控决策。  

3) **严格对账闭环（strict linked）**  
对账只认严格可追溯链路键（见第 2 节）。缺关键 link key 的样本不纳入 strict comparable 统计集，但必须单独报告。

4) **发布门禁**  
CI/每日验收只要出现 strict comparable 集合内 `matched_trades < exchange_trades` 或 `input_hash_match_rate < 100%`，直接失败并熔断发布。

---

## 2. 统一名词与唯一键（必须落盘）
### 2.1 时间与 Bar 标识
- `bar_ts_ms`：3m bar 的 UTC 毫秒时间戳（bar close 时间）。  
- `reference_bar_hash`：策略决策依据的 reference bar（或其窗口快照）的哈希指纹，用于防止“时空错位执行”。  

### 2.2 决策与执行唯一键
以下字段必须形成可追溯闭环（至少对 strict comparable 集合成立）：
- `decision_id`：策略链对“某一根 reference bar 的某一个 symbol 的某个 action（开/平/减仓）”产出的唯一 ID。  
- `attempt_id`：交易链对某个 `decision_id` 的执行尝试唯一 ID（重试时变化）。  
- `position_lifecycle_id`：从开仓开始到完全平仓结束的生命周期 ID。  
- `open_client_order_id` / `close_client_order_id`：交易所订单 client id，必须能由 `decision_id/attempt_id` 可复现生成。  
- `fill_id`：交易所成交明细唯一键（若交易所提供）。  

### 2.3 strict comparable 集合定义
**纳入 strict comparable 的样本**必须满足：
- 有 `position_lifecycle_id`，且能关联到 `open_client_order_id` 与至少一条 fill 明细（或交易所等价成交记录）。  
- 属于验收窗口（window_start_utc ≤ bar_ts < window_end_utc）的策略链决策与交易链执行。  
- 非外部干预（见第 6.4 节）；或外部干预有明确标注并从 strict comparable 中剔除。

---

## 3. 策略链（决策）规则全集
策略链的职责是：在同一输入（replay feed / parquet）下，**完全确定性**地产出可执行的“决策事件流”与“策略包（strategy_pack）”。

### 3.1 输入窗口与 warmup
- 决策窗口：`[window_start_utc, window_end_utc)`  
- warmup：`warmup_bars` 根 3m bar（用于指标预热），策略链实际读取窗口为：`[window_start - warmup, window_end)`  

### 3.2 指标与状态（统一口径）
每个 symbol 必须在策略链中按固定口径维护至少这些状态（用于信号、风控、退出、反转与 Top‑N 排序）：
- `omega`：策略核心质量指标（用于分级与门槛）。  
- `vol_ratio`：成交额或成交量相对均线的比值（用于过滤与放量防火墙）。  
- `atr` / `atr_pct`：波动与止损基础。  
- `h_max_4h` / `l_min_4h`：4H 上下轨触碰与 regime 判定基础。  

### 3.3 信号产生（Signal）
信号由每币策略配置（`config/strategies/*02_golden.json`）定义。策略链必须：
- 只以输入 bars 推导信号与指标，不依赖实盘侧附加 gate。  
- 输出 signal 事件必须带 `decision_id`（或其前身 `signal_id`）与 `reference_bar_hash`。  

### 3.4 信号分级（S/A/B）与开仓等级门控
策略链必须对每个开仓信号分级，并把“只开 S/A，不开 B”固化为策略规则（而不是交易链 gate）。
- 阈值：  
  - `S`：`omega >= SIGNAL_TIER_S_OMEGA`  
  - `A`：`SIGNAL_TIER_A_OMEGA <= omega < SIGNAL_TIER_S_OMEGA`  
  - `B`：`omega < SIGNAL_TIER_A_OMEGA`  
- 开仓等级规则：`allow_tiers = "SA"`（最终默认）。  
- 结果：不满足等级的开仓，必须在策略链中输出 **rejected**（含 reason，例如 `TierGate:B`），交易链不得再做二次拒绝。  

### 3.5 Trading Zone（每日 Top‑N）规则（可选开关，但口径必须稳定）
若启用 `daily_top_n > 0`：
- 策略链必须**按日**生成 Top‑N universe，并输出所有币当日 score 快照，形成可复现排序。  
- 排序必须稳定：同分时按 symbol 字典序二级排序，禁止依赖“到达时序/微秒差异”。  
- Top‑N 的选择结果必须进入 strategy_pack（见第 5 节），交易链只按 pack 执行，不得重算。  

### 3.6 BTC Master Gate（方向裁判，策略链内决策）
若启用 `enable_btc_master_gate`：
- 策略链从 BTCUSDT 的指标状态计算 master 方向：`MASTER_LONG / MASTER_SHORT / NOT_READY`。  
- NOT_READY 时，所有非 BTC 的开仓决策在策略链内输出 rejected（reason=`BTC_MASTER_NOT_READY`）。  
- master 与候选 side 相反时，策略链内 rejected（reason=`BTCMasterGate:LONG/SHORT`）。  

### 3.7 Global Risk Manager（仓位与杠杆，策略链内决策）
若启用 `enable_grm`：
- GRM 的职责是：在策略链内为每个“允许执行的开仓决策”给出**确定的** `notional_usd` 与 `leverage`，并可能拒绝（rejected）不满足风险约束的信号。  
- 用户偏好固化：  
  - `max_notional_usd_per_trade = 10`（单笔名义金额上限，最终默认）  
  - `default_leverage ∈ {40, 50, 60}`（最终默认 60；不得低于 40）  
- GRM 拒绝必须在策略链内产生 rejected 事件（reason=`GlobalRiskManager:*`），交易链不得再额外 gate。  

### 3.8 开仓执行语义（策略链输出）
策略链对“通过所有策略规则”的开仓信号，输出一条 **executed_open** 决策（仍是“决策语义”，非交易所成交事实），至少包含：
- `decision_id / position_lifecycle_id / reference_bar_hash`  
- `symbol / side / tier / omega`  
- `notional_usd / leverage / quantity`（quantity 基于 reference bar close 计算，交易链可按交易所规则做最小下单量对齐，但不得改变决策本意）  

### 3.9 出场（止盈/止损/移动止盈/时间止损）与反转（策略链内）
所有出场与反转规则必须在策略链内完成，并以决策事件流表达：
- 止损：`atr_sl_multiplier`（基于 ATR 或 ATR_pct）。  
- 移动止盈：`trailing_step`（按策略配置）。  
- 最大收益比：`max_rr`（到达后可触发减仓/平仓逻辑）。  
- 确认：`confirm_bars`（开仓/平仓确认都必须同口径）。  
- 最长持有：`max_hold_bars`（到期必须给出平仓决策或降风险决策）。  
- 反转：当策略定义触发反向条件时，必须输出“平旧 + 开新”的决策序列，并保证生命周期 link 清晰。  

### 3.10 部分成交与分段平仓的生命周期规则（策略链语义）
策略链允许输出 `REDUCE_*` / `CLOSE_*`（含 `close_ratio`），其含义为：
- `close_ratio` 表示按当前持仓数量的比例减仓；`>= 0.999` 视为完全平仓并终止 lifecycle。  
- 多次 reduce 必须累计到同一 `position_lifecycle_id`，并在 report 中可重建净持仓轨迹。  

---

## 4. 交易链（执行）最终边界
交易链是“反射弧”：只执行策略链的决策事件流，不做任何风控决策。

### 4.1 交易链允许做的事（工程性）
交易链允许且必须做：
- **指令合法性校验**（invalid instruction）：数量为 0、价格/杠杆越界、symbol 不在执行池、交易所规则不满足（最小下单量/步长）等。  
- **幂等去重**：同一 `decision_id` 不得重复成交；重试用 `attempt_id` 区分并保证不会多开仓。  
- **执行层状态机**：下单、部分成交归并、撤单、改单、落盘 execution events。  
- **保护单工程治理**：避免保护单堆积（清理残留、限制数量上限、确保至少有最小止损保护）。  
- **外部干预识别**：手动单/交易所强平等必须记录为 external_intervention 事件（见 6.4）。  

### 4.2 交易链禁止做的事（架构门禁）
在 `strategy_only_execution=true` 模式下，交易链禁止：
- 以 BTC master / Top‑N / GRM / 趋势锁 / 重复持仓等理由拒绝“策略已决策通过的指令”。  
一旦出现，视为架构违规，必须报警并在验收中判失败。

### 4.3 reference_bar_hash 时效性检查（防止过期执行）
交易链执行前必须验证决策包的 reference 时效：
- 若当前已进入 `reference_bar` 后超过 N 根 bar（默认 N=2），则拒绝执行并标记为 `invalid_instruction:STALE_DECISION`，同时报警。  
- 拒绝属于工程性拒绝，不纳入策略链“风控拒绝”，但必须纳入验收报告的单独桶。

---

## 5. 策略包（strategy_pack）最终规范
策略包是“可部署口径快照”，交易链启动时必须加载并强校验。

### 5.1 必须字段
- `pack_id`：唯一 ID（内容哈希或 UUID，必须可追溯）。  
- `schema_version`：例如 `"1.1"`。  
- `created_at_utc`：UTC 时间。  
- `git_sha`：产出该 pack 的代码版本指纹。  
- `symbols_hash`：执行币池/参数集合的哈希。  
- `allow_tiers`、`signal_tier_s_omega`、`signal_tier_a_omega`  
- `daily_top_n`、`enable_btc_master_gate`、`enable_grm`  
- `default_leverage`、`max_notional_usd_per_trade`  
- `strategy_only_execution=true`  
- `universe_score_snapshot_by_date`（启用 Top‑N 时必须；包含当日所有币 score + rank + selected）  
- `reference_bar_hash_policy`（TTL 规则与阈值）  

### 5.2 启动校验（必须失败即停机）
交易链启动必须校验：
- `schema_version` 兼容；`git_sha` 与当前运行版本一致（或在允许列表）；  
- `symbols_hash` 与当前执行池一致；  
- 若启用 Top‑N：pack 内必须包含 score 快照；交易链不得重算。  

---

## 6. 复跑与对账闭环（严格一致）
### 6.1 输入落盘（实盘 → replay feed）
实盘进程必须把“实际喂给 trader 的 closed 3m bars”落盘为 replay feed：  
`<dir>/bars/<SYMBOL>.jsonl`（包含来源标记）。复跑只读此输入，确保同窗口输入一致。

### 6.2 复跑执行（策略链）
复跑必须使用与实盘一致的：
- 输入（replay feed）  
- 策略配置与策略包（pack）  
- 同一状态机（策略链/执行状态机）  

复跑输出必须固定产物：
- `strategy_chain_report.json`：summary/by_symbol/top_reject_reasons/meta  
- `events_log.jsonl`（可选，默认可关闭以避免体量爆炸）：决策事件流（含 decision_id 等）  

### 6.3 严格对账（exchange truth vs replay）
对账必须覆盖交易所真实成交来源集合：
- 历史同步：`V5_HIST_SYNC`  
- 重连同步匹配：`V5_SYNC_TRADE_MATCH` / `V5_SYNC_ORDER_MATCH`  

严格匹配键优先级（至少一种可用）：
1) `position_lifecycle_id`  
2) `open_client_order_id` / `close_client_order_id`  
3) 交易所 `client_order_id`（可复现）  

输出必须包含：
- `matched`、`unmatched_exchange`、`unmatched_offline`  
- 每币种的 `top_reject_reasons / top_filter_reasons`（用于根因定位）  
- strict comparable 集合定义与剔除项统计  

### 6.4 is_real_trade_shadow（幸存者偏差隔离）
对每一笔交易所真实成交（strict comparable 集合内），复跑报告必须标记：
- `is_real_trade_shadow=true/false`：纯逻辑复跑是否也会产生同向、同生命周期的决策。  
用于区分：
- 策略逻辑漂移（decision drift）  
- 执行层/滑点/网络导致的差异（execution drift）  

### 6.5 外部干预事件（必须单独桶）
外部干预包括：手动下单、手动平仓、交易所强平等。必须：
- 以 `external_intervention` 事件类型落盘  
- 从 strict comparable 统计中剔除，但在报告中单独列出数量与样例

---

## 7. 每日验收与门禁（CI/自动化）
每日固定窗口执行以下门禁：
1) 输入哈希：`input_hash_match_rate_pct == 100`  
2) strict comparable：`matched_trades == exchange_trades == replay_trades`  
3) gap：`unmatched_exchange_trades == 0` 且 `unmatched_offline_trades == 0`  
4) 架构洁癖：strategy_only_execution 下不得出现任何“风控类拒绝”出自交易链  

失败必须输出固定最小产物（文件名/字段固定，供看板消费）：
- `accept_summary.json`（PASS/FAIL + 计数）  
- `accept_root_causes.json`（分桶原因 + 样例）  
- `live_vs_offline_diff.json`（逐币 diff 行）  

---

## 8. 默认上线口径（最终默认值）
除非策略包另有声明，上线默认值为：
- `allow_tiers = "SA"`（B 不开仓）  
- `signal_tier_s_omega = 2.0`  
- `signal_tier_a_omega = 1.0`  
- `default_leverage = 60`（允许 40/50/60，禁止 <40）  
- `max_notional_usd_per_trade = 10`  
- `daily_top_n = 0`（若启用必须使用 pack 快照）  
- `enable_btc_master_gate = true`（若 BTC 未 ready，策略链拒绝开仓）  
- `enable_grm = true`（策略链内决定 notional/leverage，并可拒绝）  
- `strategy_only_execution = true`（交易链只执行）  

---

## 9. 与仓库实现的映射（便于落地与验收）
实现/脚本入口（仅作为定位，不改变以上规则的约束力）：
- 策略链执行器：`engine/strategy_chain.py`  
- 策略包结构：`engine/strategy_pack.py`  
- 输入哈希校验：`scripts/check_input_hash_match.py`  
- live vs offline 对齐：`scripts/compare_live_vs_offline_last24h.py`  
- 一键验收：`scripts/run_consistency_acceptance.py`  
- 严格链路差异：`scripts/strict_linked_parity_report.py` / `scripts/strict_linked_parity_diff.py`  

