from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.hermes_auditor import generate_daily_audit  # noqa: E402


def _build_market_context(out_path: Path) -> Path:
    btc_path = ROOT / "data" / "btc_futures_3m_4y.parquet"
    if not btc_path.exists():
        payload = {"btc_24h": {"volatility_pct": 0.0, "volume_sum": 0.0, "depth_proxy": 0.0}, "source": "fallback"}
        out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return out_path

    df = pl.read_parquet(btc_path)
    ts_col = "ts_ms" if "ts_ms" in df.columns else ("timestamp" if "timestamp" in df.columns else "")
    if ts_col:
        df = df.sort(ts_col)
    tail = df.tail(480)  # ~24h for 3m bars
    closes = tail.get_column("close").to_list()
    volumes = tail.get_column("volume").to_list()
    if len(closes) >= 2:
        ret_abs = [abs((float(closes[i]) - float(closes[i - 1])) / float(closes[i - 1])) for i in range(1, len(closes)) if float(closes[i - 1]) != 0.0]
        vol_pct = (sum(ret_abs) / len(ret_abs) * 100.0) if ret_abs else 0.0
    else:
        vol_pct = 0.0
    vol_sum = float(sum(float(v) for v in volumes)) if volumes else 0.0
    depth_proxy = float(vol_sum / max(1, len(volumes)))
    payload = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "btc_24h": {"volatility_pct": round(vol_pct, 4), "volume_sum": round(vol_sum, 4), "depth_proxy": round(depth_proxy, 4)},
        "source": str(btc_path),
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--catalog", default="outputs/v8_mother_catalog/latest.json")
    ap.add_argument("--per-coin", default="outputs/v8_loss_trades/eth_loss_trades_20220426_20260426.json")
    ap.add_argument("--market-context", default="")
    ap.add_argument("--out", default="outputs/hermes_audit/hermes_daily_eth.json")
    args = ap.parse_args()

    out_path = (ROOT / args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if args.market_context:
        market_ctx_path = (ROOT / args.market_context).resolve()
    else:
        market_ctx_path = out_path.parent / "market_context_btc24h.json"
        _build_market_context(market_ctx_path)

    payload = generate_daily_audit(
        catalog_path=(ROOT / args.catalog).resolve(),
        per_coin_path=(ROOT / args.per_coin).resolve(),
        market_ctx_path=market_ctx_path,
        out_path=out_path,
    )
    print(json.dumps({"ok": True, "out": str(out_path), "risks": payload.get("diagnosis", {}).get("top_risks", [])}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

