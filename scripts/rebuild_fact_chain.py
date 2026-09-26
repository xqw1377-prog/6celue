#!/usr/bin/env python3
"""Rebuild 8/26–8/29 exchange-true trade fact chain from local wallets + events.

Does NOT write trades.jsonl. Output is an audit book:
  .dbg/fact_chain_aug26_29.json
"""
from __future__ import annotations

import json
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import sys

CST = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SD = ROOT / "state_live"
OUT = ROOT / ".dbg" / "fact_chain_aug26_29.json"
START = datetime(2026, 8, 26, 0, 0, tzinfo=CST).timestamp()
END = datetime(2026, 8, 29, 9, 42, tzinfo=CST).timestamp()


def _ts(x) -> float:
    try:
        v = float(x or 0)
    except (TypeError, ValueError):
        return 0.0
    return v / 1000.0 if v > 1e12 else v


def _hm(ts: float) -> str:
    return datetime.fromtimestamp(ts, CST).strftime("%m-%d %H:%M") if ts > 0 else ""


def _iter_jsonl(path: Path, tail_bytes: int = 12_000_000):
    if not path.exists():
        return
    raw = path.read_bytes()
    txt = raw[-tail_bytes:].decode("utf-8", "ignore") if len(raw) > tail_bytes else raw.decode("utf-8", "ignore")
    lines = txt.splitlines()
    if len(raw) > tail_bytes and lines:
        lines = lines[1:]
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            yield obj


def _in_win(ts: float) -> bool:
    return START <= ts <= END + 3600


def main() -> None:
    by_day: dict[str, dict] = {}
    for d in _iter_jsonl(SD / "wallet_day_ledger.jsonl", 10_000_000):
        day = str(d.get("day") or "")
        if day < "2026-08-26":
            continue
        by_day[day] = d
    cur_path = SD / "wallet_day_ledger.json"
    if cur_path.exists():
        cur = json.loads(cur_path.read_text(encoding="utf-8"))
        if str(cur.get("day") or "") >= "2026-08-26":
            by_day[str(cur["day"])] = cur

    realized: list[dict] = []
    fee_total = 0.0
    funding_total = 0.0
    income_total = 0.0
    for day, d in sorted(by_day.items()):
        inc = d.get("exchange_income") or {}
        fee_total += float(inc.get("commission") or 0.0)
        funding_total += float(inc.get("funding") or 0.0)
        income_total += float(inc.get("total_income") or 0.0)
        for r in inc.get("realized_rows") or []:
            ts = _ts(r.get("ts"))
            if not _in_win(ts):
                continue
            realized.append(
                {
                    "ts": ts,
                    "t": _hm(ts),
                    "day": day,
                    "symbol": str(r.get("symbol") or "").upper(),
                    "realized": float(r.get("amount") or 0.0),
                    "trade_id": str(r.get("trade_id") or r.get("info") or ""),
                    "tran_id": r.get("tran_id"),
                }
            )

    fills: list[dict] = []
    stops: list[dict] = []
    fails_4045: list[dict] = []
    closed: list[dict] = []
    intents: list[dict] = []
    unprotected: list[dict] = []
    for ev in _iter_jsonl(SD / "execution_events.jsonl", 16_000_000):
        ts = _ts(ev.get("ts"))
        if not _in_win(ts):
            continue
        event = str(ev.get("event") or "")
        rec = {
            "ts": ts,
            "t": _hm(ts),
            "symbol": str(ev.get("symbol") or "").upper(),
            "side": str(ev.get("side") or "").upper(),
            "reason": str(ev.get("reason") or ""),
            "client_order_id": str(ev.get("client_order_id") or ""),
            "order_id": ev.get("order_id") or 0,
            "position_lifecycle_id": str(ev.get("position_lifecycle_id") or ""),
        }
        if event == "ORDER_FILLED":
            fills.append(rec)
        elif event == "STOP_PLACED":
            stops.append(rec)
        elif event in {"ORDER_FAILED", "OPEN_FAIL"} and (
            "-4045" in rec["reason"] or "max stop" in rec["reason"].lower()
        ):
            fails_4045.append(rec)
        elif event == "POSITION_CLOSED":
            closed.append(rec)
        elif event == "INTENT_CREATED":
            intents.append(rec)
        elif event == "UNPROTECTED":
            unprotected.append(rec)

    # Unique signal_id from INTENT reason "SYM|ENG|bar|SIDE|name" or client_order_id
    unique_signals: set[str] = set()
    intent_sides: Counter[str] = Counter()
    intent_engines: Counter[str] = Counter()
    intent_by_day: Counter[str] = Counter()
    for it in intents:
        reason = it["reason"]
        parts = [p.strip() for p in reason.split("|") if p.strip()]
        sig = reason or it["client_order_id"] or it["position_lifecycle_id"]
        unique_signals.add(sig)
        if len(parts) >= 4:
            intent_engines[parts[1].upper()] += 1
            intent_sides[parts[3].upper()] += 1
        elif it["side"]:
            intent_sides[it["side"]] += 1
        intent_by_day[it["t"][:5] if it["t"] else "?"] += 1

    # Pair each realized close to nearest prior fill of same symbol
    book: list[dict] = []
    used_fills: set[int] = set()
    for row in sorted(realized, key=lambda r: r["ts"]):
        best_i = -1
        best_dt = 10**18
        for i, f in enumerate(fills):
            if i in used_fills:
                continue
            if f["symbol"] != row["symbol"]:
                continue
            dt = row["ts"] - f["ts"]
            if dt < -30:
                continue
            if dt < best_dt:
                best_dt = dt
                best_i = i
        fill = fills[best_i] if best_i >= 0 else None
        if best_i >= 0:
            used_fills.add(best_i)
        fill_ts = float(fill["ts"]) if fill else 0.0
        hold_s = (row["ts"] - fill_ts) if fill_ts else None
        sl = None
        for s in stops:
            if s["symbol"] != row["symbol"]:
                continue
            if fill_ts and abs(s["ts"] - fill_ts) <= 180:
                sl = s
                break
        hit_4045 = None
        for f4 in fails_4045:
            if f4["symbol"] != row["symbol"]:
                continue
            if fill_ts and abs(f4["ts"] - fill_ts) <= 180:
                hit_4045 = f4
                break
        if hit_4045 and not sl:
            close_class = "emergency_unprotected"
        elif sl:
            close_class = "protected"
        else:
            close_class = "unknown"
        book.append(
            {
                **row,
                "open_t": fill["t"] if fill else "",
                "open_side": fill["side"] if fill else "",
                "open_coid": (fill or {}).get("client_order_id") if fill else "",
                "hold_s": None if hold_s is None else round(hold_s, 1),
                "close_class": close_class,
                "had_stop": bool(sl),
                "had_4045": bool(hit_4045),
                "lifecycle_id": (fill or {}).get("position_lifecycle_id") if fill else "",
            }
        )

    by_class = Counter(r["close_class"] for r in book)
    pnl_by_class: dict[str, float] = defaultdict(float)
    for r in book:
        pnl_by_class[r["close_class"]] += float(r["realized"])

    # 8/27 MR short burst
    shorts_27 = [
        f
        for f in fills
        if f["t"].startswith("08-27") and f["side"] in {"SHORT", "SELL"}
    ]
    # 12-min windows
    windows: dict[int, list[str]] = defaultdict(list)
    for f in fills:
        if f["side"] not in {"SHORT", "SELL", "LONG", "BUY"}:
            continue
        bucket = int(f["ts"] // 720)
        windows[bucket].append(f"{f['t']} {f['symbol']} {f['side']}")
    crowded = {k: v for k, v in windows.items() if len(v) >= 3}

    out = {
        "window": "2026-08-26 00:00 → 08-29 09:42 CST",
        "truth": "wallet income last-per-day + execution_events join",
        "not_truth": "trades.jsonl",
        "income_total": round(income_total, 4),
        "realized_n": len(realized),
        "realized_sum": round(sum(r["realized"] for r in realized), 4),
        "commission": round(fee_total, 4),
        "funding": round(funding_total, 4),
        "fills_n": len(fills),
        "stops_n": len(stops),
        "n_4045": len(fails_4045),
        "position_closed_n": len(closed),
        "intents_n": len(intents),
        "unique_intent_signals": len(unique_signals),
        "intent_engines": dict(intent_engines),
        "intent_sides": dict(intent_sides),
        "close_class_n": dict(by_class),
        "close_class_pnl": {k: round(v, 4) for k, v in pnl_by_class.items()},
        "attribution": {
            "wallet_net": round(income_total, 4),
            "protected_realized": round(pnl_by_class.get("protected", 0.0), 4),
            "emergency_unprotected_realized": round(
                pnl_by_class.get("emergency_unprotected", 0.0), 4
            ),
            "unknown_realized": round(pnl_by_class.get("unknown", 0.0), 4),
            "commission": round(fee_total, 4),
            "note": (
                "只能证明亏损落在这些 MR 成交上；"
                "emergency_unprotected / 手续费 / 未知关账同时污染，不能把全部 −94.46 归因于 MR 模型。"
            ),
        },
        "aug27_mr_shorts": shorts_27,
        "crowded_12m_windows": {str(k): v for k, v in list(crowded.items())[:12]},
        "book": book,
        "generated_at": time.time(),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        from engine.exchange_trade_book import upsert_realized_from_ledger

        added = 0
        for day, d in sorted(by_day.items()):
            added += upsert_realized_from_ledger(SD, d)
        out["exchange_trade_book_appended"] = added
        OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"exchange_trade_book appended {added}")
    except Exception as e:
        print(f"trade book backfill skipped: {e}")
    print(f"wrote {OUT}")
    print(
        f"realized={len(realized)} fills={len(fills)} class={dict(by_class)} "
        f"pnl={ {k: round(v, 2) for k, v in pnl_by_class.items()} } "
        f"unique_intents={len(unique_signals)}/{len(intents)}"
    )


if __name__ == "__main__":
    main()
