# MARKET JUDGMENT ROUTER V1

```text
J1 CONTRACT                  = PASS
J1 SHADOW IMPLEMENTATION     = REPORTED COMPLETE
J1 BEHAVIORAL ACCEPTANCE      = PENDING   (J1R)
J2 ROUTING                   = HOLD
J3 EXIT OVERLAY              = HOLD
LIVE TRADING AUTHORITY       = P0 ONLY
E2_DIRECTIONAL_EXIT         = SHADOW ONLY
STRONG → L4/L5              = FORBIDDEN IN J1
28x ATTACK                  = STILL CLOSED
```

> 判断引擎每15秒审计市场，但不每15秒改变世界；它用方向、五级强度和行情阶段，共同决定 MR、TREND 或停止开仓，并对已有逆向仓位施加分级退出保护。

下一阶段不是 J2。先把判断引擎做成可证明的状态识别器：`docs/JUDGMENT_QUALITY_ENGINE_V1.md`（JQ0 真值 + JQ1 四域证据）。J1 快照可挂证据域，**不得**写入未来窗标签，也不得夺权。

---

## 1. 步骤（J2 之前）

| 步 | 做什么 | 现网 |
|----|--------|------|
| **J1** | 15s 只读快照 | 影子 dump，不夺权 |
| **J1R** | 验收 L1/L2/L3 影子是否可靠 | 本轮：合成场景；现网影子采集后才算行为验收 |
| J1.1 | 纯影子补 L4/L5 与 FRESH/EXTENDED/PULLBACK/RELOAD | 未做 |
| J2A | 只让 L3 关闭逆向 MR，不授予趋势开仓 | HOLD |
| J2B | L4/L5 独立验证后才考虑 TREND 或 NONE | HOLD |
| J3 | 先 E1；E2 继续影子；E3 复用 Major Trend | HOLD |

---

## 2. 影子字段，不是开仓权

J1 没有路由权，禁止把建议写成正式 `entry_engine`。

```text
suggested_entry_engine
suggested_allowed_side
suggested_blocked_side
grants_entry_permission = false
order_intent_id = ""
authority = NO_AUTHORITY
```

L3 语义必须带方向门：

```text
L3_DIRECTIONAL_DOWN
suggested_entry_engine = MR
suggested_allowed_side = SHORT
suggested_blocked_side = LONG
```

`TRANSITION` / `STALE`：

```text
suggested_entry_engine = NONE
suggested_allowed_side = NONE
```

---

## 3. 观察状态 vs 提交状态

每 15 秒同时输出：

```text
observed_side / observed_level
committed_side / committed_level
```

单次观察可以已经向下，但持续证据未到转换门：

```text
observed  = DOWN / L3
committed = DOWN / L2
reason    = EVIDENCE_DURATION_PENDING
```

相同 `as_of` 重复调用：不增加 Persistence、不改变 committed、不重复转换事件；`result_hash` 完全一致。

Persistence = `as_of_ms - state_since_ms`，不是调用次数，也不是进程运行时间。

---

## 4. 重启恢复

`start_live14` 重启不得把 `state_since_ms` / `evidence_since_ms` / `committed_level` 清空后从 L1 重来。

| 条件 | 行为 |
|------|------|
| 版本与策略指纹匹配，且未断档 | 恢复 committed 与时钟，不重放转换事件 |
| 数据断档（默认 >120s） | `STALE/NONE` |
| 版本不匹配 / 快照声称有开仓权 | 拒绝恢复，STALE |
| 相同 as_of 重放 | 状态、Persistence、result_hash 一致 |

---

## 5. 第一屏并排

| P0 执行状态 | J1 影子判断 |
|-------------|----------------|
| 当前真正控制开仓 | 只读建议 |
| `EXECUTING` | `NO AUTHORITY` |
| blocked side | suggested blocked side |
| 当前生效原因 | J1 证据与阶段 |
| 数据新鲜度 | 数据新鲜度 |

两者不一致只记录 `P0_J1_DISAGREEMENT`，**不能**让 J1 覆盖 P0。

---

## 6. J1R 验收点

1. 真震荡：稳定 L1，不能频繁跳 L2/L3
2. 缓涨：先 `UP/L2`，再在逆向 MR 继续开空前到达 `UP/L3`
3. 缓跌：先 `DOWN/L2`，再在逆向 MR 继续开多前到达 `DOWN/L3`
4. 快速反向：旧方向先 `TRANSITION/NONE`，不能直接翻向
5. 数据过期：稳定 `STALE/NONE`
6. 同一 as_of：状态、Persistence、result_hash 一致
7. 重启恢复：不丢状态，不重复转换事件
8. P0 与 J1 分歧：生产行为仍完全由 P0 决定

指标：

```text
L3到达时间
第一笔逆向MR时间
guard_lead_minutes
状态翻转次数
STALE响应时间
P0_J1分歧时长
```

合成单测在 `tests/test_judgment_router_j1r.py`。现网 K 线回放未做，**J1 BEHAVIORAL ACCEPTANCE 仍是 PENDING**。

---

## 7. 五级语义（J1 只发到 L3）

| 显示 | 机器状态 | 含义 |
|------|----------|------|
| 弱 | `L1_RANGE` | 真震荡 |
| 偏弱 | `L2_BIASED_*` | 弱方向，仍是 MR 世界 |
| 一般 | `L3_DIRECTIONAL_*` | 足以停止逆向 |
| 偏强 | `L4_TREND_*` | J1 不发出 |
| 强势 | `L5_STRONG_*` | J1 不发出 |

`L5_STRONG_DOWN + EXTENDED` 的映射表仍是 `NONE / CHASE_BLOCK`，供 J1.1 使用，不授予现网。

---

代码：`engine/orthogonal/judgment_router.py`。
测试：`tests/test_judgment_router_j1.py`、`tests/test_judgment_router_j1r.py`。
现网钉：`V5_JUDGMENT_ROUTER=1`，`V5_JUDGMENT_ROUTER_ROUTE=0`，`V5_JUDGMENT_ROUTER_EXIT=0`。
重启 `start_live14` 后才恢复影子 Persistence 并 dump。
