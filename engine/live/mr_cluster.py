"""MR same-direction risk-cluster gates.

Count caps (max 7 / same-dir 4) treat correlated shorts as diversification.
8/27 showed six MR shorts were one BTC-beta rebound factor. These gates
budget stop-loss dollars, not slot counts.

Does not change Ω, vol 1.35, TREND speed, or CONSERVATIVE enforce.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any

from engine.live.helpers import live_position_risk_pct
from engine.live.position_caps import normalize_side

logger = logging.getLogger(__name__)

# In-process recent MR opens: (ts, symbol, side, stop_risk_usd)
_RECENT_OPENS: list[tuple[float, str, str, float]] = []
# Observational cycle anchor. None means the current same-side book started
# before this process saw it flat, so experimental caps stay UNKNOWN.
_SHADOW_CYCLE_R: dict[str, float | None] = {"LONG": None, "SHORT": None}


def reset_for_tests() -> None:
    _RECENT_OPENS.clear()
    _SHADOW_CYCLE_R["LONG"] = None
    _SHADOW_CYCLE_R["SHORT"] = None


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)) or default)
    except (TypeError, ValueError):
        return float(default)


def window_s() -> float:
    v = _env_float("V5_MR_WINDOW_S", 720.0)
    return v if v > 0 else 720.0


def cluster_stop_units() -> float:
    v = _env_float("V5_MR_CLUSTER_STOP_UNITS", 2.0)
    return v if v > 0 else 2.0


def window_new_units() -> float:
    v = _env_float("V5_MR_WINDOW_NEW_UNITS", 1.0)
    return v if v > 0 else 1.0


def window_risk_cap_usd(
    wallet: float,
    *,
    entry: float = 0.0,
    stop: float = 0.0,
    leverage: int = 0,
    decision: Any = None,
    risk_mult: float = 1.0,
) -> float:
    """Rolling-window stop-dollar budget in configured live-risk units."""
    unit = unit_risk_usd(wallet)
    mult = min(1.0, max(0.12, float(risk_mult or 1.0)))
    return unit * mult * window_new_units()


def add_block_units() -> float:
    v = _env_float("V5_MR_ADD_BLOCK_UNITS", 1.0)
    return v if v > 0 else 1.0


def unit_risk_usd(wallet: float) -> float:
    """One MR stop-dollar unit = the configured planned-risk cap. Unset → 1%, never a $ floor."""
    w = max(0.0, float(wallet or 0.0))
    pct = live_position_risk_pct(0.0)
    if pct <= 0:
        pct = 0.01
    return max(0.0, w * pct)


def stop_risk_usd(*, entry: float, stop: float, qty: float, fallback: float) -> float:
    try:
        e = float(entry or 0.0)
        s = float(stop or 0.0)
        q = abs(float(qty or 0.0))
    except (TypeError, ValueError):
        return float(fallback)
    if e > 0 and s > 0 and q > 0:
        return abs(e - s) * q
    return float(fallback)


def estimate_qty_from_wallet(
    wallet: float,
    entry: float,
    leverage: int,
) -> float:
    """Conservative planned qty when intent.quantity is still 0 (pre-sizing)."""
    w = max(0.0, float(wallet or 0.0))
    e = float(entry or 0.0)
    if w <= 0 or e <= 0:
        return 0.0
    lev = max(1, int(leverage or 0) or 30)
    try:
        from engine.capital_opportunity import notional_from_margin_leverage

        ntl = float(notional_from_margin_leverage(w, lev) or 0.0)
    except Exception:
        ntl = (w / 7.0) * float(lev)
    if ntl <= 0:
        return 0.0
    return ntl / e


def slot_stop_risk_usd(
    *,
    wallet: float,
    entry: float,
    stop: float,
    leverage: int = 0,
    decision: Any = None,
    risk_mult: float = 1.0,
) -> float:
    """Stop-dollar risk at the Capital Layer single-slot margin budget."""
    from engine.capital_opportunity import margin_budget_usd

    margin = margin_budget_usd(float(wallet or 0.0), decision=decision)
    lev = max(1, int(leverage or 0))
    e = float(entry or 0.0)
    if margin <= 0 or e <= 0:
        return 0.0
    qty = margin * lev / e
    mult = min(1.0, max(0.12, float(risk_mult or 1.0)))
    return stop_risk_usd(entry=entry, stop=stop, qty=qty, fallback=0.0) * mult


def slot_notional_usd(
    *,
    wallet: float,
    leverage: int = 0,
    decision: Any = None,
) -> float:
    from engine.capital_opportunity import margin_budget_usd

    margin = margin_budget_usd(float(wallet or 0.0), decision=decision)
    lev = max(1, int(leverage or 0) or 1)
    return max(0.0, margin * lev)


def planned_stop_risk_usd(
    *,
    entry: float,
    stop: float,
    qty: float,
    wallet: float,
    leverage: int = 0,
    cap_to_unit: bool = False,
    risk_mult: float = 1.0,
    decision: Any = None,
) -> float:
    """Stop-dollar risk from qty, or a pre-sizing estimate. 0 = unknown.

    When live sizing is contractually capped to one MR risk unit, pre-sizing
    admission must use that same ceiling. Actual non-zero quantities are never
    capped here and are checked at their true stop-dollar risk.
    """
    direct = stop_risk_usd(entry=entry, stop=stop, qty=qty, fallback=0.0)
    if direct > 0:
        return direct
    q_est = estimate_qty_from_wallet(wallet, float(entry or 0.0), int(leverage or 0))
    estimated = stop_risk_usd(entry=entry, stop=stop, qty=q_est, fallback=0.0)
    if cap_to_unit and estimated > 0:
        mult = min(1.0, max(0.12, float(risk_mult or 1.0)))
        slot_risk = slot_stop_risk_usd(
            wallet=wallet,
            entry=entry,
            stop=stop,
            leverage=leverage,
            decision=decision,
            risk_mult=risk_mult,
        )
        if slot_risk > 0:
            return min(estimated, slot_risk, unit_risk_usd(wallet) * mult)
        return min(estimated, unit_risk_usd(wallet) * mult)
    return estimated


def cap_notional_to_mr_risk(
    notional: float,
    *,
    entry: float,
    stop: float,
    wallet: float,
    risk_mult: float = 1.0,
    leverage: int = 0,
    decision: Any = None,
) -> float:
    """Clamp MR notional by both slot margin and true stop-dollar risk."""
    n = max(0.0, float(notional or 0.0))
    e = float(entry or 0.0)
    s = float(stop or 0.0)
    distance = abs(e - s)
    if n <= 0 or e <= 0:
        return n
    mult = min(1.0, max(0.12, float(risk_mult or 1.0)))
    slot_ntl = slot_notional_usd(wallet=wallet, leverage=leverage, decision=decision)
    capped = min(n, slot_ntl * mult) if slot_ntl > 0 else n
    if distance <= 0:
        return capped
    risk_cap = unit_risk_usd(wallet) * mult
    max_notional = risk_cap * e / distance
    return min(capped, max(0.0, max_notional))


def record_mr_open(symbol: str, side: str, stop_risk_usd: float, *, now: float | None = None) -> None:
    ts = float(now if now is not None else time.time())
    _RECENT_OPENS.append(
        (ts, str(symbol or "").upper().strip(), normalize_side(side), float(stop_risk_usd or 0.0))
    )
    cutoff = ts - max(window_s() * 4.0, 3600.0)
    while _RECENT_OPENS and _RECENT_OPENS[0][0] < cutoff:
        _RECENT_OPENS.pop(0)


def recent_window_risk(side: str, *, now: float | None = None, exclude: str = "") -> float:
    ts = float(now if now is not None else time.time())
    sd = normalize_side(side)
    ex = str(exclude or "").upper().strip()
    start = ts - window_s()
    total = 0.0
    for t, sym, d, risk in _RECENT_OPENS:
        if t < start:
            continue
        if d != sd:
            continue
        if ex and sym == ex:
            continue
        total += float(risk or 0.0)
    return total


def _agent_engine(ag: Any) -> str:
    for src in (
        getattr(getattr(ag, "trader", None), "_pending_engine", None),
        getattr(getattr(ag, "state", None), "engine_source", None),
        getattr(ag, "_last_engine_source", None),
    ):
        s = str(src or "").upper().strip()
        if s in {"MR", "TREND"}:
            return s
    return "MR"


def _agent_stop_risk(ag: Any, fallback: float) -> float:
    tr = getattr(ag, "trader", None)
    pos = getattr(tr, "_position", None) if tr is not None else None
    st = getattr(ag, "state", None)
    entry = 0.0
    stop = 0.0
    qty = 0.0
    if pos is not None:
        try:
            entry = float(getattr(pos, "entry_price", 0.0) or 0.0)
        except (TypeError, ValueError):
            entry = 0.0
        try:
            stop = float(getattr(pos, "stop_loss", 0.0) or 0.0)
        except (TypeError, ValueError):
            stop = 0.0
        try:
            qty = abs(float(getattr(pos, "position_qty", 0.0) or getattr(pos, "quantity", 0.0) or 0.0))
        except (TypeError, ValueError):
            qty = 0.0
    if st is not None:
        if entry <= 0:
            try:
                entry = float(getattr(st, "entry_price", 0.0) or 0.0)
            except (TypeError, ValueError):
                pass
        if stop <= 0:
            try:
                stop = float(getattr(st, "stop_loss", 0.0) or 0.0)
            except (TypeError, ValueError):
                pass
    return stop_risk_usd(entry=entry, stop=stop, qty=qty, fallback=fallback)


def _agent_upnl(ag: Any) -> float:
    st = getattr(ag, "state", None)
    if st is not None:
        try:
            return float(getattr(st, "unrealized_pnl", 0.0) or 0.0)
        except (TypeError, ValueError):
            pass
    tr = getattr(ag, "trader", None)
    pos = getattr(tr, "_position", None) if tr is not None else None
    if pos is not None:
        try:
            return float(getattr(pos, "unrealized_pnl", 0.0) or 0.0)
        except (TypeError, ValueError):
            pass
    return 0.0


def collect_mr_same_dir(state_writer: Any, side: str, *, unit: float) -> list[dict[str, Any]]:
    """Existing MR (or unknown-engine) positions on this side = one beta cluster."""
    sd = normalize_side(side)
    out: list[dict[str, Any]] = []
    if not sd or state_writer is None:
        return out
    live = getattr(state_writer, "_live_agents", None) or {}
    if not isinstance(live, dict):
        return out
    for key, ag in live.items():
        sym = str(getattr(ag, "symbol", key) or key).upper().strip()
        if not sym:
            continue
        tr = getattr(ag, "trader", None)
        pos = getattr(tr, "_position", None) if tr is not None else None
        confirmed = bool(getattr(pos, "confirmed", False)) if pos is not None else False
        qty = 0.0
        if pos is not None:
            try:
                qty = abs(float(getattr(pos, "position_qty", 0.0) or 0.0))
            except (TypeError, ValueError):
                qty = 0.0
        st = getattr(ag, "state", None)
        open_flag = bool(getattr(st, "position_open", False)) if st is not None else False
        if not (confirmed and qty > 1e-12) and not (open_flag and qty > 1e-12):
            if not (confirmed and qty > 1e-12):
                continue
        pos_side = normalize_side(getattr(pos, "side", "") if pos is not None else "")
        if not pos_side and st is not None:
            pos_side = normalize_side(getattr(st, "position_side", ""))
        if pos_side != sd:
            continue
        if _agent_engine(ag) == "TREND":
            continue
        out.append(
            {
                "symbol": sym,
                "side": sd,
                "stop_risk": _agent_stop_risk(ag, unit),
                "upnl": _agent_upnl(ag),
            }
        )
    return out


def _shadow_book(state_writer: Any, side: str, symbol: str) -> list[dict[str, Any]]:
    """Exchange-confirmed same-side MR book. Missing fields stay None."""
    from engine.live.portfolio_risk_budget import STOP_CONFIRMED, confirmed_stop

    sd = normalize_side(side)
    ex = str(symbol or "").upper().strip()
    rows: list[dict[str, Any]] = []
    live = getattr(state_writer, "_live_agents", None) or {}
    if not isinstance(live, dict):
        return rows
    for key, ag in live.items():
        sym = str(getattr(ag, "symbol", key) or key).upper().strip()
        if not sym or sym == ex or _agent_engine(ag) == "TREND":
            continue
        tr = getattr(ag, "trader", None)
        pos = getattr(tr, "_position", None) if tr is not None else None
        st = getattr(ag, "state", None)
        qty = 0.0
        if pos is not None:
            try:
                qty = abs(float(getattr(pos, "position_qty", 0.0) or 0.0))
            except (TypeError, ValueError):
                qty = 0.0
        if qty <= 1e-12:
            continue
        pos_side = normalize_side(getattr(pos, "side", "") if pos is not None else "")
        if not pos_side and st is not None:
            pos_side = normalize_side(getattr(st, "position_side", ""))
        if pos_side != sd:
            continue
        entry = 0.0
        mark = 0.0
        for owner in (pos, st):
            if owner is None:
                continue
            if entry <= 0:
                try:
                    entry = float(getattr(owner, "entry_price", 0.0) or 0.0)
                except (TypeError, ValueError):
                    entry = 0.0
            if mark <= 0:
                try:
                    mark = float(getattr(owner, "mark_price", 0.0) or getattr(owner, "last_price", 0.0) or 0.0)
                except (TypeError, ValueError):
                    mark = 0.0
        note = confirmed_stop(sym, sd)
        confirmed = str(note.get("status") or "") == STOP_CONFIRMED
        trigger = float(note.get("trigger") or 0.0) if confirmed else 0.0
        covered = float(note.get("covered") or 0.0) if confirmed else 0.0
        risk = abs(entry - trigger) * covered if confirmed and entry > 0 and trigger > 0 and covered > 0 else None
        rows.append({
            "symbol": sym,
            "mark": mark if mark > 0 else None,
            "entry": entry if entry > 0 else None,
            "stop_status": str(note.get("status") or "UNKNOWN"),
            "stop": trigger if confirmed and trigger > 0 else None,
            "covered_qty": covered if confirmed and covered > 0 else None,
            "stop_risk": risk,
        })
    return rows


def _record_cap_shadow(
    *,
    symbol: str,
    side: str,
    engine: str,
    new_stop_risk: float,
    state_writer: Any,
    now: float | None,
) -> None:
    """Append-only experimental cap record. Never changes the live gate."""
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return
    if str(os.environ.get("V5_MR_CAP_SHADOW", "1")).strip().lower() in {"0", "false", "off"}:
        return
    import json
    from pathlib import Path

    sd = normalize_side(side)
    src = str(engine or "").upper().strip()
    try:
        new_risk = float(new_stop_risk or 0.0)
    except (TypeError, ValueError):
        new_risk = 0.0
    rows = _shadow_book(state_writer, sd, symbol) if sd else []
    try:
        from engine.live.position_caps import reserved_risk_for_side

        reserved = float(reserved_risk_for_side(sd, exclude=symbol) or 0.0) if sd else None
    except Exception:
        reserved = None
    known = [r for r in rows if r.get("stop_risk") is not None]
    unknown_book = len(known) != len(rows) or reserved is None or new_risk <= 0 or not sd
    existing = sum(float(r["stop_risk"]) for r in known) if not unknown_book else None
    flat = not rows and reserved == 0
    if flat and new_risk > 0 and sd:
        _SHADOW_CYCLE_R[sd] = new_risk
    cycle = _SHADOW_CYCLE_R.get(sd) if sd else None
    caps: dict[str, str] = {}
    for mult in (0.75, 1.0, 1.5):
        key = f"{mult:g}R"
        if src == "TREND":
            caps[key] = "NOT_APPLICABLE"
        elif flat and new_risk > 0:
            caps[key] = "ALLOW"
        elif unknown_book or not cycle or existing is None or reserved is None:
            caps[key] = "UNKNOWN"
        else:
            caps[key] = "ALLOW" if existing + reserved + new_risk <= mult * cycle + 1e-9 else "BLOCK"
    if flat and (not sd or new_risk <= 0):
        _SHADOW_CYCLE_R[sd or ""] = None
    state_dir = getattr(state_writer, "_dir", None) or os.environ.get("V5_STATE_DIR") or ""
    if not state_dir:
        return
    path = Path(state_dir) / "mr_cap_shadow.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "ts": float(now if now is not None else time.time()),
        "symbol": str(symbol or "").upper().strip(),
        "side": sd or None,
        "engine": src,
        "positions": rows,
        "reserved_risk": reserved,
        "new_risk": new_risk if new_risk > 0 else None,
        "cycle_r": cycle,
        "caps": caps,
    }
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def evaluate_mr_cluster(
    *,
    symbol: str,
    side: str,
    engine: str,
    new_stop_risk: float,
    state_writer: Any,
    wallet: float,
    now: float | None = None,
    entry: float = 0.0,
    stop: float = 0.0,
    leverage: int = 0,
    decision: Any = None,
    risk_mult: float = 1.0,
) -> tuple[bool, str]:
    """Four minimum gates. TREND is not clustered here."""
    try:
        _record_cap_shadow(
            symbol=symbol,
            side=side,
            engine=engine,
            new_stop_risk=new_stop_risk,
            state_writer=state_writer,
            now=now,
        )
    except Exception:
        logger.debug("mr cap shadow skipped", exc_info=True)
    src = str(engine or "").upper().strip()
    if src == "TREND":
        return True, "OK"
    sd = normalize_side(side)
    if not sd:
        return False, "MrCluster:side_unknown"
    unit = unit_risk_usd(wallet)
    try:
        new_risk = max(0.0, float(new_stop_risk or 0.0))
    except (TypeError, ValueError):
        new_risk = 0.0
    if new_risk <= 0:
        return False, "MrCluster:risk_unknown"
    members = collect_mr_same_dir(state_writer, sd, unit=unit)
    ex = str(symbol or "").upper().strip()
    members = [m for m in members if m.get("symbol") != ex]
    cluster_stop = sum(float(m.get("stop_risk") or 0.0) for m in members)
    try:
        from engine.live.position_caps import reserved_risk_for_side

        cluster_stop += float(reserved_risk_for_side(sd, exclude=ex) or 0.0)
    except Exception:
        pass
    cluster_upnl = sum(float(m.get("upnl") or 0.0) for m in members)
    max_cluster = unit * cluster_stop_units()
    if cluster_stop + new_risk > max_cluster + 1e-9:
        return False, (
            f"MrClusterStopBudget({cluster_stop:.1f}+{new_risk:.1f}>{max_cluster:.1f}"
            f",n={len(members)})"
        )
    win = recent_window_risk(sd, now=now, exclude=ex)
    wnu = window_new_units()
    max_win = window_risk_cap_usd(
        wallet,
        entry=float(entry or 0.0),
        stop=float(stop or 0.0),
        leverage=int(leverage or 0),
        decision=decision,
        risk_mult=risk_mult,
    )
    legacy_cap = unit * wnu
    if new_risk > legacy_cap + 1e-9 and new_risk > max_win + 1e-9:
        # planned_stop_risk_usd(cap_to_unit) may already reflect slot budget without prices here
        max_win = max(max_win, new_risk * wnu)
    if win + new_risk > max_win + 1e-9:
        return False, f"MrWindowNewRisk({win:.1f}+{new_risk:.1f}>{max_win:.1f})"
    block_at = -unit * add_block_units()
    if members and cluster_upnl <= block_at:
        return False, (
            f"MrClusterFloatLoss({cluster_upnl:.1f}<={block_at:.1f},n={len(members)})"
        )
    return True, "OK"
