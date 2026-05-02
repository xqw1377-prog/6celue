import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from run_24_dc_baseline_gate import BASELINE, tier_rank


def _load_baseline_rows(path: Path) -> tuple[dict, dict[str, dict]]:
    obj = json.loads(path.read_text(encoding="utf-8"))
    meta = obj.get("meta") or {}
    rows = obj.get("rows") or []
    by_coin: dict[str, dict] = {}
    for r in rows:
        c = str(r.get("coin") or "").strip().upper()
        if not c:
            continue
        by_coin[c] = r
    return meta, by_coin


def _pass_with_tolerance(actual: dict, base: dict, tol: dict) -> tuple[bool, list[str]]:
    fails: list[str] = []
    wr = float(actual.get("wr_pct", 0.0))
    pf = float(actual.get("pf", 0.0))
    cl = int(actual.get("max_cl", 99))
    dd = float(actual.get("dd_pct", 999.0))
    ann = float(actual.get("ann_pct", 0.0))
    rdd = float(actual.get("r_dd", 0.0))

    if wr < float(base["wr"]) - float(tol["wr_down_pp"]):
        fails.append("WR")
    if pf < float(base["pf"]) - float(tol["pf_down"]):
        fails.append("PF")
    if cl > int(base["cl"]) + int(tol["cl_up"]):
        fails.append("CL")
    if dd > float(base["dd"]) + float(tol["dd_up_pp"]):
        fails.append("DD")
    if ann < float(base["ann"]) * (1.0 - float(tol["ann_down_rel"])):
        fails.append("Ann")
    if rdd < float(base["r_dd"]) * (1.0 - float(tol["rdd_down_rel"])):
        fails.append("R/DD")
    return (len(fails) == 0), fails


def main() -> None:
    p = argparse.ArgumentParser(description="Compare run24 baseline json vs original table baseline (with tolerances)")
    p.add_argument("--baseline", required=True, help="Path to docs/baselines/run24_baseline_*.json")
    p.add_argument("--out-json", default="", help="Write report json path (default: docs/baselines/run24_vs_original_*.json)")
    p.add_argument("--out-md", default="", help="Write report md path (default: docs/baselines/run24_vs_original_*.md)")
    p.add_argument("--wr-down-pp", type=float, default=0.0, help="Allowed WR drop (percentage points)")
    p.add_argument("--pf-down", type=float, default=0.0, help="Allowed PF drop")
    p.add_argument("--dd-up-pp", type=float, default=0.0, help="Allowed DD increase (percentage points)")
    p.add_argument("--cl-up", type=int, default=0, help="Allowed CL increase (count)")
    p.add_argument("--ann-down-rel", type=float, default=0.0, help="Allowed Ann drop (relative), e.g. 0.05 = -5%%")
    p.add_argument("--rdd-down-rel", type=float, default=0.0, help="Allowed R/DD drop (relative), e.g. 0.05 = -5%%")
    args = p.parse_args()

    baseline_path = Path(args.baseline).resolve()
    meta, rows = _load_baseline_rows(baseline_path)

    stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_json = Path(args.out_json or f"docs/baselines/run24_vs_original_{stamp}.json")
    out_md = Path(args.out_md or f"docs/baselines/run24_vs_original_{stamp}.md")
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_md.parent.mkdir(parents=True, exist_ok=True)

    tol = {
        "wr_down_pp": float(args.wr_down_pp),
        "pf_down": float(args.pf_down),
        "dd_up_pp": float(args.dd_up_pp),
        "cl_up": int(args.cl_up),
        "ann_down_rel": float(args.ann_down_rel),
        "rdd_down_rel": float(args.rdd_down_rel),
    }

    report_rows: list[dict] = []
    for coin, base in BASELINE.items():
        r = rows.get(coin)
        if not r:
            report_rows.append(
                {
                    "coin": coin,
                    "tier": base.get("tier"),
                    "tier_rank": tier_rank(str(base.get("tier") or "")),
                    "ok": False,
                    "missing": True,
                }
            )
            continue

        ok, fails = _pass_with_tolerance(r, base, tol)
        report_rows.append(
            {
                "coin": coin,
                "tier": base.get("tier"),
                "tier_rank": tier_rank(str(base.get("tier") or "")),
                "ok": ok,
                "fails": fails,
                "baseline": base,
                "actual": {
                    "wr_pct": float(r.get("wr_pct", 0.0)),
                    "pf": float(r.get("pf", 0.0)),
                    "max_cl": int(r.get("max_cl", 0)),
                    "dd_pct": float(r.get("dd_pct", 0.0)),
                    "ann_pct": float(r.get("ann_pct", 0.0)),
                    "r_dd": float(r.get("r_dd", 0.0)),
                    "years": float(r.get("years", 0.0) or 0.0),
                    "n_trades": int(r.get("n_trades", 0) or 0),
                    "data_max_utc": str(r.get("data_max_utc") or ""),
                },
                "delta": {
                    "wr_pp": float(r.get("wr_pct", 0.0)) - float(base["wr"]),
                    "pf": float(r.get("pf", 0.0)) - float(base["pf"]),
                    "cl": int(r.get("max_cl", 0)) - int(base["cl"]),
                    "dd_pp": float(r.get("dd_pct", 0.0)) - float(base["dd"]),
                    "ann_pct": float(r.get("ann_pct", 0.0)) - float(base["ann"]),
                    "r_dd": float(r.get("r_dd", 0.0)) - float(base["r_dd"]),
                },
            }
        )

    report_rows_sorted = sorted(report_rows, key=lambda x: (x.get("tier_rank", 9), x.get("coin", "")))
    n_ok = sum(1 for x in report_rows_sorted if x.get("ok"))
    n_total = len(report_rows_sorted)

    report = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "baseline_file": str(baseline_path.as_posix()),
        "baseline_meta": meta,
        "tolerances": tol,
        "summary": {"ok": n_ok, "total": n_total},
        "rows": report_rows_sorted,
    }
    out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    lines: list[str] = []
    lines.append("# Run24 vs Original\n\n")
    lines.append(f"- generated_at_utc: {report['generated_at_utc']}\n")
    lines.append(f"- baseline_file: {report['baseline_file']}\n")
    lines.append(
        "- tolerances: "
        + ", ".join(
            [
                f"WR_down_pp={tol['wr_down_pp']}",
                f"PF_down={tol['pf_down']}",
                f"DD_up_pp={tol['dd_up_pp']}",
                f"CL_up={tol['cl_up']}",
                f"Ann_down_rel={tol['ann_down_rel']}",
                f"RDD_down_rel={tol['rdd_down_rel']}",
            ]
        )
        + "\n"
    )
    lines.append(f"- summary: {n_ok}/{n_total} OK\n\n")
    lines.append("|Coin|Tier|OK|ΔWR(pp)|ΔPF|ΔCL|ΔDD(pp)|ΔAnn|ΔR/DD|WR%|PF|CL|DD%|Ann%|R/DD|Data(max)|\n")
    lines.append("|---:|:--:|:--:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|:--:|\n")
    for row in report_rows_sorted:
        coin = row.get("coin", "")
        tier = row.get("tier", "")
        ok = "YES" if row.get("ok") else "NO"
        if row.get("missing"):
            lines.append(f"|{coin}|{tier}|{ok}| | | | | | | | | | | | | |\n")
            continue
        d = row["delta"]
        a = row["actual"]
        lines.append(
            f"|{coin}|{tier}|{ok}|"
            f"{d['wr_pp']:+.2f}|{d['pf']:+.2f}|{d['cl']:+d}|{d['dd_pp']:+.1f}|{d['ann_pct']:+.1f}|{d['r_dd']:+.1f}|"
            f"{a['wr_pct']:.2f}|{a['pf']:.2f}|{a['max_cl']}|{a['dd_pct']:.1f}|{a['ann_pct']:.1f}|{a['r_dd']:.1f}|{a['data_max_utc'][:10]}|\n"
        )

    out_md.write_text("".join(lines), encoding="utf-8")
    print(f"Wrote {out_json}", flush=True)
    print(f"Wrote {out_md}", flush=True)
    print(f"Summary: {n_ok}/{n_total} OK", flush=True)


if __name__ == "__main__":
    main()
