# 执行计划：详细任务拆解与代码改动清单

> 基于 [`OPTIMIZATION_PLAN_FINAL.md`](docs/OPTIMIZATION_PLAN_FINAL.md) v2.2 的落地执行方案
> 当前代码状态确认时间: 2026-06-07

---

## 重要修正说明

在开始执行前，需要修正审计报告 [`STOP_LOSS_TAKE_PROFIT_AUDIT.md`](docs/STOP_LOSS_TAKE_PROFIT_AUDIT.md) 中的以下不准确之处：

| 审计报告声称 | 实际代码状态 | 影响 |
|---|---|---|
| `hermes_stoploss_audit.py:369` 有"35%硬退出bug" | 实际使用 `V5_HERMES_STOPLOSS_FORCE_EXIT_STEP` 环境变量，**默认80%**，不是硬编码35% | P0-A 优先级降低，但仍需审计 env var 默认值是否合理 |
| `_absolute_exit_margin_loss_pct()` 默认34% | 实际默认 **50%**，通过 `V5_HERMES_HARD_EXIT_PCT` 或 `V5_HERMES_STOPLOSS_ABSOLUTE_EXIT_PCT` 控制 | 默认值50%比34%更合理，但仍需确认是否适合当前杠杆 |
| `EventType` 缺少专用类型 | 实际已有 `CLOSE_GHOST_GUARD`, `CLOSE_HERMES_STOPLOSS`, `CLOSE_HERMES_TAKEPROFIT`, `CLOSE_BTC_REVERSAL` 等 | P0-B 的 EventType 新增需求减少，重点是 `exit_reason` 字段传递 |

**修正后的 P0-A 任务**: 不是修复"35%硬编码bug"，而是审计并确认 `V5_HERMES_STOPLOSS_FORCE_EXIT_STEP`（默认80%）和 `V5_HERMES_HARD_EXIT_PCT`（默认50%）在当前杠杆体系下的合理性，并考虑是否降低到更保守的值。

---

## 执行顺序总览

```
Week 1 (P0):  A → B → C → D → E → F → G
Week 2 (P1):  杠杆分层 + risk_pct 分阶段
Week 3 (P2):  ATR/Cooldown 参数调整
Week 4 (P3):  Ω/κ/ADX (延后，仅当需要)
```

---

## P0-A: 硬退出阈值审计与调整

### 当前状态

- [`engine/hermes_stoploss_audit.py`](engine/hermes_stoploss_audit.py:45) `_absolute_exit_margin_loss_pct()`: 默认 **50%** 保证金亏损
- [`engine/hermes_stoploss_audit.py`](engine/hermes_stoploss_audit.py:360) `V5_HERMES_STOPLOSS_FORCE_EXIT_STEP`: 默认 **80%** 保证金亏损
- [`engine/hermes_stoploss_audit.py`](engine/hermes_stoploss_audit.py:197) `_decision_for_step()`: step>=hard_exit→EXIT, step>=70→EXIT, step>=50→TIGHTEN/EXIT

### 改动清单

#### 文件: [`engine/hermes_stoploss_audit.py`](engine/hermes_stoploss_audit.py)

| # | 位置 | 改动 | 说明 |
|---|------|------|------|
| A1 | L45-55 `_absolute_exit_margin_loss_pct()` | 将默认值从 `50` 改为 `35` | 降低硬退出阈值，减少深度亏损 |
| A2 | L360 `V5_HERMES_STOPLOSS_FORCE_EXIT_STEP` | 将默认值从 `80` 改为 `60` | 强制退出阈值从80%降至60% |
| A3 | L197-218 `_decision_for_step()` | 新增 step>=35→TIGHTEN/EXIT 层级 | 在35%处增加中间决策层 |

#### 环境变量变更

| 变量名 | 旧默认值 | 新默认值 | 说明 |
|--------|---------|---------|------|
| `V5_HERMES_HARD_EXIT_PCT` | 50 | 35 | 硬退出保证金亏损百分比 |
| `V5_HERMES_STOPLOSS_FORCE_EXIT_STEP` | 80 | 60 | 强制退出步进阈值 |
| `V5_HERMES_STOPLOSS_ABSOLUTE_EXIT_PCT` | 50 | 35 | 别名，与 HARD_EXIT_PCT 保持一致 |

#### 决策逻辑变更（`_decision_for_step` 修改后）

```python
def _decision_for_step(step_pct: float, score: float) -> tuple[DecisionType, float]:
    hard_exit = _absolute_exit_margin_loss_pct()  # 35
    if step_pct >= float(hard_exit) - 1e-9:       # >=35% → EXIT
        return "EXIT", 0.0
    if step_pct >= 70.0:                           # >=70% → EXIT (保留)
        return "EXIT", 0.0
    if step_pct >= 50.0:                           # >=50% → TIGHTEN/EXIT
        return ("TIGHTEN", 0.05) if s >= 60.0 else ("EXIT", 0.0)
    if step_pct >= 35.0:                           # [新增] >=35% → TIGHTEN/EXIT
        return ("TIGHTEN", 0.04) if s >= 50.0 else ("EXIT", 0.0)
    if step_pct >= 20.0:                           # >=20% → KEEP/TIGHTEN/EXIT
        ...
    if step_pct >= 10.0:                           # >=10% → KEEP/TIGHTEN/EXIT
        ...
    return "KEEP", 0.0
```

---

## P0-B: Exit Reason + Exit Chain Trace

### 当前状态

- [`engine/trader.py`](engine/trader.py:180) `ExitReason` 枚举已存在，包含所有退出原因
- [`engine/trader.py`](engine/trader.py:3844) `_close_event()` 已支持 `exit_reason` 参数，且已有 `V5_EXIT_CHAIN_TRACE_ENABLE` 环境变量控制
- [`engine/trader.py`](engine/trader.py:3900) Exit Chain Trace 日志已实现（写入 `exit_chain_trace.jsonl`）
- [`main_v5.py`](main_v5.py:4149) `_handle_close()` 已有 `_exit_reason_map` 但未使用 `evt.exit_reason` 字段

### 改动清单

#### 文件: [`main_v5.py`](main_v5.py)

| # | 位置 | 改动 | 说明 |
|---|------|------|------|
| B1 | L4149-4161 `_exit_reason_map` | 删除硬编码map，改为直接使用 `evt.exit_reason` | 消除重复映射逻辑 |
| B2 | L4165 | `exit_reason_cn = str(getattr(evt, "exit_reason", "") or "").strip() or _exit_reason_map.get(...)` → `exit_reason_cn = str(getattr(evt, "exit_reason", "") or "").strip()` | 直接使用 TradeEvent 的 exit_reason 字段 |
| B3 | L4215 `exit_reason_cn=exit_reason_cn` | 确保 `TradeRecord` 收到原始 exit_reason | 数据链路完整 |

#### 文件: [`engine/trader.py`](engine/trader.py)

| # | 位置 | 改动 | 说明 |
|---|------|------|------|
| B4 | L3844-3941 `_close_event()` | 无需改动（已有完整 exit_reason 逻辑） | 确认当前实现已满足需求 |
| B5 | L3900 | 确认 `V5_EXIT_CHAIN_TRACE_ENABLE` 默认值为 `"1"` | 确保默认开启退出链追踪 |
| B6 | L3242-3350 `_manage_position()` 中所有 `_close_event()` 调用 | 检查是否所有调用都传入了 `exit_reason` 参数 | 补全缺失的 exit_reason |

#### 需要补全 exit_reason 的调用点

在 [`engine/trader.py`](engine/trader.py) `_manage_position()` 中搜索所有 `_close_event(` 调用，确保每个都传入 `exit_reason=`：

| 位置 | EventType | 当前是否有 exit_reason | 需要补充 |
|------|-----------|----------------------|---------|
| L2678 | `CLOSE_LOGIC_KILL` | ❌ 无 | 添加 `exit_reason=ExitReason.LOGIC_KILL` |
| L2698 | `CLOSE_TIME_DECAY` | ❌ 无 | 添加 `exit_reason=ExitReason.TIME_DECAY` |
| L2870 | `CLOSE_BTC_REVERSAL` | ✅ 已有 | 无需改动 |
| 其他 | 各 Hermes/TP 调用 | ✅ 已有 | 无需改动 |

---

## P0-C: BTC Guard 改造（BLOCK_NEW_ENTRY 模式）

### 当前状态

- [`engine/trader.py`](engine/trader.py:2800) 已有 `V5_BTC_GUARD_MODE` 环境变量，支持 `block_entry` 模式
- [`engine/trader.py`](engine/trader.py:2808) `V4LiveTrader._btc_block_new_entry = True` 已实现
- [`engine/trader.py`](engine/trader.py:2809) `V4LiveTrader._btc_block_entry_until` 已实现
- 当前 `V5_BTC_GUARD_MODE` 默认值为 `block_entry`（L2800）

### 改动清单

#### 文件: [`engine/trader.py`](engine/trader.py)

| # | 位置 | 改动 | 说明 |
|---|------|------|------|
| C1 | L2800 | 确认 `V5_BTC_GUARD_MODE` 默认值已设为 `block_entry` | 确保新部署默认使用 BLOCK 模式 |
| C2 | L2803 | 确认 `V5_BTC_GUARD_BLOCK_DURATION_SEC` 默认 3600秒 | 1小时阻断，合理 |
| C3 | L2808-2812 | 确认 `_btc_block_new_entry` 阻断逻辑正确 | 阻断后 `return events` 不平仓 |
| C4 | 新增方法 `_check_btc_block_new_entry()` | 在 `_try_open()` 中调用，检查是否被阻断 | 确保开仓前检查 BTC 阻断状态 |

#### 文件: [`engine/trader.py`](engine/trader.py) `_try_open()` 附近

```python
# 在 _try_open() 开头添加 BTC 阻断检查
def _try_open(self, bar: Bar, side: Optional[Side] = None) -> Optional[TradeEvent]:
    # [新增] BTC Guard 阻断检查
    if getattr(V4LiveTrader, "_btc_block_new_entry", False):
        block_until = float(getattr(V4LiveTrader, "_btc_block_entry_until", 0.0) or 0.0)
        if time.time() < block_until:
            logger.warning(f"[BTC_GUARD] {self.coin} entry blocked by BTC reversal guard (until {block_until})")
            return None
        else:
            V4LiveTrader._btc_block_new_entry = False
            V4LiveTrader._btc_block_entry_until = 0.0
    ...
```

#### 环境变量确认

| 变量名 | 当前值 | 建议值 | 说明 |
|--------|-------|-------|------|
| `V5_BTC_GUARD_MODE` | `block_entry` | `block_entry` | 阻断新模式，不平仓 |
| `V5_BTC_GUARD_BLOCK_DURATION_SEC` | 3600 | 3600 | 1小时阻断 |

---

## P0-D: Circuit Breaker + Equity Drawdown Breaker

### 当前状态

- [`main_v5.py`](main_v5.py:258) `_check_daily_loss_breaker()` 已存在，基于每日已实现盈亏
- [`main_v5.py`](main_v5.py:265) 使用 `V5_DAILY_LOSS_LIMIT_USD` 环境变量（默认0=禁用）
- 缺少：**净值回撤熔断**（Equity Drawdown Breaker）
- 缺少：**策略级熔断**（单策略连续亏损N次后暂停）

### 改动清单

#### 文件: [`main_v5.py`](main_v5.py)

| # | 位置 | 改动 | 说明 |
|---|------|------|------|
| D1 | L258-310 `_check_daily_loss_breaker()` | 扩展为 `_check_circuit_breakers()` | 整合多个熔断器 |
| D2 | 新增 `_check_equity_drawdown_breaker()` | 检查总净值回撤是否超过阈值 | 净值回撤熔断 |
| D3 | 新增 `_check_strategy_circuit_breaker()` | 单策略连续亏损N次后暂停 | 策略级熔断 |
| D4 | 新增 `_reset_circuit_breakers_daily()` | 每日重置熔断状态 | 日级重置 |

#### 新增函数: `_check_equity_drawdown_breaker()`

```python
def _check_equity_drawdown_breaker(state_writer) -> tuple[bool, float]:
    """检查总净值回撤是否超过阈值"""
    global _DRAWDOWN_BREAKER_ACTIVATED, _DRAWDOWN_BREAKER_DATE
    
    try:
        max_drawdown_pct = float(os.environ.get("V5_MAX_DRAWDOWN_PCT", "15") or 15)
    except Exception:
        max_drawdown_pct = 15.0
    
    if max_drawdown_pct <= 0:
        return False, 0.0
    
    # 获取当前净值
    peak = float(getattr(state_writer, "_peak_equity", 0.0) or 0.0)
    current = float(getattr(state_writer, "_current_equity", 0.0) or 0.0)
    
    if peak <= 0 or current <= 0:
        return False, 0.0
    
    drawdown_pct = (peak - current) / peak * 100.0
    
    if drawdown_pct >= max_drawdown_pct:
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if _DRAWDOWN_BREAKER_DATE != today_str:
            _DRAWDOWN_BREAKER_ACTIVATED = True
            _DRAWDOWN_BREAKER_DATE = today_str
            logger.warning(
                "[DRAWDOWN_BREAKER] Equity drawdown %.2f%% >= %.2f%%, stopping new entries",
                drawdown_pct, max_drawdown_pct
            )
        return True, drawdown_pct
    
    return False, drawdown_pct
```

#### 新增函数: `_check_strategy_circuit_breaker()`

```python
# 策略级熔断状态
_STRATEGY_CIRCUIT_BREAKER: dict[str, dict] = {}  # symbol -> {loss_count, last_reset_date}

def _check_strategy_circuit_breaker(symbol: str, pnl_r: float) -> bool:
    """检查单策略是否触发熔断（连续亏损N次）"""
    try:
        max_consecutive_losses = int(os.environ.get("V5_STRATEGY_MAX_CONSECUTIVE_LOSSES", "5") or 5)
    except Exception:
        max_consecutive_losses = 5
    
    if max_consecutive_losses <= 0:
        return False
    
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    state = _STRATEGY_CIRCUIT_BREAKER.setdefault(symbol, {"loss_count": 0, "last_reset_date": ""})
    
    # 每日重置
    if state["last_reset_date"] != today_str:
        state["loss_count"] = 0
        state["last_reset_date"] = today_str
    
    if pnl_r <= 0:
        state["loss_count"] += 1
        if state["loss_count"] >= max_consecutive_losses:
            logger.warning(
                "[CIRCUIT_BREAKER] %s: %d consecutive losses >= %d, blocking new entries",
                symbol, state["loss_count"], max_consecutive_losses
            )
            return True  # 触发熔断
    
    return False
```

#### 环境变量新增

| 变量名 | 默认值 | 说明 |
|--------|-------|------|
| `V5_MAX_DRAWDOWN_PCT` | 15 | 净值最大回撤百分比，0=禁用 |
| `V5_STRATEGY_MAX_CONSECUTIVE_LOSSES` | 5 | 单策略连续亏损次数上限，0=禁用 |

---

## P0-E: Signal Consistency Audit（回测→实盘一致性审计）

### 当前状态

- 回测系统在 [`engine/backtest.py`](engine/backtest.py)
- 实盘信号在 [`engine/trader.py`](engine/trader.py:1357) `_check_signal()`
- 无一致性对比机制

### 改动清单

#### 新增文件: [`engine/signal_consistency_audit.py`](engine/signal_consistency_audit.py)

```python
"""
信号一致性审计：对比回测与实盘的信号触发差异
"""

import os
import json
import time
from pathlib import Path
from typing import Optional

def _env_flag(key: str, default: str = "0") -> bool:
    v = os.environ.get(key, default)
    return str(v or "").strip().lower() in {"1", "true", "yes", "y", "on"}

def record_signal_consistency(
    *,
    coin: str,
    bar_ts_ms: int,
    omega: float,
    vol_ratio: float,
    kappa_mom5: float,
    signal_triggered: bool,
    reject_reason: str = "",
    strategy_version: str = "",
) -> None:
    """记录实盘信号触发状态，供回测对比"""
    if not _env_flag("V5_SIGNAL_CONSISTENCY_ENABLE", "0"):
        return
    
    from engine.run_env_snapshot import resolve_v5_state_dir
    st_dir = resolve_v5_state_dir()
    log_path = st_dir / "signal_consistency" / f"{coin}_signal_log.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    
    rec = {
        "ts": int(time.time() * 1000),
        "bar_ts_ms": int(bar_ts_ms),
        "coin": str(coin),
        "omega": float(omega),
        "vol_ratio": float(vol_ratio),
        "kappa_mom5": float(kappa_mom5),
        "signal_triggered": bool(signal_triggered),
        "reject_reason": str(reject_reason),
        "strategy_version": str(strategy_version),
    }
    
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
```

#### 文件: [`engine/trader.py`](engine/trader.py)

| # | 位置 | 改动 | 说明 |
|---|------|------|------|
| E1 | L1357 `_check_signal()` 末尾 | 在返回信号前调用 `record_signal_consistency()` | 记录实盘信号触发 |
| E2 | L1382 `_reject()` 函数内 | 在拒绝时也调用 `record_signal_consistency()` | 记录拒绝原因 |

#### 环境变量新增

| 变量名 | 默认值 | 说明 |
|--------|-------|------|
| `V5_SIGNAL_CONSISTENCY_ENABLE` | 0 | 启用信号一致性日志 |

---

## P0-F: Entry Trace（开仓归因）

### 当前状态

- [`engine/trader.py`](engine/trader.py:1744) `_evaluate_entry()` 已有开仓评估逻辑
- [`engine/trader.py`](engine/trader.py:1965) `_try_open()` 执行开仓
- 无开仓归因日志

### 改动清单

#### 文件: [`engine/trader.py`](engine/trader.py)

| # | 位置 | 改动 | 说明 |
|---|------|------|------|
| F1 | L1744-1963 `_evaluate_entry()` | 在返回信号前记录 Entry Trace | 记录开仓决策链 |
| F2 | 新增 `_record_entry_trace()` 方法 | 写入 `entry_trace.jsonl` | 归因日志 |

#### 新增方法: `_record_entry_trace()`

```python
def _record_entry_trace(self, bar: Bar, side: Optional[Side], 
                         omega: float, vol_ratio: float, kappa: float,
                         signal_tier: str, reject_reason: str = "") -> None:
    """记录开仓归因日志"""
    if not _env_flag("V5_ENTRY_TRACE_ENABLE", "0"):
        return
    
    from engine.run_env_snapshot import resolve_v5_state_dir
    st_dir = resolve_v5_state_dir()
    log_path = st_dir / "entry_trace.jsonl"
    
    btc_state = BTCDirectionManager.get_instance()
    
    rec = {
        "ts": int(time.time() * 1000),
        "bar_ts_ms": int(bar.timestamp) if bar.timestamp else 0,
        "coin": str(self.coin or ""),
        "side": str(side.value if hasattr(side, "value") else side) if side else "NONE",
        "omega": float(omega),
        "vol_ratio": float(vol_ratio),
        "kappa_mom5": float(kappa),
        "signal_tier": str(signal_tier),
        "reject_reason": str(reject_reason),
        "btc_trend_bias": str(BTCDirectionManager.get_trend_bias() or "FLAT"),
        "btc_omega": float(getattr(btc_state, "omega", 0.0) or 0.0),
        "symbol_bias": str(self.get_symbol_bias()),
        "strategy_version": str(getattr(self, "strategy_version", "") or ""),
        "price": float(bar.close),
    }
    
    _append_jsonl(log_path, rec)
```

#### 环境变量新增

| 变量名 | 默认值 | 说明 |
|--------|-------|------|
| `V5_ENTRY_TRACE_ENABLE` | 0 | 启用开仓归因日志 |

---

## P0-G: Strategy Version（策略版本号）

### 当前状态

- [`engine/trader.py`](engine/trader.py:248) `TradeEvent` 已有 `strategy_version` 字段
- [`engine/trader.py`](engine/trader.py:3889) `_close_event()` 已写入 `strategy_version`
- 但 `V4LiveTrader` 初始化时未设置 `strategy_version`

### 改动清单

#### 文件: [`engine/trader.py`](engine/trader.py)

| # | 位置 | 改动 | 说明 |
|---|------|------|------|
| G1 | `__init__()` 方法 | 添加 `self.strategy_version = ""` 初始化 | 确保字段存在 |
| G2 | `from_config()` 类方法 | 从配置文件中读取 `version` 字段 | 自动注入版本号 |
| G3 | 所有 `TradeEvent` 创建处 | 确保传入 `strategy_version` | 数据完整 |

#### 文件: [`config/strategies/*.json`](config/strategies)

| # | 位置 | 改动 | 说明 |
|---|------|------|------|
| G4 | 每个 golden JSON | 添加 `"version": "v2.2.0"` 字段 | 策略版本标识 |

#### 示例 JSON 变更

```json
{
  "version": "v2.2.0",
  "lineage": { ... },
  "signal": { ... },
  "exit_rules": { ... }
}
```

---

## P1: 杠杆分层 + risk_pct 分阶段

### 当前状态

- [`engine/global_risk_manager.py`](engine/global_risk_manager.py:327) `TIER_LEVERAGE_CAP = {"S": 50.0, "A": 50.0, "B": 50.0}` — 所有等级都是50x
- [`engine/global_risk_manager.py`](engine/global_risk_manager.py:314) `OMEGA_S = 3.0`, `OMEGA_A = 1.25` — Omega阈值
- [`engine/trader.py`](engine/trader.py) `position_risk_pct` 在策略配置中定义

### 改动清单

#### 文件: [`engine/global_risk_manager.py`](engine/global_risk_manager.py)

| # | 位置 | 改动 | 说明 |
|---|------|------|------|
| P1-1 | L327 `TIER_LEVERAGE_CAP` | `{"S": 25.0, "A": 18.0, "B": 12.0}` | 降低杠杆上限 |
| P1-2 | L316 `SINGLE_MARGIN_MAX` | 从 `180.0` 调整为 `120.0` | 降低单笔保证金上限 |
| P1-3 | L317 `SINGLE_NOTIONAL_MAX` | 从 `10000.0` 调整为 `8000.0` | 降低单笔名义价值上限 |
| P1-4 | L325 `TIER_NOTIONAL_CAP` | `{"S": 8000.0, "A": 6000.0, "B": 3500.0}` | 按等级降低名义价值上限 |
| P1-5 | L326 `TIER_MARGIN_CAP` | `{"S": 120.0, "A": 90.0, "B": 50.0}` | 按等级降低保证金上限 |

#### 文件: [`engine/trader.py`](engine/trader.py)

| # | 位置 | 改动 | 说明 |
|---|------|------|------|
| P1-6 | `_manage_position()` 中 Hermes stoploss 调用 | 确保使用 `_effective_leverage()` 而非 `live_leverage` | 杠杆值一致性 |

#### 文件: [`config/strategies/*.json`](config/strategies) — risk_pct 分阶段调整

**第一阶段（Week 1）**: 所有币种 risk_pct 减半

| 币种 | 当前 risk_pct | 第一阶段 | 第二阶段（观察后） |
|------|-------------|---------|-----------------|
| FET | 5% | 2.5% | 待观察 |
| TIA | 5% | 2.5% | 待观察 |
| HYPE | 5% | 2.5% | 待观察 |
| AVAX | 5% | 2.5% | 待观察 |
| WLD | 5% | 2.5% | 待观察 |
| 其他C级 | 5% | 2.5% | 待观察 |
| B级 | 5% | 3% | 待观察 |
| A级 | 5% | 4% | 待观察 |

#### 环境变量变更

| 变量名 | 旧默认值 | 新默认值 | 说明 |
|--------|---------|---------|------|
| `V5_GRM_ATR_LEVERAGE_TARGET_PCT` | 0.015 | 0.012 | 降低ATR目标杠杆比例 |
| `V5_GRM_ATR_LEVERAGE_MIN_SCALE` | 0.5 | 0.4 | 降低最小杠杆缩放 |

---

## P2: ATR/Cooldown 参数调整

### 当前状态

- ATR 参数在 [`config/strategies/*.json`](config/strategies) 的 `exit_rules.atr_sl` 中定义
- Cooldown 参数在策略配置中定义

### 改动清单

#### 文件: 各策略 JSON

| 币种 | 参数 | 当前值 | 目标值 | 文件 |
|------|------|-------|-------|------|
| FET | `atr_sl` | 10 | 14 | [`config/strategies/fet02_golden.json`](config/strategies/fet02_golden.json) |
| HYPE | `atr_sl` | 8 | 12 | [`config/strategies/hype02_golden.json`](config/strategies/hype02_golden.json) |
| TIA | cooldown | 8 | 15 | [`config/strategies/tia02_golden.json`](config/strategies/tia02_golden.json) |
| AVAX | cooldown | 3 | 12 | [`config/strategies/avax02_golden.json`](config/strategies/avax02_golden.json) |
| WLD | cooldown | 5 | 12 | [`config/strategies/wld02_golden.json`](config/strategies/wld02_golden.json) |
| ORDI | cooldown | 3 | 10 | [`config/strategies/ordi02_golden.json`](config/strategies/ordi02_golden.json) |

#### 修改示例（FET）

```json
{
  "exit_rules": {
    "atr_sl": 14,        // 从 10 改为 14
    ...
  }
}
```

#### 修改示例（TIA cooldown）

```json
{
  "signal": {
    "cooldown_bars": 15,  // 从 8 改为 15
    ...
  }
}
```

---

## 完整文件改动汇总

### 修改的文件

| 文件 | 改动项数 | 涉及 P0-P2 |
|------|---------|-----------|
| [`engine/hermes_stoploss_audit.py`](engine/hermes_stoploss_audit.py) | 3 | P0-A |
| [`engine/global_risk_manager.py`](engine/global_risk_manager.py) | 5 | P1 |
| [`engine/trader.py`](engine/trader.py) | 10+ | P0-B, P0-C, P0-E, P0-F, P0-G, P1 |
| [`main_v5.py`](main_v5.py) | 6 | P0-B, P0-D |
| [`config/strategies/*.json`](config/strategies) | 6+ | P0-G, P2 |

### 新增的文件

| 文件 | 说明 |
|------|------|
| [`engine/signal_consistency_audit.py`](engine/signal_consistency_audit.py) | 信号一致性审计模块 |

### 环境变量汇总

| 变量名 | 默认值 | 所属 | 说明 |
|--------|-------|------|------|
| `V5_HERMES_HARD_EXIT_PCT` | 35 | P0-A | 硬退出保证金亏损百分比 |
| `V5_HERMES_STOPLOSS_FORCE_EXIT_STEP` | 60 | P0-A | 强制退出步进阈值 |
| `V5_BTC_GUARD_MODE` | `block_entry` | P0-C | BTC反转保护模式 |
| `V5_BTC_GUARD_BLOCK_DURATION_SEC` | 3600 | P0-C | BTC阻断持续时间 |
| `V5_MAX_DRAWDOWN_PCT` | 15 | P0-D | 净值最大回撤百分比 |
| `V5_STRATEGY_MAX_CONSECUTIVE_LOSSES` | 5 | P0-D | 单策略连续亏损次数上限 |
| `V5_SIGNAL_CONSISTENCY_ENABLE` | 0 | P0-E | 启用信号一致性日志 |
| `V5_ENTRY_TRACE_ENABLE` | 0 | P0-F | 启用开仓归因日志 |
| `V5_EXIT_CHAIN_TRACE_ENABLE` | 1 | P0-B | 启用退出链追踪（已有） |
| `V5_GRM_ATR_LEVERAGE_TARGET_PCT` | 0.012 | P1 | ATR目标杠杆比例 |
| `V5_GRM_ATR_LEVERAGE_MIN_SCALE` | 0.4 | P1 | 最小杠杆缩放 |

---

## 执行顺序与依赖关系

```mermaid
graph TD
    subgraph Week1_P0[Week 1: P0]
        P0A[P0-A: 硬退出阈值调整] --> P0B[P0-B: Exit Reason]
        P0B --> P0C[P0-C: BTC Guard]
        P0C --> P0D[P0-D: Circuit Breaker]
        P0D --> P0E[P0-E: Signal Consistency]
        P0E --> P0F[P0-F: Entry Trace]
        P0F --> P0G[P0-G: Strategy Version]
    end
    
    subgraph Week2_P1[Week 2: P1]
        P1A[P1: GRM Leverage Tiers] --> P1B[P1: risk_pct 分阶段]
    end
    
    subgraph Week3_P2[Week 3: P2]
        P2A[P2: ATR 参数调整] --> P2B[P2: Cooldown 参数调整]
    end
    
    P0G --> P1A
    P1B --> P2A
    
    style P0A fill:#ff6b6b,color:#fff
    style P0B fill:#ffa502,color:#fff
    style P0C fill:#ffa502,color:#fff
    style P0D fill:#ffa502,color:#fff
    style P0E fill:#ffa502,color:#fff
    style P0F fill:#ffa502,color:#fff
    style P0G fill:#ffa502,color:#fff
    style P1A fill:#2ed573,color:#fff
    style P1B fill:#2ed573,color:#fff
    style P2A fill:#1e90ff,color:#fff
    style P2B fill:#1e90ff,color:#fff
```

---

## 测试与验证计划

### 单元测试

| 测试项 | 覆盖范围 | 验证方法 |
|-------|---------|---------|
| `_decision_for_step` 新阈值 | P0-A | 传入不同 step_pct 验证返回决策正确 |
| `_check_equity_drawdown_breaker` | P0-D | 模拟不同回撤值验证触发逻辑 |
| `_check_strategy_circuit_breaker` | P0-D | 模拟连续亏损序列验证熔断触发 |
| `record_signal_consistency` | P0-E | 验证日志文件写入格式正确 |
| `_record_entry_trace` | P0-F | 验证归因日志字段完整 |
| `from_config` 版本号注入 | P0-G | 验证 JSON 中 version 字段正确读取 |
| GRM 杠杆上限 | P1 | 验证不同 tier 返回不同 leverage_cap |

### 集成测试

| 测试场景 | 步骤 | 预期结果 |
|---------|------|---------|
| Hermes stoploss 新阈值 | 运行实盘，观察 margin_loss 在 35%-50% 区间的决策 | 应触发 TIGHTEN 而非直接 EXIT |
| BTC 反转阻断 | 模拟 BTC 方向反转，观察新开仓 | 新开仓应被阻断，已有持仓不受影响 |
| 净值回撤熔断 | 模拟净值回撤超过 15% | 系统应停止所有新开仓 |
| 策略熔断 | 模拟同一策略连续 5 次亏损 | 第 6 次信号应被拒绝 |
| Exit Reason 链路 | 平仓后检查 exit_chain_trace.jsonl | 应包含完整的退出原因链 |

### 回滚计划

| 场景 | 回滚操作 | 影响范围 |
|------|---------|---------|
| P0-A 阈值调整导致过早退出 | 恢复 `V5_HERMES_HARD_EXIT_PCT=50` 和 `V5_HERMES_STOPLOSS_FORCE_EXIT_STEP=80` | 仅影响 Hermes stoploss 审计 |
| P1 杠杆分层导致仓位过小 | 恢复 `TIER_LEVERAGE_CAP` 到 `{"S":50,"A":50,"B":50}` | 影响所有新开仓 |
| P0-D 熔断误触发 | 设置 `V5_MAX_DRAWDOWN_PCT=0` 或 `V5_STRATEGY_MAX_CONSECUTIVE_LOSSES=0` 禁用 | 仅影响熔断逻辑 |
| P2 ATR 调整导致止损过宽 | 恢复对应币种的 `atr_sl` 到原值 | 仅影响该币种 |

---

## 风险与注意事项

1. **P0-A 阈值降低风险**: 将硬退出从 50% 降到 35% 可能导致更多提前退出，但考虑到当前 50x 杠杆下 35% 保证金亏损 = 1.75% 价格波动，实际上比之前的 50% 更安全
2. **P1 杠杆分层风险**: 降低杠杆上限会减少单笔盈亏，但也会降低整体风险暴露。需要观察是否影响策略的期望值
3. **P0-D 熔断误触发风险**: 净值回撤熔断可能在正常市场波动下误触发。建议初始设置较宽松的阈值（如 20%），观察一周后再收紧
4. **P2 ATR 调整风险**: 增大 ATR 倍数会放宽止损，可能增加单笔亏损。建议分两步调整：先改一半，观察后再改到目标值
5. **环境变量优先级**: 所有阈值都支持环境变量覆盖，部署时建议通过 `.env` 文件统一管理，避免硬编码
6. **灰度发布**: 建议先在低价值币种（如 XMR、ZEC）上验证 P0-A 和 P1 改动，确认无异常后再推广到全币种

---

> 本文档为详细执行计划，涵盖 P0-A 到 P2 的所有代码改动。
> 请审阅后确认，确认后将切换到 Code 模式开始逐项实现。