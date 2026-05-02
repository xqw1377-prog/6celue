from __future__ import annotations

import argparse
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parent


def _f(x) -> float | None:
    try:
        return float(x)
    except Exception:
        return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--draft", type=str, default="config/drafts/trend_bonus_v1_coin_profiles.json")
    ap.add_argument("--out-md", type=str, default="")
    args = ap.parse_args()

    p = Path(args.draft)
    if not p.is_absolute():
        p = ROOT / p

    payload = json.loads(p.read_text(encoding="utf-8"))
    gate = payload.get("global_rules", {}).get("candidate_promotion_gate", {})
    profiles = payload.get("profiles", {})

    eval_scope = str(gate.get("evaluation_scope", ""))
    min_ann = _f(gate.get("min_delta_m_to_b_ann_pct"))
    max_dd = _f(gate.get("max_delta_m_to_b_dd_pct"))
    min_exec = int(gate.get("min_trend_exec", 0) or 0)

    lines: list[str] = []
    lines.append("## Offline Promotion Gate Evaluation")
    lines.append("")
    lines.append(f"- evaluation_scope: `{eval_scope}`")
    lines.append(f"- min ΔM→B ann: `{min_ann}`")
    lines.append(f"- max ΔM→B dd: `{max_dd}`")
    lines.append(f"- min trend_exec: `{min_exec}`")
    lines.append("")
    lines.append("| Coin | status | enabled | ΔM→B ann | ΔM→B dd | trend_exec | PASS |")
    lines.append("| --- | --- | --- | ---: | ---: | ---: | --- |")

    for coin in sorted(profiles.keys()):
        prof = profiles.get(coin, {})
        status = str(prof.get("status", ""))
        enabled = bool(prof.get("trend_bonus_enabled", False))
        ms = prof.get("metrics_snapshot", {}) or {}
        dm = ms.get("delta_m_to_b", {}) or {}
        counts = ms.get("counts", {}) or {}

        ann = _f(dm.get("ann_pct"))
        dd = _f(dm.get("dd_pct"))
        exec_n = int(counts.get("bonus_trend_executed", 0) or 0)

        ok = True
        if not enabled:
            ok = False
        if eval_scope and str(ms.get("scope", "")) != eval_scope:
            ok = False
        if min_ann is not None and ann is not None and ann < min_ann:
            ok = False
        if max_dd is not None and dd is not None and dd > max_dd:
            ok = False
        if exec_n < min_exec:
            ok = False

        ann_s = f"{ann:.1f}%" if ann is not None else ""
        dd_s = f"{dd:+.1f}%" if dd is not None else ""
        pass_s = "PASS" if ok else "FAIL"

        lines.append(f"| {coin} | {status} | {1 if enabled else 0} | {ann_s} | {dd_s} | {exec_n} | {pass_s} |")

    out = "\n".join(lines).strip() + "\n"
    out_path = str(args.out_md or "").strip()
    if out_path:
        op = Path(out_path)
        if not op.is_absolute():
            op = ROOT / op
        op.write_text(out, encoding="utf-8")
    else:
        print(out, end="")


if __name__ == "__main__":
    main()

