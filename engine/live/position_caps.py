"""
持仓硬顶闸门：总仓 ≤7、同向 ≤4（Capital Layer 拓扑：Active/7）。

解决多 agent 并发开仓/轮换时，因 state 计数滞后或提前标平导致的超限。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Optional

logger = logging.getLogger(__name__)

_LOCK: asyncio.Lock | None = None
# symbol -> (side, expire_ts)  开仓进行中预留坑位
_RESERVATIONS: dict[str, tuple[str, float]] = {}
# symbol -> stop-risk USD still occupying the account budget (E13 amount).
_RESERVATION_RISK: dict[str, float] = {}
# expire_ts == inf: submitted/unconfirmed order still occupies the slot (E13).
_HOLD_FOREVER = float("inf")
_CLOSING: set[str] = set()
# After CAP_CULL, refuse new opens until this unix ts (stops cull-then-reopen).
_CULL_OPEN_PAUSE_UNTIL: float = 0.0
# Fail-closed until an authoritative positions fetch lands.
# Fetch-fail {} is POSITIONS_UNKNOWN, not a flat book.
STATUS_UNKNOWN = "POSITIONS_UNKNOWN"
STATUS_AUTHORITATIVE = "AUTHORITATIVE"
_BOOK_STATUS: str = STATUS_UNKNOWN
_BOOK_REASON: str = "startup"


def _lock() -> asyncio.Lock:
    global _LOCK
    if _LOCK is None:
        _LOCK = asyncio.Lock()
    return _LOCK


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)) or default)
    except Exception:
        return float(default)


def cull_open_pause_seconds() -> float:
    return max(0.0, _env_float("V5_CAP_CULL_OPEN_PAUSE_S", 1200.0))


def mark_cull_open_pause(*, n_victims: int = 1) -> None:
    """Block new opens after a cap-cull wave so we do not refill the hole."""
    global _CULL_OPEN_PAUSE_UNTIL
    if int(n_victims or 0) <= 0:
        return
    ttl = cull_open_pause_seconds()
    if ttl <= 0:
        return
    until = time.time() + ttl
    if until > _CULL_OPEN_PAUSE_UNTIL:
        _CULL_OPEN_PAUSE_UNTIL = until
        logger.warning(
            "[CAP] open-pause %.0fs after culling %d (until=%.0f)",
            ttl,
            int(n_victims),
            until,
        )


def clear_cull_open_pause() -> None:
    global _CULL_OPEN_PAUSE_UNTIL
    _CULL_OPEN_PAUSE_UNTIL = 0.0


def check_cull_open_pause() -> tuple[bool, str]:
    """Returns (blocked, reason)."""
    global _CULL_OPEN_PAUSE_UNTIL
    until = float(_CULL_OPEN_PAUSE_UNTIL or 0.0)
    if until <= 0:
        return False, ""
    now = time.time()
    if now >= until:
        _CULL_OPEN_PAUSE_UNTIL = 0.0
        return False, ""
    return True, f"CapCullOpenPause(left={until - now:.0f}s)"


def _env_int(name: str, default: int) -> int:
    try:
        return int(float(os.environ.get(name, str(default)) or default))
    except Exception:
        return int(default)


def max_total_positions() -> int:
    v = _env_int("V5_MAX_CONCURRENT_POSITIONS", 7)
    return v if v > 0 else 7


def max_same_direction() -> int:
    v = _env_int("V5_MAX_SAME_DIRECTION", 4)
    return v if v > 0 else 4


def _counter_open_risk_off_ok(side: str) -> tuple[bool, str]:
    try:
        from engine.live.open_quality import check_counter_open_risk_off

        return check_counter_open_risk_off(side=side)
    except Exception:
        return True, "OK"


def _weak_bias_counter_cap_ok(side: str, opens: list[tuple[str, str]]) -> tuple[bool, str]:
    """Lock-held reverse cap for WEAK_UP/DOWN. Aligned side is unchanged."""
    try:
        from engine.live.open_quality import check_weak_bias_counter_cap, weak_bias_counter_side
    except Exception:
        return True, "OK"
    counter = weak_bias_counter_side()
    if not counter or side != counter:
        return True, "OK"
    n = sum(1 for _, d in opens if d == counter)
    return check_weak_bias_counter_cap(side, counter_open_n=n)


def normalize_side(side: Any) -> str:
    s = str(side or "").upper().strip()
    if s in {"LONG", "BUY"}:
        return "LONG"
    if s in {"SHORT", "SELL"}:
        return "SHORT"
    return ""


def _intent_still_liable(symbol: str) -> bool:
    """True while an inflight intent can still fill. TTL must not drop that slot."""
    sym = str(symbol or "").upper().strip()
    if not sym:
        return False
    try:
        from engine.live.order_intent import INFLIGHT, get_store

        now = time.time()
        for it in get_store().all():
            if str(getattr(it, "symbol", "") or "").upper().strip() != sym:
                continue
            st = str(getattr(it, "status", "") or "").upper()
            if st not in INFLIGHT:
                continue
            if it.submit_attempted():
                return True
            exp = float(getattr(it, "expires_at", 0.0) or 0.0)
            if exp <= 0 or exp >= now:
                return True
    except Exception:
        return False
    return False


def _purge_stale_reservations(now: float | None = None) -> None:
    ts = float(now if now is not None else time.time())
    for k, (side, exp) in list(_RESERVATIONS.items()):
        if exp == _HOLD_FOREVER or not _finite_exp(exp):
            continue
        if exp > ts:
            continue
        if _intent_still_liable(k):
            _RESERVATIONS[k] = (side, ts + 60.0)
            logger.warning(
                "position_caps reservation_ttl_held_liability symbol=%s side=%s",
                k,
                side,
            )
            continue
        prev = _RESERVATIONS.pop(k, None)
        _RESERVATION_RISK.pop(k, None)
        if prev is not None:
            logger.info("position_caps reservation_expired symbol=%s side=%s", k, prev[0])


def _finite_exp(exp: float) -> bool:
    try:
        return bool(exp == exp) and abs(float(exp)) != _HOLD_FOREVER
    except (TypeError, ValueError):
        return False


def _exchange_open_map(state_writer: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        st = getattr(state_writer, "_state", None)
        exch = getattr(st, "exchange_positions", {}) or {} if st is not None else {}
        for sym, ep in (exch or {}).items():
            sym_u = str(sym or "").upper().strip()
            if not sym_u:
                continue
            try:
                qty = float(getattr(ep, "quantity", 0.0) or 0.0)
            except Exception:
                qty = 0.0
            if abs(qty) <= 1e-12:
                continue
            side = normalize_side(getattr(ep, "side", ""))
            if not side:
                side = "LONG" if qty > 0 else "SHORT"
            out[sym_u] = side
    except Exception:
        pass
    return out


def count_exchange_open(state_writer: Any) -> int:
    """Only exchange-confirmed positions. Use this before CAP_CULL."""
    return len(_exchange_open_map(state_writer))


def count_exchange_same_dir(state_writer: Any, direction: str) -> int:
    d = normalize_side(direction)
    if not d:
        return 0
    return sum(1 for side in _exchange_open_map(state_writer).values() if side == d)


def positions_from_account_info(info: Any) -> list[dict] | None:
    """Fresh /fapi/v2/account snapshot. None = no book. [] = authoritative flat."""
    if not isinstance(info, dict) or not info:
        return None
    rows = info.get("positions")
    if not isinstance(rows, list):
        return None
    return rows


def agent_believes_open(agent: Any) -> bool:
    """True only when this process still manages an open lot. Stale cache is not an open."""
    if agent is None:
        return False
    try:
        if bool(getattr(getattr(agent, "state", None), "position_open", False)):
            return True
    except Exception:
        pass
    try:
        if bool(getattr(getattr(agent, "trader", None), "has_position", False)):
            return True
    except Exception:
        pass
    return False


def count_local_agent_opens(agents: dict | None) -> int:
    n = 0
    for ag in (agents or {}).values():
        if agent_believes_open(ag):
            n += 1
    return n


def local_open_symbols(agents: dict | None) -> list[str]:
    out: list[str] = []
    for sym, ag in (agents or {}).items():
        if agent_believes_open(ag):
            su = str(sym or "").upper().strip()
            if su:
                out.append(su)
    return sorted(set(out))


def account_snapshot_usable(rows: list[dict] | None, *, local_open_n: int = 0) -> bool:
    """Empty account ``positions: []`` is not authoritative while local still has opens.

    Demo /account often returns an empty positions array even when fills exist.
    Treating that as flat phantom-clears real positions and drops the close ledger.
    """
    if not isinstance(rows, list):
        return False
    n_open = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            amt = abs(float(row.get("positionAmt") or row.get("position_amt") or 0.0))
        except (TypeError, ValueError):
            amt = 0.0
        if amt > 1e-12:
            n_open += 1
    if n_open > 0:
        return True
    return int(local_open_n or 0) <= 0


def _row_float(row: dict[str, Any], *keys: str, default: float = 0.0) -> float:
    for k in keys:
        if k not in row:
            continue
        raw = row.get(k)
        if raw in (None, ""):
            continue
        try:
            return float(raw)
        except (TypeError, ValueError):
            continue
    return float(default)


def normalize_exchange_position_row(row: Any) -> dict[str, Any]:
    """Canonicalize /account positions and /positionRisk onto one field set.

    Account snapshot uses ``unrealizedProfit`` and has no mark/liq.
    positionRisk uses ``unRealizedProfit`` / ``markPrice`` / ``liquidationPrice``.
    """
    if not isinstance(row, dict):
        return {}
    amt = _row_float(row, "positionAmt", "position_amt")
    return {
        "symbol": str(row.get("symbol") or "").upper().strip(),
        "positionAmt": amt,
        "entryPrice": _row_float(row, "entryPrice", "entry_price"),
        "unRealizedProfit": _row_float(
            row, "unRealizedProfit", "unrealizedProfit", "unrealized_pnl",
        ),
        "leverage": _row_float(row, "leverage"),
        "marginType": str(row.get("marginType") or row.get("margin_type") or ""),
        "isolatedMargin": _row_float(
            row, "isolatedMargin", "isolatedWallet", "isolated_margin",
        ),
        "markPrice": _row_float(row, "markPrice", "mark_price"),
        "liquidationPrice": _row_float(row, "liquidationPrice", "liquidation_price"),
        "updateTime": _row_float(row, "updateTime", "update_time"),
    }


def apply_mark_fallback(row: dict[str, Any], mark: float) -> dict[str, Any]:
    """Fill missing mark; derive unsigned-qty PnL if the API left it at 0."""
    out = dict(row or {})
    n = normalize_exchange_position_row(out)
    try:
        px = float(mark or 0.0)
    except (TypeError, ValueError):
        px = 0.0
    if px > 0 and float(n.get("markPrice") or 0.0) <= 0:
        out["markPrice"] = px
        n["markPrice"] = px
    amt = float(n.get("positionAmt") or 0.0)
    ep = float(n.get("entryPrice") or 0.0)
    upnl = float(n.get("unRealizedProfit") or 0.0)
    mk = float(n.get("markPrice") or 0.0)
    if abs(upnl) <= 1e-15 and mk > 0 and ep > 0 and abs(amt) > 1e-12:
        out["unRealizedProfit"] = (mk - ep) * amt
    return out


_MARK_OVERLAY_KEYS = (
    "markPrice",
    "liquidationPrice",
    "leverage",
    "marginType",
    "isolatedMargin",
    "isolatedWallet",
    "unRealizedProfit",
    "unrealizedProfit",
    "updateTime",
)


def prefer_open_position_row(prev: Any, new: Any) -> dict[str, Any]:
    """Keep the nonzero same-symbol row when hedge/dual-side books emit a flat twin."""
    pn = normalize_exchange_position_row(prev)
    nn = normalize_exchange_position_row(new)
    prev_amt = abs(float(pn.get("positionAmt") or 0.0))
    new_amt = abs(float(nn.get("positionAmt") or 0.0))
    if new_amt > 1e-12 and prev_amt <= 1e-12:
        return dict(new or {}) if isinstance(new, dict) else {}
    if prev_amt > 1e-12 and new_amt <= 1e-12:
        return dict(prev or {}) if isinstance(prev, dict) else {}
    if isinstance(new, dict) and new:
        return dict(new)
    if isinstance(prev, dict) and prev:
        return dict(prev)
    return {}


def merge_position_mark_detail(raw: Any, detail: Any) -> dict[str, Any]:
    """Copy mark/liq from positionRisk without flattening an open account row.

    Hedge / dual-side books append a qty=0 opposite-side row for the same
    symbol. A blind dict.update then zeros positionAmt and the dashboard
    drops the live position (qty<=0).
    """
    merged = dict(raw or {}) if isinstance(raw, dict) else {}
    if not isinstance(detail, dict) or not detail:
        return merged
    raw_n = normalize_exchange_position_row(raw)
    det_n = normalize_exchange_position_row(detail)
    raw_amt = float(raw_n.get("positionAmt") or 0.0)
    det_amt = float(det_n.get("positionAmt") or 0.0)
    for k in _MARK_OVERLAY_KEYS:
        if k in detail and detail.get(k) not in (None, ""):
            merged[k] = detail[k]
    same_dir = abs(raw_amt) <= 1e-12 or abs(det_amt) <= 1e-12 or (raw_amt > 0) == (det_amt > 0)
    if abs(det_amt) > 1e-12 and same_dir:
        if "positionAmt" in detail:
            merged["positionAmt"] = detail["positionAmt"]
        if "entryPrice" in detail:
            merged["entryPrice"] = detail["entryPrice"]
        elif "entry_price" in detail:
            merged["entryPrice"] = detail["entry_price"]
    return merged


def positions_book_unknown(state_writer: Any = None) -> bool:
    if str(_BOOK_STATUS or "") == STATUS_UNKNOWN:
        return True
    try:
        st = getattr(state_writer, "_state", None) if state_writer is not None else None
        if st is not None and str(getattr(st, "positions_book_status", "") or "") == STATUS_UNKNOWN:
            return True
    except Exception:
        pass
    return False


def mark_positions_unknown(reason: str = "", state_writer: Any = None) -> None:
    global _BOOK_STATUS, _BOOK_REASON
    _BOOK_STATUS = STATUS_UNKNOWN
    _BOOK_REASON = str(reason or "fetch_failed")
    try:
        st = getattr(state_writer, "_state", None) if state_writer is not None else None
        if st is not None:
            setattr(st, "positions_book_status", STATUS_UNKNOWN)
            setattr(st, "positions_book_ts", time.time())
    except Exception:
        pass
    logger.warning("POSITIONS_UNKNOWN reason=%s — block new opens, do not flatten", _BOOK_REASON)


def mark_positions_authoritative(state_writer: Any = None) -> None:
    global _BOOK_STATUS, _BOOK_REASON
    _BOOK_STATUS = STATUS_AUTHORITATIVE
    _BOOK_REASON = ""
    try:
        st = getattr(state_writer, "_state", None) if state_writer is not None else None
        if st is not None:
            setattr(st, "positions_book_status", STATUS_AUTHORITATIVE)
            setattr(st, "positions_book_ts", time.time())
    except Exception:
        pass


def positions_bulk_query_symbols(
    universe: list[str],
    *,
    book_unknown: bool,
    local_open_syms: list[str] | None = None,
) -> list[str]:
    """Symbols to query on a bulk positionRisk fan-out.

    While the book is UNKNOWN, prefer only locally-managed opens so one
    flaky symbol in the 24-coin universe cannot keep the whole book stuck.
    Full-universe bulk remains for periodic smart refresh when authoritative.
    """
    uni = [str(s).upper().strip() for s in (universe or []) if str(s or "").strip()]
    opens = sorted({str(s).upper().strip() for s in (local_open_syms or []) if str(s or "").strip()})
    if book_unknown:
        # With no locally managed position there is nothing small and
        # authoritative to recover per-symbol.  Fanning out the whole universe
        # after an account timeout amplifies one failure into 24 signed
        # positionRisk requests and starves order/protection traffic.  Keep the
        # book UNKNOWN until the next account snapshot instead.
        return opens
    return uni


def should_refresh_positions_bulk(
    *,
    sync_mode: str = "bulk",
    now_ts: float = 0.0,
    last_bulk_ts: float = 0.0,
    bulk_refresh_s: float = 600.0,
    cached_positions: Any = None,
    book_unknown: bool = False,
) -> bool:
    """Smart mode may skip bulk — never while the book is UNKNOWN."""
    mode = str(sync_mode or "bulk").strip().lower()
    if mode != "smart":
        return True
    if book_unknown:
        return True
    if not cached_positions:
        return True
    try:
        return (float(now_ts) - float(last_bulk_ts or 0.0)) >= float(bulk_refresh_s or 0.0)
    except (TypeError, ValueError):
        return True


def stamp_bulk_positions_sync_ts(*, ok: bool, now_ts: float, prev_ts: float = 0.0) -> float:
    """Only advance the bulk clock after a successful fetch so UNKNOWN can retry."""
    if ok:
        try:
            return float(now_ts)
        except (TypeError, ValueError):
            return time.time()
    try:
        return float(prev_ts or 0.0)
    except (TypeError, ValueError):
        return 0.0


def live_universe_symbols(symbols: Any) -> list[str]:
    """Deduped USDT universe for positionRisk. Empty means skip, never full-book."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in symbols or []:
        su = str(raw or "").upper().strip()
        if not su or su in seen:
            continue
        seen.add(su)
        out.append(su)
    return out


def _exchange_book_known(state_writer: Any) -> bool:
    """True only for an AUTHORITATIVE book. Fetch-fail {} is not flat."""
    if positions_book_unknown(state_writer):
        return False
    try:
        st = getattr(state_writer, "_state", None)
        if st is None:
            return False
        return hasattr(st, "exchange_positions")
    except Exception:
        return False


def _live_confirmed_qty(trader: Any) -> tuple[bool, float]:
    """Broker-backed live fill: confirmed and nonzero qty. Paper seed is not."""
    try:
        pos = getattr(trader, "_position", None) if trader is not None else None
    except Exception:
        pos = None
    if pos is None:
        return False, 0.0
    try:
        confirmed = bool(getattr(pos, "confirmed", False))
    except Exception:
        confirmed = False
    qty = 0.0
    for attr in ("position_qty", "quantity", "qty", "size"):
        try:
            qty = float(getattr(pos, attr, 0.0) or 0.0)
        except Exception:
            qty = 0.0
        if abs(qty) > 1e-12:
            break
    return confirmed, qty


def list_open_positions(state_writer: Any) -> list[tuple[str, str]]:
    """
    返回 [(SYMBOL, LONG|SHORT), ...]。

    有效仓位 = 交易所真实仓 + 未过期开仓预留 / 平仓占用。
    exchange_positions == {} 是合法空仓，不是 unavailable，不得回退
    agent snapshot 或未成交本地纸仓（否则 0 仓会被数成 7 幽灵）。
    仅当 exchange_positions 属性缺失时才回退 snapshot。
    刚成交、快照未回写：只合并 confirmed 且 qty>0 的 live trader。
    """
    out: dict[str, str] = _exchange_open_map(state_writer)
    book_known = _exchange_book_known(state_writer)
    try:
        st = getattr(state_writer, "_state", None)
    except Exception:
        st = None

    # 2) agent snapshots — only when exchange book attribute is missing
    if not book_known:
        try:
            agents = getattr(st, "agents", {}) or {} if st is not None else {}
            for sym, snap in (agents or {}).items():
                sym_u = str(sym or "").upper().strip()
                if not sym_u or not bool(getattr(snap, "position_open", False)):
                    continue
                if sym_u in out:
                    continue
                v5s = getattr(snap, "v5_state", None) or {}
                pos = v5s.get("position") if isinstance(v5s, dict) else {}
                side = normalize_side((pos or {}).get("side") if isinstance(pos, dict) else "")
                if not side:
                    side = normalize_side(getattr(snap, "position_side", ""))
                if side:
                    out[sym_u] = side
        except Exception:
            pass

    # 3) live agents (in-memory, freshest)
    try:
        live = getattr(state_writer, "_live_agents", None) or {}
        for sym, ag in (live or {}).items():
            sym_u = str(sym or "").upper().strip()
            if not sym_u:
                continue
            tr = None
            try:
                tr = getattr(ag, "trader", None)
                trader_open = bool(getattr(tr, "has_position", False))
            except Exception:
                trader_open = False
            try:
                state_open = bool(getattr(getattr(ag, "state", None), "position_open", False))
            except Exception:
                state_open = False
            confirmed, fill_qty = _live_confirmed_qty(tr)
            # Empty/known book: paper (unconfirmed/qty=0) is not a slot.
            # Missing book: keep prior fallback so startup without state still counts.
            if book_known:
                open0 = trader_open and confirmed and abs(fill_qty) > 1e-12
            else:
                open0 = trader_open or state_open
            if not open0:
                continue
            if sym_u in out:
                continue
            side = ""
            try:
                tr = getattr(ag, "trader", None)
                pos = getattr(tr, "_position", None) if tr is not None else None
                if pos is not None:
                    side = normalize_side(getattr(getattr(pos, "side", None), "value", getattr(pos, "side", "")))
            except Exception:
                side = ""
            if not side:
                side = normalize_side(getattr(getattr(ag, "state", None), "position_side", ""))
            if side:
                out[sym_u] = side
    except Exception:
        pass

    # 4) reservations + in-flight closes still occupy a slot
    _purge_stale_reservations()
    for sym_u, (side, _) in list(_RESERVATIONS.items()):
        if sym_u not in out:
            out[sym_u] = normalize_side(side) or "LONG"
    for sym_u in list(_CLOSING):
        if sym_u not in out:
            out[sym_u] = out.get(sym_u, "LONG")

    return [(s, d) for s, d in sorted(out.items())]


def count_open(state_writer: Any) -> int:
    return len(list_open_positions(state_writer))


def count_same_dir(state_writer: Any, direction: str) -> int:
    d = normalize_side(direction)
    if not d:
        return 0
    return sum(1 for _, side in list_open_positions(state_writer) if side == d)


def _set_reservation_risk(symbol: str, risk_usd: float = 0.0) -> None:
    sym = str(symbol or "").upper().strip()
    if not sym:
        return
    try:
        risk = abs(float(risk_usd or 0.0))
    except (TypeError, ValueError):
        risk = 0.0
    prev = float(_RESERVATION_RISK.get(sym, 0.0) or 0.0)
    if risk > 0.0:
        _RESERVATION_RISK[sym] = max(prev, risk)
    elif sym not in _RESERVATION_RISK:
        _RESERVATION_RISK[sym] = 0.0


def set_reservation_risk(symbol: str, risk_usd: float) -> None:
    """Final sized risk replaces the pre-sizing estimate for this slot."""
    sym = str(symbol or "").upper().strip()
    if not sym:
        return
    try:
        risk = abs(float(risk_usd or 0.0))
    except (TypeError, ValueError):
        return
    if risk > 0.0:
        _RESERVATION_RISK[sym] = risk


def reservation_risk_usd(symbol: str) -> float:
    return float(_RESERVATION_RISK.get(str(symbol or "").upper().strip(), 0.0) or 0.0)


def reserved_risk_for_side(side: str, *, exclude: str = "") -> float:
    sd = normalize_side(side)
    if not sd:
        return 0.0
    ex = str(exclude or "").upper().strip()
    total = 0.0
    _purge_stale_reservations()
    for sym, (held_side, _exp) in list(_RESERVATIONS.items()):
        if ex and sym == ex:
            continue
        if normalize_side(held_side) != sd:
            continue
        total += float(_RESERVATION_RISK.get(sym, 0.0) or 0.0)
    return total


def reserve_open_slot(symbol: str, side: str, *, ttl_s: float = 45.0, risk_usd: float = 0.0) -> None:
    sym = str(symbol or "").upper().strip()
    if not sym:
        return
    _RESERVATIONS[sym] = (normalize_side(side) or "LONG", time.time() + float(ttl_s))
    _set_reservation_risk(sym, risk_usd)


def hold_open_slot(symbol: str, side: str = "", *, risk_usd: float = 0.0) -> None:
    """Keep occupying the slot until explicit release. Timeout is not a cancel ACK."""
    sym = str(symbol or "").upper().strip()
    if not sym:
        return
    prev = _RESERVATIONS.get(sym)
    held_side = normalize_side(side) or (prev[0] if prev else "LONG") or "LONG"
    _RESERVATIONS[sym] = (held_side, _HOLD_FOREVER)
    _set_reservation_risk(sym, risk_usd)
    logger.info(
        "position_caps reservation_held symbol=%s side=%s risk_usd=%.4f",
        sym,
        held_side,
        reservation_risk_usd(sym),
    )


def has_open_reservation(symbol: str) -> bool:
    _purge_stale_reservations()
    return str(symbol or "").upper().strip() in _RESERVATIONS


def restore_liability_reservations(intents: Any = None) -> int:
    """Rebuild slot + amount budget from durable intents after process start.

    Crash after exchange accept but before in-memory hold_open_slot must not
    drop risk: SUBMITTING/UNKNOWN/PENDING with reservation_owned occupy both
    a slot and stop-risk dollars, not just filled position count.
    """
    rows: list[Any]
    if intents is None:
        try:
            from engine.live.order_intent import get_store

            rows = list(get_store().all())
        except Exception:
            return 0
    else:
        rows = list(intents)
    n = 0
    now = time.time()
    for it in rows:
        if it is None:
            continue
        st = str(getattr(it, "status", "") or "").upper()
        if st not in {"PENDING", "CLAIMED", "SUBMITTING", "UNKNOWN"}:
            continue
        submitted = bool(getattr(it, "submit_attempted", lambda: False)())
        owned = bool(getattr(it, "reservation_owned", True))
        if (not submitted) and (not owned):
            continue
        sym = str(getattr(it, "symbol", "") or "").upper().strip()
        if not sym:
            continue
        side = str(getattr(it, "side", "") or "")
        risk = _intent_stop_risk_usd(it)
        if submitted:
            hold_open_slot(sym, side, risk_usd=risk)
        else:
            exp = float(getattr(it, "expires_at", 0.0) or 0.0)
            ttl = max(1.0, exp - now) if exp > now else 60.0
            reserve_open_slot(sym, side, ttl_s=ttl, risk_usd=risk)
        n += 1
        logger.warning(
            "position_caps reservation_restored symbol=%s side=%s status=%s submitted=%s risk_usd=%.4f",
            sym,
            normalize_side(side),
            st,
            submitted,
            risk,
        )
    return n


def _intent_stop_risk_usd(it: Any) -> float:
    try:
        stored = float(getattr(it, "risk_usd", 0.0) or 0.0)
    except (TypeError, ValueError):
        stored = 0.0
    if stored > 0.0:
        return stored
    snap = getattr(it, "evt_snapshot", None) or {}
    if not isinstance(snap, dict):
        snap = {}
    try:
        from engine.live.mr_cluster import stop_risk_usd

        qty = float(getattr(it, "quantity", 0.0) or snap.get("quantity") or 0.0)
        return float(
            stop_risk_usd(
                entry=float(snap.get("entry_price") or 0.0),
                stop=float(snap.get("stop_loss") or 0.0),
                qty=qty,
                fallback=float(snap.get("risk_usd") or 0.0),
            )
            or 0.0
        )
    except Exception:
        try:
            entry = float(snap.get("entry_price") or 0.0)
            stop = float(snap.get("stop_loss") or 0.0)
            qty = abs(float(getattr(it, "quantity", 0.0) or snap.get("quantity") or 0.0))
        except (TypeError, ValueError):
            return 0.0
        if entry > 0 and stop > 0 and qty > 0:
            return abs(entry - stop) * qty
        return 0.0


def release_open_slot(symbol: str) -> None:
    sym = str(symbol or "").upper().strip()
    if not sym:
        return
    prev = _RESERVATIONS.pop(sym, None)
    _RESERVATION_RISK.pop(sym, None)
    if prev is not None:
        logger.info("position_caps reservation_released symbol=%s side=%s", sym, prev[0])
    try:
        from engine.live.protection_slots import release_protection_slot

        release_protection_slot(sym)
    except Exception:
        pass


def mark_closing(symbol: str) -> bool:
    """标记正在平仓；若已在平仓返回 False（防止多信号同时轮换同一币）。"""
    sym = str(symbol or "").upper().strip()
    if not sym:
        return False
    if sym in _CLOSING:
        return False
    _CLOSING.add(sym)
    return True


def is_closing(symbol: str) -> bool:
    return str(symbol or "").upper().strip() in _CLOSING


def clear_closing(symbol: str) -> None:
    sym = str(symbol or "").upper().strip()
    if sym:
        _CLOSING.discard(sym)


async def acquire_open_permit(
    state_writer: Any,
    *,
    symbol: str,
    side: str,
    max_total: int | None = None,
    max_same: int | None = None,
) -> tuple[bool, str, int, int]:
    """
    在全局锁下检查硬顶并预留坑位。

    Returns: (ok, reason, total_now, same_now)
    注意：超限时不在这里做轮换，由调用方在锁外/锁内协调；
    本函数只负责原子计数与预留。调用方可先轮换再 acquire。
    """
    sym = str(symbol or "").upper().strip()
    sd = normalize_side(side)
    mt = int(max_total if max_total is not None else max_total_positions())
    ms = int(max_same if max_same is not None else max_same_direction())

    if positions_book_unknown(state_writer):
        return False, "POSITIONS_UNKNOWN", 0, 0

    async with _lock():
        if positions_book_unknown(state_writer):
            return False, "POSITIONS_UNKNOWN", 0, 0
        blocked, pause_why = check_cull_open_pause()
        if blocked:
            return False, pause_why, 0, 0
        ok_ro, why_ro = _counter_open_risk_off_ok(sd)
        if not ok_ro:
            return False, why_ro, 0, 0
        _purge_stale_reservations()
        # 自己旧预留先清掉再重算
        _RESERVATIONS.pop(sym, None)
        _RESERVATION_RISK.pop(sym, None)
        opens = list_open_positions(state_writer)
        # 不含本币
        opens = [(s, d) for s, d in opens if s != sym]
        total = len(opens)
        same = sum(1 for _, d in opens if d == sd)
        if total >= mt:
            return False, f"MaxTotalPositions({total}>={mt})", total, same
        if same >= ms:
            return False, f"MaxSameDirectionPositions({sd}={same}>={ms})", total, same
        ok_ct, why_ct = _weak_bias_counter_cap_ok(sd, opens)
        if not ok_ct:
            return False, why_ct, total, same
        reserve_open_slot(sym, sd)
        return True, "OK", total, same


def pick_cull_victims(
    state_writer: Any,
    *,
    max_total: int | None = None,
    max_same: int | None = None,
) -> list[str]:
    """
    若已超限，按动态评分从低到高选出需要强制平仓的币，直到回到硬顶内。
    趋势确认后逆势超过 V5_WEAK_BIAS_COUNTER_MAX（默认 1）也裁到上限。
    """
    from engine.position_rotation import collect_open_metrics, score_position

    mt = int(max_total if max_total is not None else max_total_positions())
    ms = int(max_same if max_same is not None else max_same_direction())
    opens = list_open_positions(state_writer)
    if not opens:
        return []

    metrics = collect_open_metrics(state_writer)
    score_map = {m.symbol: score_position(m) for m in metrics}
    ranked = sorted(
        opens,
        key=lambda sd: (
            float(getattr(score_map.get(sd[0]), "score", 0.0) or 0.0),
            float(getattr(score_map.get(sd[0]), "roi_pct", 0.0) or 0.0),
        ),
    )

    victims: list[str] = []
    remaining = {s: d for s, d in opens}
    counter = ""
    try:
        from engine.live.open_quality import confirmed_counter_side

        counter = str(confirmed_counter_side() or "")
    except Exception:
        counter = ""

    # New reverse opens are gated by WeakBiasCounterCap. Do not flatten
    # already-open lots (restart adopt + 20min open-pause). Total/same-dir
    # hard caps still cull.

    def _hard_over() -> bool:
        if len(remaining) > mt:
            return True
        longs = sum(1 for d in remaining.values() if d == "LONG")
        shorts = sum(1 for d in remaining.values() if d == "SHORT")
        return longs > ms or shorts > ms

    # Total overflow: drop reverse book first so we do not flatten the bias side.
    if len(remaining) > mt and counter in {"LONG", "SHORT"}:
        for sym, side in ranked:
            if len(remaining) <= mt:
                break
            if side != counter or sym in _CLOSING or sym in victims:
                continue
            victims.append(sym)
            remaining.pop(sym, None)

    for sym, side in ranked:
        if not _hard_over():
            break
        if sym in _CLOSING or sym in victims:
            continue
        longs = sum(1 for d in remaining.values() if d == "LONG")
        shorts = sum(1 for d in remaining.values() if d == "SHORT")
        if longs > ms and shorts <= ms and side != "LONG":
            continue
        if shorts > ms and longs <= ms and side != "SHORT":
            continue
        victims.append(sym)
        remaining.pop(sym, None)
    return victims
