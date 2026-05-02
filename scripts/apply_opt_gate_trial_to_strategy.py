from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_v5


def _set_path(obj: dict, path: str, value) -> None:
    cur = obj
    parts = path.split(".")
    for p in parts[:-1]:
        if p not in cur or not isinstance(cur[p], dict):
            cur[p] = {}
        cur = cur[p]
    cur[parts[-1]] = value


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--coin", required=True)
    ap.add_argument("--opt-gate-json", required=True)
    ap.add_argument("--rank", type=int, default=0)
    args = ap.parse_args()

    coin = str(args.coin).strip().upper()
    if coin not in run_v5.COIN_MAP:
        raise SystemExit(f"Unknown coin: {coin}")

    cfg_path = ROOT / "config" / "strategies" / run_v5.COIN_MAP[coin][0]
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))

    payload = json.loads(Path(args.opt_gate_json).resolve().read_text(encoding="utf-8"))
    best_pass = payload.get("best_pass") or []
    if not best_pass:
        raise SystemExit("No best_pass in opt-gate json (coin did not pass gates).")

    idx = int(args.rank or 0)
    if idx < 0 or idx >= len(best_pass):
        raise SystemExit(f"rank out of range: {idx} (len(best_pass)={len(best_pass)})")

    trial = (best_pass[idx].get("trial") or {}) if isinstance(best_pass[idx], dict) else {}
    if not trial:
        raise SystemExit("best_pass entry missing trial")

    _set_path(cfg, "signal.omega_range", [float(trial["omega_low"]), float(trial["omega_high"])])
    _set_path(cfg, "signal.edge_threshold", float(trial["edge"]))
    _set_path(cfg, "signal.volume_ratio_max", float(trial["vol_max"]))
    _set_path(cfg, "exit_rules.atr_sl_multiplier", float(trial["atr_sl"]))
    _set_path(cfg, "exit_rules.trailing_step", float(trial["trail"]))
    _set_path(cfg, "exit_rules.max_rr", float(trial["max_rr"]))
    _set_path(cfg, "exit_rules.cooldown_bars", int(trial["cooldown"]))
    _set_path(cfg, "exit_rules.confirm_bars", int(trial["confirm"]))
    _set_path(cfg, "exit_rules.max_hold_bars", int(trial["max_hold"]))

    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(str(cfg_path), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

