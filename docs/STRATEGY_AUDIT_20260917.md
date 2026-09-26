# 策略全面审计报告 2026-09-17

审计范围：MR 主引擎（trader.py / physics.py / exit_guards）、趋势链路与 regime 路由（regime_router / trend_continuation_engine / htf_structure / btc advisory / handover）、实盘执行与风控（live/agent / orchestrator / heartbeat / risk_guards / position_caps / binance_client / GRM / kill_switch）、回测方法学与实际绩效（backtest.py / docs/baselines / state_live/trades.jsonl / equity_snapshots.jsonl）。

- 原始基线 commit：`39889a4`。P0 级代码指控经人工二次核验。
- **本文档状态：2026-09-17 15:45。** 工作树未 commit。
- **现网：** pid **35152**（`live_20260917_152828`），`DISABLE_NEW_OPENS=1` / `V5_RESTRICTED_PATCH_LOAD=1`。旧 pid 24008 已退出。不 flatten。
- **R1 未通过前，受限运行不升级为安全运行。** 恢复正常新增开仓 **DENIED**。

### 运行态裁定（收紧）

```text
受限启动                 = PASS
禁新开加载               = PASS（报告证据）
旧进程退出               = PASS（报告证据）
仓位权威对账             = INCOMPLETE
保护单覆盖               = UNKNOWN
受限运行安全验收         = NOT YET PASS
正常新增开仓             = DENIED
```

### 最终门禁

```text
R0 受限进程替换            = 完成
R1 仓位与保护单认领        = 进行中
R2 原审计1–10逐项代码复核  = 未完成
R3 账户风险与执行恢复演练   = 未完成
NORMAL OPENS               = DENIED
```

### 下一道门（仅六项）

1. 账户模式查询成功，不能是 `UNKNOWN`。
2. 交易所所有持仓逐笔列出：币种、方向、数量、开仓价。
3. 每笔交易所持仓映射到本地仓位；失败留在 `RECONCILIATION_REQUIRED`，不能当空仓。
4. 每笔持仓有交易所侧有效保护单，并验证 `positionSide`、`reduceOnly/closePosition`、数量、触发价。
5. 本地有仓但交易所无仓，仅在权威查询成功后关闭责任。
6. 意图、预留坑位、`risk_usd`、未决订单与实际持仓总风险守恒。

需至少两次连续成功的权威快照，中间经历一次完整心跳/对账周期且结果一致。若交易所存在仓位但保护单仍未知，保持 `DISABLE_NEW_OPENS=1` + `PROTECTION_RESTORE_PENDING`；允许查询、补保护、撤孤儿单、减仓；禁止增加风险。

### 已知阻塞（pid 35152）

- 启动时 `[ORPHAN] Failed to scan exchange positions at startup`（超时），不能证明已有仓位全部被新进程接管。
- 本地 `state.json` 缓存 **6** 笔 `exchange_positions`，但 agent `position_open=true` 仅 **WLDUSDT**；其余五币（SOL/AVAX/BNB/XMR/OP）为 **RECONCILIATION_REQUIRED** 形态，直至权威闭环完成。
- `balance.sync_ok=false`（`account_info_timeout_using_cache`），权威账户维度仍不完整。

### 出场恢复与记账（未闭合，禁止当策略改动）

- `on_bar` 异常后回放漏管 K 线方向正确，但出场事件须幂等：同一 `symbol + side + bar_close_ts + exit_rule_version` 只能消费一次，否则可能重复减仓/平仓（禁新开挡不住重复退出）。
- 「决策棒不成交、下一棒才 `_try_open`」未闭合 `bar.open`：若市价单在下一棒开盘后提交，记账不得使用已过去的开盘价；应记真实成交价；回放用决策后首个可成交价并计滑点。**诊断回放仅可查信号与状态，不可做可信收益排名。**

### 裁定（补丁 / 审计）

```
补丁代码完成        = 报告证据支持，未独立复核
原审计1–10关闭      = 未通过
受限运行安全验收    = NOT YET PASS
诊断回放            = 可继续（非收益排名）
调参与放宽门控      = 暂停
```

本文 **不支持**「执行安全已全部止血」或「下一步直接跑出可信收益」。

---

## 编号映射（上一份 1…10 ≠ ZCode P0-1…6；不得合并）

| 上一份执行安全（同日上午 Devin） | 问题 | 可接受证据 | 不能当证据 | ZCode |
|---|---|---|---|---|
| 1 | TREND shadow 意图不可恢复执行 | `shadow_blocks_intent`；SHADOW 不可 resume 下单 | — | 不在 ZCode 表 |
| 2 | Worker 开仓终端风控再校验 | 额度 / 时效 / 数据新鲜度 / 订单绑定，外加 REDUCE_ONLY 与 Kill Switch | 只写 REDUCE_ONLY 或 Kill Switch | 与 P0-4 部分重叠 |
| 3 | 平仓 None/timeout 保持 UNKNOWN | 不把超时当成已平 | — | 不在 ZCode 表 |
| 4a | **变量作用域异常** | 多空 `_check_signal` + `_try_open` 复现，无 UnboundLocal；函数内不再 import | `confirm_bars≥1`、止损 R 函数 | 无 |
| 4b | 止损 R 记账 | `_pnl_r_at_stop` | 与 4a/4c 无关 | P0-1 |
| 4c | **收盘决策却使用同根开盘价** | 决策棒无 OPEN，下一棒才成交；入场价取决策后那根的 open | 只写 `confirm_bars≥1`；`bar.open` 记账问题仍在 | 无 |
| 5a | **账户风险预算** | 数量 = 预算/止损距；组合止损美元；并发预占占用额度 | HWM、出入金剥离（那是回撤计量） | 无 |
| 5b | HWM + 出入金剥离 | `equity_hwm.json` + ledger `transfer` | 不能替代 5a | 无 |
| 6 | 3m 窗口 ≠ 60s 成交量 | rolling book `vol_short_s` | — | 无 |
| 7–10 | 同快照 / 无假 60s / HWM 持久化 / confirm 下限 | 分别对应 4c/6/5b/4c | 不得再写成「与 4–6 同一批」 | 无 |
| E13 | 提交前持久化预留 | 磁盘 SUBMITTING + risk_usd **先于** 网络 place；重启恢复坑位和金额 | 仅内存 `hold_open_slot` | 无 |
| — | 双边有仓 / `-4061` / REDUCE_ONLY / harvest 放宽 / omega 900 | 见下表 P0-2…6 | — | ZCode P0-2…6 |

账户对账仍未完成：parity 有效净 +13.78 vs 权益 +11.08，差额约 **2.70 USD**。两端点未实现盈亏均为 0，不能再用端点 uPnL 解释。待核费用、资金费、出入金、时间边界。

---

## 落地状态（相对原始指控）

| 项 | 原始结论 | 现在 | 说明 |
|---|---|---|---|
| P0-1 止损 R 记账 | 回测被 `max(best_r−trail_step,0)` 抬高 | **代码已关；golden 未重放** | 旧 WR/PF **即刻失效待重算**。重跑只是「修正止损记账后的诊断基线」 |
| P0-2 双边有仓 | 只能 ATR 孤儿领养 | **报告称已随 24008 加载** | 运行证据待核验 |
| P0-3 `-4061` | 逻辑方向当 positionSide | **半关** | 已确认对冲/单向才映射。**UNKNOWN 不得猜 BOTH**（本轮代码已改，未加载） |
| P0-4 REDUCE_ONLY | 看板不挡开仓 | **报告称已加载** | 运行证据待核验 |
| P0-5 tighter-only | Harvest / reduce_70 放宽 | **本轮补全路径** | `reduce_50` / `tighten_be` / 逆势保本 / Stage 阶梯均走 `_maybe_tighten_stop`。未加载 |
| P0-6 omega 900 | 回测无上限 | **报告称已加载** | VPE 后置 900=关闭上限仍保留 |
| E4 孤儿止损清扫 | 延迟快照误删在管保护单 | **代码已改，未加载** | 必须 live `get_position`；延迟账本/重启宽限/在途预留均不取消 |
| E5 止损校验 | 拉簿失败当缺单 | **报告称已加载** | True/False/None |
| E6 on_bar | 无保护 | **捕获 ≠ 出场可靠** | 本轮补：异常后不重放该棒事件、尝试 `_ensure_protective_stop`。未证明后续管理恢复。未加载 |
| E7 parity_gap | 解析失败当 0 | **代码已改，未加载** | 输出 `PARITY_GAP_UNKNOWN` 并阻断新开，不静默当 0 |
| E11 快照无 TTL | 过期许可进终闸 | **代码已改，未加载** | 消费端校验 ts / TTL / version；过期 fail-closed |
| E13 预留过期 | 超时当额度已释放 | **代码已改，未加载** | 已提交订单 `hold_open_slot`；超时 ≠ 撤单成功 |
| P1 HTF / regime / 砍门控 | 结构性 | **明确不上实盘** | 继续暂停 |
| 磁盘 GC | 未列 | **已随 24008 加载** | 一次清 411.5MB |

---

## 0. 总体结论

工程底盘（下单幂等、仓位对账、交易所侧止损、信号无前视）仍强于同类。**执行安全整体关闭不通过**：上一轮 P0 是部分修复且运行证据待核验；本轮五项安全补丁还在工作树。

黄金回测：现在就可以重跑，名称只能是 **「修正止损记账后的诊断基线」**。入场时点、ATR 棒、部分退出、资金费、棒内成交假设仍未对齐，**不是第一份可信预期收益**。旧 WR/PF **现在就标记失效**，不必等重跑结束才停止引用。

**判断引擎优化、砍门控、放宽 TREND：继续暂停。**

---

## 1. 实盘绩效（快照 2026-09-05 13:40 → 09-17 02:07，统计暂定）

账户权益对账（`equity_snapshots.jsonl`）：

| 点 | 时间 (CST) | equity | wallet | upnl |
|---|---|---|---|---|
| 起点 | 2026-09-05 13:40:51 | 285.5427 | 285.5427 | 0 |
| 峰值 | 2026-09-10 20:55:49 | 363.4645 | — | — |
| 谷值 | 2026-09-13 00:01:16 | 241.0391 | — | — |
| 原报告终点 | 2026-09-17 02:07:16 | **296.6266** | 296.6266 | 0 |

权益变动 **+11.08 USD**。最大回撤 (241.04−363.46)/363.46 = **−33.7%**。

成交清单（`trades.jsonl`，同窗 closed_at，现文件 366 笔，原报告 365）：

| 口径 | 笔数 | Σ pnl_usd | Σ fee_usd | pnl−fee |
|---|---|---|---|---|
| 全部成交行 | 366 | +105.38 | 58.43 | +46.95 |
| 原报告「毛利−手续费」 | 365 | +110.35 | 58.34 | **+52.01** |
| `invalid_for_parity=false` | 280 | +63.87 | 50.09 | **+13.78** |
| 排除「历史补账」 | 255 | +130.85 | 39.22 | +91.64 |

**+52.01 与 +11.08 相差约 41 USD**，不是四舍五入。逐项：

1. **清单合计不是账户**。365 行含 85/86 笔 parity 无效、约 111 笔「历史补账」、约 39–40 笔 `closed_at < opened_at`。这些行的 `pnl_usd` 进入 +52，多数不进入钱包。
2. **对账接近项**：parity 有效净额 +13.78 vs 权益 +11.08，差约 2.7 USD，量级符合资金费、窗口截断、未实现、以及 `pnl_usd` 是否含费的混用。
3. **未做**：逐笔 `pnl_usd` 与 Binance income `REALIZED_PNL+COMMISSION+FUNDING+TRANSFER` 对齐。在完成之前，**账户收益对账仍标未完成（差项已定位，未闭合）**。

其它口径问题：

- 胜率 41.4% / 有效 42.9%、累计 R **均标暂定**（85 笔 parity 无效 + 39 笔时间倒挂）。有效 280 笔 ΣR ≈ **+2.09R / 12 天 ≈ 0.17R/天**。
- 出场分类：**不是同一轴上的分割**。`outcome=tp` 202 笔；`exit_reason_cn` 另有「交易所平仓」约 158、「BTC 反转全平」36。202+158+36>365 是交叉统计，不是重复记账证明，也不是互斥分区。
- 基线 2R/天 ÷ 0.17R/天 ≈ **12 倍**（不是约 8 倍）。
- 手续费/所报毛利 58.34/110.35 ≈ 53% 只是该混口径的算术。有效集上 50.09/63.87 ≈ 78%。这能说明摩擦大，**不足以单独证明「成本杀死策略」**。

| 指标 | 实盘（暂定） | 基线宣称 |
|---|---|---|
| 交易数 | 365–366 行；280 有效 | 三引擎 30 天 442 笔 |
| 胜率 | 暂定 41% / 有效 43% | golden 4 年 75–77%（**已失效待重算**） |
| 累计 R | 有效约 +2.09R / 12 天 ≈ 0.17R/天 | +60R / 30 天 ≈ 2R/天（约 12 倍） |
| 账户权益 | 285.54 → 296.63（+11.08 USD），maxDD −33.7% | 单币 4 年 dd 5–7% |


---

## 2. P0 缺陷（原始指控 + 落地）

### P0-1 止损/追踪平仓 PnL 记账 — **已关闭（回测对齐；golden 未重放）**

**原始问题：** 止损触发记 `pr = max(best_r − trail_step, 0)`，Stage1/Stage3 系统性高估；`backtest.py` 同款公式污染 golden WR/PF 与学习闭环。

**现状：**
- 实盘：`trader.py` `_pnl_r_at_stop(pos, stop_loss)`，CLOSE_STOP / CLOSE_TRAIL 按止损价。
- 回测：`engine/backtest.py` 硬止损 8 处改为 `(tsl − ep) / sd`（空为 `(ep − tsl) / sd`）；追踪**更新**公式未改；成本仍在循环后扣。
- **未做：** 24 币 golden 全量重放。旧基线数字作废前必须重跑。

### P0-2 `sync_position_from_exchange` 死代码 — **已关闭**

**原始问题：** `local_confirmed_open and not exchange_pos` 分支 `return` 之后 1029–1108 不可达。即便拿掉 return，`exchange_pos` 也是 None。真正缺的是**双边都有仓**分支，fallthrough 会把 `state.position_open` 抹成 False。

**现状：** `agent.py` 在孤儿领养之前插入：

- `if local_has_position and exchange_pos: await _sync_open_with_exchange(...); return`
- `_sync_open_with_exchange`：未确认则 `confirm_open_filled`；SL 取本地原值（可做保证金 60% 夹紧，**不是** ATR 重建）；`_ensure_protective_stop`；不抹本地仓。
- ATR 重建仍只在「仅交易所一侧有仓」的孤儿领养路径。

### P0-3 保护性止损 `-4061` — **半关**

**原始问题：** heartbeat ~2240、agent 减仓补 SL 把逻辑 LONG/SHORT 直接当 `positionSide`，单向账户 -4061 后紧急平仓。

**现状：** 心跳两处恢复/下单、harvest 与 reduce 补 SL 均 `resolve_position_side()`。**本轮收紧：** 账户模式 `None` 抛 `PositionModeUnknown`，`try_resolve_position_side` 返回 None，下单/补 SL **跳过而不是猜 BOTH**。`mode_fatal` 失败不再写 `_hedge_mode=False`。未随 24008 加载。

### P0-4 REDUCE_ONLY 不拦截开仓 — **已关闭**

**原始问题：** `agent.event_mode` 只被赋值，开仓路径不读；看板手动 REDUCE_ONLY 无效。

**现状：**
- `exec_safety.event_mode_blocks_opens()` 读 `REDUCE_ONLY` / `PANIC_EXIT`（agent 字段、state、磁盘 event_state）。
- `_pre_open_checks` 开头拦截并 `abort_open`。
- Worker `_should_enqueue` 对非减仓意图终检；`process_intent` 执行前再跑一遍。减仓意图放行。

### P0-5 Harvest_V2 / reduce_70 放宽止损 — **指定范围已随 24008；全路径本轮未加载**

**原始问题：** harvest 无条件 `pos.stop_loss = ep ± (max_rr−1)×sd`；reduce_70 用 close 口径 `current_r` 裸赋值。

**现状：** `_maybe_tighten_stop` 现为 `manage_position` 内唯一写 `pos.stop_loss` 的入口（含 Harvest、reduce_70/50、tighten_be、逆势保本、Ghost、Stage0–3）。保本价比现价更差时不得覆盖。未随 24008 加载。

### P0-6 omega_high=900 哨兵 — **已关闭**

**原始问题：** 回测 `omega_high>=900` 跳过上限；实盘 900→`V5_OPEN_MAX_OMEGA`，默认值 12 与 25 混用。

**现状：**
- 默认与 `runtime_pin` / `start_live14.ps1` / `open_quality.open_max_omega` / `trader._effective_omega_high` / confirm 闸均为 **25**。
- `gen_signals` Python 包装：`_effective_signal_omega_high(900) → V5_OPEN_MAX_OMEGA`（0 则仍 900=无帽）。
- `filter_signals_post_vpe` **不**重映射 900（VPE「关闭上限」语义保留）。

---

## 3. P1 策略结构性问题（**仍开放，未上实盘**）

### 3.1 实盘/回测口径漂移（5 处，方向一致的"回测更乐观"）

1. **ATR 基准**：回测用信号棒 `atr[sb]`，实盘用成交棒 `_cur_atr`。
2. **κ 最小周期**：实盘 `V5_KAPPA_MIN_PERIODS`（parity 钉 480），回测完整 480；非 parity 默认曾为 120。
3. **入场价口径**：实盘记账 `bar.open` 但市价单偏收盘。
4. **max_rr 行为**：回测全平，实盘 80/20 留仓。
5. **资金费**：回测做多恒付、做空恒收。

P0-1 只修了**硬止损记账数字**，不解决这五条。

### 3.2 HTF 结构层：4H EMA200 永不收敛

- `htf_structure.py`：EMA200_4h 以 α=2/201 在第一个完整 4H 收盘处播种；1500 根 3m ≈ 17–18 个 4H 桶，播种值仍占大头。
- **未做：** 拉 ~400 根 4H 初始化。按约束不上实盘。

### 3.3 Regime 层：无滞回 + 三套词汇表 + 双世界选择器

- 分类器每 3m 全量重判，无最小驻留。
- 三套词汇：regime_router / trend_regime_gate / orthogonal·handover。
- 文档说 router 是唯一选择器，与 orthogonal ENFORCE 并存。
- **未做：** 词汇表合并、滞回、MR 仓 regime 感知出场。

### 3.4 开仓链路过度门控（饥饿）

- TREND ~15 道串行否决；MR ~11 道。基线窗口曾 8663 次拒绝。
- **未做：** 砍门控。TREND 仍 shadow 默认不可执行。

### 3.5 参数面过拟合

- 每币 ~30 旋钮 + 大量 env；stage1/2/3 仍是代码常量。
- 配置 description vs 生效块仍可能不一致。本批未做参数卫生。

---

## 4. P2 工程/风控缺陷（择要）

| 编号 | 位置 | 问题 | 状态 |
|---|---|---|---|
| E1 | trader.py 保证金检查 | 「每秒」实际每 3 分钟（on_bar） | 仍开放 |
| E2 | get_state margin_loss_r | 用 risk_pct 当杠杆 | 仍开放 |
| E3 | `_atr_24h_mean` | 注释 20 天实际 24h；重启缺口 | 仍开放 |
| E4 | heartbeat 孤儿止损清扫 | 延迟快照误删在管保护单 | **代码已改，未加载**：live 持仓查询 + 宽限 + 在途预留；仅刷新快照不够 |
| E5 | binance_client 止损校验 | 拉簿失败当没有单 | **报告称已加载**（True/False/None） |
| E6 | agent on_bar | 无 try/except | **捕获 ≠ 出场可靠**。本轮：不重放该棒事件 + 尝试补保护单。未证明恢复/不重复执行。未加载 |
| E7 | risk_guards parity_gap | 解析失败返回 0.0 | **代码已改，未加载**：`PARITY_GAP_UNKNOWN` 阻断新开 |
| E8 | 日损断路器默认 | helpers 默认关，脚本开启 | 仍开放（脚本仍钉开启） |
| E9 | `_get_symbol_max_qty` | 首次异常缓存 0 | 仍开放 |
| E10 | 信号 ID 4h 量化 | 同窗同侧形态坍缩 | 仍开放 |
| E11 | breadth / btc_reversal 快照 | 无 TTL | **代码已改，未加载**：ts / TTL / version，过期 fail-closed |
| E12 | 重复棒推进 confirm | 靠上游去重 | 仍开放 |
| E13 | 预留 TTL | 超时释放后订单仍可能成交 | **代码已改，未加载**：submit 后 `hold_open_slot`，超时 ≠ 撤单成功 |
| E14 | 相对强度算完无人消费 | 监控 shadow | 仍开放 |
| — | state.json 原子写 tmp 泄漏 | 593 个残留 tmp 占盘 | **已关闭**：写失败删 tmp + 心跳 disk_gc |

回测乐观假设（未改）：止损精确成交、max_rr 棒内最优价、无复利无波动率归一、样本内网格。

---

## 5. 值得保留的优点

1. **下单路径异常严谨**：intent-before-network + 确定性 clientOrderId + submit-attempt 闩锁 + 崩溃恢复只对账不重发。
2. **交易所侧止损 + 校验**：UNKNOWN ≠ naked。E5 后网络失败不再误判为缺单。
3. **tighter-only**：`manage_position` 止损写入收口到 `_maybe_tighten_stop`（本轮，未加载）。
4. **信号无前视**：4H 极值 shift(1)、收棒出信号、confirm_bars 下限 1。
5. **pending 状态机** + `abort_open` 反幽灵单。
6. **exit_audit** 未验证出场不进学习闭环。
7. 回测成本模型与实盘常量一致；硬止损 R 现已按止损价记账（与实盘同公式）。

---

## 6. 优化建议（按优先级）

### 第一批：止血 — **部分完成，整体不关闭**

1. ~~修 P0-1 记账~~ 实盘+回测已改。旧 WR/PF **即刻失效**。可重跑 golden，只叫诊断基线。
2. ~~修 P0-2 死代码~~ 报告称已加载；运行证据待核验。
3. P0-3：映射已统一；**UNKNOWN 不猜 BOTH** 本轮才改，未加载。
4. ~~修 P0-4 REDUCE_ONLY~~ 报告称已加载；运行证据待核验。
5. P0-5：Harvest/reduce_70 已改；**reduce_50/tighten_be/全路径** 本轮才改，未加载。
6. ~~修 P0-6 单一 OPEN_MAX_OMEGA~~ 报告称已加载。
7. E5 报告称已加载。E6 捕获已加载，**出场可靠未证明**；恢复路径本轮才改。E4/E7/E11/E13 本轮代码已改，**未加载**。

加载本轮补丁仍走 stop-by-pid + `_hold_live.ps1`，不 flatten。加载后才进入「运行证据核验」。**在此之前不开放判断引擎优化。**

### 第二批：口径对齐 + 重新校准（3–5 天，**未做**）

8. 统一 ATR 棒、κ min_periods、max_rr 80/20 或全平（二选一）、资金费符号。对齐后 24 币全量回放才是合法预期来源。
9. HTF EMA200：拉 ~400 根 4H，或降级为 ret_72h 别名。**不上本轮实盘。**
10. `parity_window_start_ts` 真正生效，STRICT_PARITY 逐笔对账。

### 第三批：策略结构精简（**不上本轮实盘**）

11. Regime 一套词汇、一个世界选择器。
12. Regime 滞回 / 最小驻留。
13. MR 仓在 RANGE→STRONG 反向翻转时至少收紧到 BE。
14. 趋势入场/出场对称读桥接结果。
15. 砍门控（需影子 A/B，禁止直接热更）。
16. 成本感知出场（小 R 不主动止盈 / 被动出场）。
17. 小账户频率与名义摩擦。

### 第四批：参数卫生（持续）

18. stage1/2/3 入配置；description 与生效块合一。
19. walk-forward + 邻域敏感性，报样本外数字。
20. `bt_v4` 直接单测（P0-1 已有止损记账行为测，仍缺引擎本体覆盖）。

### 风控补强（部分）

21. 日损断路器代码默认开启；kill-switch 持久化。E7 代码已改为 UNKNOWN，未加载。
22. E4：不以刷新 `exchange_positions` 为验收；本轮要求 live 持仓确认。未加载。
23. 磁盘：心跳 `disk_gc` 已随 24008。勿删 `state.json` / `event_state.json` / `trades.jsonl` / 当前 live 日志。
24. 账户对账下一步：逐笔 `pnl_usd` vs Binance income。在闭合前不引用 +52 当账户收益。

---

## 7. 审计方法与同步说明

- 原始四路深读：MR / 趋势与路由 / 实盘执行 / 回测与绩效。实盘绩效由当时 trades.jsonl 与 equity_snapshots.jsonl 计算。
- 2026-09-17 下午对照工作树复核。相关测试：`tests/test_zcode_p0_exec_safety.py`、`tests/test_exec_safety_followup.py`、`tests/test_disk_gc.py`。
- 本轮补丁（E4/E13/全路径 tighter/E7/E11/UNKNOWN 模式/E6 恢复）**未随 pid 24008 加载**。
- **明确未做、且不得读成已上实盘：** regime 词汇表合并、HTF 拉 400 根 4H、砍开仓门控、TREND 可执行授权、flatten、git commit、golden 可信预期收益。
