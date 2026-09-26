# P4 结构前置事件发现

```text
P3.10 PROBE VALUE              = COMPLETE
CURRENT SCORE FAMILY           = PROBE_LACKS_VALUE
THRESHOLD / WEIGHT SEARCH      = STOP
BUILDING / PROBE               = RETIRED AS ENTRY SIGNAL
P4 STRUCTURAL EARLY-EVENT      = DISCOVERY_RAN
HARD_ACCEPTANCE                = FAIL
FORMAL OOS / PAPER             = HOLD
LIVE                           = DENIED
```

**裁定：** 旧评分路线结束，但“三个早”项目没有结束。下一阶段从结构事件重开，不再从分数阈值重开。

现有 `persistence_axis / acceleration / BUILDING / PROBE` 主要描述已经发生的趋势，不具备稳定领先。问题不是误报特别多，而是**在真正趋势里也普遍晚于突破**。

预注册：`tests/fixtures/three_early/p4_preregistration.json`。失败基线：`analysis/three_early_p4_20260911/p4_failed_score_baseline.json`。本轮 JSON：`analysis/three_early_p4_20260911/`。

```text
python -m analysis.three_early.run_p4_structural_discovery
```


---

## 1. 保留与封存

| 对象 | 处置 |
|------|------|
| 日线/4H 压力账本 | 保留，只回答长期压力是否积累、结构事件是否顺着高周期；**不能直接触发开仓** |
| as-of、不重绘、事件簇、P3.8D 资格合同 | 保留 |
| 六轴状态、Arm 生命周期、Extension 框架 | 保留基础设施，**暂停选择** |
| Build Score、Persistence、PROBE | **封存为失败基线**，禁止换权重/阈值继续搜索 |

第一阶段不接 Arm、Extension、杠杆或收益模拟。先证明结构事件本身有领先信息。

---

## 2. 第一轮只研究四类前置事件

定义冻结在预注册里。确认时间 = 事件在 as-of 15m 上可确认的 `available_at_ms`。摆动左右各 2 根，确认在右窗最后一根。失败收复用局部 8 根，刻意与 P3.6 的 16 根结构位区分，避免和 `BREAKOUT_TIME` 撞车。

| 结构事件 | 空头 | 多头 |
|----------|------|------|
| 反弹/回撤衰减 `DECAY` | 最近 3 段反弹高度严格递减，持续根数与量能非增 | 最近 3 段回撤深度严格递减，持续根数与量能非增 |
| 关键位重复测试 `RETEST` | 近摆动低点聚在 0.25 ATR 内至少 3 次，反弹幅度递减，收盘仍未打穿 | 近摆动高点聚在 0.25 ATR 内至少 3 次，回落幅度递减，收盘仍未打穿 |
| 失败收复 `FAILED_RECLAIM` | 局部支撑跌破后 2 根无法收回结构且收在滚动 VWAP 下 | 局部阻力突破后 2 根回踩不失守且收在滚动 VWAP 上 |
| 压缩与释放准备 `COMPRESSION` | 8/24 根区间比 <0.45，收盘压在 24 根下沿 25%，贴近支撑且尚未打穿 | 对称地顶在阻力上沿 |

本轮不为过门改这些常数。

---

## 3. 时间合同

```text
WATCH_TIME         = 该方向第一个结构事件可确认的时间
DETERMINATION_TIME = 至少两个独立结构族形成一致方向的时间
ENTRY_TIME         = 已有确定失效位，且尚未突破，或突破后 1 根 15m 内仍可执行
BREAKOUT_TIME      = 冻结 P3.6 预注册结构位首次有效突破（不从分数重算）
```

`ENTRY_TIME` 晚于突破 + 1 根 15m = `CHASE_NOT_EARLY`，不得冒充早进场。无事件必须标 `MISS_NO_WATCH` / `MISS_NO_DETERMINATION` / `MISS_NO_ENTRY`，不得从领先中位数里删掉。

领先仍用 P3.8A：`breakout − event`，**正数才是提前**。

硬验收只看：

1. `WATCH_TIME` 是否在多空两侧稳定早于突破（有事件样本的中位领先 > 0）；
2. `DETERMINATION_TIME` 是否在多空两侧都具有正领先；
3. `ENTRY_TIME` 是否给出明确失效位，并且追单不能算早进场。

样本仍是 P3.8A/P3.8D 冻结 52 Macro，分折沿用 P3.9 的 `DEV_TRAIN_P39` / `DEV_VAL_P39`。

---

## 4. 本轮结果（冻结 52 Macro，未调参）

```text
VERDICT = STRUCTURAL_EVENTS_LACK_LEAD
```

硬验收：

| 问题 | 全样本 | 验证折 | 过门 |
|------|--------|--------|------|
| 1. WATCH 多空中位领先 > 0 | UP **+180** 分钟（22 早 / 9 晚 / 0 漏报）；DOWN **+75**（13 早 / 8 晚 / 0 漏报） | UP +90；DOWN +90 | 是 |
| 2. DETERMINATION 多空正领先 | UP **−30**（11 早 / 15 晚 / 4 漏报）；DOWN **−105**（6 早 / 13 晚 / 2 漏报） | UP −150；DOWN −15 | **否** |
| 3. ENTRY 有失效位且追单不冒充早进场 | 计入早进场的样本失效位缺失 = 0；追单标成 EARLY = 0 | 同 | 是 |

追单本身很多：UP 15、DOWN 13 个 Macro 的确定时刻已在突破 +1 根 15m 之后，记为 `CHASE_NOT_EARLY`，没有写进 `ENTRY_TIME`。

完整 JSON：`analysis/three_early_p4_20260911/p4_summary.json`、`p4_per_macro.json`。

### 4.1 不要把 WATCH 过门读成“已经能早确定”

WATCH 零漏报、中位为正，主要是因为 **`FAILED_RECLAIM` 在局部 8 根上很勤**：首次事件 UP 22/31、DOWN 17/21 都是它。`RETEST` 本轮一次都没出现。`DECAY` 作首次事件只有 UP 6、DOWN 4。

两个独立族对齐之后（DETERMINATION），时间又回到突破附近或之后。也就是：

> 单一局部恶化可以早于突破出现；第二族一致方向，在这套冻结定义下仍然普遍不早。

这与 P3.10 的失败同构：不是完全没有事件，而是**能当“确定”的那一层没有稳定领先**。本轮不为过门放宽第二族、也不为过门收紧失败收复。

按簇类型看更清楚（开发观察，不是新验收）：

| | n | WATCH 提前 | DETERMINATION 提前 |
|--|--:|--:|--:|
| PULLBACK 续涨/续跌 UP | 9 | 9 | 8 |
| PULLBACK DOWN | 3 | 3 | 3 |
| TREND UP | 22 | 13 | **3** |
| TREND DOWN | 18 | 10 | **3** |

回撤续走簇上结构事件更早；正统 TREND 簇上第二族仍然晚。

### 4.2 日线/4H 只作背景

WATCH 时与高周期同向：UP 21/31、DOWN 12/21。确定时 UP 21/27、DOWN 12/19。所有快照 `grants_entry_permission = false`，没有用压力触发开仓。

### 4.3 第一阶段结论

结构事件**有**可计算的发生时间，WATCH 层按登记口径早于突破；但 DETERMINATION 在多空两侧都没有正领先，硬验收失败。后面的开仓权、Arm、杠杆、收益模拟仍然没有研究基础。

下一刀如果还做 P4，应先回答：`FAILED_RECLAIM` 是否只是局部噪声、`RETEST` 为何全灭，而不是回去改分数权重。
