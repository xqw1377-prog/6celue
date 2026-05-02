from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _pick_metrics(d: dict) -> dict:
    m = d.get("v8_metrics") or d.get("metrics") or {}
    out = {}
    for k in ["wr", "pf", "ann", "dd", "cl", "r_dd", "trades", "wr_pct", "max_dd_pct", "max_consec_losses", "ann_return_pct"]:
        if k in m:
            out[k] = m.get(k)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True, help="outputs/v8_library_build/<run_id>/per_coin")
    ap.add_argument("--symbols", default="", help="comma-separated, e.g. ADAUSDT,DOGEUSDT")
    args = ap.parse_args()

    per_coin_dir = Path(args.dir)
    if not per_coin_dir.is_absolute():
        per_coin_dir = (ROOT / per_coin_dir).resolve()
    if not per_coin_dir.exists():
        raise SystemExit(f"per_coin dir not found: {per_coin_dir}")

    if str(args.symbols or "").strip():
        symbols = [s.strip().upper() for s in str(args.symbols).split(",") if s.strip()]
    else:
        symbols = [p.stem.upper() for p in per_coin_dir.glob("*.json")]
        symbols.sort()

    for s in symbols:
        fp = per_coin_dir / f"{s}.json"
        if not fp.exists():
            print(f"\n{s}\n  missing: {fp}")
            continue
        d = json.loads(fp.read_text(encoding="utf-8"))
        g = d.get("gate") or {}
        fails = list(g.get("rigorous_fails") or []) + list(g.get("profit_fails") or []) + list(g.get("fails") or [])
        near = list(g.get("near_miss") or [])
        print(f"\n{s}")
        print("  metrics:", json.dumps(_pick_metrics(d), ensure_ascii=False))
        print("  fails:", json.dumps(fails[:12], ensure_ascii=False))
        print("  near:", json.dumps(near[:12], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

