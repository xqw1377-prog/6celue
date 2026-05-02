from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_v5


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--coin", nargs="+", required=True)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    rows: list[dict] = []
    for coin in [c.upper() for c in args.coin]:
        m = run_v5.run_coin(coin, verbose=False)
        if not m:
            print(f"{coin} ERROR run failed", flush=True)
            continue
        row = {
            "coin": coin,
            "wr_pct": round(float(m["wr"]) * 100.0, 2),
            "pf": round(float(m["pf"]), 2),
            "max_cl": int(m["max_cl"]),
            "dd_pct": round(float(m["dd_pct"]), 1),
            "ann_pct": round(float(m["ann_pct"]), 1),
            "r_dd": round(float(m["r_dd"]), 1),
            "n_trades": int(m["n_trades"]),
        }
        rows.append(row)
        print(
            f"{coin}: WR {row['wr_pct']:.2f} / PF {row['pf']:.2f} / CL {row['max_cl']} / "
            f"DD {row['dd_pct']:.1f} / Ann {row['ann_pct']:.1f} / RDD {row['r_dd']:.1f} / "
            f"trades {row['n_trades']}",
            flush=True,
        )

    if args.out.strip():
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"\nout: {out.resolve()}", flush=True)


if __name__ == "__main__":
    main()
