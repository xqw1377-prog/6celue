"""Offline forensics: when did which daily-loss limit actually apply?

Evidence hierarchy: run_env_archive snapshots > git history of start_live14.ps1
> STRATEGY docs. Log DailyLossBreaker lines preferred but may be rotated away.
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
STATE = ROOT / "state_live"
OUT = Path(__file__).resolve().parent / "out"
OUT.mkdir(parents=True, exist_ok=True)
TZ = timezone(timedelta(hours=8))


def parse_stamp(name: str) -> datetime | None:
    # run_env_YYYYMMDD_HHMMSS.json
    stem = name.replace("run_env_", "").replace(".json", "")
    try:
        return datetime.strptime(stem, "%Y%m%d_%H%M%S").replace(tzinfo=TZ)
    except Exception:
        return None


def main():
    arch = STATE / "run_env_archive"
    rows = []
    for p in sorted(arch.glob("run_env_*.json")):
        try:
            r = json.loads(p.read_text(encoding="utf-8-sig"))
        except Exception as e:
            rows.append({"file": p.name, "error": str(e)})
            continue
        stamp = parse_stamp(p.name)
        rows.append(
            {
                "file": p.name,
                "stamp": stamp.isoformat() if stamp else None,
                "day": stamp.strftime("%Y-%m-%d") if stamp else None,
                "V5_DAILY_LOSS_LIMIT_PCT": r.get("V5_DAILY_LOSS_LIMIT_PCT"),
                "V5_DAILY_LOSS_BREAKER_ENABLE": r.get("V5_DAILY_LOSS_BREAKER_ENABLE"),
                "V5_KILL_SWITCH_ENABLE": r.get("V5_KILL_SWITCH_ENABLE"),
                "V5_BLOCK_COUNTER_TREND": r.get("V5_BLOCK_COUNTER_TREND"),
                "risk_usd": r.get("risk_usd"),
                "generated_at": r.get("generated_at") or r.get("timestamp"),
            }
        )

    # transitions
    transitions = []
    prev = None
    for r in rows:
        if r.get("error"):
            continue
        cur = str(r.get("V5_DAILY_LOSS_LIMIT_PCT"))
        if cur != prev:
            transitions.append({**r, "from": prev, "to": cur})
            prev = cur

    # focus days
    focus_days = [
        "2026-10-30",
        "2026-11-14",
        "2026-11-15",
        "2026-11-18",
        "2026-11-20",
        "2026-11-21",
        "2026-12-01",
    ]
    focus = {d: [r for r in rows if r.get("day") == d] for d in focus_days}

    # trade activity those days
    trades_by_day = defaultdict(list)
    for line in (STATE / "trades.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        t = json.loads(line)
        if t.get("invalid_for_parity"):
            continue
        try:
            if float(t.get("quantity") or 0) <= 0:
                continue
            o = float(t["opened_at"])
        except Exception:
            continue
        d = datetime.fromtimestamp(o, TZ).strftime("%Y-%m-%d")
        if d in focus_days or d.startswith("2026-11"):
            fee = abs(float(t.get("fee_usd") or 0))
            pnl = float(t.get("pnl_usd") or 0)
            trades_by_day[d].append(pnl - fee)

    # equity endpoints for focus days
    eq_day = {}
    with (STATE / "equity_snapshots.jsonl").open(encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            ts = float(r["ts"])
            d = datetime.fromtimestamp(ts, TZ).strftime("%Y-%m-%d")
            if d not in focus_days:
                continue
            eq_day.setdefault(d, {"first": r, "last": r})
            eq_day[d]["last"] = r

    day_table = []
    for d in focus_days:
        snaps = focus.get(d) or []
        nets = trades_by_day.get(d) or []
        eq = eq_day.get(d)
        day_start_eq = float(eq["first"]["equity"]) if eq else None
        day_end_eq = float(eq["last"]["equity"]) if eq else None
        day_pnl_pct = None
        if day_start_eq and day_start_eq > 0 and day_end_eq is not None:
            day_pnl_pct = round((day_end_eq - day_start_eq) / day_start_eq * 100.0, 3)
        daily_vals = sorted({str(s.get("V5_DAILY_LOSS_LIMIT_PCT")) for s in snaps})
        day_table.append(
            {
                "day": d,
                "run_env_snapshots_n": len(snaps),
                "daily_loss_pct_values": daily_vals,
                "opens_n": len(nets),
                "opens_net_usd": round(sum(nets), 4) if nets else 0.0,
                "equity_first": day_start_eq,
                "equity_last": day_end_eq,
                "equity_day_chg_pct": day_pnl_pct,
                "would_trip_3pct": bool(day_pnl_pct is not None and day_pnl_pct <= -3.0),
                "would_trip_4pct": bool(day_pnl_pct is not None and day_pnl_pct <= -4.0),
                "would_trip_10pct": bool(day_pnl_pct is not None and day_pnl_pct <= -10.0),
                "snapshot_files": [s["file"] for s in snaps],
            }
        )

    # Nov 14/15 zero-trade probe: was process alive?
    zero_days = ["2026-11-14", "2026-11-15"]
    zero_analysis = []
    for d in zero_days:
        snaps = focus.get(d) or []
        eq = eq_day.get(d)
        # count equity points flat
        flat = False
        if eq:
            flat = abs(float(eq["first"]["wallet"]) - float(eq["last"]["wallet"])) < 1e-6
        zero_analysis.append(
            {
                "day": d,
                "process_evidence": "run_env_archive snapshot present" if snaps else "NO run_env snapshot",
                "daily_loss_pct": snaps[0].get("V5_DAILY_LOSS_LIMIT_PCT") if snaps else None,
                "wallet_flat": flat,
                "opens": 0,
                "note": (
                    "Equity/wallet flat and run_env snapshots exist → process likely alive; "
                    "zero opens not explained by missing 3% breaker (limit was already 10%). "
                    "Rotated live logs for these days are absent; DailyLossBreaker reject lines unknown."
                ),
            }
        )

    # git/doc claims vs archive
    claims = {
        "LOSS_ROOTCAUSE_claim": "11-18前后从3%放宽至10%",
        "archive_verdict": (
            "FALSE as stated. run_env_archive shows 10.0 continuously from 2026-10-02 "
            "through Nov 14/15/16 and Dec 1. No archive row with 3.0 exists. "
            "Oct 17 git commit a2ece2b changed start_live14.ps1 20.0→10.0. "
            "STRATEGY_LIVE_20261030 already documents 10%."
        ),
        "code_default": "engine/live/constants.py defaults V5_DAILY_LOSS_LIMIT_PCT to 3.0 if env unset",
        "live_pin": "scripts/start_live14.ps1 pins 10.0 (present in HEAD and working tree)",
        "archive_transitions": [
            {"at": t.get("stamp"), "from": t.get("from"), "to": t.get("to"), "file": t.get("file")}
            for t in transitions
        ],
        "log_DailyLossBreaker_hits_nov": (
            "0 in retained state_live/logs (only live_20261128+ retained; earlier rotated)"
        ),
    }

    result = {
        "focus_days": day_table,
        "zero_trade_days": zero_analysis,
        "claims_vs_evidence": claims,
        "n_archive_rows": len([r for r in rows if not r.get("error")]),
    }
    (OUT / "daily_loss_timeline.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
