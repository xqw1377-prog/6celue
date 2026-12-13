# 开仓引擎与开仓策略审计 2026-12-03

范围：MR 开仓全链路（信号→确认→门控→定尺寸→下单）。数据侧基于封存 290 笔（A=11-01~17，B=11-18~12-03）+ signals.jsonl 漏斗（W48-49）；代码侧基于当前工作区（含未提交改动，即线上实际运行版本）。所有 CRITICAL 级指控均经主审计者对源码逐行二次核验，半仓失效另有生产数据实证。

---

## 0. 执行摘要

**最重要的发现：你以为在跑的"半仓守卫入场"实际从未以半仓运行过。**
`P0_ALIGNED_MR` 路径（`V5_P0_ALIGNED_MR=1`，MAX=2 槽，SIZE_MULT=0.5）的半仓乘数与 2 槽上限在 `agent.py:5459-5463` 被正交层权限覆写 `entry_mode` 后**全部失效**（下游 5 处检查成为死代码）。生产实证：150 笔 P0 单的 `frozen_risk_usd` 中位 **4.76U** vs 常规单 4.68U，**比值 1.02**（若半仓生效应≈0.5）。该路径封存窗净 **-31.56U**（WR 58%），最差格 B×LONG×24H 下跌 = 26 笔 35% 胜率 **-34.68U**——**在全仓风险下亏出来的**。此路径 `backtest.py` 零引用，从未被回测。

第二重要：**RS 空槽半仓填充标志同样丢失**（`rs_fill` 不是 TradeEvent 字段，OrderIntent 序列化丢弃），杠杆安全降档在 `agent.py:6596-6601` 被跳过后 Zero-Liq 钳制把宽止损压到 3.33%、数量放大 ~2.1 倍——与 11-18 后"止损占比 26%→42%、平均亏损加深"的出场侧现象直接同源。

第三重要：**防同向聚集的 mr_cluster 预算控制自身半残**——引擎分类读取不存在的属性恒返回 "MR"（TREND 仓错算）、杠杆缺省 30x/1x 不一致造成最高 30 倍低估、首笔超限单可自抬上限通过、滚动窗口重启清零、预检无锁且 permit 以 risk=0 占位（TOCTOU）。本应阻止 11-20 式"一个 BTC 段干掉多笔同向仓"的机制，恰恰在那类日子最靠不住。

## 1. 数据侧：入场质量分解（封存 290 笔）

| 切片 | n | WR | 净额 |
|---|---|---|---|
| entry_mode=MR_EDGE（几乎全部） | 282 | 62% | **-7.39U** |
| sizing=P0_ALIGNED_MR | 150 | 58% | **-31.56U** |
| sizing=常规 | 140 | 66% | +24.24U |
| B×LONG×P0×lean24h=DOWN（最差格） | 26 | 35% | **-34.68U** |
| A SHORT（最好格） | 76 | 78% | +74.88U |
| A LONG | 42 | 57% | -20.05U |

- **MR_EDGE 入场族整体无净边际**（282 笔 -7.39U）：A 段盈利来自空头方向性风，不来自入场信号族本身。
- tier 结构倒挂（68 笔可关联）：S 7 笔全胜 +3.81U；B 22 笔 77% +0.93U；**A 39 笔 46% -20.56U**——亏损集中在中间档；omega≥3.5 是唯一干净为正的桶。
- 信号漏斗：W48/W49 每周 2600-3500 笔确认信号仅执行 31-49 笔（**1.2-1.9%**），EXPIRED（1563/2382）与 P0GuardBlock（843/506）为最大拦阻项。

## 2. 门控与仓位链（代码侧）

### 2.1 门控总量
MR 开仓端到端 **46 道串行检查**（4 阶段；evaluate_open_quality 内 16 道子门；worker 最后一公里再重跑 P0 check、MR cluster 等）。fail-open 与 fail-closed 混用：clock_skew（agent.py:5107）、positions_unknown（5220）、regime_conservative（5285）、weak_bias_counter_cap（5625）、margin_pool（5862）、btc_momentum（open_quality.py:683）等**异常时放行**。

### 2.2 CRITICAL：三处尺寸/风险失效（均已二次核验）
1. **`entry_mode` 覆写**（agent.py:5459-5463）：`cur_mode not in TREND_STAGES → evt.entry_mode = perm.entry_mode`。P0_ALIGNED_MR 不在 TREND_STAGES，被改写为 MR_EDGE/NORMAL → agent.py:5572/5774/6845/6924、order_worker.py:294 的 P0 检查全部失活。**半仓（0.5x→1.0x）与 2 槽上限（→4）同时失效**。生产实证见 §0。
2. **`rs_fill` 序列化丢失**（agent.py:5652 setattr → trader.py:148-196 TradeEvent 无此字段 → asdict 丢弃 → order_intent.py:699-734 重建不含）：agent.py:6931 恒读 False → **RS 空槽填充按 1.0x 风险执行**（设计 0.5x）。
3. **杠杆安全降档跳过**（agent.py:6596-6601）：`_safe < V5_OPEN_MIN_LEVERAGE(10) <= 当前杠杆` 时**保持 18x 不降不拒**；随后 `calibrate_stop_loss`（6725-6764）把逻辑止损钳到 `0.6/18=3.33%`，`max_qty` 放大 ~2.1 倍——同样美元风险下，名义/杠杆翻倍、**止损被打概率翻倍**。

### 2.3 HIGH
4. `check_mr_session_drift_gate` 漏传 `entry_mode`（open_quality.py:772-779）：第 16 道门带 P0_ALIGNED_MR 放行（directional_guard.py:1677-1695 的 aligned_broken_ok 路径），此处重查时又拒绝——同一候选一次放行一次拒绝，行为取决于调用顺序。
5. `strategy_risk_pct` 反馈环（agent.py:6903-6937）：先被 `risk_budget_usd/available_balance`（可用而非总余额）覆写，再 `min(·,0.02)`，再乘 `risk_mult`——symbol_confidence 缩过一次的仓位可能被 risk_mult 再缩（0.25x 而非 0.5x）；post-sizing MR cluster（7106-7116）用可用余额当钱包且丢 risk_mult，产生假阳性拦截。
6. **陈旧数据假新鲜**：Breadth/BtcShock/BtcReversal/BookSpine 四个管理器 `__init__` 用 `ts=time.time()` 占位，启动后 180s 内空快照通过新鲜检查（breadth_manager.py:42 等）；heartbeat.py:420-483 ticker 拉取失败时用无 TTL 的缓存仍打新时间戳；directional_guard.py:1138-1141 `_ticker_24h_book` 强制 `fresh=True` 且无 TTL。
7. 3m 与 4H 偏好源混用：agent.py:5295 传 3m EMA200 偏好给 regime/CN breadth 门，open_quality.py:243-268 用 4H 组合偏好——同一决策链两种 BTC 方向口径（9 月审计遗留未修）。

### 2.4 自我缴械的门（输入被覆写后检查）
- `open_quality.py:613-618`：engine_source∈{MR,TREND} 时强制 `market_flat=False` → FlatBlockAll/FlatBlockTierB/FlatOmegaTooLow 对 MR 全部死代码。
- `open_quality.py:1014-1015`：TREND 路径 symbol_bias 为 FLAT 时覆写为 side → SymbolTrendRequired 永不触发。
- `mr_cluster.py:555-557`：首个超限开仓自我抬高 `max_win` 后通过检查。
- `open_quality.py:907`：`check_oscillating_trend_counter_open` 是前一门的完全重复。

### 2.5 环境变量默认值分裂（同一变量多文件不同值）
| 变量 | 分裂值 |
|---|---|
| SIGNAL_TIER_S_OMEGA | 3.5 / 0.0 / 3.0 / 2.0（4 处） |
| SIGNAL_TIER_A_OMEGA | 2.0 / 0.0 / 1.25 / 1.0（4 处） |
| V5_OPEN_MIN_OMEGA | 1.5（open_quality 3 处）vs 1.0（trader/启动脚本/run_env） |
| V5_LIVE_RISK_PCT | 0.02（线上）vs 0.05（runtime_pin 平价回退，2.5 倍） |
| OPEN_ALLOW_TIERS | "SA"（代码默认）vs "SAB"（线上）——不设环境变量时 B 档被静默全拒 |
| V5_GHOST_GUARD_EXEMPT_OMEGA | 8 vs OPEN_MAX_OMEGA 25：**Ω∈[8,25) 的入场静默绕过 Ghost Guard** |
| V5_MAX_CONCURRENT_POSITIONS | 6（constants.py）vs 7（线上） |

另：`MIN_BARS_BEFORE_TRADING` 在 run_env.json 里但无任何代码读取（死变量）。

### 2.6 未提交改动（当前工作区 vs HEAD，即线上增量）
- portfolio_risk_budget.py（+75/-13）：stop 覆盖检查改为"任一端点成功即确认"、新增 `release_reserved_unsent()`——方向合理。
- directional_guard.py（+34/-10）：IMPULSE_4H_REVERSAL 不再给反向 ALLOW、GUARD_DOWN/UP 显式禁新多/新空。
- live_gate.py（+14/-2）：breadth/RANGE 抖动不再把 EXIT 降级为 PROTECT——防止闪断平仓。
- **这些改动没有 commit，无法与绩效段对应**（版本化问题第三次强调）。

## 3. 开仓控制流（confirm_queue / open_selection / mr_cluster / 幂等性）

### 3.1 幂等性底盘（值得肯定）
防重复开仓有五层真实保护：confirm_queue 持久化 NO_REOPEN 状态闩锁（CLAIMED/INTENT_CREATED/SUBMITTING 不可降级）；order_intents.json 在 `place_market_order` **之前**落盘 `SUBMITTING`+`submit_attempted_at`（重启后严格走 reconcile 不重发）；启动时恢复槽位与止损风险占位；确定性 clientOrderId（V5O+sha1(signal_id)）提供交易所侧幂等；开仓前交易所仓位权威守卫拦同向重复。棒级去重（ts_ms==last 丢弃、乱序丢弃、REST 回填冻结）确定性无吞异常。

### 3.2 幂等性缺口（6 处）
1. **`_mark_submit_attempt` 写盘失败仍发单**（agent.py:652-666）：intent 状态异常被吞后照样 `place_market_order`——磁盘写失败时重启看到 submit_attempted=None 可能重发，只剩交易所 coid 去党和仓位守卫兜底。
2. **轮换在 claim 之前**（agent.py:5670-5772 → 574）：同一 4h 桶内开平后新信号会先**市价平掉轮换受害者**，然后才被 `CONFIRM_CLAIM_DENIED` 拒绝——白平一次真仓位。
3. **终态 intent 复用泄漏幽灵仓**（order_intent.py:339-340 + order_worker.py:441）：confirm_queue 缺行而 intents 有终态 ACK 时，worker 直接返回，不 abort 不释放——留下未确认 `_position` + 600s 槽泄漏，等心跳 force_flatten 还会错误施加冷却。
4. **confirm_queue 读-改-写无锁**（confirm_queue.py:368/411/772/888）：upsert/drop/release/mark 在 `_IO_LOCK` 外 load，与 claim/expire 存在丢更新窗口。
5. `release_unsubmitted_claim` 与内存 trader 状态不同步：worker 预提交失败后队列行回到 CONFIRMED 但 trader 侧已 abort，孤儿行挂到重启。
6. trader.py:1244 忽略 confirm_queue 写失败；agent.py:584 对非 claim 异常 fail-open。

### 3.3 mr_cluster（同向聚集预算控制）——设计正确，实现半残
该模块本应防止 11-20 式"一个 BTC 段干掉多笔同向仓"，但其自身有 5 个已核验缺陷：
1. **`_agent_engine` 恒返回 "MR"**（mr_cluster.py:247-256）：检查的三个属性（`trader._pending_engine`、`state.engine_source`、`ag._last_engine_source`）在代码库中**不存在**（真实字段是 `_pending_origin_engine`/`_position.engine_source`）——TREND 仓被错算进 MR 集群。
2. **自抬上限**（554-559）：首笔超限单把 `max_win` 抬到自身后通过窗口预算。
3. **杠杆 0 的 30 倍低估**（108 vs 133）：estimate 按 30x、slot_risk 按 1x，`min()` 取到 1x 值。
4. **`_RECENT_OPENS` 内存态重启即失**：12 分钟滚动窗口清零。
5. post-sizing 检查用可用余额当钱包且丢 risk_mult（agent.py:7106-7116），保证金占用后产生假阳性拦截。

### 3.4 open_selection（RS 相对强度选优）——批处理机制实际失效
1. **WS 分片串行化击穿批处理**：每条 WS 连接 8 个 symbol 顺序 await `on_kline`；第一个进 `choose_open_candidate` 的 symbol 睡 6 秒时，同分片其余 7 个进不了同一批（REST 轮询模式下每批恒为 1）——**选优退化为单候选**，6 秒等待只留下延迟。
2. **无排名填充者击败有排名候选**（open_selection.py:123-141）：`pool = ranked_in_slots or ranked_any` 会把 rank>slots 的优选候选挤掉，再用方向不符的 allow_fill 填充者补位——违反自己的"Ranked candidates always win"注释。
3. 半仓标志 `rs_fill` 死亡（§2.2-2），填充者全仓。
4. 取消的等待者仍占批槽位（162-172）；矩阵年龄 1ms 负偏移即 RS_UNKNOWN 否决（与文档"UNKNOWN 永不独立否决"矛盾）；损坏 JSON fail-closed 但坏 rank 抛异常 fail-open——同一功能两种失败方向。

### 3.5 竞态
- **mr_cluster TOCTOU**：预检（5585）无锁无占位 → open_selection 睡 6 秒 → permit 以 risk_usd=0.0 占位 → 真实风险直到 worker 的 admit_sized_risk 才入账——跨分片多 symbol 可同时看到"$0 已占风险"全部过检，worker 串行处再批量拒绝（配合 3.2-2 的轮换，可能已经平了受害者）。
- **心跳仓位缓存 900 秒**（exchange_position_guard）：开仓守卫信任最长 15 分钟的心跳快照，外部手动仓/刚成交未入快照的仓位可绕过重复开仓检测。
- CAP_CULL 暂停只在 acquire_permit 检查，已入 worker 队列的 intent 不复查。
- **`fail_closed` 抹掉真实仓位状态**（order_worker.py:556-561/666-671 + agent.py:6127-6187）：DUPLICATE_OPEN/反向平仓失败后无条件 `position_open=False`，把交易所真实持仓从本地状态/看板藏到下一次心跳。

### 3.6 未提交改动的意图（当前工作区增量，均合理但未版本化）
open_selection 批窗 20s→6s（防 25s 硬超时丢候选）；mr_cluster 新增 0.75R/1R/1.5R 影子额度遥测（mr_cap_shadow.jsonl）；confirm_queue 持久化 entry_source/impulse 元数据 + impulse_switch_pause 防重启复活；agent 预检入口新增 impulse 暂停检查、算法单刷新限 4s；position_caps 账户快照超时且无本地仓时不再扇出 24 个逐币请求。

## 4. 改进建议

### 立即修复（bug，不属参数变更）
1. **§2.2-1 entry_mode 覆写**：`TREND_STAGES` 判断前保留 P0_ALIGNED_MR（或把覆写改为仅当 perm.entry_mode 非空且 evt.entry_mode 为空时）。修完后 P0 路径才真正以半仓+2 槽运行——但注意：修复本身会改变风险特征，需按"重开半仓"观察而非回溯推断。
2. **§2.2-2 rs_fill**：加入 TradeEvent 字段或写进 intent payload（`entry_source`/`impulse_switch_side` 同样在重建时丢失，一并处理）。
3. **§2.2-3 杠杆跳过**：`_safe < MIN_LEVERAGE` 时应拒单或用可用杠杆+宽止损，而不是保持高杠杆+钳窄止损。
4. **§3.2-2 轮换顺序**：`claim_confirmed` 必须先于轮换平仓，否则 4h 桶冲突会白平真仓。
5. **§3.5 fail_closed 抹状态**：DUPLICATE_OPEN 分支不应把 `position_open` 置 False（交易所有真实仓位）。
6. **§3.2-1 发单顺序**：`_mark_submit_attempt` 写盘失败必须中止发单（当前吞异常照发）。
7. **§3.3 mr_cluster**：修 `_agent_engine` 属性名（当前恒 "MR"）、统一 leverage=0 缺省、删自抬上限、`_RECENT_OPENS` 落盘；post-sizing 用总余额并带 risk_mult。
8. **§3.4 open_selection**：修 pool 选择逻辑（ranked 优先于 fillers）；WS 分片串行化不解决则批处理形同虚设——要么按分片并行 on_kline，要么承认单候选模式去掉 6 秒等待。
9. **§3.2-4 confirm_queue IO 锁**：读-改-写全部收进 `_IO_LOCK`。
10. **允许清单 fail-open**（helpers.py:535 + agent.py:5496）：空清单=全部允许且键名不一致（读 "symbols"/"allow"，不读 orchestrator 检查的 "allow_symbols"）——当前 `open_allow_symbols.json` 恰好为空，即全币种放开；需要显式决定策略。
11. Ghost Guard 豁免 8 与 OPEN_MAX 25 对齐；四个事实管理器的 init 假新鲜 + ticker 缓存 TTL；开仓守卫 900s 仓位缓存降龄。

### 策略层（证据驱动，需预注册/影子，不直接上线）
6. **P0_ALIGNED_MR 路径存废**：修 bug 前它以全仓亏 -31.56U；修 bug 后它也是从未回测的实盘独有路径。建议：先修 bug 让它以设计风险运行，同时照 5656063 的 OOS 格式做预注册有效性研究；研究未过前把 `V5_P0_ALIGNED_MR` 置 0（这是恢复设计意图，不是新参数）。
7. **A 级 tier 审查**：39 笔 46% 胜率 -20.56U 集中在中间档；S/B 两端反而为正。预注册研究 tier 阈值（4 处默认值先统一）。
8. **EXPIRED 占漏斗 60%**：3935→2382 笔确认信号 TTL 内未完成确认——确认棒数/TTL 的机会成本需要一次复放量化（用现有 trail_replay 管线即可，不选参）。
9. 门控从 46 道做减法：删除死代码门（FlatBlock×3、oscillating 重复门）、统一 fail-open 策略为白名单制——饥饿即逆选择（1.2-1.9% 执行率）。

### 工程卫生
10. 环境变量默认值统一为单一常量源（§2.5 表全部收口）。
11. **全部未提交改动 commit 打 tag**——本次审计的代码结论全部基于无法追溯版本的工作区，这是第四次强调。

## 5. 与既往审计的关系
- 9 月审计的 P0-6（omega-900/OpenMax 分裂）现状：OPEN_MAX_OMEGA 已统一为 25，但 Ghost 豁免 8 的新分裂出现。
- 9 月"B10 P0_ALIGNED_MR 为实盘独有路径"——本次以生产数据确认其规模（150/290 笔）与全仓风险实况。
- 11 月"多单漏损翻倍"的微观机制补全：全仓 P0 多单（§0）+ 杠杆钳窄止损放大 knockout（§2.2-3）。
