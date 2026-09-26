"""JQ2A real episode replay. JQ0 universe first. No live authority."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from engine.market_judgment_shadow.jq2_real_replay import run_real_replay

OUT_DEFAULT = Path("analysis") / "market_judgment_jq2a_real_20260912"


def _public(obj: dict) -> dict:
    skip = {"rows", "manifest"}
    out = {k: v for k, v in obj.items() if k not in skip}
    man = obj.get("manifest") or {}
    out["manifest_summary"] = {
        "n_episodes": man.get("n_episodes"),
        "n_mr_signals": man.get("n_mr_signals"),
        "episode_selection": man.get("episode_selection"),
        "replay_resolution": man.get("replay_resolution"),
        "timing_validity": man.get("timing_validity"),
        "j1_used_for_sample_selection": man.get("j1_used_for_sample_selection"),
    }
    rows = obj.get("rows") or []
    out["episode_table"] = [
        {
            "episode_id": r.get("episode_id"),
            "truth_side": r.get("truth_side"),
            "t_flow": r.get("t_flow"),
            "t_l3_observed": r.get("t_l3_observed"),
            "t_l3_committed": r.get("t_l3_committed"),
            "t_first_harmful_mr": r.get("t_first_harmful_mr"),
            "guard_lead_minutes": r.get("guard_lead_minutes"),
            "harmful_mr_before_guard": r.get("harmful_mr_before_guard"),
            "harmful_mr_after_guard": r.get("harmful_mr_after_guard"),
            "beneficial_mr_after_guard": r.get("beneficial_mr_after_guard"),
            "failure_attribution": r.get("failure_attribution"),
            "evaluation_status": r.get("evaluation_status"),
            "split": r.get("split"),
        }
        for r in rows
    ]
    return out


def main() -> None:
    p = argparse.ArgumentParser(description="JQ2A real replay. Descriptive action table only.")
    p.add_argument("--out-dir", default=str(OUT_DEFAULT))
    p.add_argument("--start-ms", type=int, default=0)
    p.add_argument("--end-ms", type=int, default=0)
    args = p.parse_args()
    seal_path = Path("tests/fixtures/market_judgment/jq2a_seal.json")
    if seal_path.exists():
        seal = json.loads(seal_path.read_text(encoding="utf-8"))
        if not seal.get("rerun_jq2a_capability", True):
            print(json.dumps({
                "jq2_step": "JQ2A_SEALED",
                "verdict": seal.get("jq2a_verdict"),
                "rerun": False,
                "threshold_tuning": "PROHIBITED",
                "next": "JQ2R_L3_FAILURE_DECOMPOSITION",
                "source_result": seal.get("source_result"),
            }, ensure_ascii=False, indent=2))
            return
    scored = run_real_replay(
        start_ms=args.start_ms or None,
        end_ms=args.end_ms or None,
    )
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "jq2a_real_replay_result.json").write_text(
        json.dumps(_public(scored), ensure_ascii=False, indent=2), encoding="utf-8",
    )
    (out_dir / "jq2a_episode_manifest.json").write_text(
        json.dumps(scored.get("manifest") or {}, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    print(json.dumps({
        "verdict": scored.get("verdict"),
        "coverage": scored.get("coverage"),
        "up": {k: scored.get("up", {}).get(k) for k in (
            "precision", "recall", "positive_lead_rate", "median_guard_lead",
            "miss_rate", "first_harmful_trade_prevented_rate", "episode_count",
        )},
        "down": {k: scored.get("down", {}).get(k) for k in (
            "precision", "recall", "positive_lead_rate", "median_guard_lead",
            "miss_rate", "first_harmful_trade_prevented_rate", "episode_count",
        )},
        "negative": {
            "RANGE_false_guard_episode_rate": (scored.get("negative") or {}).get("RANGE_false_guard_episode_rate"),
            "RANGE_false_guard_duration_ratio": (scored.get("negative") or {}).get("RANGE_false_guard_duration_ratio"),
            "MIXED_false_guard_episode_rate": (scored.get("negative") or {}).get("MIXED_false_guard_episode_rate"),
            "MIXED_false_guard_duration_ratio": (scored.get("negative") or {}).get("MIXED_false_guard_duration_ratio"),
            "direction_flip_count": (scored.get("negative") or {}).get("direction_flip_count"),
            "transition_release_delay": (scored.get("negative") or {}).get("transition_release_delay"),
        },
        "replay": scored.get("replay"),
        "action_table_status": scored.get("action_table_status"),
        "live_authority": scored.get("live_authority"),
        "jq3": scored.get("jq3"),
        "out_dir": str(out_dir),
        "jq2a_pass_is_not_go_live": True,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
