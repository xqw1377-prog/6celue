"""Daily strategy-chain orchestrator.

Runs whatever child scripts exist (factor library / loser review / 24h replay /
optional 30d optimize) and always writes outputs/strategy_chain_pipeline/latest.json.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.strategy_chain_automation import (  # noqa: E402
    enrich_latest_with_fingerprint,
    get_state_dir,
    utc_iso,
    write_latest,
)


def _run_step(name: str, script: str, extra: list[str]) -> dict[str, Any]:
    path = ROOT / script
    rec: dict[str, Any] = {"step": name, "script": script, "ok": False}
    if not path.exists():
        rec["reason"] = "script_missing"
        return rec
    cmd = [sys.executable, script, *extra]
    t0 = time.time()
    try:
        cp = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace")
        rec["returncode"] = int(cp.returncode)
        rec["seconds"] = round(time.time() - t0, 2)
        rec["ok"] = cp.returncode == 0
        if cp.returncode != 0:
            rec["reason"] = (cp.stderr or cp.stdout or "nonzero_exit")[-400:]
        else:
            rec["reason"] = "ok"
    except Exception as e:
        rec["reason"] = str(e)
    return rec


def main() -> int:
    ap = argparse.ArgumentParser(description="Strategy chain daily pipeline")
    ap.add_argument("--use-llm", action="store_true")
    ap.add_argument("--run-optimize", action="store_true")
    ap.add_argument("--optimize-scope", default="chain")
    ap.add_argument("--optimize-iters", type=int, default=200)
    ap.add_argument("--optimize-sync", action="store_true")
    ap.add_argument("--skip-factor-library", action="store_true")
    args = ap.parse_args()

    llm_flag = ["--use-llm"] if args.use_llm else ["--no-llm"]
    steps: list[dict[str, Any]] = []

    if not args.skip_factor_library:
        steps.append(_run_step("factor_library", "scripts/run_daily_kline_factor_library.py", []))
    steps.append(_run_step("loser_review", "scripts/hermes_daily_loser_review.py", llm_flag))
    steps.append(_run_step("replay_24h", "scripts/strategy_chain_replay_24h_hermes.py", llm_flag))
    # Always refresh midnight/nightly so dashboard health has fresh latest.json
    steps.append(_run_step("midnight_review", "scripts/hermes_midnight_review.py", ["--fast", "--days", "1"]))
    steps.append(_run_step("nightly_review", "scripts/hermes_nightly_trading_review.py", ["--hours", "24", "--no-llm"]))

    if args.run_optimize:
        opt = ["--scope", str(args.optimize_scope or "chain"), "--iters", str(int(args.optimize_iters or 200))]
        if args.optimize_sync:
            opt.append("--sync")
        steps.append(_run_step("optimize_30d", "scripts/run_coin_optimize_30d.py", opt))

    required = {"midnight_review", "nightly_review"}
    required_ok = all(s.get("ok") for s in steps if s.get("step") in required)
    payload = enrich_latest_with_fingerprint(
        {
            "ok": bool(required_ok),
            "generated_at_utc": utc_iso(),
            "use_llm": bool(args.use_llm),
            "run_optimize": bool(args.run_optimize),
            "steps": steps,
        },
        state_dir=get_state_dir(),
    )
    latest = write_latest(ROOT / "outputs" / "strategy_chain_pipeline", payload)
    print(f"[OK] pipeline -> {latest}")
    for s in steps:
        print(f"  {s.get('step')}: ok={s.get('ok')} {s.get('reason')}")
    return 0 if required_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
