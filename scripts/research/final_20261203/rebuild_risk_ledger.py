"""Offline: rebuild per-trade initial-risk ledger for Nov 2026 cohort (302 trades).

Does not change production. Unknowns stay unknown; never invent 0R.
"""
from __future__ import annotations

import hashlib
import json
import math
import subprocess
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
STATE = ROOT / "state_live"
OUT = Path(__file__).resolve().parent / "out"
OUT.mkdir(parents=True, exist_ok=True)
TZ = timezone(timedelta(hours=8))

CUT_A0 = datetime(2026, 11, 1, tzinfo=TZ).timestamp()
CUT_MID = datetime(2026, 11, 18, tzinfo=TZ).timestamp()
CUT_B1 = datetime(2026, 12, 4, tzinfo=TZ).timestamp()  # exclusive end


def dt(ts: float) -> str:
    return datetime.fromtimestamp(ts, TZ).strftime("%Y-%m-%d %H:%M:%S")


def day(ts: float) -> str:
    return datetime.fromtimestamp(ts, TZ).strftime("%Y-%m-%d")


def period(ts: float) -> str:
    if ts < CUT_MID:
        return "A_11-01_17"
    return "B_11-18_12-03"


def side_norm(s: str) -> str:
    u = str(s or "").upper()
    if u in {"BUY", "LONG"}:
        return "LONG"
    if u in {"SELL", "SHORT"}:
        return "SHORT"
    return u


def safe_float(x, default=None):
    try:
        if x is None or x == "":
            return default
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return default
        return v
    except (TypeError, ValueError):
        return default


def load_trades() -> list[dict]:
    rows = []
    for line in (STATE / "trades.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        t = json.loads(line)
        if t.get("invalid_for_parity"):
            continue
        qty = safe_float(t.get("quantity"), 0.0) or 0.0
        o = safe_float(t.get("opened_at"))
        if qty <= 0 or o is None:
            continue
        if not (CUT_A0 <= o < CUT_B1):
            continue
        pnl = safe_float(t.get("pnl_usd"), 0.0) or 0.0
        fee = abs(safe_float(t.get("fee_usd"), 0.0) or 0.0)
        rows.append(
            {
                **t,
                "_opened": o,
                "_closed": safe_float(t.get("closed_at")),
                "_qty": qty,
                "_side": side_norm(t.get("side")),
                "_pnl_usd": pnl,
                "_fee_usd": fee,
                "_net_usd": pnl - fee,
                "_recorded_r": safe_float(t.get("pnl_r")),
            }
        )
    rows.sort(key=lambda r: r["_opened"])
    return rows


def load_intents() -> list[dict]:
    raw = json.loads((STATE / "order_intents.json").read_text(encoding="utf-8"))
    out = []
    for it in raw.get("intents", []):
        ca = safe_float(it.get("created_at"))
        if ca is None:
            continue
        ev = it.get("evt_snapshot") or {}
        out.append(
            {
                "intent_id": it.get("intent_id"),
                "created_at": ca,
                "symbol": it.get("symbol"),
                "side": side_norm(it.get("side")),
                "status": it.get("status"),
                "signal_id": it.get("signal_id"),
                "client_order_id": it.get("client_order_id"),
                "quantity": safe_float(it.get("quantity")),
                "risk_usd_intent": safe_float(it.get("risk_usd")),
                "entry_mode": it.get("entry_mode") or ev.get("entry_mode"),
                "entry_source": ev.get("entry_source"),
                "sizing_source": ev.get("sizing_source"),
                "entry_price": safe_float(ev.get("entry_price") or ev.get("entry_price_raw")),
                "stop_loss": safe_float(ev.get("stop_loss")),
                "risk_distance": safe_float(ev.get("risk_distance")),
                "position_risk_pct": safe_float(ev.get("position_risk_pct")),
            }
        )
    return out


def load_stop_placed() -> dict[str, dict]:
    """Map position_lifecycle_id / client_order_id prefix -> first STOP_PLACED."""
    by_life: dict[str, dict] = {}
    path = STATE / "execution_events.jsonl"
    if not path.exists():
        return by_life
    with path.open(encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            if r.get("event") != "STOP_PLACED":
                continue
            life = str(r.get("position_lifecycle_id") or "")
            reason = str(r.get("reason") or "")
            stop = None
            if reason.startswith("stop="):
                try:
                    stop = float(reason.split("=", 1)[1])
                except Exception:
                    stop = None
            row = {"ts": r.get("ts"), "stop": stop, "reason": reason, "raw": r}
            if life and life not in by_life:
                by_life[life] = row
    return by_life


def match_intent(trade: dict, intents: list[dict]) -> tuple[dict | None, str]:
    """Return (intent, match_quality)."""
    coid = str(trade.get("open_client_order_id") or trade.get("client_order_id") or "")
    life = str(trade.get("position_lifecycle_id") or "")
    sid = str(trade.get("signal_id") or "")
    sym = trade.get("symbol")
    side = trade["_side"]
    opened = trade["_opened"]

    # 1) client_order_id exact
    if coid:
        for it in intents:
            if it.get("client_order_id") and it["client_order_id"] == coid:
                return it, "client_order_id"
    # lifecycle often equals open client id
    if life:
        for it in intents:
            if it.get("client_order_id") and it["client_order_id"] == life:
                return it, "lifecycle_as_coid"
    # 2) signal_id
    if sid and "|" in sid:
        for it in intents:
            if it.get("signal_id") == sid and it.get("symbol") == sym:
                return it, "signal_id"
    # 3) nearest ACK intent same symbol/side within ±3 min
    best = None
    best_d = 1e9
    for it in intents:
        if it.get("symbol") != sym or it.get("side") != side:
            continue
        if it.get("status") not in {"ACK", "FILLED", "SUBMITTED", None, ""}:
            # still allow FAILED? no — need submitted path; ACK is fill path
            if it.get("status") != "ACK":
                continue
        d = abs(it["created_at"] - opened)
        if d < best_d and d <= 180:
            best = it
            best_d = d
    if best:
        return best, f"nearest_ack_{int(best_d)}s"
    return None, "unmatched"


def rebuild_risk(trade: dict, intent: dict | None, stop_ev: dict | None) -> dict:
    """Classify coverage and compute initial risk / net R when possible."""
    entry = safe_float(trade.get("open_fill_price") or trade.get("entry_price"))
    qty = trade["_qty"]
    side = trade["_side"]
    recorded_r = trade["_recorded_r"]
    net = trade["_net_usd"]

    init_stop = None
    risk_dist = None
    frozen_risk = None
    stop_source = None

    if intent:
        if intent.get("stop_loss") is not None:
            init_stop = intent["stop_loss"]
            stop_source = "intent.stop_loss"
        if intent.get("risk_distance") is not None:
            risk_dist = intent["risk_distance"]
        if intent.get("risk_usd_intent") is not None:
            frozen_risk = intent["risk_usd_intent"]

    if init_stop is None and stop_ev and stop_ev.get("stop") is not None:
        init_stop = stop_ev["stop"]
        stop_source = "execution.STOP_PLACED"

    if risk_dist is None and entry is not None and init_stop is not None:
        risk_dist = abs(entry - init_stop)

    # Prefer fill×initial stop distance over intent.risk_usd when both exist,
    # but keep intent frozen risk as the reservation figure.
    rebuilt_risk = None
    if entry is not None and init_stop is not None and qty > 0:
        rebuilt_risk = abs(entry - init_stop) * qty

    # Choose denominator for R: frozen intent risk if >0, else rebuilt
    risk_for_r = None
    risk_for_r_src = None
    if frozen_risk is not None and frozen_risk > 1e-9:
        risk_for_r = frozen_risk
        risk_for_r_src = "intent.risk_usd"
    elif rebuilt_risk is not None and rebuilt_risk > 1e-9:
        risk_for_r = rebuilt_risk
        risk_for_r_src = "fill×|entry−init_stop|"

    net_r = None
    if risk_for_r is not None and risk_for_r > 1e-9:
        net_r = net / risk_for_r

    # Coverage class
    if abs(net) < 1e-9 and (recorded_r == 0.0 or recorded_r is None):
        # true zero net may be real; still can have risk
        coverage = "true_net_zero"
    elif intent and init_stop is not None and risk_for_r is not None:
        coverage = "complete_rebuildable"
    elif intent and (frozen_risk is not None or risk_dist is not None):
        coverage = "partial_rebuildable"
    elif recorded_r not in (None, 0.0) and abs(recorded_r) > 1e-12:
        coverage = "recorded_r_only"
    else:
        coverage = "unrebuildable"

    # usable for R-parameter work?
    r_usable = coverage in {"complete_rebuildable", "partial_rebuildable"} and net_r is not None
    # recorded_r==0 with nonzero pnl is NOT usable
    recorded_r_usable = (
        recorded_r is not None
        and not (recorded_r == 0.0 and abs(net) > 0.01)
    )

    return {
        "init_stop": init_stop,
        "stop_source": stop_source,
        "risk_distance": risk_dist,
        "frozen_risk_usd": frozen_risk,
        "rebuilt_risk_usd": rebuilt_risk,
        "risk_for_r": risk_for_r,
        "risk_for_r_src": risk_for_r_src,
        "net_r_rebuilt": net_r,
        "coverage": coverage,
        "r_usable": r_usable,
        "recorded_r_usable": recorded_r_usable,
        "entry_fill": entry,
    }


def sha256_file(path: Path) -> str | None:
    if not path.exists():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def git_head() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=str(ROOT), text=True
        ).strip()
    except Exception:
        return "unknown"


def main():
    trades = load_trades()
    intents = load_intents()
    stops = load_stop_placed()
    print(f"cohort trades={len(trades)} intents={len(intents)} stop_events={len(stops)}")

    ledger = []
    for t in trades:
        intent, match_q = match_intent(t, intents)
        life = str(t.get("position_lifecycle_id") or "")
        stop_ev = stops.get(life)
        risk = rebuild_risk(t, intent, stop_ev)
        side = t["_side"] or (intent.get("side") if intent else "") or ""
        row = {
            "opened_at": t["_opened"],
            "opened_at_str": dt(t["_opened"]),
            "day": day(t["_opened"]),
            "period": period(t["_opened"]),
            "symbol": t.get("symbol"),
            "side": side,
            "side_from_trade": t["_side"] or None,
            "qty": t["_qty"],
            "entry_price": t.get("entry_price"),
            "exit_price": t.get("exit_price"),
            "pnl_usd": t["_pnl_usd"],
            "fee_usd": t["_fee_usd"],
            "net_usd": t["_net_usd"],
            "recorded_pnl_r": t["_recorded_r"],
            "signal_id": t.get("signal_id"),
            "position_lifecycle_id": life,
            "open_client_order_id": t.get("open_client_order_id") or t.get("client_order_id"),
            "order_id": t.get("order_id"),
            "outcome": t.get("outcome"),
            "exit_reason_cn": t.get("exit_reason_cn"),
            "intent_match": match_q,
            "entry_mode": intent.get("entry_mode") if intent else None,
            "entry_source": intent.get("entry_source") if intent else None,
            "sizing_source": intent.get("sizing_source") if intent else None,
            "funding_usd": None,  # not in trades.jsonl; unknown this pass
            **risk,
        }
        ledger.append(row)

    # summaries
    def summarize(rows: list[dict], label: str) -> dict:
        by_cov = Counter(r["coverage"] for r in rows)
        r_ok = [r for r in rows if r["r_usable"]]
        r_bad = [r for r in rows if not r["r_usable"]]
        rec_zero_mis = [
            r
            for r in rows
            if r["recorded_pnl_r"] == 0.0 and abs(r["net_usd"]) > 0.01
        ]
        return {
            "label": label,
            "n": len(rows),
            "coverage": dict(by_cov),
            "n_r_usable": len(r_ok),
            "n_r_unusable": len(r_bad),
            "net_usd_all": round(sum(r["net_usd"] for r in rows), 4),
            "net_usd_r_usable": round(sum(r["net_usd"] for r in r_ok), 4),
            "net_usd_r_unusable": round(sum(r["net_usd"] for r in r_bad), 4),
            "sum_net_r_usable": round(sum(r["net_r_rebuilt"] for r in r_ok), 4)
            if r_ok
            else None,
            "avg_net_usd_loss_only": _avg(
                [r["net_usd"] for r in rows if r["net_usd"] < 0]
            ),
            "avg_net_r_loss_only_usable": _avg(
                [r["net_r_rebuilt"] for r in r_ok if r["net_r_rebuilt"] is not None and r["net_r_rebuilt"] < 0]
            ),
            "avg_net_r_win_only_usable": _avg(
                [r["net_r_rebuilt"] for r in r_ok if r["net_r_rebuilt"] is not None and r["net_r_rebuilt"] > 0]
            ),
            "recorded_r_zero_but_nonzero_pnl_n": len(rec_zero_mis),
            "recorded_r_zero_but_nonzero_pnl_usd": round(
                sum(r["net_usd"] for r in rec_zero_mis), 4
            ),
            "by_side": {
                s: {
                    "n": sum(1 for r in rows if r["side"] == s),
                    "net_usd": round(sum(r["net_usd"] for r in rows if r["side"] == s), 4),
                    "n_r_usable": sum(1 for r in r_ok if r["side"] == s),
                }
                for s in ("LONG", "SHORT")
            },
            "by_entry_source": _by_field(rows, "entry_source"),
            "by_entry_mode": _by_field(rows, "entry_mode"),
        }

    def _avg(xs):
        xs = [x for x in xs if x is not None]
        return round(sum(xs) / len(xs), 4) if xs else None

    def _by_field(rows, field):
        groups = defaultdict(list)
        for r in rows:
            groups[str(r.get(field) or "UNKNOWN")].append(r)
        out = {}
        for k, g in sorted(groups.items(), key=lambda kv: -len(kv[1])):
            ok = [x for x in g if x["r_usable"]]
            out[k] = {
                "n": len(g),
                "net_usd": round(sum(x["net_usd"] for x in g), 4),
                "n_r_usable": len(ok),
                "net_usd_r_usable": round(sum(x["net_usd"] for x in ok), 4),
                "net_usd_r_unusable": round(sum(x["net_usd"] for x in g if not x["r_usable"]), 4),
            }
        return out

    summary = {
        "cohort": "Nov1–Dec3 valid trades (invalid_for_parity excluded, qty>0)",
        "n_total": len(ledger),
        "all": summarize(ledger, "all"),
        "period_A": summarize([r for r in ledger if r["period"].startswith("A_")], "A"),
        "period_B": summarize([r for r in ledger if r["period"].startswith("B_")], "B"),
        "match_quality": dict(Counter(r["intent_match"] for r in ledger)),
        "coverage_all": dict(Counter(r["coverage"] for r in ledger)),
    }

    # baseline fingerprint (whitelist only)
    whitelist = [
        "scripts/start_live14.ps1",
        "engine/live/constants.py",
        "engine/live/helpers.py",
        "engine/orthogonal/directional_guard.py",
        "engine/orthogonal/mr_premise.py",
        "engine/trader.py",
        "state_live/run_env.json",
    ]
    fingerprints = []
    for rel in whitelist:
        p = ROOT / rel
        fingerprints.append(
            {
                "path": rel,
                "sha256": sha256_file(p),
                "mtime": datetime.fromtimestamp(p.stat().st_mtime, TZ).isoformat()
                if p.exists()
                else None,
                "size": p.stat().st_size if p.exists() else None,
            }
        )

    # process start from latest log header if any
    proc_start = None
    for path in sorted((STATE / "logs").glob("live_*.out.log"), reverse=True)[:3]:
        try:
            with path.open(encoding="utf-8", errors="replace") as f:
                for i, line in enumerate(f):
                    if i > 40:
                        break
                    if "Risk per trade" in line or "START" in line or "live14" in line.lower():
                        proc_start = {"log": path.name, "line": line.strip()[:240]}
                        break
        except Exception:
            pass
        if proc_start:
            break

    # sanitized effective config from run_env (no secrets)
    run_env = {}
    try:
        run_env = json.loads((STATE / "run_env.json").read_text(encoding="utf-8-sig"))
    except Exception:
        run_env = {}
    cfg_keys = [
        "V5_DAILY_LOSS_LIMIT_PCT",
        "V5_DAILY_LOSS_BREAKER_ENABLE",
        "V5_KILL_SWITCH_ENABLE",
        "V5_BLOCK_COUNTER_TREND",
        "V5_P0_ALIGNED_MR",
        "V5_P0_DIRECTIONAL_GUARD",
        "risk_usd",
        "V5_GRM_TOTAL_SLOTS",
        "V5_MAX_CONCURRENT_POSITIONS",
        "generated_at",
        "timestamp",
        "param_hash",
        "runtime_version",
    ]
    sanitized_cfg = {k: run_env.get(k) for k in cfg_keys if k in run_env or True}
    sanitized_cfg = {k: run_env.get(k) for k in cfg_keys}

    baseline = {
        "git_head": git_head(),
        "fingerprints": fingerprints,
        "process_log_hint": proc_start,
        "sanitized_run_env": sanitized_cfg,
        "note": "No .env / keys / raw account streams collected.",
    }

    (OUT / "risk_ledger_nov2026.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in ledger) + "\n",
        encoding="utf-8",
    )
    (OUT / "risk_ledger_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (OUT / "baseline_fingerprint.json").write_text(
        json.dumps(baseline, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # CSV-ish compact for canvas
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("wrote", OUT / "risk_ledger_nov2026.jsonl")
    print("wrote", OUT / "risk_ledger_summary.json")
    print("wrote", OUT / "baseline_fingerprint.json")


if __name__ == "__main__":
    main()
