# P0 事实链修复变更记录（2026-08-25）

背景：08-23 15:12 后零新开仓。排查确认三层根因：
1. 行情链路单点（WS 被禁用、REST 全部共用一个 session/信号量，行情轮询阻塞心跳并饿死账户/订单请求）；
2. 持仓/账户查询失败被当作空仓 → 本地幽灵仓位持续数日，并产生**交易所不存在的假平仓记录**（08-25 晨 6 笔，已污染 exit_audit）；
3. RegimeOverlay 参考资产错误回退到 AAVEUSDT（字母序第一），用单山寨币波动率独立否决全市场。

交易所权威事实（12:25 对账，全部查询成功）：空仓、零挂单、余额 5017.24 USDT、
08-23 23:18（XRP 平仓）后零成交。TAO/LINK/XMR/TIA 交易所 08-22 中午即已 net=0。

本次改动**不含任何策略阈值调整、不关任何 ENFORCE 闸门**。

## 代码变更

### P0-2 持仓 UNKNOWN + 权威对账
- `engine/exit_audit.py`：`ExitRecord` 增加 `verified` 字段；live 平仓先暂存（不进统计、不落盘），
  新增 `confirm_exit()`（交易所确认后提交）/ `void_exit()`（作废留 forensic 痕迹）。
- `engine/trader.py`：live 平仓审计记录改为 `verified=False` 暂存；learning_loop 喂养延迟到确认后。
- `engine/live/agent.py` `_handle_close`：
  - 不再在交易所确认前置 `position_open=False`；
  - 平仓成功 → 置空仓 + `confirm_exit` + learning_loop；
  - 平仓失败 → `void_exit` + `CLOSE_ORDER_UNKNOWN` 事件 + `sync_position_from_exchange()` 自愈。
- `engine/live/agent.py` 新增 `reconcile_against_authoritative_book()`：
  权威账本无该仓而本地认为有 → 清幽灵（不编造交易记录），发 `PHANTOM_POSITION_CLEARED` 事件；
  180s 开仓 grace 豁免。
- `engine/live/heartbeat.py`：bulk 持仓查询成功后对全部 agent 跑权威对账
  （`V5_POSITIONS_RECONCILE_ENABLE=1` 默认开）。
- 开仓侧 POSITIONS_UNKNOWN fail-closed（position_caps）原有，未动。

### P0-3 数据 STALE 冻结 signal_id
- `engine/live/agent.py` `_on_kline_impl`：`trader.on_bar` 产生的 OPEN_* 事件在
  「回补 bar（feed_source=rest_backfill）」或「bar 收盘延迟 > V5_OPEN_BAR_MAX_DELAY_MS（默认
  3×bar 周期+90s）」时被丢弃，并清除 pending 信号（signal_id 源头冻结）；发 `SIGNAL_FROZEN_STALE` 事件。
  CLOSE/REDUCE/TRAIL 不冻结（降风险不受影响）。开关 `V5_OPEN_STALE_FREEZE_ENABLE=1`。

### P0-4 BTC 独立参考源
- `engine/regime_trace.py`：`choose_ref_symbol` 永远返回 BTCUSDT（删除字母序回退）；
  价格序列优先 state 历史，BTC 不在交易列表时用 `btc_observer.recent_closes()`；
  `assess_regime` 支持空 omega（跳过 omega 项，标注 `omega_source=unavailable`）；
  `regime_enforce_should_block` UNKNOWN fail-closed（快照缺失/过期/数据不足 → 拦，
  `V5_REGIME_UNKNOWN_BLOCK=1` 默认开）；非 BTC 参考的快照一律不拦（防回退复发）。
- `engine/live/btc_observer.py`：新增 BTC 3m 收盘序列（dedup、拒乱序）及访问器。
- 测试：`tests/test_regime_conservative_enforce.py` 新增 7 个用例。

### P0-5 连接池拆分 + 心跳不阻塞
- `exchange/binance_client.py`：三个独立 ClientSession/connector——kline（limit 8，total 30s）、
  account（默认池）、order（limit 4，total 45s）；`_pool_for` 路由 + 每池独立信号量/间隔
  （并行会话已加信号量拆分，本次补齐 session 级隔离）。
- `engine/live/heartbeat.py`：WS 兜底轮询改后台任务（并行会话完成），不再 await 阻塞心跳。

### P0-6 订单 UNKNOWN + 幂等
- 开/平/减/止损单的 clientOrderId 幂等对账原有（`engine/order_reconcile.py`）；
  补齐：开仓模糊错误（超时类）对账失败 → `ORDER_UNKNOWN` 事件 + 立即
  `sync_position_from_exchange()` 从交易所领回可能已成交的裸仓。

### 数据完整性（并行会话 WIP 缺口）
- `engine/orthogonal/coverage.py`：币间 watermark 离散度 >1 bar 时不再判对齐
  （原实现漏检「某币领先 2 bar=其余币有洞」）。

## 新增工具
- `scripts/recon_exchange_state.py`：交易所↔本地权威对账（只读）。
- `scripts/net_probe_live_env.py`：同环境并发压测（同解释器/直连配置/超时/并发形态）。
- `scripts/replay_funnel_20260824.py`：08-24 唯一 signal_id 漏斗回放（P2 准备，结论待网络稳定复核）。

## 验证
- 全量测试 277 passed（含新增 regime/observer 用例）。
- 连接池冒烟：kline/account 双池真实请求通过。

## 未做（按指令）
- 未放宽任何策略闸（Orthogonal/TierB/ExtremeMomentumCT/CONSERVATIVE 全部维持 ENFORCE）。
- 未动孤儿进程（44 个 multiprocessing worker 父进程已死、仅本地 socketpair、无外部连接，
  项目归属无法确认 → 只列清单不停止）。
- 08-24 是否误杀：待网络稳定后跑 `scripts/replay_funnel_20260824.py` 复核（首轮纯边际
  CONSERVATIVE 拦截 27 次已列于 audit_funnel_20260824.md）。

## 生效方式
当前实盘进程（12:38 启动）仍运行旧代码，需**重启**后以上修复才生效。
