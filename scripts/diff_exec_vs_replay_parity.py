import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any


def _load(path: str) -> dict[str, Any]:
    p = Path(path)
    return json.loads(p.read_text(encoding="utf-8"))


def _as_set(items: list[dict[str, Any]], key: str) -> set[str]:
    out: set[str] = set()
    for it in items or []:
        v = str(it.get(key) or "").strip()
        if v:
            out.add(v)
    return out


def _side_set(items: list[dict[str, Any]]) -> set[str]:
    out: set[str] = set()
    for it in items or []:
        v = str(it.get("side") or "").upper().strip()
        if v:
            out.add(v)
    return out


def _symbol_rows(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for r in report.get("rows") or []:
        sym = str(r.get("symbol") or "").upper().strip()
        if sym:
            out[sym] = r
    return out


def main() -> None:
    p = argparse.ArgumentParser(description="Diff parity reports: exec baseline vs replay")
    p.add_argument("--exec-report", type=str, required=True, help="Path to offline-mode=exec report JSON")
    p.add_argument("--replay-report", type=str, required=True, help="Path to offline-mode=v4/bt report JSON")
    p.add_argument("--out", type=str, default="", help="Output diff report path")
    args = p.parse_args()

    exec_r = _load(args.exec_report)
    replay_r = _load(args.replay_report)
    exec_rows = _symbol_rows(exec_r)
    replay_rows = _symbol_rows(replay_r)
    symbols = sorted(set(exec_rows.keys()) | set(replay_rows.keys()))

    buckets = Counter()
    rows: list[dict[str, Any]] = []

    for sym in symbols:
        er = exec_rows.get(sym) or {}
        rr = replay_rows.get(sym) or {}

        ex_exec = er.get("exchange_trades") or []
        off_exec = er.get("offline_trades") or []
        ex_replay = rr.get("exchange_trades") or []
        off_replay = rr.get("offline_trades") or []

        exec_ex_links = _as_set(ex_exec, "open_client_order_id") | _as_set(ex_exec, "position_lifecycle_id")
        exec_off_links = _as_set(off_exec, "lifecycle_id")
        replay_off_links = _as_set(off_replay, "lifecycle_id")
        ex_side = _side_set(ex_exec)
        replay_side = _side_set(off_replay)

        exec_link_gap = sorted(exec_ex_links - exec_off_links)
        replay_link_gap = sorted(exec_ex_links - replay_off_links)

        ms_exec = er.get("match_stats") or {}
        ms_replay = rr.get("match_stats") or {}
        strict_exec = int(ms_exec.get("strict_linked_matched") or 0)
        strict_replay = int(ms_replay.get("strict_linked_matched") or 0)

        if strict_replay == strict_exec:
            bucket = "aligned_with_exec"
        elif strict_replay == 0 and strict_exec > 0:
            bucket = "replay_zero_match"
        elif strict_replay < strict_exec:
            bucket = "replay_partial_match"
        else:
            bucket = "other"
        buckets[bucket] += 1

        if strict_exec > 0 and len(off_replay) == 0:
            root_cause = "replay_no_trade"
        elif strict_exec > strict_replay and ex_side and replay_side and ex_side.isdisjoint(replay_side):
            root_cause = "replay_side_mismatch"
        elif strict_exec > strict_replay and replay_link_gap:
            root_cause = "replay_lifecycle_mismatch"
        else:
            root_cause = "aligned_or_no_comparable_trade"

        rows.append(
            {
                "symbol": sym,
                "strict_exec": strict_exec,
                "strict_replay": strict_replay,
                "strict_gap": int(strict_exec - strict_replay),
                "exec_exchange_trades": len(ex_exec),
                "exec_offline_trades": len(off_exec),
                "replay_offline_trades": len(off_replay),
                "exec_link_gap_count": len(exec_link_gap),
                "replay_link_gap_count": len(replay_link_gap),
                "replay_missing_lifecycle_sample": replay_link_gap[:5],
                "exchange_side_set": sorted(ex_side),
                "replay_side_set": sorted(replay_side),
                "root_cause": root_cause,
                "bucket": bucket,
            }
        )

    out = {
        "exec_report": str(Path(args.exec_report)),
        "replay_report": str(Path(args.replay_report)),
        "summary": {
            "symbols": len(symbols),
            "aligned_with_exec": int(buckets.get("aligned_with_exec", 0)),
            "replay_zero_match": int(buckets.get("replay_zero_match", 0)),
            "replay_partial_match": int(buckets.get("replay_partial_match", 0)),
            "other": int(buckets.get("other", 0)),
        },
        "rows": rows,
    }

    out_path = Path(str(args.out).strip() or "docs/baselines/diff_exec_vs_replay_latest.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path}")
    print(json.dumps(out["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

