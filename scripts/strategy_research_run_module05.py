"""Run Module 05 pack into research_state only when --write."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from strategy_research.iqta_maps.isolation import write_research_json
from strategy_research.iqta_maps.overview.build import build_module05_pack


def main() -> int:
    ap = argparse.ArgumentParser(description="Module 05 research pipeline (no live writes)")
    ap.add_argument("--state-dir", default=str(ROOT / "state_live"))
    ap.add_argument("--account-scope", default="live_demo")
    ap.add_argument("--data-dir", default="")
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()
    data_root = Path(args.data_dir) if str(args.data_dir).strip() else None
    pack = build_module05_pack(
        state_dir=Path(args.state_dir),
        account_scope=str(args.account_scope),
        data_root=data_root,
    )
    bundle = pack["bundle"]
    print(json.dumps(bundle, ensure_ascii=False, indent=2, default=str))
    if args.write:
        inv, gate, ledger, profiles, replay, overview = (
            pack["inventory"], pack["gate"], pack["ledger"],
            pack["profiles"], pack["replay"], pack["overview"],
        )
        write_research_json("r0/inventory_latest.json", inv)
        write_research_json("r0/isolation_gate_latest.json", gate)
        day = str(ledger.get("research_day") or overview.get("research_day") or "unknown")
        write_research_json(f"profit_ledger/snapshot_{day}.json", ledger)
        write_research_json("profit_ledger/latest.json", ledger)
        write_research_json(f"daily_profiles/profiles_{day}.json", profiles)
        write_research_json("daily_profiles/latest.json", profiles)
        write_research_json(f"replay/replay_{day}.json", replay)
        write_research_json("replay/latest.json", replay)
        write_research_json(f"overview/overview_{day}.json", overview)
        write_research_json("overview/latest.json", overview)
        write_research_json("pipeline/latest.json", bundle)
        print("wrote research_state/iqta_maps/{r0,profit_ledger,daily_profiles,replay,overview,pipeline}", file=sys.stderr)
    ok = bool(bundle.get("gate_ok")) and not bundle.get("failures")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
