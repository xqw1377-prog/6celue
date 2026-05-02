import json
import os
from pathlib import Path

ORIG = {
    "HYPE": {"wr": 79.30, "pf": 12.46, "cl": 3, "dd": 5.1, "ann": 680.5, "rdd": 132.2},
    "ENA": {"wr": 73.99, "pf": 17.32, "cl": 4, "dd": 5.2, "ann": 632.4, "rdd": 120.3},
    "NEAR": {"wr": 76.01, "pf": 13.49, "cl": 4, "dd": 5.2, "ann": 418.3, "rdd": 80.6},
    "TAO": {"wr": 78.29, "pf": 11.56, "cl": 4, "dd": 6.3, "ann": 625.7, "rdd": 99.5},
    "LINK": {"wr": 76.65, "pf": 12.40, "cl": 4, "dd": 6.8, "ann": 346.7, "rdd": 51.2},
    "AAVE": {"wr": 76.53, "pf": 10.68, "cl": 5, "dd": 5.7, "ann": 384.5, "rdd": 67.3},
    "DOGE": {"wr": 77.00, "pf": 11.28, "cl": 4, "dd": 5.3, "ann": 207.6, "rdd": 39.0},
    "ADA": {"wr": 76.17, "pf": 10.21, "cl": 3, "dd": 5.2, "ann": 200.4, "rdd": 38.7},
    "XMR": {"wr": 77.62, "pf": 9.31, "cl": 4, "dd": 6.8, "ann": 390.9, "rdd": 57.3},
    "SUI": {"wr": 75.81, "pf": 10.92, "cl": 4, "dd": 8.5, "ann": 303.5, "rdd": 35.7},
    "FET": {"wr": 78.08, "pf": 8.74, "cl": 4, "dd": 6.8, "ann": 397.6, "rdd": 58.3},
    "ORDI": {"wr": 79.30, "pf": 8.74, "cl": 4, "dd": 10.0, "ann": 427.8, "rdd": 42.7},
    "SOL": {"wr": 77.31, "pf": 9.61, "cl": 3, "dd": 5.2, "ann": 111.8, "rdd": 21.6},
    "ETH": {"wr": 76.43, "pf": 10.11, "cl": 3, "dd": 5.2, "ann": 83.5, "rdd": 16.1},
    "XRP": {"wr": 77.20, "pf": 8.33, "cl": 4, "dd": 6.5, "ann": 246.6, "rdd": 37.8},
    "LTC": {"wr": 80.11, "pf": 7.04, "cl": 3, "dd": 5.1, "ann": 200.2, "rdd": 39.5},
    "AVAX": {"wr": 77.66, "pf": 7.59, "cl": 4, "dd": 9.4, "ann": 317.8, "rdd": 33.7},
    "WLD": {"wr": 76.73, "pf": 8.14, "cl": 5, "dd": 8.2, "ann": 291.4, "rdd": 35.5},
    "BNB": {"wr": 75.70, "pf": 6.08, "cl": 4, "dd": 6.7, "ann": 291.9, "rdd": 43.8},
    "OP": {"wr": 79.60, "pf": 5.20, "cl": 4, "dd": 10.0, "ann": 480.0, "rdd": 48.0},
    "TIA": {"wr": 80.00, "pf": 5.97, "cl": 5, "dd": 9.2, "ann": 437.4, "rdd": 47.3},
    "RENDER": {"wr": 78.00, "pf": 5.28, "cl": 4, "dd": 6.5, "ann": 235.1, "rdd": 36.0},
    "BTC": {"wr": 75.71, "pf": 5.18, "cl": 3, "dd": 7.4, "ann": 144.6, "rdd": 19.6},
    "BCH": {"wr": 75.38, "pf": 5.46, "cl": 5, "dd": 9.0, "ann": 257.9, "rdd": 28.6},
}


def _f(name: str, default: float) -> float:
    v = str(os.environ.get(name, "") or "").strip()
    return float(v) if v else default


def main() -> None:
    baseline_path = Path(os.environ.get("BASELINE_PATH") or "")
    if not baseline_path:
        raise SystemExit("BASELINE_PATH missing")
    state_dir = Path(os.environ.get("V5_STATE_DIR") or "state_live")

    dd_slack = _f("OPEN_BASELINE_DD_SLACK", 0.2)
    pf_slack = _f("OPEN_BASELINE_PF_SLACK", 1.0)
    ann_slack = _f("OPEN_BASELINE_ANN_SLACK", 80.0)
    wr_slack = _f("OPEN_BASELINE_WR_SLACK", 2.5)
    rdd_slack = _f("OPEN_BASELINE_RDD_SLACK", 5.0)

    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    rows = baseline.get("rows") or []
    idx = {r.get("coin"): r for r in rows if isinstance(r, dict) and r.get("coin")}

    allow: list[str] = []
    blocked: list[dict] = []
    for coin, o in ORIG.items():
        r = idx.get(coin)
        if not r:
            blocked.append({"coin": coin, "reason": "missing_in_baseline"})
            continue

        cl_ok = int(r.get("max_cl") or 0) <= int(o["cl"])
        dd_ok = float(r.get("dd_pct") or 0.0) <= float(o["dd"]) + dd_slack
        pf_ok = float(r.get("pf") or 0.0) >= float(o["pf"]) - pf_slack

        ann_ok = float(r.get("ann_pct") or 0.0) >= float(o["ann"]) - ann_slack
        wr_ok = float(r.get("wr_pct") or 0.0) >= float(o["wr"]) - wr_slack
        rdd_ok = float(r.get("r_dd") or 0.0) >= float(o["rdd"]) - rdd_slack

        soft_ok = sum([ann_ok, wr_ok, rdd_ok])
        passed = cl_ok and dd_ok and pf_ok and soft_ok >= 2

        if passed:
            allow.append(f"{coin}USDT")
        else:
            reasons = []
            if not cl_ok:
                reasons.append("CL")
            if not dd_ok:
                reasons.append("DD")
            if not pf_ok:
                reasons.append("PF")
            if soft_ok < 2:
                reasons.append("SOFT")
            blocked.append({"coin": coin, "reason": ",".join(reasons) or "unknown"})

    out = {
        "baseline": str(baseline_path.as_posix()),
        "generated_at_utc": (baseline.get("meta") or {}).get("generated_at_utc"),
        "rules": {
            "dd_slack": dd_slack,
            "pf_slack": pf_slack,
            "ann_slack": ann_slack,
            "wr_slack": wr_slack,
            "rdd_slack": rdd_slack,
            "require_soft_ok_ge": 2,
            "cl_hard": True,
            "dd_hard": True,
            "pf_hard": True,
        },
        "symbols": sorted(allow),
        "blocked": blocked,
    }

    state_dir.mkdir(parents=True, exist_ok=True)
    out_path = state_dir / "open_allow_symbols.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path.as_posix()} allow={len(allow)} blocked={len(blocked)}")


if __name__ == "__main__":
    main()

