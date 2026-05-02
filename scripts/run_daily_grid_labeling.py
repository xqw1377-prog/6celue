from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

RUN24 = [
    "HYPE",
    "ENA",
    "NEAR",
    "TAO",
    "LINK",
    "AAVE",
    "DOGE",
    "ADA",
    "XMR",
    "SUI",
    "FET",
    "ORDI",
    "SOL",
    "ETH",
    "XRP",
    "LTC",
    "AVAX",
    "WLD",
    "BNB",
    "OP",
    "TIA",
    "RENDER",
    "BTC",
    "BCH",
]


def _utc_today() -> datetime:
    return datetime.now(tz=timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)


def _load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _cleanup_older_than(dir_path: Path, *, retention_days: int) -> None:
    if retention_days <= 0 or not dir_path.exists():
        return
    cutoff = _utc_today() - timedelta(days=int(retention_days))
    for p in dir_path.glob("*_summary.json"):
        try:
            name = p.name
            if len(name) >= 10:
                dt = datetime.fromisoformat(name[:10]).replace(tzinfo=timezone.utc)
                if dt < cutoff:
                    p.unlink(missing_ok=True)
        except Exception:
            continue


def _run(cmd: list[str]) -> int:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    p = subprocess.run(cmd, cwd=str(ROOT), env=env)
    return int(p.returncode)


def _run_once(*, coins: list[str], baseline_json: str, out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(tz=timezone.utc).strftime("%Y-%m-%d")
    results = []
    ok = True
    for coin in coins:
        coin_u = str(coin).strip().upper()
        if not coin_u:
            continue
        out_sig = out_dir / f"{stamp}_signal_grid_{coin_u}.json"
        out_exit = out_dir / f"{stamp}_exit_grid_{coin_u}.json"
        rc1 = _run([sys.executable, "scripts/scan_signal_grid_gate.py", "--coin", coin_u, "--cutoff-baseline-json", baseline_json, "--out", str(out_sig)])
        rc2 = _run([sys.executable, "scripts/scan_exit_grid_gate.py", "--coin", coin_u, "--cutoff-baseline-json", baseline_json, "--out", str(out_exit)])
        ok = ok and (rc1 == 0) and (rc2 == 0)
        results.append(
            {
                "coin": coin_u,
                "signal_grid_ok": (rc1 == 0),
                "exit_grid_ok": (rc2 == 0),
                "signal_out": str(out_sig),
                "exit_out": str(out_exit),
            }
        )
    payload = {
        "date": stamp,
        "ok": bool(ok),
        "baseline_json": str(baseline_json),
        "coins": coins,
        "rows": results,
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
    }
    return payload


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--coins", default="", help="Comma-separated coins (default: RUN24)")
    ap.add_argument("--baseline-json", default="docs/baselines/run24_baseline_latest.json")
    ap.add_argument("--out-dir", default="docs/baselines/grid_daily")
    ap.add_argument("--retention-days", type=int, default=30)
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--run-at-utc", default="00:05")
    args = ap.parse_args()

    coins_raw = str(args.coins or "").strip()
    coins = [c.strip().upper() for c in coins_raw.split(",") if c.strip()] if coins_raw else list(RUN24)

    out_dir = (ROOT / Path(str(args.out_dir))).resolve()
    baseline_json = str(args.baseline_json).strip() or "docs/baselines/run24_baseline_latest.json"
    run_at = str(args.run_at_utc or "00:05").strip() or "00:05"
    try:
        hh_s, mm_s = run_at.split(":", 1)
        run_h = int(hh_s)
        run_m = int(mm_s)
        if run_h < 0 or run_h > 23 or run_m < 0 or run_m > 59:
            raise ValueError("out_of_range")
    except Exception as e:
        raise SystemExit(f"Invalid --run-at-utc: {run_at} ({e})")

    latest_path = out_dir / "latest.json"
    while True:
        now = datetime.now(tz=timezone.utc)
        target = now.replace(hour=run_h, minute=run_m, second=0, microsecond=0)
        if target <= now:
            target = target + timedelta(days=1)
        sleep_sec = max(1.0, (target - now).total_seconds())
        if not args.loop:
            payload = _run_once(coins=coins, baseline_json=baseline_json, out_dir=out_dir)
            _write_json(out_dir / f"{payload['date']}_summary.json", payload)
            _write_json(latest_path, payload)
            _cleanup_older_than(out_dir, retention_days=int(args.retention_days))
            return 0 if payload.get("ok") else 1
        time.sleep(sleep_sec)
        payload = _run_once(coins=coins, baseline_json=baseline_json, out_dir=out_dir)
        _write_json(out_dir / f"{payload['date']}_summary.json", payload)
        _write_json(latest_path, payload)
        _cleanup_older_than(out_dir, retention_days=int(args.retention_days))


if __name__ == "__main__":
    raise SystemExit(main())

