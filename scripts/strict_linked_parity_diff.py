#!/usr/bin/env python3
"""Strict Linked Parity Diff - 4D parity on linked && valid trades.

4D metrics: entry_ts / side / exit_ts / outcome
"""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
STATE_PATH = ROOT / "state_live" / "state.json"
EX_TYPES = {"V5_HIST_SYNC", "V5_SYNC_TRADE_MATCH", "V5_SYNC_ORDER_MATCH"}
STRICT_EXCHANGE_COMPARABLE_TYPES = {"V5_HIST_SYNC"}


def _load_state() -> dict[str, Any]:
    if not STATE_PATH.exists():
        raise FileNotFoundError(f"state file not found: {STATE_PATH}")
    return json.loads(STATE_PATH.read_text(encoding="utf-8"))


def _norm_side(side: str) -> str:
    s = str(side or "").upper().strip()
    if s in {"BUY", "LONG"}:
        return "LONG"
    if s in {"SELL", "SHORT"}:
        return "SHORT"
    return s


def _key_of_trade(t: dict[str, Any]) -> str:
    k = str(t.get("position_lifecycle_id") or "").strip()
    if k:
        return k
    k = str(t.get("open_client_order_id") or "").strip()
    if k:
        return k
    return ""


def _safe_float(v: Any) -> float:
    try:
        return float(v or 0.0)
    except Exception:
        return 0.0


def _reason_prefix(reason: Any) -> str:
    text = str(reason or "").strip()
    if not text:
        return "(empty)"
    if "|" in text:
        return text.split("|", 1)[0].strip() or "(empty)"
    return text


def _exchange_parity_bucket(t: dict[str, Any]) -> tuple[bool, str]:
    st = str(t.get("signal_type") or "").upper().strip()
    if bool(t.get("invalid_for_parity", False)):
        return False, f"exchange_invalid:{_reason_prefix(t.get('invalid_reason'))}"
    if st in STRICT_EXCHANGE_COMPARABLE_TYPES:
        return True, "exchange_truth:hist_sync"
    if st == "V5_SYNC_TRADE_MATCH":
        return False, "exchange_truth:sync_trade_match"
    if st == "V5_SYNC_ORDER_MATCH":
        return False, "exchange_truth:sync_order_match"
    if st == "V5_SYNC_PRICE_FALLBACK":
        return False, "exchange_truth:sync_price_fallback"
    if st:
        return False, f"exchange_truth:{st.lower()}"
    return False, "exchange_truth:(empty)"


def _strategy_parity_bucket(t: dict[str, Any]) -> tuple[bool, str]:
    if bool(t.get("invalid_for_parity", False)):
        return False, _reason_prefix(t.get("invalid_reason"))
    st = str(t.get("signal_type") or "").upper().strip()
    if st in {"V5_REVERSE", "V5_SYNC_ADOPT", "V5_SYNC_PRICE_FALLBACK", "V5_SYNC_TRADE_MATCH", "V5_SYNC_ORDER_MATCH"}:
        return False, f"strategy_signal_type:{st.lower()}"
    return True, "strategy:comparable"


def _coin_to_symbol(coin: str) -> str:
    c = str(coin or "").upper().strip()
    if not c:
        return ""
    return f"{c}USDT"


def _build_symbol_side_lifecycle_index(ex_trades: list[dict[str, Any]]) -> dict[tuple[str, str], list[tuple[int, str]]]:
    out: dict[tuple[str, str], list[tuple[int, str]]] = {}
    for tr in ex_trades:
        sym = str(tr.get("symbol") or "").upper().strip()
        side = _norm_side(tr.get("side") or "")
        lid = _key_of_trade(tr)
        opened_ms = int(_safe_float(tr.get("open_fill_ts") or tr.get("opened_at")) * 1000.0)
        if not sym or side not in {"LONG", "SHORT"} or not lid or opened_ms <= 0:
            continue
        out.setdefault((sym, side), []).append((opened_ms, lid))
    for k in list(out.keys()):
        out[k].sort(key=lambda x: int(x[0]))
    return out


def _resolve_trace_link_key(symbol: str, side: str, entry_ts_ms: int, index: dict[tuple[str, str], list[tuple[int, str]]]) -> str:
    sym = str(symbol or "").upper().strip()
    sside = _norm_side(side)
    ent = int(entry_ts_ms or 0)
    candidates = list(index.get((sym, sside), []) or [])
    if not sym or sside not in {"LONG", "SHORT"} or ent <= 0 or not candidates:
        return ""
    exact = [lid for opened_ms, lid in candidates if opened_ms == ent]
    if exact:
        return str(exact[0])
    bar_floor = (ent // 180000) * 180000
    nearby: list[tuple[int, str]] = []
    for opened_ms, lid in candidates:
        if opened_ms == bar_floor or abs(opened_ms - ent) <= 360000:
            nearby.append((abs(opened_ms - ent), lid))
    if nearby:
        nearby.sort(key=lambda x: x[0])
        return str(nearby[0][1])
    coarse: list[tuple[int, str]] = []
    for opened_ms, lid in candidates:
        if abs(opened_ms - ent) <= 86400000:
            coarse.append((abs(opened_ms - ent), lid))
    if coarse:
        coarse.sort(key=lambda x: x[0])
        return str(coarse[0][1])
    return ""


def _load_offline_trace_trades(trace_path: Path, ex_trades: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], Counter[str]]:
    obj = json.loads(trace_path.read_text(encoding="utf-8"))
    rows = list(obj.get("trades") or [])
    coin = str(obj.get("coin") or "").upper().strip()
    symbol_default = _coin_to_symbol(coin)
    lifecycle_index = _build_symbol_side_lifecycle_index(ex_trades)
    strategy_trades: list[dict[str, Any]] = []
    invalid_counter: Counter[str] = Counter()
    for tr in rows:
        if not isinstance(tr, dict):
            continue
        side = _norm_side(tr.get("side") or "")
        entry_ts_ms = int(tr.get("entry_ts") or 0)
        exit_ts_ms = int(tr.get("exit_ts") or 0)
        symbol = str(tr.get("symbol") or symbol_default).upper().strip()
        link_key = _resolve_trace_link_key(symbol, side, entry_ts_ms, lifecycle_index)
        if not link_key:
            invalid_counter["trace_unlinked"] += 1
            continue
        pnl_r = _safe_float(tr.get("pnl_r"))
        strategy_trades.append(
            {
                "symbol": symbol,
                "side": side,
                "opened_at": float(entry_ts_ms) / 1000.0 if entry_ts_ms > 0 else 0.0,
                "closed_at": float(exit_ts_ms) / 1000.0 if exit_ts_ms > 0 else 0.0,
                "open_fill_ts": float(entry_ts_ms) / 1000.0 if entry_ts_ms > 0 else 0.0,
                "close_fill_ts": float(exit_ts_ms) / 1000.0 if exit_ts_ms > 0 else 0.0,
                "open_fill_price": _safe_float(tr.get("entry_price")),
                "entry_price": _safe_float(tr.get("entry_price")),
                "close_fill_price": _safe_float(tr.get("exit_price")),
                "exit_price": _safe_float(tr.get("exit_price")),
                "pnl_r": pnl_r,
                "pnl_usd": 0.0,
                "outcome": "win" if pnl_r > 0 else ("loss" if pnl_r < 0 else "flat"),
                "position_lifecycle_id": link_key,
                "open_client_order_id": link_key,
            }
        )
    return strategy_trades, invalid_counter


def main() -> None:
    p = argparse.ArgumentParser(description="Strict linked parity diff")
    p.add_argument("--hours", type=float, default=24.0)
    p.add_argument("--min-strict-match-rate", type=float, default=99.0)
    p.add_argument("--ts-tolerance-sec", type=float, default=120.0, help="entry/exit timestamp tolerance")
    p.add_argument("--offline-trace", type=str, default="", help="Path to run_v5 parity trace json file")
    p.add_argument("--out", type=str, default="")
    args = p.parse_args()

    now = time.time()
    w0 = now - float(args.hours) * 3600.0
    w1 = now
    tol = float(args.ts_tolerance_sec)

    state = _load_state()
    trades = state.get("trades") or []

    ex_trades: list[dict[str, Any]] = []
    strategy_trades: list[dict[str, Any]] = []
    invalid_strategy_reason_counter: Counter[str] = Counter()
    excluded_exchange_reason_counter: Counter[str] = Counter()
    for t in trades:
        closed_at = _safe_float(t.get("closed_at"))
        if not (w0 <= closed_at < w1):
            continue
        st = str(t.get("signal_type") or "").upper().strip()
        if st in EX_TYPES:
            comparable, reason = _exchange_parity_bucket(t)
            if comparable:
                ex_trades.append(t)
            else:
                excluded_exchange_reason_counter[reason] += 1
        else:
            strategy_trades.append(t)

    offline_trace_path = str(args.offline_trace or "").strip()
    if offline_trace_path:
        tp = Path(offline_trace_path)
        if not tp.is_absolute():
            tp = ROOT / tp
        strategy_trades, trace_invalid_counter = _load_offline_trace_trades(tp, ex_trades)
        invalid_strategy_reason_counter.update(trace_invalid_counter)

    ex_by_key: dict[str, dict[str, Any]] = {}
    unlinked_ex = 0
    for t in ex_trades:
        k = _key_of_trade(t)
        if not k:
            unlinked_ex += 1
            continue
        ex_by_key[k] = t

    strat_by_key: dict[str, dict[str, Any]] = {}
    for t in strategy_trades:
        comparable, reason = _strategy_parity_bucket(t)
        if not comparable:
            invalid_strategy_reason_counter[reason] += 1
            continue
        k = _key_of_trade(t)
        if not k:
            invalid_strategy_reason_counter["strategy:no_link_key"] += 1
            continue
        strat_by_key[k] = t

    linked_keys = sorted(set(ex_by_key.keys()) & set(strat_by_key.keys()))
    details: list[dict[str, Any]] = []
    entry_ok_n = 0
    side_ok_n = 0
    exit_ok_n = 0
    outcome_ok_n = 0
    strict_ok_n = 0

    for k in linked_keys:
        ex_t = ex_by_key[k]
        st_t = strat_by_key[k]
        st_entry = _safe_float(st_t.get("open_fill_ts") or st_t.get("opened_at"))
        ex_entry = _safe_float(ex_t.get("open_fill_ts") or ex_t.get("opened_at"))
        st_exit = _safe_float(st_t.get("close_fill_ts") or st_t.get("closed_at"))
        ex_exit = _safe_float(ex_t.get("close_fill_ts") or ex_t.get("closed_at"))
        st_side = _norm_side(st_t.get("side"))
        ex_side = _norm_side(ex_t.get("side"))
        st_outcome = str(st_t.get("outcome") or "").lower().strip()
        ex_outcome = str(ex_t.get("outcome") or "").lower().strip()
        st_entry_px = _safe_float(st_t.get("open_fill_price") or st_t.get("entry_price"))
        ex_entry_px = _safe_float(ex_t.get("open_fill_price") or ex_t.get("entry_price"))
        st_exit_px = _safe_float(st_t.get("close_fill_price") or st_t.get("exit_price"))
        ex_exit_px = _safe_float(ex_t.get("close_fill_price") or ex_t.get("exit_price"))
        st_pnl_r = _safe_float(st_t.get("pnl_r"))
        ex_pnl_r = _safe_float(ex_t.get("pnl_r"))
        st_pnl_usd = _safe_float(st_t.get("pnl_usd"))
        ex_pnl_usd = _safe_float(ex_t.get("pnl_usd"))

        entry_ok = abs(st_entry - ex_entry) <= tol if st_entry > 0 and ex_entry > 0 else False
        side_ok = st_side == ex_side and st_side in {"LONG", "SHORT"}
        exit_ok = abs(st_exit - ex_exit) <= tol if st_exit > 0 and ex_exit > 0 else False
        outcome_ok = bool(st_outcome) and st_outcome == ex_outcome
        strict_ok = entry_ok and side_ok and exit_ok and outcome_ok

        entry_ok_n += int(entry_ok)
        side_ok_n += int(side_ok)
        exit_ok_n += int(exit_ok)
        outcome_ok_n += int(outcome_ok)
        strict_ok_n += int(strict_ok)
        details.append(
            {
                "key": k,
                "entry_ts_delta_sec": round(abs(st_entry - ex_entry), 3) if st_entry > 0 and ex_entry > 0 else None,
                "exit_ts_delta_sec": round(abs(st_exit - ex_exit), 3) if st_exit > 0 and ex_exit > 0 else None,
                "entry_price_delta": round(st_entry_px - ex_entry_px, 8) if st_entry_px > 0 and ex_entry_px > 0 else None,
                "exit_price_delta": round(st_exit_px - ex_exit_px, 8) if st_exit_px > 0 and ex_exit_px > 0 else None,
                "pnl_r_delta": round(st_pnl_r - ex_pnl_r, 8),
                "pnl_usd_delta": round(st_pnl_usd - ex_pnl_usd, 8),
                "strategy_side": st_side,
                "exchange_side": ex_side,
                "strategy_outcome": st_outcome,
                "exchange_outcome": ex_outcome,
                "strategy_entry_price": st_entry_px,
                "exchange_entry_price": ex_entry_px,
                "strategy_exit_price": st_exit_px,
                "exchange_exit_price": ex_exit_px,
                "strategy_pnl_r": st_pnl_r,
                "exchange_pnl_r": ex_pnl_r,
                "strategy_pnl_usd": st_pnl_usd,
                "exchange_pnl_usd": ex_pnl_usd,
                "entry_ok": bool(entry_ok),
                "side_ok": bool(side_ok),
                "exit_ok": bool(exit_ok),
                "outcome_ok": bool(outcome_ok),
                "strict_4d_ok": bool(strict_ok),
            }
        )

    linked_n = len(linked_keys)
    strict_match_rate = round((strict_ok_n / linked_n * 100.0) if linked_n > 0 else 0.0, 2)
    summary = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "window_start_utc": datetime.fromtimestamp(w0, tz=timezone.utc).isoformat(),
        "window_end_utc": datetime.fromtimestamp(w1, tz=timezone.utc).isoformat(),
        "ts_tolerance_sec": tol,
        "exchange_trades": len(ex_trades),
        "exchange_trades_excluded": int(sum(excluded_exchange_reason_counter.values())),
        "strategy_trades_valid": len(strat_by_key),
        "strategy_trades_invalid": int(sum(invalid_strategy_reason_counter.values())),
        "unlinked_exchange_trades": int(unlinked_ex),
        "linked_exchange_trades": int(linked_n),
        "matched_linked_exchange_trades": int(strict_ok_n),
        "entry_ts_match_count": int(entry_ok_n),
        "side_match_count": int(side_ok_n),
        "exit_ts_match_count": int(exit_ok_n),
        "outcome_match_count": int(outcome_ok_n),
        "strict_match_rate_pct": float(strict_match_rate),
        "exchange_excluded_reason_buckets": excluded_exchange_reason_counter.most_common(20),
        "invalid_strategy_reason_buckets": invalid_strategy_reason_counter.most_common(20),
    }

    print("=" * 60)
    print("Strict Linked Parity Diff (4D)")
    print("=" * 60)
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    if str(args.out).strip():
        out = Path(str(args.out).strip())
        if not out.is_absolute():
            out = ROOT / out
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps({"summary": summary, "details_sample": details[:80]}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"[Wrote] {out}")

    thr = float(args.min_strict_match_rate)
    if strict_match_rate < thr:
        raise SystemExit(f"[FAIL] strict_match_rate {strict_match_rate}% < {thr}%")
    print(f"[OK] strict_match_rate {strict_match_rate}% >= {thr}%")


if __name__ == "__main__":
    main()