# THREE EARLY TREND ENGINE V1.1 — P2 验收

> 日期：2026-09-11  
> 范围：日线与 4H 压力账本、逐时点因果回放。  
> 边界：SHADOW ONLY；不输出开仓权限，不进入现有交易链。

## 1. 当前裁定

```text
P1 SHADOW SCHEMA          = PASS
P1R INCIDENT REPRODUCTION = PASS
P2 PRESSURE LEDGER        = PASS
THREE EARLY CAPABILITY    = NOT YET EVALUATED
20:54 CHASE BLOCK         = NOT YET EVALUATED
PAPER                     = HOLD
LIVE                      = DENIED
```

P2 只证明压力可以使用当时可见输入确定性重建，不评价压力是否具有预测价值，也不评价是否应开仓。

## 2. P1 语义修订

1. 旧系统没有组合级 Entry Arm，事故事实记为 `legacy_arm=ABSENT`。新合同适配器可以把缺失 Arm 视为不满足新合同，但不能声称旧系统违反当时存在的 Arm 规则。
2. `DISARMED → PREARMED → ARMED → CONSUMED` 是成功提交路径，不是完整生命周期。`PREARMED/ARMED → DISARMED` 可因数据过期、证据失效或风险中断立即发生；`CONSUMED` 不可直接回到 `ARMED`。

## 3. 数据合同

关联数据集：

- `tests/fixtures/three_early/incident_20260910_2054_market.jsonl.gz`
- `tests/fixtures/three_early/incident_20260910_2054_market_manifest.json`
- 覆盖：2026-06-01 至 2026-09-11，共 48,801 根 BTCUSDT 3m K 线，超过 90 天前置历史。

事故原夹具保持独立且原字节未改：

```text
tests/fixtures/three_early/incident_20260910_2054.json
SHA256 = 1c2b12e80ba6c43233a5537782ca2c7cbdaed8bb9e4a5b5aa2fc4ff01b21027a
```

历史 parquet 没有真实网络到达时间，所以本次只能标记：

```text
replay_mode = DELAY_ASSUMPTION_REPLAY
arrival_time_ms = close_time_ms + 1000
```

不能称为当时数据可见性的精确复现。

## 4. 压力记录

每个日线和 4H 快照分别记录：

- `as_of_ms`
- 市场事件时间 `market_event_time_ms`
- 数据到达时间 `observed_at_ms`
- 最后一根已确认聚合 K
- 当前发展中聚合 K
- 多空压力水平与变化率
- 主导方向持续窗数、持续毫秒
- 反证列表与组件明细
- 输入指纹、算法版本、延迟假设

压力算法仍是 `diagnostic-pressure-v1-unregistered`。P2 不注册分数门，不输出 `BUILDING`、`EARLY_CONFIRMED`、`EXTENDED`、Entry Arm、`entry_action` 或 `CHASE_BLOCK`。

## 5. 因果与不重绘

- 每次快照只消费 `arrival_time_ms <= as_of_ms` 的 3m K。
- 日线/4H 已收盘聚合只有在完整包含 480/80 根 3m 且桶结束不晚于 `as_of` 时才进入 confirmed。
- 当前日线/4H 只进入 developing，不能伪装成 confirmed。
- 截断输入回放与包含未来数据的全量回放，在相同 `as_of` 输出完全一致。
- 给输入追加未来数据后，既有快照与输入指纹不变。

20:54 快照中，当前日线只消费 258 根已到达 3m，当前 4H 只消费 18 根；均为 developing，不使用后续最终收盘。

## 6. 隔离

实现位于 `engine/three_early_shadow/pressure.py` 和 `p2_replay.py`。它们不导入：

- `engine.live`
- `engine.trader`
- `engine.capital_opportunity`
- `engine.orthogonal.runtime`
- `engine.orthogonal.live_gate`
- `engine.orthogonal.decision_engine`

生产 `agent.py`、`trader.py`、`orchestrator.py`、正交 runtime/live_gate/decision、资金层和 `start_live14.ps1` 均不引用 shadow 包。

输出固定：

```text
grants_entry_permission = false
order_intent_id = ""
```

## 7. 后续验收措辞

P3 应：

> 检验瀑布前是否出现更早的合法权限，以及 20:54 是否应关闭追空；两者是待验证假设，不是必须算出来的预设答案。

“趋势仍空但已经延伸”和“开仓权已经消费”是两条独立阻断理由。P3 不得为了通过验收而强制同时输出 `STRONG + EXTENDED + CONSUMED`。

## 8. 自动验证

```text
python -m pytest \
  tests/test_three_early_shadow_p1.py \
  tests/test_three_early_shadow_p1r.py \
  tests/test_three_early_shadow_p2.py \
  tests/test_three_early_shadow_isolation.py -q

29 passed
```
