# 事故补丁冻结（2026-08-23）

状态：正式冻结，作为 `ORTHOGONAL_STATE_BASELINE_20260822.md` 的安全补丁  
交易代码：本文冻结时不自动改实盘；落地需另令  

根因四词：**数据失效后放行、时间尺度串层、当前冲突不否决、仓位来源不持久化。**

不是 CoinTrend 方向完全算错，也不是再加一个 STRONG 标签。

---

## 一、BTC 失联：阻断所有新开

`last_btc_ts=0` 或超过有效期，或数据源未 READY →

- `BTCShock = UNKNOWN`
- `PortfolioEngine = NONE`
- `EntryMode = BLOCKED`
- `CurrentEntryGate = UNKNOWN`

同时禁止：趋势新开、MR 新开、FAST_PROBE、加仓和补仓。

已有仓不自动平，统一 `PROTECT`。恢复后不得立刻放行：必须拿到新的**已完成** BTC 3 分钟 K，并完成数据质量确认。

有效性按「最后一根已完成 3 分钟 K 的事件时间」判断，不看进程心跳或本地接收时间。

原因：失联时无法知道是否正在冲击。只禁趋势、放开 MR，会在暴跌里继续触边抄底。

---

## 二、72 小时彻底退出 MarketBreadth

广度只回答：现在全市场资金是否同向。

使用（截止最后一根已完成 3 分钟 K）：

- 最近 4 小时 / 8 小时标准化收益
- UP / NEUTRAL / DOWN 票（自身波动中性区）
- 中位标准化收益（截尾）
- 同向成交额（权重封顶）
- 广度变化速度与连续窗口

72 小时只作 CoinTrend 慢证据之一，且必须波动率标准化，**不能单独决定 UP/DOWN**，**不得维持当前 RISK_ON**。

今天：72h 20/23 仍正、近 8h 大面积转弱 → 不得输出当前 RISK_ON。

---

## 三、CurrentEntryGate（入场否决层，不是第五个市场状态）

输出：`PASS / BLOCK / PROBE_ONLY / UNKNOWN`

不改变 CoinTrend、MarketBreadth、PortfolioEngine。只有否决权和降级权，**没有独立授权反向开仓的权力**。

全市场闸：近窗广度是否连续恶化、中位是否翻向、同向量能是否退潮、BTC 是否 READY、是否 Shock/FAST_TRANSITION。

单币闸：近 4h/8h 方向、1 日作慢背景、是否与 CoinTrend 冲突、是否远离合理入场。

多头权限（空头对称）：

| CoinTrend | 近 4/8h | 1 日 | 当前广度 | 权限 |
|---|---|---|---|---|
| UP | 同向 | 同向或不冲突 | 稳定 RISK_ON | NORMAL_TREND |
| UP | UP | DOWN | 未改善 | BLOCKED |
| UP | UP | DOWN | FAST 确认且持续改善 | 最多 FAST_PROBE |
| UP | DOWN | 任意 | MIXED / RISK_OFF | BLOCKED |
| UP | 数据不足 | 任意 | 任意 | BLOCKED |

SUI：8h=UP、1d=DOWN、综合 FLAT → 不得 NORMAL_TREND LONG；无快路径确认则 BLOCKED。

---

## 四、两条转向路径

**自然转向（无 BTC ±2%）：**  
RISK_ON → 近窗同向下降 → 中位转弱/翻负 → MIXED → 下跌扩散确认 → RISK_OFF。

RISK_OFF 可立刻禁新多，**不能单独授权全组合趋势空**。

| 变化 | PortfolioEngine |
|---|---|
| RISK_ON 开始恶化 | NONE（停趋势多） |
| MIXED 尚未确认震荡 | NONE |
| RISK_OFF 但下跌趋势共识不足 | NONE |
| RISK_OFF + 组合下跌趋势确认 | TREND_DOWN |
| MIXED 持续且确认无趋势 | MR |

**冲击路径：** BTCShock → OBSERVING → FAST_TRANSITION → 24 币扩散 → FAST 方向。负责突发；自然路径负责渐进。

---

## 五、仓位归属不可重算

按批次持久化，重启从账本恢复，禁止按当前标签认领：

`origin_engine, entry_mode_at_open, entry_direction, permission_snapshot_id, portfolio_regime_at_open, confirmation_source_at_open, strategy_version, opened_at, fast_transition_id`

- 趋势仓只走趋势生命周期
- MR 仓只走 MR 阶梯
- FAST_PROBE 失败必须退出
- 全局风险与已确认快速反转可覆盖原引擎
- 缺来源 → `LEGACY_UNKNOWN`，保护，禁止猜归属

`entry_mode_at_open` 不随 4 小时确认覆盖。可另记 `current_position_mode` / `promoted_from`。

---

## 六、这些项前移为 P0 安全正确性

立即纳入 P0：

1. BTC 观察者 READY/STALE/UNKNOWN 及全引擎 fail-closed
2. 72 小时退出 MarketBreadth
3. CurrentEntryGate
4. origin_engine 与 entry_mode_at_open 持久化
5. 近窗广度恶化时 PortfolioEngine 先切 NONE
6. 对应原因码与决策快照

完整 FAST、相关/Beta、分阶段加仓仍属 P1/P2。

---

## 七、今天事故验收

| 回放条件 | 必须结果 |
|---|---|
| last_btc_ts=0 | 全部新开 BLOCKED（趋势和 MR） |
| BTC 数据过期 | BTCShock=UNKNOWN，不得沿用旧 RISK_ON |
| 72h 仍多、近 4/8h 广度转弱 | 不得仅凭 72h 维持趋势多权限 |
| CoinTrend=UP、8h/1d 冲突、综合 FLAT | 不得 NORMAL_TREND LONG |
| SUI/XRP 15:09 原始快照 | 必须 BLOCKED 并留下原因码 |
| RISK_ON 连续两窗恶化 | 至少 PortfolioEngine=NONE，停新多 |
| 无 BTC 冲击但 24 币持续普跌 | 允许广度自然转 RISK_OFF |
| RISK_OFF 但下跌趋势未确认 | 禁多，不得自动开趋势空 |
| AAVE/ENA 重启 | 原引擎、原 EntryMode、原始决策版本必须恢复 |
| 历史仓缺归属 | LEGACY_UNKNOWN 并保护，不得猜成 MR 或趋势 |

固定事故原因码：

- `BTC_DATA_UNKNOWN`
- `CURRENT_DIRECTION_CONFLICT`
- `BREADTH_DETERIORATING`
- `POSITION_PROVENANCE_UNKNOWN`

---

四层职责不变：CoinTrend 保存慢事实；近窗广度表达当前市场；CurrentEntryGate 负责当下否决；BTC 数据异常做全局禁开。不新增趋势标签。

---

## Landed (P0 safety in code, 2026-08-23)

代码已落地：BTC READY/STALE/UNKNOWN fail-closed、72h 退出 MarketBreadth、CurrentEntryGate 否决层、广度连续恶化切 NONE、仓位 origin/entry_mode_at_open 持久化、ENFORCE=1 的 live_gate/pre_open 消费这些闸。

**实盘进程需要重启后才会加载本补丁。本次未重启 live，也未 commit/push。**

## Wiring (2026-08-23): observer singleton == runtime.btc_quality

Live `btc_observer.feed_ohlcv` writes `get_btc_quality()`. `OrthogonalRuntime` must bind `self.btc_quality = get_btc_quality()` — a second `BTCQualityObserver()` left `last_btc_ts=0` because BTCUSDT is observer-only, not a trade agent.

The same observer completed-3m path also calls `get_runtime().shock.on_btc_3m` (and P2 `beta.on_btc_ret`) so FAST/shock `last_bar_ts` is not stuck at 0. `maybe_record` BTC updates stay as idempotent second writes on that same object. BTC stays off the trade whitelist. P0 unchanged: `last_btc_ts=0` / UNKNOWN still blocks all new opens.

