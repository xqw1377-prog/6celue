"""JQ2R failure decomposition. Frozen JQ2A verdict. No L3 retune."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

from engine.coin_registry import DEFAULT_SYMBOLS_ORDER
from engine.market_judgment_shadow.jq2_real_replay import (
    build_p0_j1_timeline,
    load_symbol_3m,
)
from engine.market_judgment_shadow.jq2r_decompose import (
    decompose_at_first_harmful,
    decompose_false_direction,
    decompose_mixed_release,
    jq2r_from_frozen,
    load_frozen_episodes,
    load_seal,
)

OUT = Path("analysis") / "market_judgment_jq2r_20260912"


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--frozen", default="")
    p.add_argument("--out-dir", default=str(OUT))
    p.add_argument("--timeline", action="store_true", help="Rebuild P0/J1 timeline for B/C/D. No MR. No JQ2A.")
    args = p.parse_args()
    seal = load_seal()
    rows = load_frozen_episodes(args.frozen or None)
    out = jq2r_from_frozen(rows)
    if args.timeline:
        man_path = Path("analysis/market_judgment_jq2a_real_20260912/jq2a_episode_manifest.json")
        man = json.loads(man_path.read_text(encoding="utf-8"))
        start_ms = int(man["span_start_ms"])
        end_ms = int(man["span_end_ms"])
        pool = list(DEFAULT_SYMBOLS_ORDER)
        btc = load_symbol_3m("BTCUSDT", start_ms, end_ms)
        ts_ms = np.array([int(r.close_time) for r in btc.itertuples(index=False)], dtype=np.int64)
        btc_open = btc["timestamp"].to_numpy().astype(np.int64)
        n = len(ts_ms)
        close_by = {}
        for sym in pool:
            fr = load_symbol_3m(sym, start_ms, end_ms)
            series = np.full(n, np.nan)
            if not fr.empty:
                m = {int(r.timestamp): float(r.close) for r in fr.itertuples(index=False)}
                for i, ot in enumerate(btc_open.tolist()):
                    if ot in m:
                        series[i] = m[ot]
            close_by[sym] = series
            print(f"JQ2R loaded {sym}", flush=True)
        print("JQ2R ticking P0+J1 for decomposition only", flush=True)
        timeline = build_p0_j1_timeline(close_by, ts_ms)
        out["B"] = decompose_at_first_harmful(rows, timeline)
        out["C"] = decompose_false_direction(rows, timeline, man.get("episodes") or [])
        share = out["B"].get("combo_l3_cannot_save_first_trade_if_no_aligned_flow")
        out["mr_premise_validity_gate"] = "CANDIDATE" if (share or 0) >= 0.50 else "HOLD_NOT_FORCED"
        out["D"] = decompose_mixed_release(rows, timeline, man.get("episodes") or [])
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "jq2r_result.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "jq_step": out["jq_step"],
        "jq2a_verdict_frozen": out["jq2a_verdict_frozen"],
        "threshold_tuning": "PROHIBITED",
        "A": out["A"],
        "B": out.get("B"),
        "C": out.get("C"),
        "D": out.get("D"),
        "mr_premise_validity_gate": out.get("mr_premise_validity_gate"),
        "p0_live_authority": seal["p0_live_authority"],
        "j1_live_promotion": seal["j1_live_promotion"],
        "out_dir": str(out_dir),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
