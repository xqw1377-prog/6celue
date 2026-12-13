"""Shared helpers for live trading."""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from dashboard.state import AccountBalance, SignalRecord, StateWriter, TradeRecord, read_event_state
from engine.exception_tracker import EXCEPTION_LOG
from engine.trader import TradeEvent
from exchange.binance_client import BinanceClient

from engine.live.constants import (
    DAILY_LOSS_LIMIT_PCT,
    DEFAULT_SYMBOLS,
    STRATEGY_PARITY_MODE,
    get_daily_loss_breaker_date,
    set_daily_loss_breaker_date,
    _OPEN_ALLOW_CACHE_MTIME,
    _OPEN_ALLOW_CACHE_PATH,
    _OPEN_ALLOW_CACHE_SYMBOLS,
)

logger = logging.getLogger(__name__)

def mark_balance_sync_failed(prev: Any, err: str) -> AccountBalance:
    """Keep last wallet numbers on a failed account pull; only mark sync stale."""
    return AccountBalance(
        total_balance=float(getattr(prev, "total_balance", 0.0) or 0.0),
        available_balance=float(getattr(prev, "available_balance", 0.0) or 0.0),
        margin_used=float(getattr(prev, "margin_used", 0.0) or 0.0),
        unrealized_pnl=float(getattr(prev, "unrealized_pnl", 0.0) or 0.0),
        margin_ratio=float(getattr(prev, "margin_ratio", 0.0) or 0.0),
        initial_balance=float(getattr(prev, "initial_balance", 0.0) or 0.0),
        timestamp=time.time(),
        sync_ok=False,
        sync_error=str(err or "account_info_unavailable")[:240],
    )


def _env_truthy(name: str, default: str = "") -> bool:
    v = os.environ.get(name, default)
    return str(v or "").strip().lower() in {"1", "true", "yes", "y", "on"}


_DEFAULT_TIER_LEVERAGE = {"S": 30, "A": 20, "B": 15}


def _env_int(name: str, default: int) -> int:
    try:
        return int(float(os.environ.get(name, str(default)) or default))
    except (TypeError, ValueError):
        return int(default)


def resolve_signal_tier(omega: float, *, explicit: str = "") -> str:
    """S/A/B from current omega; fall back to an explicit label."""
    try:
        om = float(omega)
    except (TypeError, ValueError):
        om = float("nan")
    try:
        tier_s = float(os.environ.get("SIGNAL_TIER_S_OMEGA", "0") or 0)
        tier_a = float(os.environ.get("SIGNAL_TIER_A_OMEGA", "0") or 0)
    except (TypeError, ValueError):
        tier_s = tier_a = 0.0
    if om == om and tier_s > 0 and om >= tier_s:
        return "S"
    if om == om and tier_a > 0 and om >= tier_a:
        return "A"
    t = str(explicit or "").upper().strip()
    if t in {"S", "A", "B"}:
        return t
    return "B"


def resolve_open_leverage(
    tier: str = "",
    *,
    omega: float | None = None,
    fallback: int = 0,
    explicit: int = 0,
) -> int:
    """Per-open leverage: event override → S/A/B table → fallback. Hard-capped by V5_LEVERAGE_MAX."""
    if int(explicit or 0) > 0:
        target = int(explicit)
    else:
        t = str(tier or "").upper().strip()
        if t not in {"S", "A", "B"}:
            t = resolve_signal_tier(float(omega) if omega is not None else float("nan"), explicit=t)
        default = int(_DEFAULT_TIER_LEVERAGE.get(t, _DEFAULT_TIER_LEVERAGE["B"]))
        target = _env_int(f"V5_LEVERAGE_TIER_{t}", default)
        if target <= 0:
            target = int(fallback or default)
    cap = _env_int("V5_LEVERAGE_MAX", 50)
    if cap <= 0:
        cap = 50
    return max(1, min(int(target), int(cap)))


def open_min_leverage() -> int:
    """Minimum effective leverage required to open. 0 disables the gate."""
    return max(0, _env_int("V5_OPEN_MIN_LEVERAGE", 10))


def leverage_meets_open_min(leverage: int) -> tuple[bool, str]:
    """Skip open when effective leverage is below V5_OPEN_MIN_LEVERAGE. Never bump."""
    mn = open_min_leverage()
    n = int(leverage or 0)
    if mn <= 0:
        return True, "OK"
    if n < mn:
        return False, f"LeverageBelowMin({n}<{mn})"
    return True, "OK"


def live_position_risk_pct(strategy_pct: float) -> float:
    """Live sizing cap. Golden risk_pct stays 0.05 for backtest R→% conversion.

    V5_LIVE_RISK_PCT is a fraction (0.01 = 1%). If unset, RISK_PER_TRADE_PCT
    is read as percent when >1 (1.5 → 0.015) or as a fraction when ≤1.
    """
    try:
        strat = float(strategy_pct or 0.0)
    except (TypeError, ValueError):
        strat = 0.0
    cap = 0.0
    raw = str(os.environ.get("V5_LIVE_RISK_PCT", "") or "").strip()
    if raw:
        try:
            cap = float(raw)
        except (TypeError, ValueError):
            cap = 0.0
    if cap <= 0.0:
        raw2 = str(os.environ.get("RISK_PER_TRADE_PCT", "") or "").strip()
        if raw2:
            try:
                pct = float(raw2)
            except (TypeError, ValueError):
                pct = 0.0
            if pct > 1.0:
                cap = pct / 100.0
            elif pct > 0.0:
                cap = pct
    if cap > 0.0 and strat > 0.0:
        return min(strat, cap)
    if strat > 0.0:
        return strat
    return max(0.0, cap)


def _maybe_reset_event_state_on_boot(*, state_dir: Path) -> None:
    """Boot must never coerce REDUCE_ONLY/PANIC/UNKNOWN into NORMAL.

    V5_RESET_EVENT_STATE_ON_BOOT is a forbidden restart mutation. The file
    is left as-is; missing files are handled by restore_event_state_on_boot.
    """
    if _env_truthy("V5_RESET_EVENT_STATE_ON_BOOT", "0"):
        logger.error(
            "[BOOT] V5_RESET_EVENT_STATE_ON_BOOT=1 is forbidden; event_state preserved as-is (%s)",
            state_dir,
        )
    return


def _maybe_trigger_sync_cooldown(*, state_dir: Path, symbol: str, signal_type: str) -> bool:
    if STRATEGY_PARITY_MODE:
        return False
    if not _env_truthy("V5_SYNC_COOLDOWN_ENABLE", "1"):
        return False
    st = str(signal_type or "").upper().strip()
    if not st:
        return False
    trigger_hist = _env_truthy("V5_SYNC_COOLDOWN_ON_HIST_SYNC", "1")
    is_sync = st.startswith("V5_SYNC_") or (trigger_hist and ("HIST_SYNC" in st))
    if not is_sync:
        return False
    cooldown_sec = float(os.environ.get("V5_SYNC_COOLDOWN_SEC", "1800") or 1800)
    if cooldown_sec <= 0:
        return False
    now_ts = time.time()
    until_ts = now_ts + cooldown_sec
    try:
        from dashboard.state import write_event_state
        es = read_event_state(state_dir=state_dir)
        if es.mode == "PANIC_EXIT":
            return False
        if es.mode == "REDUCE_ONLY" and "DailyLossBreaker" in str(es.reason or ""):
            return False
        es.mode = "REDUCE_ONLY"
        es.requested_by = "sync_cooldown"
        es.reason = f"SyncCooldown:{str(symbol or '').upper().strip()}:{st}"
        es.auto_cooldown_until = max(float(getattr(es, "auto_cooldown_until", 0.0) or 0.0), float(until_ts))
        es.updated_at = now_ts
        write_event_state(es, state_dir=state_dir)
        return True
    except Exception as e:
        logger.warning("[SYNC_COOLDOWN] Failed to write event_state: %s", e)
        return False


def _maybe_trigger_position_reconcile_cooldown(*, state_dir: Path, reason: str) -> bool:
    if STRATEGY_PARITY_MODE:
        return False
    if not _env_truthy("V5_POSITION_RECONCILE_COOLDOWN_ENABLE", "1"):
        return False
    cooldown_sec = float(os.environ.get("V5_POSITION_RECONCILE_COOLDOWN_SEC", "900") or 900)
    if cooldown_sec <= 0:
        return False
    now_ts = time.time()
    until_ts = now_ts + cooldown_sec
    try:
        from dashboard.state import write_event_state
        es = read_event_state(state_dir=state_dir)
        if es.mode == "PANIC_EXIT":
            return False
        if es.mode == "REDUCE_ONLY" and "DailyLossBreaker" in str(es.reason or ""):
            return False
        es.mode = "REDUCE_ONLY"
        es.requested_by = "position_reconcile"
        es.reason = str(reason or "PositionReconcile")
        es.auto_cooldown_until = max(float(getattr(es, "auto_cooldown_until", 0.0) or 0.0), float(until_ts))
        es.updated_at = now_ts
        write_event_state(es, state_dir=state_dir)
        return True
    except Exception as e:
        logger.warning("[POSITION_RECONCILE] Failed to write event_state: %s", e)
        return False


def _count_open_positions(state_writer) -> int:
    """Count open positions (exchange + agents + in-flight reservations)."""
    try:
        from engine.live.position_caps import count_open
        return int(count_open(state_writer))
    except Exception:
        try:
            agents_dict = getattr(state_writer._state, "agents", {}) or {}
            return sum(1 for snap in agents_dict.values() if bool(getattr(snap, "position_open", False)))
        except Exception:
            return 0


def _count_directional_positions(state_writer, direction: str) -> int:
    """Count open positions with a specific direction (LONG/SHORT; BUY/SELL normalized)."""
    try:
        from engine.live.position_caps import count_same_dir
        return int(count_same_dir(state_writer, direction))
    except Exception:
        try:
            from engine.live.position_caps import normalize_side
            agents_dict = getattr(state_writer._state, "agents", {}) or {}
            count = 0
            d = normalize_side(direction)
            for snap in agents_dict.values():
                if not bool(getattr(snap, "position_open", False)):
                    continue
                v5s = getattr(snap, "v5_state", None) or {}
                pos = v5s.get("position") or {}
                side = normalize_side(pos.get("side") or getattr(snap, "position_side", ""))
                if side == d:
                    count += 1
            return count
        except Exception:
            return 0


def _find_worst_unrealized_position(state_writer, exclude_symbol: str = "") -> tuple[str, float, str] | None:
    """Find the open position with the worst unrealized P&L.

    Returns (symbol, unrealized_pnl, side) or None if no open positions.
    """
    try:
        agents_dict = getattr(state_writer._state, "agents", {}) or {}
        worst_sym = ""
        worst_pnl = float("inf")
        worst_side = ""
        exclude = str(exclude_symbol or "").upper().strip()
        for sym, snap in agents_dict.items():
            if not bool(getattr(snap, "position_open", False)):
                continue
            if str(sym or "").upper().strip() == exclude:
                continue
            v5s = getattr(snap, "v5_state", None) or {}
            pos = v5s.get("position") or {}
            entry_price = float(pos.get("entry_price", 0) or 0)
            last_price = float(getattr(snap, "last_price", 0) or 0)
            side = str(pos.get("side", "") or "").upper().strip()
            if entry_price <= 0 or last_price <= 0 or not side:
                continue
            if side == "LONG":
                upnl = last_price - entry_price
            else:
                upnl = entry_price - last_price
            if upnl < worst_pnl:
                worst_pnl = upnl
                worst_sym = str(sym or "")
                worst_side = side
        if worst_sym:
            return worst_sym, worst_pnl, worst_side
        return None
    except Exception:
        return None


def _has_any_profitable_position(state_writer, exclude_symbol: str = "") -> bool:
    """Check if any open position is in profit."""
    try:
        agents_dict = getattr(state_writer._state, "agents", {}) or {}
        exclude = str(exclude_symbol or "").upper().strip()
        for sym, snap in agents_dict.items():
            if not bool(getattr(snap, "position_open", False)):
                continue
            if str(sym or "").upper().strip() == exclude:
                continue
            v5s = getattr(snap, "v5_state", None) or {}
            pos = v5s.get("position") or {}
            entry_price = float(pos.get("entry_price", 0) or 0)
            last_price = float(getattr(snap, "last_price", 0) or 0)
            side = str(pos.get("side", "") or "").upper().strip()
            if entry_price <= 0 or last_price <= 0 or not side:
                continue
            if side == "LONG" and last_price > entry_price:
                return True
            if side == "SHORT" and last_price < entry_price:
                return True
        return False
    except Exception:
        return False


def _restore_daily_loss_event_state(state_writer, *, reason: str) -> None:
    """Clear a daily-loss REDUCE_ONLY latch. Other freeze reasons stay put."""
    try:
        from dashboard.state import write_event_state

        state_dir = Path(
            getattr(state_writer, "_dir", "")
            or os.environ.get("V5_STATE_DIR", "")
            or (Path(__file__).resolve().parents[2] / "state_live")
        )
        es = read_event_state(state_dir=state_dir)
        if es.mode == "REDUCE_ONLY" and "DailyLossBreaker" in str(es.reason or ""):
            es.mode = "NORMAL"
            es.reason = str(reason or "DailyLossBreaker:auto_reset")
            es.requested_by = "circuit_breaker"
            es.updated_at = time.time()
            write_event_state(es, state_dir=state_dir)
            logger.info("[CIRCUIT_BREAKER] Restored event_state to NORMAL.")
    except Exception as _e_es:
        EXCEPTION_LOG.record("main.daily_loss_breaker_auto_reset", _e_es)


def _check_daily_loss_breaker(state_writer) -> tuple[bool, float]:
    """Check if daily loss exceeds limit (trades + equity drop).

    Returns (breaker_tripped, daily_pnl_pct).
    优先用当日首条权益快照→当前权益的回撤（避免 trades 漏记导致熔断失效）。

    默认关闭：V5_DAILY_LOSS_BREAKER_ENABLE=0（熔断易误锁 REDUCE_ONLY，阻碍正常交易）。
    """
    from datetime import datetime, timedelta, timezone
    try:
        if not _env_truthy("V5_DAILY_LOSS_BREAKER_ENABLE", "0"):
            if get_daily_loss_breaker_date():
                set_daily_loss_breaker_date("")
            return False, 0.0

        # 按东八区自然日熔断（与实盘用户时区一致）
        cst = timezone(timedelta(hours=8))
        now_cst = datetime.now(cst)
        today_str = now_cst.strftime("%Y-%m-%d")

        # 用户手动放行当日：state_live/daily_loss_resume.json（多路径兼容）
        try:
            _candidates: list[Path] = []
            _sw_dir = getattr(state_writer, "_dir", None)
            if _sw_dir:
                _candidates.append(Path(_sw_dir))
            _env_dir = str(os.environ.get("V5_STATE_DIR", "") or "").strip()
            if _env_dir:
                _candidates.append(Path(_env_dir))
            _candidates.append(Path(__file__).resolve().parents[2] / "state_live")
            try:
                from engine.v5_state_dir import resolve_v5_state_dir
                _candidates.append(Path(resolve_v5_state_dir()))
            except Exception:
                pass
            seen: set[str] = set()
            for _base in _candidates:
                try:
                    _key = str(_base.resolve())
                except Exception:
                    _key = str(_base)
                if _key in seen:
                    continue
                seen.add(_key)
                resume_path = Path(_base) / "daily_loss_resume.json"
                if not resume_path.exists():
                    continue
                obj = json.loads(resume_path.read_text(encoding="utf-8"))
                if str(obj.get("date") or "").strip() != today_str:
                    continue
                if get_daily_loss_breaker_date() == today_str:
                    set_daily_loss_breaker_date("")
                # 放行时同步清掉 REDUCE_ONLY，避免看板/门控继续显示熔断
                try:
                    from dashboard.state import write_event_state
                    es = read_event_state(state_dir=Path(_base))
                    if es.mode == "REDUCE_ONLY" and "DailyLossBreaker" in str(es.reason or ""):
                        es.mode = "NORMAL"
                        es.reason = "DailyLossBreaker:manual_resume"
                        es.requested_by = "daily_loss_resume"
                        es.updated_at = time.time()
                        write_event_state(es, state_dir=Path(_base))
                except Exception as _e_es:
                    EXCEPTION_LOG.record("main.daily_loss_breaker_resume_clear_mode", _e_es)
                return False, 0.0
        except Exception as _e:
            EXCEPTION_LOG.record("main.daily_loss_breaker_resume", _e)

        latched = get_daily_loss_breaker_date()
        if latched and latched != today_str:
            set_daily_loss_breaker_date("")
            _restore_daily_loss_event_state(state_writer, reason="DailyLossBreaker:auto_reset")
            latched = ""
        if latched == today_str:
            return True, 0.0

        balance = 0.0
        upnl = 0.0
        try:
            bal_obj = getattr(state_writer._state, "balance", None)
            if bal_obj is not None:
                balance = float(getattr(bal_obj, "total_balance", 0.0) or 0.0)
                upnl = float(getattr(bal_obj, "unrealized_pnl", 0.0) or 0.0)
        except Exception as _e:
            EXCEPTION_LOG.record("main.daily_loss_breaker_balance", _e)
        if balance <= 0:
            return False, 0.0

        equity_now = balance + upnl
        day0 = now_cst.replace(hour=0, minute=0, second=0, microsecond=0)
        today_start_ts = day0.timestamp()

        # 1) trades 已实现（可能漏记）
        trades = list(getattr(state_writer._state, "trades", []) or [])
        daily_trade_pnl = 0.0
        for t in trades:
            closed_at = float(getattr(t, "closed_at", 0.0) or 0.0)
            if closed_at >= today_start_ts:
                daily_trade_pnl += float(getattr(t, "pnl_usd", 0.0) or 0.0)

        # 2) 权益回撤（真）
        equity_pnl = 0.0
        try:
            snap_path = Path(getattr(state_writer, "_dir", "")) / "equity_snapshots.jsonl"
            if snap_path.exists():
                first_eq = None
                with snap_path.open("r", encoding="utf-8") as f:
                    for line in f:
                        try:
                            o = json.loads(line)
                        except Exception:
                            continue
                        ts = float(o.get("ts") or 0.0)
                        if ts < today_start_ts:
                            continue
                        if o.get("equity") is not None:
                            eq = float(o.get("equity") or 0.0)
                        else:
                            eq = float(o.get("wallet") or 0.0) + float(o.get("upnl") or 0.0)
                        if eq > 0:
                            first_eq = eq
                            break
                if first_eq and first_eq > 0:
                    equity_pnl = equity_now - first_eq
        except Exception as _e:
            EXCEPTION_LOG.record("main.daily_loss_breaker_equity", _e)

        # 取更差的一侧（更保守）
        daily_pnl = min(float(daily_trade_pnl), float(equity_pnl)) if equity_pnl != 0.0 else float(daily_trade_pnl)
        base = max(balance, abs(equity_now), 1.0)
        daily_pnl_pct = (daily_pnl / base) * 100.0
        if daily_pnl_pct <= -float(DAILY_LOSS_LIMIT_PCT):
            set_daily_loss_breaker_date(today_str)
            logger.warning(
                "[CIRCUIT_BREAKER] Daily loss %.2f%% (trade=%.2f equity=%.2f) exceeds -%.1f%%. REDUCE_ONLY.",
                daily_pnl_pct, daily_trade_pnl, equity_pnl, DAILY_LOSS_LIMIT_PCT,
            )
            try:
                from dashboard.state import write_event_state
                _es_dir = Path(getattr(state_writer, "_dir", "") or os.environ.get("V5_STATE_DIR", "") or (Path(__file__).resolve().parents[2] / "state_live"))
                es = read_event_state(state_dir=_es_dir)
                if es.mode != "REDUCE_ONLY":
                    es.mode = "REDUCE_ONLY"
                    es.reason = f"DailyLossBreaker:{daily_pnl_pct:.2f}%"
                    es.requested_by = "circuit_breaker"
                    es.updated_at = time.time()
                    write_event_state(es, state_dir=_es_dir)
            except Exception as e:
                logger.warning("[CIRCUIT_BREAKER] Failed to write REDUCE_ONLY: %s", e)
            return True, daily_pnl_pct
        return False, daily_pnl_pct
    except Exception as e:
        logger.debug("[CIRCUIT_BREAKER] check error: %s", e)
        if str(os.environ.get("V5_RISK_FAIL_CLOSED", "0") or "0").strip().lower() in {
            "1", "true", "yes", "y", "on",
        }:
            return True, 0.0
        return False, 0.0


def _load_open_allow_symbols(state_dir: Path) -> set[str] | None:
    global _OPEN_ALLOW_CACHE_PATH, _OPEN_ALLOW_CACHE_MTIME, _OPEN_ALLOW_CACHE_SYMBOLS
    path = state_dir / "open_allow_symbols.json"
    try:
        if not path.exists():
            if _OPEN_ALLOW_CACHE_PATH == path:
                _OPEN_ALLOW_CACHE_MTIME = 0.0
                _OPEN_ALLOW_CACHE_SYMBOLS = None
            return None
        mtime = float(path.stat().st_mtime)
        if _OPEN_ALLOW_CACHE_PATH == path and mtime == _OPEN_ALLOW_CACHE_MTIME:
            return _OPEN_ALLOW_CACHE_SYMBOLS
        from engine.json_io import load_json

        obj = load_json(path)
        items: list[Any]
        if isinstance(obj, dict):
            items = obj.get("symbols") or obj.get("allow") or []
        elif isinstance(obj, list):
            items = obj
        else:
            items = []
        syms: set[str] = set()
        for it in items:
            s = str(it or "").strip().upper()
            if not s:
                continue
            if not s.endswith("USDT") and s.isalpha():
                s = s + "USDT"
            syms.add(s)
        _OPEN_ALLOW_CACHE_PATH = path
        _OPEN_ALLOW_CACHE_MTIME = mtime
        _OPEN_ALLOW_CACHE_SYMBOLS = syms
        return syms
    except Exception as e:
        logger.error("Failed to load open_allow_symbols.json: %s", e)
        return None

# Symbol whitelist/blacklist control (per docs/TRADING_CHAIN_SYNC_v1.md)
_ACTIVE_SYMBOLS = str(os.environ.get("V5_ACTIVE_SYMBOLS", "") or "").strip().upper()
_DISABLED_SYMBOLS = str(os.environ.get("V5_DISABLED_SYMBOLS", "") or "").strip().upper()

if _ACTIVE_SYMBOLS:
    # Whitelist mode: only listed symbols are active
    _allowed = {s.strip() for s in _ACTIVE_SYMBOLS.split(",") if s.strip()}
    DEFAULT_SYMBOLS = [s for s in DEFAULT_SYMBOLS if s.upper() in _allowed or s.upper().replace("USDT", "") in _allowed]
elif _DISABLED_SYMBOLS:
    # Blacklist mode: listed symbols are excluded
    _blocked = {s.strip() for s in _DISABLED_SYMBOLS.split(",") if s.strip()}
    DEFAULT_SYMBOLS = [s for s in DEFAULT_SYMBOLS if s.upper() not in _blocked and s.upper().replace("USDT", "") not in _blocked]


def _reset_history_keep_positions() -> None:
    from dashboard.state import STATE_DIR as DASHBOARD_STATE_DIR

    state_path = DASHBOARD_STATE_DIR / "state.json"
    if not state_path.exists():
        logger.info("[ResetHistory] state.json not found, skipping history reset: %s", state_path)
        return

    with open(state_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    now_ts = time.time()
    data["trades"] = []
    data["signals"] = []
    data["reviews"] = []
    data["pending_suggestions"] = []
    data["system_start_time"] = now_ts
    data["last_update"] = now_ts

    for snap in (data.get("agents", {}) or {}).values():
        if not isinstance(snap, dict):
            continue
        snap["total_trades"] = 0
        snap["winning_trades"] = 0

    tmp_path = state_path.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, state_path)
    logger.info("[ResetHistory] Cleared historical trades/signals/reviews and reset counters, preserving positions: %s", state_path)


def _ensure_entry_time(v5_state: dict, exchange_update_time: float) -> dict:
    """If v5_state.position has no entry_time, inject exchange updateTime as fallback."""
    if not isinstance(v5_state, dict):
        return v5_state
    pos = v5_state.get("position")
    if isinstance(pos, dict) and pos.get("entry_time"):
        return v5_state  # already has entry_time
    if exchange_update_time > 0:
        # Binance updateTime is in milliseconds
        if pos is None:
            v5_state = dict(v5_state)
            v5_state["position"] = {"entry_time": exchange_update_time / 1000.0}
        else:
            pos = dict(pos)
            pos["entry_time"] = exchange_update_time / 1000.0
            v5_state = dict(v5_state)
            v5_state["position"] = pos
    return v5_state


def _merge_live_position_into_state(
    v5_state: dict,
    *,
    exchange_position_open: bool | None,
    exchange_entry_price: float | None,
    exchange_position_qty: float | None,
    exchange_position_side: str | None,
    exchange_update_time: float,
    position_sl: float,
) -> dict:
    if not isinstance(v5_state, dict):
        return v5_state
    merged = dict(v5_state)
    pos = dict(merged.get("position") or {})
    if exchange_position_open:
        if exchange_entry_price and exchange_entry_price > 0:
            pos["entry_price"] = float(exchange_entry_price)
        if exchange_position_qty and exchange_position_qty > 0:
            pos["entry_qty"] = float(exchange_position_qty)
        if position_sl and position_sl > 0:
            pos["stop_loss"] = float(position_sl)
        if exchange_position_side:
            pos["side"] = "LONG" if str(exchange_position_side).upper() == "BUY" else "SHORT"
        if (not pos.get("entry_time")) and exchange_update_time > 0:
            pos["entry_time"] = exchange_update_time / 1000.0
        merged["position"] = pos if pos else None
    else:
        merged["position"] = None
    return merged


def _evt_side_value(evt: TradeEvent) -> str:
    side_obj = getattr(evt, "side", None)
    return str(getattr(side_obj, "value", side_obj) or "").upper()


def _compose_parity_invalid_reason(prefix: str, missing: list[str]) -> str:
    prefix_norm = str(prefix or "").strip()
    if missing:
        suffix = "missing:" + ",".join(missing)
        return f"{prefix_norm}|{suffix}" if prefix_norm else suffix
    return prefix_norm


def first_positive_qty(*values: Any) -> float:
    """First strictly-positive quantity from fallbacks. Never treats 0 as valid."""
    for raw in values:
        try:
            qty = abs(float(raw or 0.0))
        except (TypeError, ValueError):
            continue
        if qty > 1e-12:
            return qty
    return 0.0


_HIST_SENTINEL_PRICES = frozenset({1.0, 10.0, 100.0, 1000.0})
_HIST_IMPLAUSIBLE_MOVE = 0.15


def is_implausible_hist_sync_fill(
    *,
    client_order_id: str = "",
    entry_price: float = 0.0,
    exit_price: float = 0.0,
    realized_pnl: float = 0.0,
    min_move: float = _HIST_IMPLAUSIBLE_MOVE,
) -> bool:
    """True for demo ADL / sentinel prices that invent a huge move (HYPE 74→100)."""
    coid = str(client_order_id or "").lower()
    is_adl = "adl" in coid
    try:
        entry = float(entry_price or 0.0)
        exit_px = float(exit_price or 0.0)
        raw_pnl = float(realized_pnl or 0.0)
    except (TypeError, ValueError):
        return False
    if exit_px <= 0.0:
        return bool(is_adl)
    sentinel = exit_px in _HIST_SENTINEL_PRICES
    if is_adl and sentinel and entry <= 0.0:
        return True
    if entry <= 0.0:
        return False
    move = abs(exit_px / entry - 1.0)
    if move < float(min_move):
        return False
    if is_adl or sentinel:
        return True
    return abs(raw_pnl) <= 1e-12


def is_inflated_bookkeeping_pnl(
    *,
    pnl_usd: float,
    entry_price: float,
    exit_price: float,
    quantity: float,
    max_roi: float | None = None,
) -> bool:
    """True when pnl implies an impossible ROI vs notional (bad signal/qty match)."""
    try:
        pnl = float(pnl_usd or 0.0)
        ep = float(entry_price or 0.0)
        xp = float(exit_price or 0.0)
        qty = abs(float(quantity or 0.0))
    except (TypeError, ValueError):
        return False
    if abs(pnl) <= 1e-9 or ep <= 0 or xp <= 0 or qty <= 0:
        return False
    notional = ep * qty
    if notional <= 1e-9:
        return False
    roi = abs(pnl) / notional
    cap = float(max_roi if max_roi is not None else os.environ.get("V5_HIST_MAX_ROI", "0.35") or 0.35)
    cap = max(0.05, min(cap, 2.0))
    # Price move vs pnl-implied move
    move = abs(xp / ep - 1.0)
    implied_move = abs(pnl) / (qty * ep) if qty * ep > 0 else 0.0
    if roi > cap and move < cap * 0.5:
        return True
    if abs(implied_move - move) > max(0.15, cap):
        return True
    return False


def pnl_from_exchange_fills(fills: list[dict[str, Any]]) -> tuple[float, float, float, float]:
    """Return (realized_pnl, fee_usd, total_qty, vwap_exit) from userTrades fills."""
    realized = 0.0
    fee = 0.0
    qty = 0.0
    px_qty = 0.0
    for f in fills or []:
        if not isinstance(f, dict):
            continue
        realized += float(f.get("realizedPnl") or 0.0)
        try:
            fee += abs(float(f.get("commission") or 0.0))
        except (TypeError, ValueError):
            pass
        q = abs(float(f.get("qty") or 0.0))
        qty += q
        px_qty += float(f.get("price") or 0.0) * q
    vwap = (px_qty / qty) if qty > 0 else 0.0
    return float(realized), float(fee), float(qty), float(vwap)


def compute_pnl_usd(side: str, entry_price: float, exit_price: float, quantity: float) -> float:
    """Unsigned qty * signed side. 0 if any leg is missing."""
    sd = str(side or "").upper().strip()
    try:
        ep = float(entry_price or 0.0)
        xp = float(exit_price or 0.0)
        qty = abs(float(quantity or 0.0))
    except (TypeError, ValueError):
        return 0.0
    if ep <= 0.0 or xp <= 0.0 or qty <= 0.0:
        return 0.0
    if sd in {"BUY", "LONG"}:
        return (xp - ep) * qty
    if sd in {"SELL", "SHORT"}:
        return (ep - xp) * qty
    return 0.0

    """Unsigned qty * signed side. 0 if any leg is missing."""
    sd = str(side or "").upper().strip()
    try:
        ep = float(entry_price or 0.0)
        xp = float(exit_price or 0.0)
        qty = abs(float(quantity or 0.0))
    except (TypeError, ValueError):
        return 0.0
    if ep <= 0.0 or xp <= 0.0 or qty <= 0.0:
        return 0.0
    if sd in {"BUY", "LONG"}:
        return (xp - ep) * qty
    if sd in {"SELL", "SHORT"}:
        return (ep - xp) * qty
    return 0.0


def is_close_like_order(order: dict[str, Any] | None) -> bool:
    """True for reduce-only / stop / V5 close-reduce client ids (demo often has realizedPnl=0)."""
    if not isinstance(order, dict):
        return False
    reduce_only = order.get("reduceOnly")
    if reduce_only is True or str(reduce_only or "").strip().lower() in {"true", "1", "yes"}:
        return True
    close_pos = order.get("closePosition")
    if close_pos is True or str(close_pos or "").strip().lower() in {"true", "1", "yes"}:
        return True
    typ = str(order.get("type") or order.get("orderType") or order.get("algoType") or "").upper()
    if typ in {"STOP_MARKET", "TAKE_PROFIT_MARKET", "STOP", "TAKE_PROFIT", "TRAILING_STOP_MARKET"}:
        return True
    coid = str(order.get("clientOrderId") or order.get("clientAlgoId") or "").upper()
    return coid.startswith("V5C_") or coid.startswith("V5R_")


def should_include_user_trade_fill(trade: dict[str, Any] | None, close_order_ids: set[int]) -> bool:
    """Keep realized-PnL closes and demo/testnet closes that only look like exits."""
    if not isinstance(trade, dict):
        return False
    try:
        realized_pnl = float(trade.get("realizedPnl", 0) or 0.0)
    except (TypeError, ValueError):
        realized_pnl = 0.0
    if abs(realized_pnl) > 1e-12:
        return True
    try:
        oid = int(trade.get("orderId", 0) or 0)
    except (TypeError, ValueError):
        oid = 0
    return oid > 0 and oid in close_order_ids


async def _fee_usd_from_user_trades(
    client: BinanceClient,
    fills: list[dict[str, Any]],
    *,
    price_cache: dict[str, float] | None = None,
) -> float:
    cache = price_cache if price_cache is not None else {}
    total = 0.0
    for f in fills:
        try:
            commission = float(f.get("commission", 0) or 0.0)
        except Exception:
            commission = 0.0
        if abs(commission) <= 1e-12:
            continue
        asset = str(f.get("commissionAsset", "") or "").upper().strip()
        if not asset:
            # USDT-M commissionAsset is usually present; treat bare commission as USDT.
            asset = "USDT"
        amt = abs(float(commission))
        if asset in {"USDT", "BUSD", "USD"}:
            total += amt
            continue
        px = cache.get(asset)
        if px is None:
            sym = f"{asset}USDT"
            try:
                px = float(await client.get_ticker_price(sym) or 0.0)
            except Exception:
                px = 0.0
            cache[asset] = float(px or 0.0)
        if float(px or 0.0) > 0.0:
            total += amt * float(px)
    return float(total)


async def _fee_usd_for_order(
    client: BinanceClient,
    symbol: str,
    *,
    order_id: int = 0,
    client_order_id: str = "",
    lookback_limit: int = 80,
    fills: list[dict[str, Any]] | None = None,
    price_cache: dict[str, float] | None = None,
) -> float:
    """Sum commission (USDT) for one order from userTrades (or provided fills)."""
    oid = int(order_id or 0)
    coid = str(client_order_id or "").strip()
    if oid <= 0 and not coid:
        return 0.0
    if fills is None:
        try:
            recent = await client.get_user_trades(
                str(symbol).upper(), limit=int(max(20, min(lookback_limit, 1000)))
            )
        except Exception:
            return 0.0
    else:
        recent = fills
    matched: list[dict[str, Any]] = []
    for tr in recent or []:
        if not isinstance(tr, dict):
            continue
        try:
            toid = int(tr.get("orderId") or 0)
        except (TypeError, ValueError):
            toid = 0
        tcoid = str(tr.get("clientOrderId") or "").strip()
        if oid > 0 and toid == oid:
            matched.append(tr)
            continue
        if coid and tcoid and tcoid == coid:
            matched.append(tr)
    if not matched:
        return 0.0
    return float(await _fee_usd_from_user_trades(client, matched, price_cache=price_cache))


async def _fee_usd_for_roundtrip(
    client: BinanceClient,
    symbol: str,
    *,
    close_order_id: int = 0,
    close_client_order_id: str = "",
    open_order_id: int = 0,
    open_client_order_id: str = "",
    lookback_limit: int = 200,
) -> float:
    """Open + close commissions for one position (actual net PnL fee)."""
    try:
        fills = await client.get_user_trades(
            str(symbol).upper(), limit=int(max(50, min(lookback_limit, 1000)))
        )
    except Exception:
        fills = []
    cache: dict[str, float] = {}
    close_fee = await _fee_usd_for_order(
        client,
        symbol,
        order_id=int(close_order_id or 0),
        client_order_id=str(close_client_order_id or ""),
        fills=fills,
        price_cache=cache,
    )
    open_fee = 0.0
    o_oid = int(open_order_id or 0)
    o_coid = str(open_client_order_id or "").strip()
    c_coid = str(close_client_order_id or "").strip()
    # Avoid double-count if open coid accidentally equals close coid
    if o_coid and o_coid == c_coid and o_oid <= 0:
        o_coid = ""
    if o_oid > 0 or o_coid:
        open_fee = await _fee_usd_for_order(
            client,
            symbol,
            order_id=o_oid,
            client_order_id=o_coid,
            fills=fills,
            price_cache=cache,
        )
    return float(close_fee or 0.0) + float(open_fee or 0.0)


def fee_usd_from_fills_for_trade(
    fills: list[dict[str, Any]],
    *,
    order_id: int = 0,
    client_order_id: str = "",
    open_client_order_id: str = "",
    open_order_id: int = 0,
) -> float:
    """Sync helper: sum |commission| in USDT for open+close ids (USDT assets only)."""
    oid = int(order_id or 0)
    coid = str(client_order_id or "").strip()
    o_oid = int(open_order_id or 0)
    o_coid = str(open_client_order_id or "").strip()
    if o_coid and o_coid == coid and o_oid <= 0:
        o_coid = ""
    total = 0.0
    seen: set[str] = set()
    for tr in fills or []:
        if not isinstance(tr, dict):
            continue
        try:
            toid = int(tr.get("orderId") or 0)
        except (TypeError, ValueError):
            toid = 0
        tcoid = str(tr.get("clientOrderId") or "").strip()
        hit = False
        if oid > 0 and toid == oid:
            hit = True
        elif coid and tcoid == coid:
            hit = True
        elif o_oid > 0 and toid == o_oid:
            hit = True
        elif o_coid and tcoid == o_coid:
            hit = True
        if not hit:
            continue
        # de-dup by trade id
        tid = str(tr.get("id") or f"{toid}|{tr.get('time')}|{tr.get('qty')}")
        if tid in seen:
            continue
        seen.add(tid)
        try:
            commission = abs(float(tr.get("commission") or 0.0))
        except (TypeError, ValueError):
            commission = 0.0
        if commission <= 1e-12:
            continue
        asset = str(tr.get("commissionAsset") or "USDT").upper().strip()
        if asset in {"USDT", "BUSD", "USD", ""}:
            total += commission
        # non-USDT assets skipped in sync path (rare on USDT-M)
    return float(total)


async def _backfill_trade_history_from_exchange(
    state_writer: StateWriter,
    client: BinanceClient,
    symbols: list[str],
    start_ts: float,
) -> int:
    """Backfill missing completed trades from recent Binance user trade history.

    Fills from the same orderId are aggregated into a single TradeRecord so that
    one position close = one trade record with the correct total PnL.
    """

    def _finalize_trade_parity_fields(trade: Any) -> None:
        """Normalize parity fields so exchange/local records share one schema."""
        open_coid = str(getattr(trade, "open_client_order_id", "") or "").strip()
        close_coid = str(getattr(trade, "close_client_order_id", "") or "").strip()
        open_from_close = False
        if not open_coid:
            # fallback to close coid when we only have a close order mapping
            open_coid = str(close_coid or "").strip()
            if open_coid:
                trade.open_client_order_id = open_coid
                open_from_close = True
        if not close_coid and str(getattr(trade, "client_order_id", "") or "").strip():
            close_coid = str(getattr(trade, "client_order_id", "") or "").strip()
            trade.close_client_order_id = close_coid
        if not str(getattr(trade, "client_order_id", "") or "").strip() and close_coid:
            trade.client_order_id = close_coid

        if not str(getattr(trade, "position_lifecycle_id", "") or "").strip() and open_coid:
            trade.position_lifecycle_id = open_coid
        if not str(getattr(trade, "signal_id", "") or "").strip():
            seed = open_coid or close_coid or f"{getattr(trade, 'symbol', '')}_{int(float(getattr(trade, 'closed_at', 0.0) or 0.0))}"
            trade.signal_id = str(seed)

        # If fill fields are absent, use available trade-level values as conservative fallback.
        if float(getattr(trade, "open_fill_ts", 0.0) or 0.0) <= 0:
            trade.open_fill_ts = float(getattr(trade, "opened_at", 0.0) or 0.0)
        if float(getattr(trade, "open_fill_price", 0.0) or 0.0) <= 0:
            trade.open_fill_price = float(getattr(trade, "entry_price", 0.0) or 0.0)
        if float(getattr(trade, "open_fill_qty", 0.0) or 0.0) <= 0:
            trade.open_fill_qty = abs(float(getattr(trade, "quantity", 0.0) or 0.0))
        if float(getattr(trade, "close_fill_ts", 0.0) or 0.0) <= 0:
            trade.close_fill_ts = float(getattr(trade, "closed_at", 0.0) or 0.0)
        if float(getattr(trade, "close_fill_price", 0.0) or 0.0) <= 0:
            trade.close_fill_price = float(getattr(trade, "exit_price", 0.0) or 0.0)
        if float(getattr(trade, "close_fill_qty", 0.0) or 0.0) <= 0:
            trade.close_fill_qty = abs(float(getattr(trade, "quantity", 0.0) or 0.0))

        missing: list[str] = []
        if not str(getattr(trade, "signal_id", "") or "").strip():
            missing.append("signal_id")
        if not str(getattr(trade, "position_lifecycle_id", "") or "").strip():
            missing.append("position_lifecycle_id")
        if not str(getattr(trade, "open_client_order_id", "") or "").strip():
            missing.append("open_client_order_id")
        if not str(getattr(trade, "close_client_order_id", "") or "").strip():
            missing.append("close_client_order_id")
        if open_from_close and str(open_coid or "").strip():
            missing.append("open_coid_fallback")
        if float(getattr(trade, "open_fill_ts", 0.0) or 0.0) <= 0 or float(getattr(trade, "open_fill_price", 0.0) or 0.0) <= 0 or float(getattr(trade, "open_fill_qty", 0.0) or 0.0) <= 0:
            missing.append("open_fill")
        if float(getattr(trade, "close_fill_ts", 0.0) or 0.0) <= 0 or float(getattr(trade, "close_fill_price", 0.0) or 0.0) <= 0 or float(getattr(trade, "close_fill_qty", 0.0) or 0.0) <= 0:
            missing.append("close_fill")
        trade.invalid_for_parity = bool(missing)
        existing_reason = str(getattr(trade, "invalid_reason", "") or "").strip()
        reason_prefix = existing_reason or str(getattr(trade, "signal_type", "") or "").strip().lower()
        trade.invalid_reason = _compose_parity_invalid_reason(reason_prefix, missing)

    existing_ids = {t.signal_id for t in state_writer._state.trades}
    existing_order_keys = {(str(t.symbol or "").upper(), int(t.order_id or 0)) for t in state_writer._state.trades if int(t.order_id or 0) > 0}
    added = 0
    executed_by_symbol: dict[str, list[SignalRecord]] = {}
    fee_px_cache: dict[str, float] = {}

    def _maybe_update_fee_for_existing(symbol: str, order_id: int, fee_usd: float) -> bool:
        if fee_usd <= 0:
            return False
        sym0 = str(symbol or "").upper().strip()
        oid0 = int(order_id or 0)
        if not sym0 or oid0 <= 0:
            return False
        try:
            for tr in reversed(state_writer._state.trades):
                if str(getattr(tr, "symbol", "") or "").upper().strip() != sym0:
                    continue
                if int(getattr(tr, "order_id", 0) or 0) != oid0:
                    continue
                cur = float(getattr(tr, "fee_usd", 0.0) or 0.0)
                if cur <= 0:
                    setattr(tr, "fee_usd", float(fee_usd))
                    return True
                return False
        except Exception:
            return False

    def _maybe_update_fee_by_client_id(symbol: str, client_order_id: str, fee_usd: float, order_id: int = 0) -> bool:
        if fee_usd <= 0:
            return False
        sym0 = str(symbol or "").upper().strip()
        coid = str(client_order_id or "").strip()
        if not sym0 or not coid:
            return False
        try:
            for tr in reversed(state_writer._state.trades):
                if str(getattr(tr, "symbol", "") or "").upper().strip() != sym0:
                    continue
                row_coid = str(getattr(tr, "client_order_id", "") or getattr(tr, "close_client_order_id", "") or "").strip()
                if row_coid != coid:
                    continue
                cur = float(getattr(tr, "fee_usd", 0.0) or 0.0)
                changed = False
                if cur <= 0:
                    setattr(tr, "fee_usd", float(fee_usd))
                    changed = True
                if int(order_id or 0) > 0 and int(getattr(tr, "order_id", 0) or 0) <= 0:
                    setattr(tr, "order_id", int(order_id))
                    changed = True
                return changed
        except Exception:
            return False
        return False

    try:
        for s in state_writer._state.signals:
            if str(getattr(s, "signal_type", "") or "").upper() != "V5":
                continue
            if str(getattr(s, "action", "") or "").lower() != "executed":
                continue
            sym = str(getattr(s, "symbol", "") or "").upper()
            if not sym:
                continue
            executed_by_symbol.setdefault(sym, []).append(s)
        for sym in executed_by_symbol:
            executed_by_symbol[sym].sort(key=lambda x: float(getattr(x, "timestamp", 0.0) or 0.0))
    except Exception:
        executed_by_symbol = {}

    for symbol in symbols:
        try:
            user_trades = await client.get_user_trades(symbol, limit=100)
            logger.info("[%s] Trade backfill: fetched %d trades", symbol, len(user_trades))
        except Exception as e:
            logger.warning("[%s] Trade history backfill failed: %s", symbol, e)
            continue

        order_id_to_coid: dict[int, str] = {}
        close_order_ids: set[int] = set()
        recent_orders: list[dict[str, Any]] = []
        try:
            recent_orders = await client.get_all_orders(symbol, limit=200)
            for o in recent_orders:
                oid = int(o.get("orderId", 0) or 0)
                coid = str(o.get("clientOrderId", o.get("clientAlgoId", "")) or "")
                if oid > 0 and coid:
                    order_id_to_coid[oid] = coid
                if oid > 0 and str(o.get("status", "") or "").upper() == "FILLED" and is_close_like_order(o):
                    close_order_ids.add(oid)
        except Exception as e:
            logger.debug("[%s] Trade backfill: failed to load recent orders for clientOrderId mapping: %s", symbol, e)

        def _exit_execution_source(order_id: int, coid: str) -> tuple[str, str, float]:
            order_row = next(
                (
                    o
                    for o in recent_orders
                    if int(o.get("orderId", 0) or 0) == int(order_id or 0)
                ),
                {},
            )
            order_type = str(
                order_row.get("type")
                or order_row.get("origType")
                or order_row.get("algoType")
                or ""
            ).upper()
            trigger_price = float(
                order_row.get("stopPrice") or order_row.get("triggerPrice") or 0.0
            )
            if "TAKE_PROFIT" in order_type:
                return "EXCHANGE_PROTECTIVE_TAKE_PROFIT", order_type, trigger_price
            if "TRAILING" in order_type:
                return "EXCHANGE_PROTECTIVE_TRAILING", order_type, trigger_price
            if "STOP" in order_type:
                return "EXCHANGE_PROTECTIVE_STOP", order_type, trigger_price
            if str(coid or "").upper().startswith("V5C_"):
                return "ACTIVE_EXIT_ORDER", order_type, trigger_price
            return "EXCHANGE_SYNC_CLOSE", order_type, trigger_price

        # Group fills by orderId so one close order = one aggregated trade.
        # Demo/testnet often leaves realizedPnl=0; still keep reduce-only / stop closes.
        from collections import defaultdict
        order_fills: dict[int, list[dict]] = defaultdict(list)
        for trade in user_trades:
            if not should_include_user_trade_fill(trade, close_order_ids):
                continue
            oid = int(trade.get("orderId", 0) or 0)
            if oid <= 0:
                continue
            order_fills[oid].append(trade)

        for order_id, fills in order_fills.items():
            fee_usd = await _fee_usd_from_user_trades(client, fills, price_cache=fee_px_cache)
            mapped_coid_early = order_id_to_coid.get(order_id, "")
            if (str(symbol).upper(), int(order_id or 0)) in existing_order_keys:
                updated = _maybe_update_fee_for_existing(symbol, int(order_id or 0), float(fee_usd or 0.0))
                if (not updated) and mapped_coid_early:
                    updated = _maybe_update_fee_by_client_id(
                        symbol, mapped_coid_early, float(fee_usd or 0.0), order_id=int(order_id or 0)
                    )
                if updated:
                    try:
                        state_writer.flush()
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.backfill_flush_fee_update", _e)
                continue
            # Also patch fee on V5 rows that share clientOrderId but missing/zero order_id
            if mapped_coid_early and _maybe_update_fee_by_client_id(
                symbol, mapped_coid_early, float(fee_usd or 0.0), order_id=int(order_id or 0)
            ):
                try:
                    state_writer.flush()
                except Exception as _e:
                    EXCEPTION_LOG.record("main.backfill_flush_fee_coid", _e)
                # Avoid HIST duplicate when a live V5 row already owns this close coid
                continue
            if mapped_coid_early:
                try:
                    already = False
                    for tr in state_writer._state.trades:
                        if str(getattr(tr, "symbol", "") or "").upper() != str(symbol).upper():
                            continue
                        if str(getattr(tr, "client_order_id", "") or "").strip() == mapped_coid_early:
                            already = True
                            break
                        if str(getattr(tr, "close_client_order_id", "") or "").strip() == mapped_coid_early:
                            already = True
                            break
                    if already:
                        continue
                except Exception:
                    pass
            total_pnl = sum(float(f.get("realizedPnl", 0) or 0) for f in fills)
            total_qty = sum(float(f.get("qty", 0) or 0) for f in fills)
            latest_fill = max(fills, key=lambda f: int(f.get("time", 0) or 0))
            latest_time_ms = int(latest_fill.get("time", 0) or 0)
            closed_at = latest_time_ms / 1000 if latest_time_ms > 0 else time.time()
            if closed_at < float(start_ts or 0.0):
                continue

            # Volume-weighted average exit price
            px_sum = sum(float(f.get("price", 0) or 0) * float(f.get("qty", 0) or 0) for f in fills)
            exit_price = (px_sum / total_qty) if total_qty > 0 else float(latest_fill.get("price", 0) or 0)

            mapped_coid = order_id_to_coid.get(order_id, "")
            signal_id = mapped_coid or f"hist_{symbol}_{order_id}_{latest_time_ms}"
            if signal_id in existing_ids:
                continue
            # Also skip if per-fill IDs were already recorded (backward compat)
            fill_ids = {f"hist_{symbol}_{order_id}_{int(f.get('time', 0) or 0)}" for f in fills}
            if fill_ids & existing_ids:
                continue

            buyer = bool(latest_fill.get("buyer", False))
            close_side = str(latest_fill.get("side", "") or ("BUY" if buyer else "SELL"))
            position_side = "BUY" if close_side == "SELL" else "SELL"

            matched_signal = None
            matched_ts = 0.0
            try:
                sym_exec = executed_by_symbol.get(str(symbol).upper()) or []
                for s in reversed(sym_exec):
                    ts = float(getattr(s, "timestamp", 0.0) or 0.0)
                    if ts <= float(closed_at) + 1.0:
                        matched_signal = s
                        matched_ts = ts
                        break
            except Exception as _e:
                EXCEPTION_LOG.record("main.backfill_hist_opened_at", _e)
                matched_signal = None

            sig_entry = 0.0
            sig_open_coid = ""
            if matched_signal is not None:
                try:
                    sig_entry = float(getattr(matched_signal, "entry_price", 0.0) or 0.0)
                except (TypeError, ValueError):
                    sig_entry = 0.0
                sig_open_coid = str(getattr(matched_signal, "client_order_id", "") or "").strip()

            fill_coid = str(mapped_coid or latest_fill.get("clientOrderId") or "")
            raw_pnl, fee_from_fills, fill_qty, fill_exit = pnl_from_exchange_fills(fills)
            total_pnl = float(raw_pnl or 0.0)
            if fill_qty > 0:
                total_qty = fill_qty
            if fill_exit > 0:
                exit_price = fill_exit
            if fee_from_fills > 0:
                fee_usd = fee_from_fills
            if is_implausible_hist_sync_fill(
                client_order_id=fill_coid,
                entry_price=float(sig_entry or 0.0),
                exit_price=float(exit_price or 0.0),
                realized_pnl=total_pnl,
            ):
                logger.warning(
                    "[%s] Trade backfill skip implausible fill: coid=%s entry=%.4f exit=%.4f pnl=%.4f",
                    symbol, fill_coid or signal_id, float(sig_entry or 0.0), float(exit_price or 0.0), total_pnl,
                )
                continue

            # Never invent PnL from matched signals when exchange realized is zero.
            if abs(total_pnl) <= 1e-12:
                try:
                    from engine.position_continuity.shadow import record_exit_execution

                    source, order_type, trigger_price = _exit_execution_source(
                        order_id, mapped_coid
                    )
                    record_exit_execution(
                        symbol=symbol,
                        side=position_side,
                        status="FILLED",
                        execution_source=source,
                        order_id=int(order_id or 0),
                        client_order_id=str(mapped_coid or ""),
                        fill_price=float(exit_price or 0.0),
                        fill_qty=abs(float(total_qty or 0.0)),
                        fee_usd=float(fee_usd or 0.0),
                        realized_pnl_usd=0.0,
                        exchange_order_type=order_type,
                        trigger_price=trigger_price,
                        original_exit_reason=(
                            "exchange_protective_trigger"
                            if source.startswith("EXCHANGE_PROTECTIVE_")
                            else "exchange_close_fill"
                        ),
                    )
                except Exception as _e:
                    EXCEPTION_LOG.record("main.backfill_zero_pnl_exit_execution", _e)
                logger.debug(
                    "[%s] Trade backfill skip zero realized: oid=%s coid=%s",
                    symbol, order_id, fill_coid or signal_id,
                )
                continue

            if total_qty > 0 and exit_price > 0 and abs(total_pnl) > 1e-12:
                if close_side == "SELL":
                    entry_price = exit_price - total_pnl / total_qty
                else:
                    entry_price = exit_price + total_pnl / total_qty
            elif sig_entry > 0:
                entry_price = sig_entry
            else:
                entry_price = exit_price

            if is_implausible_hist_sync_fill(
                client_order_id=fill_coid,
                entry_price=float(entry_price or 0.0),
                exit_price=float(exit_price or 0.0),
                realized_pnl=total_pnl,
            ):
                logger.warning(
                    "[%s] Trade backfill skip implausible inferred fill: coid=%s entry=%.4f exit=%.4f",
                    symbol, fill_coid or signal_id, float(entry_price or 0.0), float(exit_price or 0.0),
                )
                continue
            if is_inflated_bookkeeping_pnl(
                pnl_usd=total_pnl,
                entry_price=float(entry_price or 0.0),
                exit_price=float(exit_price or 0.0),
                quantity=float(total_qty or 0.0),
            ):
                logger.warning(
                    "[%s] Trade backfill skip inflated pnl: oid=%s pnl=%.2f entry=%.4f exit=%.4f qty=%.4f",
                    symbol, order_id, total_pnl, float(entry_price or 0.0), float(exit_price or 0.0), float(total_qty or 0.0),
                )
                continue

            outcome = "tp" if total_pnl > 0 else "sl"
            opened_at = matched_ts if matched_ts > 0 else max(closed_at - 60.0, 0.0)
            strategy_linked = str(mapped_coid or "").upper().startswith("V5") or str(sig_open_coid or "").upper().startswith("V5")
            if strategy_linked:
                exec_source, _, _ = _exit_execution_source(order_id, mapped_coid)
                from engine.live.protection_sm import exit_reason_cn_from_link

                exit_reason_cn = exit_reason_cn_from_link(exec_source, mapped_coid)
                signal_type = "V5"
            else:
                exit_reason_cn = "历史补账"
                signal_type = "V5_HIST_SYNC"

            logger.info("[%s] Trade backfill: id=%s %s entry=%.4f exit=%.4f pnl=%.4f %s (fills=%d)",
                        symbol, signal_id, position_side, entry_price, exit_price, total_pnl, outcome, len(fills))

            hist_trade = TradeRecord(
                signal_id=signal_id,
                position_lifecycle_id=str(sig_open_coid or ""),
                order_id=int(order_id or 0),
                client_order_id=str(mapped_coid or ""),
                open_client_order_id=str(sig_open_coid or ""),
                close_client_order_id=str(mapped_coid or ""),
                symbol=symbol,
                side=position_side,
                entry_price=entry_price,
                exit_price=exit_price,
                quantity=total_qty,
                pnl_usd=total_pnl,
                fee_usd=float(fee_usd or 0.0),
                pnl_r=0.0,
                outcome=outcome,
                opened_at=opened_at,
                closed_at=closed_at,
                omega_at_entry=0.0,
                signal_type=signal_type,
                exit_reason_cn=exit_reason_cn,
                close_fill_ts=closed_at,
                close_fill_price=exit_price,
                close_fill_qty=abs(float(total_qty or 0.0)),
            )
            if not strategy_linked:
                hist_trade.invalid_for_parity = True
                hist_trade.invalid_reason = "v5_hist_sync|bookkeeping_only"
            _finalize_trade_parity_fields(hist_trade)
            if strategy_linked:
                hist_trade.signal_type = "V5"
                hist_trade.invalid_for_parity = False
                hist_trade.invalid_reason = ""
            state_writer.record_trade(hist_trade)
            try:
                from engine.position_continuity.shadow import record_exit_execution

                execution_source, order_type, trigger_price = _exit_execution_source(
                    order_id, mapped_coid
                )
                record_exit_execution(
                    symbol=symbol,
                    side=position_side,
                    status="FILLED",
                    execution_source=execution_source,
                    order_id=int(order_id or 0),
                    client_order_id=str(mapped_coid or ""),
                    fill_price=float(exit_price or 0.0),
                    fill_qty=abs(float(total_qty or 0.0)),
                    fee_usd=float(fee_usd or 0.0),
                    realized_pnl_usd=float(total_pnl or 0.0),
                    exchange_order_type=order_type,
                    trigger_price=trigger_price,
                    original_exit_reason=(
                        "exchange_protective_trigger"
                        if execution_source.startswith("EXCHANGE_PROTECTIVE_")
                        else "exchange_close_fill"
                    ),
                )
            except Exception as _e:
                EXCEPTION_LOG.record("main.backfill_continuity_exit_execution", _e)
            existing_ids.add(signal_id)
            existing_order_keys.add((str(symbol).upper(), int(order_id or 0)))
            added += 1

    return added


def is_max_stop_limit_error(msg: str | None) -> bool:
    """Binance -4045: account/demo algo-stop cap reached."""
    m = str(msg or "")
    return "-4045" in m or "max stop order limit" in m.lower()


def should_abort_unconfirmed_desync(
    *,
    local_confirmed: bool,
    has_position_obj: bool,
    inflight_open: bool,
    reserved: bool,
    unconfirmed_age_s: float,
    grace_s: float,
) -> bool:
    """True only for a stuck local ghost, not an in-flight Intent/reservation."""
    if local_confirmed or not has_position_obj:
        return False
    if inflight_open or reserved:
        return False
    if float(grace_s or 0.0) > 0 and 0.0 <= float(unconfirmed_age_s) < float(grace_s):
        return False
    return True


def is_tentative_paper_ghost(agent: Any) -> bool:
    """_try_open writes a local position before fill (qty=0, confirmed=False)."""
    pos = getattr(getattr(agent, "trader", None), "_position", None)
    if pos is None:
        return False
    if bool(getattr(pos, "confirmed", False)):
        return False
    try:
        qty = abs(float(getattr(pos, "position_qty", 0.0) or 0.0))
    except (TypeError, ValueError):
        qty = 0.0
    return qty <= 1e-12


def abort_tentative_paper_ghost(agent: Any) -> bool:
    """Drop paper ghosts unless an open intent/reservation is in flight."""
    if not is_tentative_paper_ghost(agent):
        return False
    sym = str(getattr(agent, "symbol", "") or "")
    try:
        from engine.live.order_intent import symbol_has_inflight_open

        if bool(symbol_has_inflight_open(sym)):
            return False
    except Exception:
        pass
    try:
        from engine.live.position_caps import has_open_reservation

        if bool(has_open_reservation(sym)):
            return False
    except Exception:
        pass
    abort = getattr(getattr(agent, "trader", None), "abort_open", None)
    if callable(abort):
        abort()
    st = getattr(agent, "state", None)
    if st is not None:
        try:
            st.position_open = False
        except Exception:
            pass
        try:
            st.entry_price = 0.0
            st.unrealized_pnl = 0.0
        except Exception:
            pass
    return True


def snapshot_reports_position_open(
    *,
    local_open: bool,
    v5_position: dict | None,
    exchange_open: bool | None,
    exchange_qty: float | None,
) -> bool:
    """Dashboard/book OPEN only for exchange qty or a confirmed local fill."""
    try:
        eqty = abs(float(exchange_qty or 0.0))
    except (TypeError, ValueError):
        eqty = 0.0
    if exchange_open is True and eqty > 1e-12:
        return True
    if not local_open:
        return False
    pos = v5_position if isinstance(v5_position, dict) else {}
    if not pos or not bool(pos.get("confirmed")):
        return False
    try:
        qty = abs(float(pos.get("position_qty") or pos.get("entry_qty") or 0.0))
    except (TypeError, ValueError):
        qty = 0.0
    return qty > 1e-12

