"""Recent 8/19-8/20 slice only. Writes outputs/dual_engine_offline_23/d2.json."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ["BACKTEST_START_DATE"] = "2026-08-01"
sys.path.insert(0, str(ROOT / "scripts" / "lab"))
from dual_engine_offline_23 import COINS, OUT_DIR, _portfolio, run_coin  # noqa: E402


def main() -> int:
    rows = []
    errors = []
    print("d2 slice 2026-08-19..08-21 UTC", flush=True)
    for i, coin in enumerate(COINS, 1):
        try:
            rec = run_coin(coin)
            d2 = rec["windows"]["d2"]
            rows.append(rec)
            print(
                f"[{i:02d}/23] {coin:7} MR {d2['mr_only']['n_trades']:3} wr={d2['mr_only']['wr']:.2f} R={d2['mr_only']['total_R']:+5.2f}  "
                f"DUAL {d2['true_dual']['n_trades']:3} wr={d2['true_dual']['wr']:.2f} R={d2['true_dual']['total_R']:+5.2f}  "
                f"BO {d2['breakout']['n_trades']:3} R={d2['breakout']['total_R']:+5.2f}  "
                f"CT {d2['mr_countertrend_strong']['n_trades']:3} R={d2['mr_countertrend_strong']['total_R']:+5.2f}",
                flush=True,
            )
        except Exception as exc:
            errors.append(f"{coin}:{type(exc).__name__}:{exc}")
            print(f"[{i:02d}/23] {coin} ERROR {exc}", flush=True)
    payload = {
        "meta": {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "window": "2026-08-19T00:00:00+00:00 .. 2026-08-21T00:00:00+00:00",
            "errors": errors,
            "note": "BACKTEST_START_DATE=2026-08-01 warmup; same engines as latest.json",
        },
        "portfolio": _portfolio(rows, "d2"),
        "by_coin": [
            {
                "coin": r["coin"],
                **r["windows"]["d2"],
            }
            for r in rows
        ],
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / "d2.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("PORTFOLIO d2", json.dumps(payload["portfolio"], ensure_ascii=False), flush=True)
    print("wrote", path, flush=True)
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
