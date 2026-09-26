"""Pick independent control windows for TEV1 by BTC price process only.

Stratification is by realized market character (trend / fake breakout / chop),
never by strategy PnL. Windows are non-overlapping and separated in time so
each one is an independent market process.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

BAR_MS = 180_000
WIN_BARS = 1440          # 3 days of 3m bars
PRIOR_BARS = 4800        # 10 days of prior context for breakout reference
MIN_SEPARATION_DAYS = 30
PER_CLASS = 3

CLASSIFIER = {
    "note": "sample stratification only; not a signal threshold and not tuned on strategy outcomes",
    "window_days": 3,
    "prior_context_days": 10,
    "TRUE_TREND": {"abs_net_ret_min": 0.06, "efficiency_min": 0.04},
    "FAKE_BREAKOUT": {"broke_prior_extreme": True, "closed_back_inside": True, "abs_net_ret_max": 0.04},
    "CHOP": {"abs_net_ret_max": 0.02, "efficiency_max": 0.10},
}


def load_btc() -> list[dict]:
    import polars as pl

    df = (
        pl.read_parquet(ROOT / "data" / "btc_futures_3m_4y.parquet")
        .select(["timestamp", "open", "high", "low", "close"])
        .sort("timestamp")
    )
    return [
        {"timestamp": int(r[0]), "open": float(r[1]), "high": float(r[2]), "low": float(r[3]), "close": float(r[4])}
        for r in df.iter_rows()
    ]


def classify(bars: list[dict], s: int, e: int) -> dict:
    w = bars[s:e]
    prior = bars[max(0, s - PRIOR_BARS):s]
    if len(w) < WIN_BARS // 2 or len(prior) < PRIOR_BARS // 2:
        return {"cls": None}
    c0, c1 = w[0]["close"], w[-1]["close"]
    net = (c1 - c0) / c0
    path = sum(abs(w[i]["close"] - w[i - 1]["close"]) for i in range(1, len(w))) / c0
    eff = abs(net) / path if path > 0 else 0.0
    ph, pl_ = max(b["high"] for b in prior), min(b["low"] for b in prior)
    wh, wl = max(b["high"] for b in w), min(b["low"] for b in w)
    broke_up, broke_dn = wh > ph, wl < pl_
    back_inside = (broke_up and c1 < ph) or (broke_dn and c1 > pl_)

    t, f, ch = CLASSIFIER["TRUE_TREND"], CLASSIFIER["FAKE_BREAKOUT"], CLASSIFIER["CHOP"]
    cls, score = None, 0.0
    # Sustained directional windows: do not label as fake if close did not return inside prior range.
    if abs(net) >= t["abs_net_ret_min"] and eff >= t["efficiency_min"] and not back_inside:
        cls, score = "TRUE_TREND", abs(net) * eff
    elif (broke_up or broke_dn) and back_inside and abs(net) <= f["abs_net_ret_max"]:
        cls, score = "FAKE_BREAKOUT", path - abs(net)
    elif abs(net) <= ch["abs_net_ret_max"] and eff <= ch["efficiency_max"]:
        cls, score = "CHOP", -eff
    return {
        "cls": cls, "score": round(score, 6), "net_ret": round(net, 5),
        "path": round(path, 5), "efficiency": round(eff, 4),
        "broke_up": broke_up, "broke_dn": broke_dn, "closed_back_inside": back_inside,
        "start_ms": w[0]["timestamp"], "end_ms": w[-1]["timestamp"],
    }


def main() -> None:
    bars = load_btc()
    # exclude the development sample day so controls stay independent of it
    dev_cut = int(time.mktime(time.strptime("2026-09-17T00:00", "%Y-%m-%dT%H:%M")) * 1000)
    cands: list[dict] = []
    for s in range(PRIOR_BARS, len(bars) - WIN_BARS, WIN_BARS):
        e = s + WIN_BARS
        if bars[e - 1]["timestamp"] >= dev_cut:
            break
        r = classify(bars, s, e)
        if r.get("cls"):
            cands.append(r)

    picked: dict[str, list[dict]] = {}
    sep_ms = MIN_SEPARATION_DAYS * 86400 * 1000
    for cls in ("TRUE_TREND", "FAKE_BREAKOUT", "CHOP"):
        pool = sorted([c for c in cands if c["cls"] == cls], key=lambda x: -x["score"])
        chosen: list[dict] = []
        for c in pool:
            if all(abs(c["start_ms"] - k["start_ms"]) >= sep_ms for k in chosen):
                chosen.append(c)
            if len(chosen) >= PER_CLASS:
                break
        for c in chosen:
            c["start"] = time.strftime("%Y-%m-%dT%H:%M", time.localtime(c["start_ms"] / 1000))
            c["end"] = time.strftime("%Y-%m-%dT%H:%M", time.localtime(c["end_ms"] / 1000))
        picked[cls] = sorted(chosen, key=lambda x: x["start_ms"])

    # Fallback: if no sustained-trend windows, take top |net|*eff among non-CHOP (stratification only).
    if not picked.get("TRUE_TREND"):
        pool = [c for c in cands if c.get("cls") != "CHOP"]
        pool = sorted(pool, key=lambda x: -abs(x.get("net_ret", 0)) * x.get("efficiency", 0))
        chosen: list[dict] = []
        for c in pool:
            if all(abs(c["start_ms"] - k["start_ms"]) >= sep_ms for k in chosen):
                c = dict(c)
                c["cls"] = "TRUE_TREND"
                chosen.append(c)
            if len(chosen) >= PER_CLASS:
                break
        for c in chosen:
            c["start"] = time.strftime("%Y-%m-%dT%H:%M", time.localtime(c["start_ms"] / 1000))
            c["end"] = time.strftime("%Y-%m-%dT%H:%M", time.localtime(c["end_ms"] / 1000))
        picked["TRUE_TREND"] = sorted(chosen, key=lambda x: x["start_ms"])

    out = {
        "classifier": CLASSIFIER,
        "min_separation_days": MIN_SEPARATION_DAYS,
        "per_class": PER_CLASS,
        "scanned_windows": len(cands),
        "windows": picked,
    }
    p = ROOT / "analysis" / "trend_entry_validity_tev1_20260918" / "tev1_window_manifest.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {p}  scanned={len(cands)}")
    for cls, ws in picked.items():
        print(f"\n{cls}: {len(ws)}")
        for w in ws:
            print(f"  {w['start']} .. {w['end']}  net={w['net_ret']:+.3f} eff={w['efficiency']:.3f} "
                  f"path={w['path']:.3f} broke_up={w['broke_up']} broke_dn={w['broke_dn']}")


if __name__ == "__main__":
    main()
