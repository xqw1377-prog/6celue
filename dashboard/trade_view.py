"""Pure helpers for 历史持仓 / 当日交易汇总 (no Streamlit import)."""

from __future__ import annotations

import json
from typing import Any


def wallet_by_symbol_pnl(ledger: dict[str, Any] | None) -> dict[str, float]:
    """Exchange REALIZED_PNL by symbol from wallet_day_ledger.json."""
    if not isinstance(ledger, dict):
        return {}
    inc = ledger.get("exchange_income")
    if not isinstance(inc, dict):
        return {}
    raw = inc.get("by_symbol_pnl")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, float] = {}
    for k, v in raw.items():
        sym = str(k or "").upper().strip()
        if not sym:
            continue
        try:
            out[sym] = float(v or 0.0)
        except (TypeError, ValueError):
            continue
    return out


def wallet_realized_rows(ledger: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Per-fill REALIZED_PNL rows from today's wallet ledger."""
    if not isinstance(ledger, dict):
        return []
    inc = ledger.get("exchange_income")
    if not isinstance(inc, dict):
        return []
    rows = inc.get("realized_rows")
    if not isinstance(rows, list):
        return []
    out: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        sym = str(r.get("symbol") or "").upper().strip()
        if not sym:
            continue
        try:
            amt = float(r.get("amount") or 0.0)
        except (TypeError, ValueError):
            amt = 0.0
        try:
            ts = float(r.get("ts") or 0.0)
        except (TypeError, ValueError):
            ts = 0.0
        out.append(
            {
                "symbol": sym,
                "amount": amt,
                "ts": ts,
                "trade_id": str(r.get("trade_id") or r.get("info") or ""),
            }
        )
    return out


def group_wallet_closes(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse same-second REALIZED_PNL fills into one close."""
    buckets: dict[tuple[str, int], dict[str, Any]] = {}
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        sym = str(r.get("symbol") or "").upper().strip()
        if not sym:
            continue
        try:
            ts = float(r.get("ts") or 0.0)
        except (TypeError, ValueError):
            ts = 0.0
        try:
            amt = float(r.get("amount") or 0.0)
        except (TypeError, ValueError):
            amt = 0.0
        key = (sym, int(round(ts)))
        cur = buckets.get(key)
        if cur is None:
            buckets[key] = {
                "symbol": sym,
                "ts": ts,
                "amount": amt,
                "trade_id": str(r.get("trade_id") or ""),
                "n_fills": 1,
            }
        else:
            cur["amount"] = float(cur.get("amount") or 0.0) + amt
            cur["n_fills"] = int(cur.get("n_fills") or 0) + 1
    return sorted(buckets.values(), key=lambda x: float(x.get("ts") or 0.0), reverse=True)


def wallet_close_win_stats(rows: list[dict[str, Any]]) -> dict[str, float | int]:
    """One wallet close = same symbol + same second. Skip flat 0."""
    scored: list[dict[str, Any]] = []
    for g in group_wallet_closes(rows):
        try:
            amt = float(g.get("amount") or 0.0)
        except (TypeError, ValueError):
            amt = 0.0
        if abs(amt) <= 1e-12:
            continue
        scored.append(g)
    n = len(scored)
    wins = sum(1 for g in scored if float(g.get("amount") or 0.0) > 0.0)
    losses = n - wins
    total = sum(float(g.get("amount") or 0.0) for g in scored)
    wr = (wins / n * 100.0) if n else 0.0
    return {"n": n, "wins": wins, "losses": losses, "wr": wr, "sum": total}


def realized_rows_from_income_book(path: Any, day: str | None = None) -> list[dict[str, Any]]:
    """Read exchange_trade_book.jsonl into wallet_realized_rows shape."""
    from pathlib import Path

    p = Path(path) if path is not None else None
    if p is None or not p.exists():
        return []
    out: list[dict[str, Any]] = []
    try:
        text = p.read_text(encoding="utf-8")
    except OSError:
        return []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        if str(obj.get("income_type") or "") != "REALIZED_PNL":
            continue
        if day and str(obj.get("day") or "") != str(day):
            continue
        sym = str(obj.get("symbol") or "").upper().strip()
        if not sym:
            continue
        try:
            amt = float(obj.get("amount") if obj.get("amount") is not None else obj.get("realized") or 0.0)
        except (TypeError, ValueError):
            amt = 0.0
        try:
            ts = float(obj.get("ts") or 0.0)
        except (TypeError, ValueError):
            ts = 0.0
        out.append(
            {
                "symbol": sym,
                "amount": amt,
                "ts": ts,
                "trade_id": str(obj.get("trade_id") or ""),
            }
        )
    return out


def _event_ts(ev: dict[str, Any]) -> float:
    try:
        ts = float(ev.get("ts") or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return ts / 1000.0 if ts > 1e12 else ts


def scan_order_fills_from_jsonl(
    path: Any,
    *,
    oldest_ts: float,
    max_bytes: int = 48_000_000,
    max_fills: int = 400,
    lookback_s: float = 48 * 3600,
) -> list[dict[str, Any]]:
    """Walk execution_events backward collecting only ORDER_FILLED.

    A full tail of mixed gate events will miss today's opens; this skips them.
    """
    from pathlib import Path

    p = Path(path)
    if not p.exists():
        return []
    try:
        cutoff = float(oldest_ts or 0.0) - float(lookback_s)
    except (TypeError, ValueError):
        cutoff = 0.0
    fills: list[dict[str, Any]] = []
    try:
        size = p.stat().st_size
    except OSError:
        return []
    take = min(int(max_bytes), int(size))
    if take <= 0:
        return []
    with p.open("rb") as fb:
        fb.seek(size - take)
        raw = fb.read(take)
    text = raw.decode("utf-8", "ignore")
    lines = text.splitlines()
    if take < size and lines:
        lines = lines[1:]
    for line in reversed(lines):
        if "ORDER_FILLED" not in line:
            continue
        try:
            ev = json.loads(line)
        except Exception:
            continue
        if not isinstance(ev, dict) or str(ev.get("event") or "") != "ORDER_FILLED":
            continue
        ts = _event_ts(ev)
        if cutoff > 0 and ts > 0 and ts < cutoff:
            break
        fills.append(ev)
        if len(fills) >= int(max_fills):
            break
    fills.reverse()
    return fills


def history_margin_usd(qty: float, entry: float, leverage: float) -> float:
    try:
        q = abs(float(qty or 0.0))
        e = abs(float(entry or 0.0))
        lev = float(leverage or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if q <= 0 or e <= 0:
        return 0.0
    if lev > 0:
        return (q * e) / lev
    return q * e


def history_roi_pct(pnl: float, qty: float, entry: float, leverage: float) -> float | None:
    """ROI on isolated margin. None when size is unknown — never fake margin=1."""
    try:
        p = float(pnl or 0.0)
    except (TypeError, ValueError):
        return None
    m = history_margin_usd(qty, entry, leverage)
    if m <= 0:
        return None
    return (p / m) * 100.0


def _fill_field(ev: dict[str, Any], *keys: str) -> Any:
    payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
    for k in keys:
        if k in ev and ev.get(k) not in (None, ""):
            return ev.get(k)
        if k in payload and payload.get(k) not in (None, ""):
            return payload.get(k)
    return None


def match_open_fill(fills: list[dict[str, Any]], symbol: str, close_ts: float) -> dict[str, Any] | None:
    """Latest market_open fill for symbol at or before close (max 48h)."""
    sym = str(symbol or "").upper().strip()
    close = float(close_ts or 0.0)
    if not sym or close <= 0:
        return None
    best: dict[str, Any] | None = None
    best_ts = -1.0
    for ev in fills or []:
        if not isinstance(ev, dict):
            continue
        if str(ev.get("symbol") or "").upper() != sym:
            continue
        event = str(ev.get("event") or "")
        if event and event != "ORDER_FILLED":
            continue
        ts = _event_ts(ev)
        if ts <= 0 or ts > close + 2.0:
            continue
        if (close - ts) > 48 * 3600:
            continue
        if ts >= best_ts:
            best_ts = ts
            best = ev
    return best


def wallet_close_to_trade(row: dict[str, Any], fill: dict[str, Any] | None) -> Any:
    """Build a history-row object from a grouped wallet close + optional fill."""
    from types import SimpleNamespace

    sym = str(row.get("symbol") or "").upper()
    close_ts = float(row.get("ts") or 0.0)
    pnl = float(row.get("amount") or 0.0)
    side = ""
    qty = 0.0
    entry = 0.0
    open_ts = 0.0
    oid = 0
    if isinstance(fill, dict):
        side = str(_fill_field(fill, "side") or "").upper()
        try:
            qty = abs(float(_fill_field(fill, "fill_qty", "quantity") or 0.0))
        except (TypeError, ValueError):
            qty = 0.0
        try:
            entry = float(_fill_field(fill, "fill_price", "entry_price") or 0.0)
        except (TypeError, ValueError):
            entry = 0.0
        open_ts = _event_ts(fill)
        try:
            oid = int(_fill_field(fill, "order_id") or 0)
        except (TypeError, ValueError):
            oid = 0
    exit_px = 0.0
    if entry > 0 and qty > 0:
        if side in {"LONG", "BUY"}:
            exit_px = entry + (pnl / qty)
        elif side in {"SHORT", "SELL"}:
            exit_px = entry - (pnl / qty)
    return SimpleNamespace(
        symbol=sym,
        side=side,
        quantity=qty,
        entry_price=entry,
        exit_price=exit_px,
        pnl_usd=pnl,
        opened_at=open_ts,
        closed_at=close_ts,
        order_id=oid if oid > 0 else 1,
        signal_type="WALLET",
        exit_reason_cn="交易所平仓",
        client_order_id="",
        close_fill_qty=qty,
    )


def history_times_ok(opened_at: float, closed_at: float) -> bool:
    oa = float(opened_at or 0.0)
    ca = float(closed_at or 0.0)
    if oa > 1e12:
        oa /= 1000.0
    if ca > 1e12:
        ca /= 1000.0
    if oa > 0 and ca > 0 and oa > ca + 60.0:
        return False
    return True


def merge_history_trades(
    *,
    local_trades: list[Any],
    wallet_rows: list[dict[str, Any]],
    fills: list[dict[str, Any]],
    symbols: list[str] | set[str],
) -> list[Any]:
    """Wallet closes first (today's truth), then local rows that do not overlap."""
    sym_set = {str(s).upper() for s in (symbols or []) if s}
    grouped = group_wallet_closes(wallet_rows)
    wallet_objs: list[Any] = []
    wallet_keys: list[tuple[str, float]] = []
    for g in grouped:
        sym = str(g.get("symbol") or "").upper()
        if sym_set and sym not in sym_set:
            continue
        fill = match_open_fill(fills, sym, float(g.get("ts") or 0.0))
        obj = wallet_close_to_trade(g, fill)
        wallet_objs.append(obj)
        wallet_keys.append((sym, float(obj.closed_at or 0.0)))

    def _overlaps(t: Any) -> bool:
        try:
            sym = str(getattr(t, "symbol", "") or "").upper()
            ca = float(getattr(t, "closed_at", 0.0) or 0.0)
        except Exception:
            return False
        if ca > 1e12:
            ca /= 1000.0
        for wsym, wts in wallet_keys:
            if sym == wsym and abs(ca - wts) <= 180.0:
                return True
        return False

    locals_kept: list[Any] = []
    for t in closed_trades_for_history(local_trades, symbols):
        if _overlaps(t):
            continue
        try:
            oa = float(getattr(t, "opened_at", 0.0) or 0.0)
            ca = float(getattr(t, "closed_at", 0.0) or 0.0)
        except Exception:
            oa, ca = 0.0, 0.0
        if not history_times_ok(oa, ca):
            continue
        locals_kept.append(t)
    return wallet_objs + locals_kept


def closed_trades_for_history(trades: list[Any], symbols: list[str] | set[str]) -> list[Any]:
    """Closed trades in the UI symbol set (caller still applies order_id filter)."""
    sym_set = {str(s).upper() for s in (symbols or []) if s}
    out: list[Any] = []
    for t in trades or []:
        if not t:
            continue
        try:
            sym = str(getattr(t, "symbol", "") or "").upper()
            ca = float(getattr(t, "closed_at", 0.0) or 0.0)
        except Exception:
            continue
        if sym_set and sym not in sym_set:
            continue
        if ca <= 0:
            continue
        out.append(t)
    return out

def ui_open_position_qty_side(exchange_pos: Any | None, agent: Any | None) -> tuple[float, str, float, float]:
    """Qty / side / entry / uPnL for 持仓表现（交易所钱包口径）.

    Prefer the exchange row when qty>0. If the stored book still has a qty=0
    opposite-side twin (hedge last-write), recover qty/side/entry from the
    live agent snapshot adopted from the same exchange fill. Display only.

    A missing exchange row is not a twin: never invent a wallet position from
    local HOLDING. That paints unconfirmed / aborted ghosts as live inventory.
    An explicit qty=0 exchange row is flat: do not recover agent qty as current.
    """
    qty = 0.0
    side = ""
    entry = 0.0
    upnl = 0.0
    if exchange_pos is not None:
        try:
            qty = float(getattr(exchange_pos, "quantity", 0.0) or 0.0)
        except (TypeError, ValueError):
            qty = 0.0
        side = str(getattr(exchange_pos, "side", "") or "").upper()
        try:
            entry = float(getattr(exchange_pos, "entry_price", 0.0) or 0.0)
        except (TypeError, ValueError):
            entry = 0.0
        try:
            upnl = float(getattr(exchange_pos, "unrealized_pnl", 0.0) or 0.0)
        except (TypeError, ValueError):
            upnl = 0.0
    if abs(qty) > 1e-12:
        return abs(qty), side, entry, upnl
    return 0.0, side, entry, upnl


AGENT_SNAP_STALE_S = 90.0


def agent_position_view(
    *,
    position_open: bool = False,
    snap_ts: float = 0.0,
    now: float = 0.0,
    exchange_qty: float | None = None,
    book_status: str = "",
    book_ts: float = 0.0,
    max_age_s: float = AGENT_SNAP_STALE_S,
) -> tuple[str, str]:
    """Current / unknown / historical. Closed lots must not stay labeled 持仓中."""
    book = str(book_status or "").upper().strip()
    if book in {"POSITIONS_UNKNOWN", "UNKNOWN"}:
        return "UNKNOWN", "未知"
    if book == "AUTHORITATIVE":
        if book_ts > 0 and now > 0 and (now - float(book_ts)) > float(max_age_s or AGENT_SNAP_STALE_S):
            return "UNKNOWN", "未知"
        if exchange_qty is not None:
            if abs(float(exchange_qty or 0.0)) > 1e-12:
                return "CURRENT", "持仓中"
            if position_open:
                return "HISTORICAL", "历史"
            return "FLAT", "无持仓"
    if position_open:
        if snap_ts <= 0 or now <= 0 or (now - float(snap_ts)) > float(max_age_s or AGENT_SNAP_STALE_S):
            return "UNKNOWN", "未知"
        return "CURRENT", "持仓中"
    return "FLAT", "无持仓"


def ui_symbols_for_open_book(
    symbols: list[str] | None,
    exchange_positions: dict[str, Any] | None,
    agents: dict[str, Any] | None,
) -> list[str]:
    """UI symbol list plus any exchange/agent open that the allow-list omitted."""
    out: list[str] = []
    seen: set[str] = set()
    for s in list(symbols or []):
        su = str(s or "").upper().strip()
        if not su or su in seen:
            continue
        seen.add(su)
        out.append(su)
    for k in (exchange_positions or {}):
        ku = str(k or "").upper().strip()
        if not ku or ku in seen:
            continue
        seen.add(ku)
        out.append(ku)
    for k, snap in (agents or {}).items():
        ku = str(k or "").upper().strip()
        if not ku or ku in seen:
            continue
        open_ = bool(getattr(snap, "position_open", False))
        try:
            aq = float(getattr(snap, "position_qty", 0.0) or 0.0)
        except (TypeError, ValueError):
            aq = 0.0
        if open_ or abs(aq) > 1e-12:
            seen.add(ku)
            out.append(ku)
    return out

