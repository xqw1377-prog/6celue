# 止损 & 止盈策略审计报告

> **过期。** 现行离场以 [`PRODUCT_SYSTEM.md`](PRODUCT_SYSTEM.md) §4.2 / `engine/trader.py::_manage_position` 为准。
> 本文 2026-06-07 的 16 层顺序（预期偏差 / LOGIC_KILL / TIME_DECAY / 本金退出 / Dream）已不在现行 K 线路径。Hermes 与齿轮锁盈走心跳 mark，这一点仍对。
>
> 审计日期: 2026-06-07
> 审计范围: `engine/trader.py` `_manage_position` (L2052-3240), `maybe_hermes_stoploss_audit_by_mark` (L3242-3395), `maybe_profit_protect_by_mark` (L3397-3524), `maybe_hermes_takeprofit_audit_by_mark` (L3526-3733), `_close_event` (L3735-3770), `engine/hermes_stoploss_audit.py` (全文件), `engine/hermes_takeprofit_audit.py` (全文件)

---

## 一、执行顺序总览

`_manage_position` 中 16 层退出逻辑按以下顺序执行（每根 K 线触发一次）：

```
1.  Expectation Deviation     (L2075-2136)  ← 预期偏差止损/收紧
2.  Zero-Liquidation          (L2138-2406)  ← 零清算保护（70% margin loss 强平）
3.    └─ Hermes Stoploss Audit (L2167-2384) ← 嵌入在 Zero-Liquidation 内部
4.  Timeout                   (L2408-2421)  ← 持仓超时强平
5.  GHOST_GUARD               (L2448-2549)  ← BTC 背离检测
6.  LOGIC_KILL                (L2552-2587)  ← 均值回归前提失效
7.  TIME_DECAY                (L2589-2607)  ← 12h 僵持仓清理
8.  BTC Reversal 8502_V6      (L2609-2765)  ← BTC 方向反转分级响应
9.  Counter-trend tighten     (L2767-2777)  ← 逆势收紧
10. Hard Stop                 (L2779-2803)  ← 硬止损（bar low/high 触发）
11. Trailing Stop (Stage 0-3) (L2805-3106)  ← 锁盈阶梯
12. Drawdown TP               (L2822-2850)  ← 回撤止盈
13. Principal Out             (L2852-2956)  ← 本金退出
14. Gear Lock Profit          (L2972-3031)  ← 齿轮锁盈
15. MAX_RR Harvest             (L3128-3208)  ← 最大 R 收割
16. Dream Mode                (L3210-3238)  ← 梦想模式（ATR 追踪）
```

此外，`maybe_hermes_stoploss_audit_by_mark` (L3242-3395) 和 `maybe_hermes_takeprofit_audit_by_mark` (L3526-3733) 由外部心跳循环调用，**不**在 `_manage_position` 内部执行。

---

## 二、各层详细审计

### 1. Expectation Deviation（预期偏差止损）— L2075-2136

**逻辑**: 比较当前 `pnl_r` 与配置的 `exit_r` / `tighten_r` 阈值。

```
if pnl_r <= exit_r:      → 直接平仓（CLOSE_STOP）
if pnl_r <= tighten_r:   → 按 0.05R 步进收紧止损
```

**问题**:
- ⚠️ `exit_r` 和 `tighten_r` 在策略 JSON 中配置，但部分币种（如 pool24 候选）未显式设置，使用默认值 0.0 → 永不触发
- ⚠️ 收紧步进 0.05R 是硬编码，不可按币种调整

**建议**:
- 确认每个币种的 `exit_r` / `tighten_r` 是否合理（参考 24coins_strategy_params_table.md）
- 对高波动币种（HYPE、WLD）考虑增大收紧步进到 0.08-0.10R

---

### 2. Zero-Liquidation（零清算保护）— L2138-2406

**逻辑**: 每秒检查 margin_loss。如果 `margin_loss >= 50%` → 触发 Hermes stoploss audit。如果 `price_move >= max_move`（对应 70% margin loss）→ 强制平仓。

```python
# L2148-2156
margin_loss = max(0.0, (entry_price - current_price) / entry_price * leverage * 100)
# 注意: 使用 bar.close 而非实时 mark price
```

**问题**:
- 🔴 **使用 bar.close 而非 mark price**: 在 3m K 线周期内，bar.close 是上一个收盘价，可能严重滞后于实时价格。如果行情在 K 线内部剧烈波动，margin_loss 计算可能低估实际风险
- ⚠️ 检查间隔 1s 但使用 `time.time() - last_zl_check >= 1.0`，在异步环境中可能不精确

**建议**:
- P1 优先级: 将 Zero-Liquidation 的 price 源改为 mark price（与 `maybe_hermes_stoploss_audit_by_mark` 保持一致）
- 或至少使用 bar.high/low 而非 bar.close 来计算最大潜在亏损

---

### 3. Hermes Stoploss Audit（嵌入在 Zero-Liquidation 内部）— L2167-2384

**逻辑**: 在 Zero-Liquidation 检查中，当 `margin_loss >= 50%` 时调用 `maybe_stoploss_audit()`。审计结果决定 KEEP / TIGHTEN / EXIT。

**调用路径**:
```
_manage_position L2275 → hermes_stoploss_audit.maybe_stoploss_audit()
```

**问题**:
- 🔴 **双重调用路径**: `maybe_hermes_stoploss_audit_by_mark` (L3242) 也调用 `maybe_stoploss_audit()`，但使用 mark price。两个路径可能同时触发，导致重复审计
- ⚠️ `_manage_position` 中的调用使用 `bar.close`，而 `maybe_hermes_stoploss_audit_by_mark` 使用 mark price → 两个路径可能给出不同决策

**建议**:
- P2 优先级: 统一 stoploss audit 的调用路径，废弃 `_manage_position` 中的内部调用，仅保留 `maybe_hermes_stoploss_audit_by_mark` 外部调用

---

### 4. Timeout（超时强平）— L2408-2421

**逻辑**: 如果 `hold_bars >= max_hold_bars`，强制平仓。

```python
# L2412-2419
if hold_bars >= max_hold_bars:
    events.append(self._close_event(bar, EventType.CLOSE_TIMEOUT, ...))
```

**问题**:
- ⚠️ `max_hold_bars` 在策略 JSON 中配置，但部分币种未设置或值不合理
- ⚠️ 超时事件类型为 `CLOSE_TIMEOUT`，但未区分是"盈利超时"还是"亏损超时"

**建议**:
- 确认每个币种的 `max_hold_bars` 值（参考策略参数表）
- 考虑在超时时检查 pnl，如果是盈利状态可改为部分平仓而非全平

---

### 5. GHOST_GUARD（幽灵防护 — BTC 背离检测）— L2448-2549

**逻辑**: 检测 BTC 方向与当前持仓方向的背离。如果背离 + 负 PnL → IMMEDIATE_EXIT。如果背离 + 正 PnL → TIGHT_LOCK（0.05R 步进追踪）。

Omega 豁免阈值: 正常 1.5，极端 RS>1.2 时 2.0。

```python
# L2503-2504
events.append(self._close_event(bar, EventType.CLOSE_STOP, ...))
```

**问题**:
- 🔴 **事件类型错误**: GHOST_GUARD 退出使用 `CLOSE_STOP` 事件类型，而非专用的 `CLOSE_GHOST_GUARD`。导致无法区分退出原因
- ⚠️ Omega 豁免阈值 1.5/2.0 是硬编码，不可按币种调整
- ⚠️ TIGHT_LOCK 步进 0.05R 是硬编码

**建议**:
- P0 优先级: 新增 `EventType.CLOSE_GHOST_GUARD` 事件类型，实现退出归因
- P2 优先级: 将 Omega 豁免阈值改为可配置（env var 或 per-coin config）

---

### 6. LOGIC_KILL（逻辑击杀 — 均值回归前提失效）— L2552-2587

**逻辑**: 如果价格突破 4H 轨道，说明均值回归前提失效。

```
SHORT: price > 4H_upper_rail + 0.5%  → 平仓
LONG:  price < 4H_lower_rail - 0.5%  → 平仓
```

**问题**:
- ⚠️ 0.5% 缓冲是硬编码，不可按币种调整
- ⚠️ 使用 `bar.close` 而非 bar.high/low，可能在 K 线内部假突破后收盘价回归

**建议**:
- P2 优先级: 将缓冲值改为可配置，对高波动币种（HYPE、WLD）增大到 1.0-1.5%
- 考虑使用 bar.high/low 而非 close 来判断突破

---

### 7. TIME_DECAY（时间衰减 — 僵持仓清理）— L2589-2607

**逻辑**: 如果 `hold_bars >= 240`（12h）且 `|ROI| < 0.3R`，平仓。

**问题**:
- ⚠️ 240 bars（12h）和 0.3R 阈值是硬编码
- ⚠️ 未区分方向：亏损僵持和微利僵持都平仓

**建议**:
- P2 优先级: 将阈值改为可配置，对趋势不明朗的币种可缩短到 160 bars（8h）

---

### 8. BTC Reversal 8502_V6（BTC 方向反转分级响应）— L2609-2765

**逻辑**: 根据 ROI 分四级响应 BTC 方向反转：

| ROI 范围 | 操作 |
|----------|------|
| ROI > 100% | 平 70%，剩余 20% 紧追踪 |
| ROI 50-100% | 平 50%，止损移到开仓价 |
| ROI 0-50% | 止损移到保本 |
| ROI ≤ 0 | 全平 |

**问题**:
- ⚠️ 分级阈值（100%/50%/0%）是硬编码
- ⚠️ 平仓比例（70%/50%/100%）是硬编码
- ⚠️ 与 GHOST_GUARD 功能重叠：GHOST_GUARD 检测 BTC 背离，BTC Reversal 处理 BTC 反转。两者可能同时触发

**建议**:
- P0 优先级（用户已确认）: 将 BTC 全平机制改为 BLOCK_NEW_ENTRY 模式
- P2 优先级: 将分级阈值改为可配置

---

### 9. Counter-trend tighten（逆势收紧）— L2767-2777

**逻辑**: 如果 SHORT 在 BULLISH 趋势中，或 LONG 在 BEARISH 趋势中，将止损移到保本。

**问题**:
- ⚠️ 无条件收紧到保本，不考虑当前 PnL 大小
- ⚠️ 趋势判断依赖 `get_symbol_bias()`，该方法的准确性影响此逻辑

**建议**:
- 当前逻辑合理，但建议在 PnL 为负时跳过（负 PnL 逆势收紧到保本可能立即触发止损）

---

### 10. Hard Stop（硬止损）— L2779-2803

**逻辑**: 如果 bar low <= stop_loss（LONG）或 bar high >= stop_loss（SHORT），平仓。

**问题**:
- ✅ 逻辑正确，使用 bar 的 extreme price 判断
- ⚠️ 但 `stop_loss` 可能被前面各层修改过，最终硬止损可能已经非常接近当前价格

**建议**:
- 无重大修改建议

---

### 11. Trailing Stop（追踪止损 — Lock-in Ladder）— L2805-3106

**逻辑**: 4 阶段锁盈阶梯：

| Stage | 条件 | 操作 |
|-------|------|------|
| 0 | best_r < trail_trigger_r | trail_step 追踪 |
| 1 | best_r >= trail_trigger_r | 止损移到保本 |
| 2 | best_r >= trail_trigger_r * 2 | 锁定 50% 利润 |
| 3 | best_r >= trail_trigger_r * 3 | ATR 追踪 |

**问题**:
- ⚠️ `trail_trigger_r` 在策略 JSON 中配置，但部分币种未设置
- ⚠️ Stage 3 的 ATR 追踪参数（multiplier）是硬编码

**建议**:
- 确认每个币种的 `trail_trigger_r` 值
- P2 优先级: 将 Stage 3 的 ATR multiplier 改为可配置

---

### 12. Drawdown TP（回撤止盈）— L2822-2850

**逻辑**: 如果 `best_gain` 从高点回撤超过 `drawdown_tp_pct`，平仓。

```python
# L2835-2848
if best_gain - current_gain >= drawdown_tp_pct * best_gain:
    events.append(self._close_event(bar, EventType.CLOSE_TP, ...))
```

**问题**:
- ✅ 逻辑合理
- ⚠️ 使用 `CLOSE_TP` 事件类型，但未区分是 Drawdown TP 还是其他 TP

**建议**:
- P2 优先级: 新增 `CLOSE_DRAWDOWN_TP` 事件类型

---

### 13. Principal Out（本金退出）— L2852-2956

**逻辑**: 如果 `best_r >= principal_out_r`，按比例减仓，止损移到开仓价。

**问题**:
- ⚠️ `principal_out_r` 在策略 JSON 中配置，部分币种未设置
- ⚠️ 减仓比例是硬编码（通常 50%）

**建议**:
- 确认每个币种的 `principal_out_r` 值

---

### 14. Gear Lock Profit（齿轮锁盈）— L2972-3031

**逻辑**: 如果 `profit_protect_mode == "gear_lock_profit"`，按阶梯锁定利润。

**问题**:
- ✅ 逻辑合理，由 `maybe_profit_protect_by_mark` 外部调用
- ⚠️ 齿轮阶梯参数是硬编码

**建议**:
- P2 优先级: 将齿轮阶梯参数改为可配置

---

### 15. MAX_RR Harvest（最大 R 收割）— L3128-3208

**逻辑**: 如果 `best_r >= max_rr`，收割 80% 利润，剩余 20% 锁定在 `max_rr - 1.0R`。

Dream Mode: 收割 35%，剩余使用 ATR 追踪（1.5-2.8x ATR multiplier）。

**问题**:
- ⚠️ 收割比例（80%/35%）是硬编码
- ⚠️ `max_rr` 在策略 JSON 中配置，部分币种未设置或值不合理
- ⚠️ Dream Mode 的 ATR multiplier 范围（1.5-2.8）是硬编码

**建议**:
- 确认每个币种的 `max_rr` 值
- P2 优先级: 将收割比例改为可配置

---

### 16. Dream Mode（梦想模式）— L3210-3238

**逻辑**: MAX_RR 收割后的 ATR 追踪模式，使用 1.5-2.8x ATR multiplier。

**问题**:
- ⚠️ ATR multiplier 范围是硬编码
- ⚠️ 与 Trailing Stop Stage 3 功能重叠

**建议**:
- P3 优先级: 考虑合并 Trailing Stop Stage 3 和 Dream Mode

---

## 三、Hermes Stoploss Audit 审计

### 文件: `engine/hermes_stoploss_audit.py`（443 行）

#### 3.1 阈值阶梯

| Step | Margin Loss | 默认决策逻辑 |
|------|-------------|-------------|
| 10% | 10% | KEEP (score>=65) / TIGHTEN (score>=45) / EXIT |
| 20% | 20% | KEEP (score>=65) / TIGHTEN (score>=45) / EXIT |
| 35% | 35% | **EXIT（强制）** ← 问题 |
| 50% | 50% | TIGHTEN (score>=60) / EXIT |
| 70% | 70% | EXIT |
| 80% | 80% | EXIT |

#### 3.2 规则评分

```python
base = 55
+8  if BTC bias supports position
+10 if symbol bias supports position
+8  if omega >= 2.8
+4  if vol_ratio >= 1.2
-8  if BTC adverse pressure
-12 if symbol adverse pressure
```

#### 3.3 🔴 严重问题

**问题 1: 35% 硬退出覆盖所有决策（L369-371）**

```python
# hermes_stoploss_audit.py L369-371
if step_pct >= 35.0:
    decision = "EXIT"
    reason = f"step_pct={step_pct}% >= 35% hard exit"
```

这行代码在 `maybe_stoploss_audit()` 函数的末尾，**无条件覆盖**所有之前的决策（包括 LLM 异步决策）。这意味着：
- 即使规则评分建议 KEEP，LLM 建议 KEEP，只要 margin loss >= 35%，就强制 EXIT
- 这与 `_decision_for_step()` 函数中的逻辑矛盾（L194-217），后者在 35% 时本应根据评分做决策

**问题 2: 硬退出阈值重叠（L197-198 vs L369-371）**

```python
# L45-52: _absolute_exit_margin_loss_pct() 默认返回 34%
# L197-198: 在 _decision_for_step 中
if step_pct >= hard_exit_pct:  # 默认 34%
    return "EXIT", 0.0

# L369-371: 在 maybe_stoploss_audit 末尾
if step_pct >= 35.0:
    decision = "EXIT"
```

两个硬退出阈值（34% 和 35%）非常接近但不同，逻辑混乱。34% 的硬退出在 `_decision_for_step` 中，35% 的硬退出在 `maybe_stoploss_audit` 末尾。

**问题 3: 双重调用路径**

- 路径 A: `_manage_position` L2275 → `maybe_stoploss_audit()`（使用 bar.close）
- 路径 B: `maybe_hermes_stoploss_audit_by_mark` L3284 → `maybe_stoploss_audit()`（使用 mark price）

两个路径使用不同的价格源，可能给出不同决策。且路径 A 嵌入在 Zero-Liquidation 检查中（每 1s 可能触发），路径 B 由心跳循环调用（每 3m K 线触发）。

**问题 4: 35% 硬退出与 OPTIMIZATION_PLAN 冲突**

OPTIMIZATION_PLAN_FINAL.md 中 P1 建议将 FET ATR 从 10→14、HYPE ATR 从 8→12，目的是减少过早止损。但 35% 硬退出意味着即使 ATR 放宽，margin loss 达到 35% 仍然强制退出——这削弱了 ATR 调整的效果。

#### 3.4 建议修复

1. **P0 优先级**: 删除或修改 L369-371 的 35% 硬退出，让 `_decision_for_step()` 的评分逻辑决定是否退出
2. **P1 优先级**: 统一两个调用路径，废弃 `_manage_position` 中的内部调用
3. **P1 优先级**: 统一硬退出阈值（34% 和 35% 合并为一个可配置值）

---

## 四、Hermes Takeprofit Audit 审计

### 文件: `engine/hermes_takeprofit_audit.py`（295 行）

#### 4.1 触发条件

```python
# L136-140
if best_roi_pct < 20.0:  # 可配置 V5_HERMES_TP_MIN_ROI_PCT
    return None
if drawdown_step <= 0:
    return None
```

#### 4.2 规则评分

```python
base = 70
-22 if symbol adverse
-18 if BTC adverse
+6  if omega >= 2.8
-8  if omega <= 1.4
-28 if big win pullback (best >= 60% AND dd >= 10%)
-20 if adverse trend (dd >= 10% AND adverse)
```

#### 4.3 特殊规则

- dd >= 20% → 强制退出（可配置 `V5_HERMES_TP_FORCE_EXIT_DD_PCT`）
- dd >= 10% + adverse_btc + omega <= 1.4 → EXIT
- dd >= 10% + adverse_sym + omega <= 1.2 → EXIT

#### 4.4 问题

- ✅ 逻辑相对清晰，无重大 bug
- ⚠️ 评分规则中 `-28` 的 big win pullback 惩罚非常激进，可能在大幅盈利后的正常回调中误退出
- ⚠️ 触发阈值 20% ROI 是全局配置，不可按币种调整

#### 4.5 建议

- P2 优先级: 将 big win pullback 的 `-28` 惩罚降低到 `-20`，减少误触发
- P2 优先级: 将触发阈值改为按币种可配置

---

## 五、`_close_event` 退出归因审计

### 文件: `trader.py` L3735-3770

```python
def _close_event(
    self,
    bar: Bar,
    event_type: EventType,
    close_ratio: float = 1.0,
    stop_loss: float | None = None,
) -> TradeEvent:
```

**问题**:
- 🔴 **无 exit_reason 字段**: `TradeEvent` 中只有 `event_type`，没有结构化的退出原因字符串
- 🔴 **事件类型映射不完整**: 多个退出路径使用相同的事件类型：
  - GHOST_GUARD → `CLOSE_STOP`（应与硬止损区分）
  - Drawdown TP → `CLOSE_TP`（应与 MAX_RR Harvest 区分）
  - Hermes Stoploss Audit → `CLOSE_STOP`（无法知道是 AI 决策退出）
  - BTC Reversal → `CLOSE_STOP`（无法知道是 BTC 反转退出）

#### 建议修复

**P0 优先级**: 新增退出原因枚举，在 `_close_event` 中增加 `exit_reason` 参数：

```python
class ExitReason(str, Enum):
    EXPECTATION_DEVIATION = "expectation_deviation"
    ZERO_LIQUIDATION = "zero_liquidation"
    HERMES_STOPLOSS = "hermes_stoploss"
    TIMEOUT = "timeout"
    GHOST_GUARD = "ghost_guard"
    LOGIC_KILL = "logic_kill"
    TIME_DECAY = "time_decay"
    BTC_REVERSAL = "btc_reversal"
    HARD_STOP = "hard_stop"
    TRAILING_STOP = "trailing_stop"
    DRAWDOWN_TP = "drawdown_tp"
    PRINCIPAL_OUT = "principal_out"
    GEAR_LOCK = "gear_lock"
    MAX_RR_HARVEST = "max_rr_harvest"
    HERMES_TAKEPROFIT = "hermes_takeprofit"
    COUNTER_TREND = "counter_trend"
```

---

## 六、`maybe_hermes_stoploss_audit_by_mark` 审计

### 文件: `trader.py` L3242-3395

**逻辑**: 使用 mark price 计算 margin loss，调用 `maybe_stoploss_audit()`。

**问题**:
- ⚠️ 与 `_manage_position` 中的 stoploss audit 调用路径重复
- ⚠️ 审计结果通过 `confirm_hermes_stop_applied` / `mark_hermes_stop_apply_failed` 回写，但回写逻辑在 `_manage_position` 中处理 → 异步时序可能混乱

**建议**:
- P1 优先级: 统一为单一调用路径，建议保留 `maybe_hermes_stoploss_audit_by_mark`（使用 mark price 更准确），废弃 `_manage_position` 中的内部调用

---

## 七、`maybe_profit_protect_by_mark` 审计

### 文件: `trader.py` L3397-3524

**逻辑**: 使用 mark price 计算利润保护，支持 `gear_lock_profit` 模式。

**问题**:
- ✅ 逻辑合理
- ⚠️ 齿轮阶梯参数硬编码

**建议**:
- P2 优先级: 将齿轮阶梯参数改为可配置

---

## 八、`maybe_hermes_takeprofit_audit_by_mark` 审计

### 文件: `trader.py` L3526-3733

**逻辑**: 使用 mark price 计算回撤，调用 `maybe_takeprofit_audit()`。

**问题**:
- ✅ 逻辑合理
- ⚠️ 与 `_manage_position` 中的 Drawdown TP 功能重叠（两者都监控回撤）

**建议**:
- P2 优先级: 明确区分 Hermes Takeprofit Audit 和 Drawdown TP 的职责边界

---

## 九、问题汇总与优先级

| 优先级 | 问题 | 影响 | 涉及文件 |
|--------|------|------|---------|
| 🔴 P0 | 35% 硬退出覆盖所有决策（L369-371） | 导致 35% margin loss 时无视评分/LLM 强制退出 | `hermes_stoploss_audit.py` |
| 🔴 P0 | 无 exit_reason 归因 | 无法分析退出原因分布 | `trader.py` `_close_event` |
| 🔴 P0 | GHOST_GUARD 使用 CLOSE_STOP 事件类型 | 无法区分 GHOST_GUARD 退出 | `trader.py` L2503-2504 |
| 🟠 P1 | 双重调用路径（bar.close vs mark price） | 审计结果不一致 | `trader.py` L2275 vs L3284 |
| 🟠 P1 | 硬退出阈值重叠（34% vs 35%） | 逻辑混乱 | `hermes_stoploss_audit.py` L197-198 vs L369-371 |
| 🟠 P1 | Zero-Liquidation 使用 bar.close | 风险低估 | `trader.py` L2148-2156 |
| 🟡 P2 | 多个阈值硬编码（GHOST_GUARD omega 豁免、LOGIC_KILL 缓冲、TIME_DECAY 参数等） | 不可按币种调整 | `trader.py` 多处 |
| 🟡 P2 | Hermes Takeprofit big win pullback -28 惩罚过激 | 可能误退出 | `hermes_takeprofit_audit.py` |
| 🟢 P3 | Trailing Stop Stage 3 与 Dream Mode 功能重叠 | 代码冗余 | `trader.py` L3210-3238 |

---

## 十、与 OPTIMIZATION_PLAN_FINAL.md 的对齐

| 优化方案条目 | 审计发现的支持/冲突 |
|-------------|-------------------|
| P0-4: BTC guard BLOCK_NEW_ENTRY | ✅ BTC Reversal 8502_V6 逻辑完整，修改为 BLOCK_NEW_ENTRY 可行 |
| P1: FET ATR 10→14, HYPE ATR 8→12 | ⚠️ 但 35% 硬退出（P0 bug）会削弱 ATR 调整效果 |
| P2: exit_reason 日志（12 类别） | ✅ 需要新增 ExitReason 枚举 + 修改 _close_event |
| P2: 观察 50+ 笔交易 | ✅ 需要 exit_reason 归因才能有效分析 |
| P3: 看跌列表 FET/TIA/HYPE/AVAX/WLD | ✅ 需要先修复 35% 硬退出 bug |

**关键发现**: 35% 硬退出 bug（P0）是当前最严重的问题，应在执行 P1 ATR 调整之前修复，否则 ATR 放宽的效果会被 35% 硬退出抵消。

---

## 十一、总结

1. **止损层数过多（16 层）**: 部分层功能重叠（GHOST_GUARD vs BTC Reversal, Drawdown TP vs Hermes Takeprofit），建议逐步合并
2. **35% 硬退出 bug**: 最严重的代码缺陷，应优先修复
3. **退出归因缺失**: 无法有效分析退出原因，建议 P0 优先级添加
4. **硬编码阈值过多**: 至少 8 个关键阈值硬编码，建议逐步改为可配置
5. **双重调用路径**: Hermes Stoploss Audit 有两个调用路径，建议统一
