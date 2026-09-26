# THREE EARLY TREND ENGINE V1.1 — P3 离线诊断

> 日期：2026-09-11  
> 范围：趋势形成识别、最小充分证据、阶段、Extension、影子入场候选与独立 Arm 消费。  
> 边界：SHADOW ONLY；无生产接入、无订单提交、无参数样本外认可。

## 1. 裁定

```text
P1/P1R ENGINEERING                 = PASS
P2 PRESSURE LEDGER ENGINEERING     = PASS
P3 DIAGNOSTIC ENGINEERING          = PASS
P3 INCIDENT EARLY DETECTION        = PARTIAL / NOT ACTIONABLE
P3 INCIDENT ENTRY CANDIDATE        = FAIL (NONE)
P3 20:54 CHASE BLOCK               = FAIL (NOT VALIDATED)
THREE EARLY CAPABILITY             = FAIL IN CURRENT DIAGNOSTIC
FORMAL OOS                         = HOLD
PAPER                              = HOLD
LIVE                               = DENIED
```

工程验收通过只表示实现可复现、因果、隔离且符合影子合同，不表示指标有预测价值。当前事故诊断没有同时满足“瀑布前形成可用候选”和“瀑布尾关闭追空”，因此不能进入 PAPER。

## 2. 冻结合同与数据

- 参数版本：`three-early-p3-diagnostic-v1-20260911`
- 冻结文件：`tests/fixtures/three_early/p3_diagnostic_preregistration.json`
- BTC 日线/4H 压力：P2 的 102 天 BTCUSDT 3m 数据
- 横截面传播：24 币、2026-09-07 至 2026-09-11，共 42,264 根 3m K
- 横截面数据：`tests/fixtures/three_early/p3_cross_market_20260907_11.jsonl.gz`
- 数据 SHA256：`0277f052c2239a5e3911b223c69317b88fba023387323a59fb32867911ee3846`
- 原事故夹具 SHA256 仍为：`1c2b12e80ba6c43233a5537782ca2c7cbdaed8bb9e4a5b5aa2fc4ff01b21027a`

所有历史源均无真实网络到达时间，继续明确标记：

```text
replay_mode = DELAY_ASSUMPTION_REPLAY
arrival_time_ms = close_time_ms + 1000
```

缺少历史盘口、清算流和组合风险快照，所以所有结果固定：

```text
candidate_status  ∈ {ENTRY_CANDIDATE, NO_CANDIDATE}
execution_status   = EXECUTION_NOT_EVALUATED
execution_order_id = ""
grants_entry_permission = false
```

## 3. P3 实现

Build Score 对 UP/DOWN 分别计算并保留：

- 日线压力水平；
- 4H 已确认压力与发展中压力；
- 中周期结构；
- 24 币传播广度及变化；
- ETH/SOL/BNB 核心确认；
- 行为证据；
- 成交参与度；
- 15 分钟、1 小时、4 小时归一化速度。

候选所需三类独立证据为：

```text
structure
propagation
behavior
```

分数高不能越过证据持久性。Extension 独立输出，不与 Arm 消费合并。有效 ATR 使用历史中位数下限；压缩后首次释放有折减项，不能只因旧 ATR 很小直接判为延伸。

影子候选只能从 `ARMED` 消费，生成确定性的 `shadow_intent_id`；旧 FAST_PROBE、旧成交和旧订单 ID 完全不参与新 Arm 消费。测试使用合成候选验证了：

```text
PREARMED → ARMED → CONSUMED
shadow_intent_id = SHD-...
execution_order_id = ""
```

事故窗口本身没有生成候选，所以事故结果中的 `shadow_intent_id` 为空，Arm 也没有被消费。

## 4. 事故时间线（UTC+8）

### 20:15

```text
side       = DOWN
score      = 47.100990
strength   = WEAK
phase      = LATENT
counter    = registered_support_holds
arm        = DISARMED
```

### 20:30

三类证据同时出现，但总分只有 `49.461013`，低于冻结的 BUILDING 门槛 `55`。这证明“证据齐全”和“压力水平足够”被分别呈现。

### 20:45

这是当前参数第一次进入形成态，也是第一次达到早确定：

```text
side              = DOWN
score             = 72.422680
fast_velocity     = +22.961667
medium_velocity   = +57.993007
slow_velocity     = +36.110450
strength          = EARLY_CONFIRMED
phase             = TRIGGER_READY
extension         = 42.416494
evidence_complete = true
arm               = DISARMED → PREARMED
entry_candidate   = NONE
```

相对旧 FAST_PROBE 的 20:54:04.466，方向识别提前约 9.07 分钟，但没有形成影子入场候选。原因不是流动性或组合门，而是 Arm 仅到 `PREARMED`。

### 20:54:04.466

逐毫秒事故时点的真实诊断为：

```text
side              = DOWN
score             = 64.001587
fast_velocity     = -13.920031
medium_velocity   = +17.521399
slow_velocity     = +45.098933
strength          = BUILDING
phase             = RELEASE
extension         = 66.008878
evidence_complete = true
arm               = PREARMED
entry_candidate   = NONE
block_reason      = ARM_NOT_ARMED
```

该结果不能写成 `CHASE_BLOCK`：

1. 阶段是 `RELEASE`，不是 `EXTENDED`；
2. Extension 为 `66.008878`，未达到冻结门槛 `70`；
3. Arm 未消费，不能写 `ARM_CONSUMED`；
4. 没有候选的实际原因只有 `ARM_NOT_ARMED`。

因此本版虽然没有在 20:54 生成追空候选，但并未证明目标中的“延伸阻断”。这是合同假设未通过，不是验收成功。

### 21:15

```text
score = 37.205290
strength = WEAK
propagation counter-evidence = breadth_not_accelerating_down
arm = PREARMED → DISARMED
```

这验证了证据/分数失效可立即回退，不受成功路径“禁止跳步”误伤。

## 5. 三个问题的回答

1. **最早何时 BUILDING？**  
   当前回放没有先经过单独的 BUILDING 台阶；20:45 第一次越过 55 时直接为 `EARLY_CONFIRMED DOWN`。20:15 的明确反证是支撑仍保持，20:30 虽三类证据齐全但总压力不足。

2. **最早何时出现新鲜候选？是否提前、随后是否失败？**  
   没有生成任何 `ENTRY_CANDIDATE`，所以候选领先时间与候选失败均不可评价。20:45 的方向识别比旧 FAST_PROBE 早约 9.07 分钟，但“识别提前”不能替代“候选提前”。

3. **20:54 属于什么阶段，哪条规则阻断？**  
   `DOWN / BUILDING / RELEASE`。Extension 未达门槛；独立阻断项是 `ARM_NOT_ARMED`，不是 `EXTENSION_HIGH`，也不是 `ARM_CONSUMED`。

## 6. 控制案例

预注册未触发窗口（2026-09-09 08:00–14:00 UTC+8）：

```text
BUILDING         = NONE
EARLY_CONFIRMED  = NONE
ENTRY_CANDIDATE  = NONE
```

按冻结规则选出的首个假破位案例：

```text
breakout = 2026-09-07 15:45 UTC+8
side     = DOWN
level    = 79362.5
reclaim  = 2026-09-07 16:15 UTC+8
```

该窗口只达到 BUILDING，没有早确定，也没有候选。未来 60 分钟数据仅用于事后标注 `EVALUATION_LABEL_ONLY`，不进入运行时状态。

## 7. 隔离与红线证据

- shadow 包继续不导入 live/trader/capital/orthogonal 决策模块；
- 生产链文件继续零引用 `three_early_shadow`；
- 红线文件任务开始与结束 SHA256 逐项一致；
- 哈希证明：`analysis/three_early_p3_20260911/protected_files_attestation.json`；
- 未修改退出策略、4H 退出、Hermes、交易所 STOP、BTC Shock、Major Trend 平仓、杠杆带或生产开仓条件。

这两类证据含义分开：

```text
零引用     → 证明没有生产接入
起止哈希相同 → 证明本轮没有编辑红线文件
```

## 8. 自动验证

```text
python -m pytest \
  tests/test_three_early_shadow_p1.py \
  tests/test_three_early_shadow_p1r.py \
  tests/test_three_early_shadow_p2.py \
  tests/test_three_early_shadow_p3.py \
  tests/test_three_early_shadow_isolation.py -q

35 passed
```

新增测试覆盖参数/数据冻结、最小证据不可被高分绕过、影子 Arm 合法消费、独立 Extension 与 Arm 阻断、确定性、不重绘、无执行订单、假破位只作评价标签及生产隔离。

## 9. 下一步建议

当前缺陷集中在两个不同位置，不能用单一阈值修补：

1. `PREARMED` 出现太晚：第一次强确认才开始预武装，随后分数回落，导致从未 `ARMED`；
2. 20:54 Extension 只到 66，当前模型把瀑布启动识别为 RELEASE，而不是追空尾段。

下一轮应保持本事故为锁定回归样本，另外建立训练/验证/样本外分割，分别研究：

- 让预武装由更早的压力斜率和证据积累触发，而不是等到早确定后才开始；
- 重新定义“释放起点”和“已经走完的路径”，避免只调低 Extension 门槛去迎合 20:54；
- 用多个真趋势、未触发和假破位样本做阈值稳定性与失败率评价。

在样本外同时证明“候选更早”和“尾部关闭追入”之前，继续：

```text
FORMAL OOS = HOLD
PAPER      = HOLD
LIVE       = DENIED
```
