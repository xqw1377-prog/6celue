from __future__ import annotations

import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent


def _load_json(p: Path) -> dict:
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


def _pick_result(payload: dict, coin: str) -> dict | None:
    results = payload.get("results", [])
    if not isinstance(results, list):
        return None
    coin_u = coin.upper()
    for r in results:
        if isinstance(r, dict) and str(r.get("coin", "") or "").upper() == coin_u:
            return r
    return None


def _gate_pass(r: dict, min_delta_ann: float = 0.0, max_delta_dd: float = 0.5, min_trend_exec: int = 20) -> tuple[bool, str]:
    try:
        mastr = r["master"]
        bonus = r["bonus"]
        counts = r.get("counts", {}) or {}
        delta_ann = float(bonus["ann_pct"]) - float(mastr["ann_pct"])
        delta_dd = float(bonus["dd_pct"]) - float(mastr["dd_pct"])
        trend_exec = int(counts.get("bonus_trend_executed", 0) or 0)
        ok = (delta_ann >= min_delta_ann) and (delta_dd <= max_delta_dd) and (trend_exec >= min_trend_exec)
        detail = f"ΔM→B_ann={delta_ann:+.1f}% ΔM→B_dd={delta_dd:+.1f}% trend_exec={trend_exec}"
        return ok, detail
    except Exception as e:
        return False, f"gate_eval_failed:{e}"


def _line(label: str, r: dict) -> str:
    base = r["base"]
    mastr = r["master"]
    bonus = r["bonus"]
    counts = r.get("counts", {}) or {}
    trend_exec = int(counts.get("bonus_trend_executed", 0) or 0)
    delta_ann = float(bonus["ann_pct"]) - float(mastr["ann_pct"])
    delta_dd = float(bonus["dd_pct"]) - float(mastr["dd_pct"])
    return (
        f"{label:11s} "
        f"BONUS ann={bonus['ann_pct']:.1f}% dd={bonus['dd_pct']:.1f}% r/dd={bonus['r_dd']:.2f} wr={bonus['wr']*100:.1f}% "
        f"| MASTR ann={mastr['ann_pct']:.1f}% dd={mastr['dd_pct']:.1f}% "
        f"| ΔM→B ann={delta_ann:+.1f}% dd={delta_dd:+.1f}% trend_exec={trend_exec} "
        f"| BASE ann={base['ann_pct']:.1f}% dd={base['dd_pct']:.1f}%"
    )


def main(argv: list[str]) -> int:
    if len(argv) < 4:
        print("usage: python compare_tbv1_results.py <coin> <out_json_a> <out_json_b>")
        return 2
    coin = argv[1].upper()
    a = Path(argv[2])
    b = Path(argv[3])
    if not a.is_absolute():
        a = ROOT / a
    if not b.is_absolute():
        b = ROOT / b
    pa = _load_json(a)
    pb = _load_json(b)
    ra = _pick_result(pa, coin)
    rb = _pick_result(pb, coin)
    if ra is None:
        print(f"ERROR: coin {coin} not found in {a}")
        return 2
    if rb is None:
        print(f"ERROR: coin {coin} not found in {b}")
        return 2

    ok_a, detail_a = _gate_pass(ra)
    ok_b, detail_b = _gate_pass(rb)

    print(f"coin={coin}")
    print(f"A={a}")
    print(f"B={b}")
    print("")
    print(_line("A", ra))
    print(f"gate_pass={ok_a} {detail_a}")
    print("")
    print(_line("B", rb))
    print(f"gate_pass={ok_b} {detail_b}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

