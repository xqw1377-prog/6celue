from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from engine.strategy_pack import pack_from_strategy_chain_report, write_strategy_pack  # noqa: E402


def _resolve_report_path(raw: str | None) -> Path:
    if raw and str(raw).strip():
        p = Path(str(raw).strip())
        if p.exists():
            return p

    preferred = _ROOT / "docs" / "baselines" / "strategy_chain_latest.json"
    if preferred.exists():
        return preferred

    base = _ROOT / "docs" / "baselines"
    cands = sorted(
        [p for p in base.glob("strategy_chain*.json") if p.is_file()],
        key=lambda x: x.stat().st_mtime,
        reverse=True,
    )
    if cands:
        return cands[0]

    raise FileNotFoundError(
        "找不到策略链报告 JSON。请先在 dashboard 的“策略链”里点一次“运行复跑并生成报告”，"
        "或先跑 scripts/strategy_chain_daily_rerun.py 生成 docs/baselines/strategy_chain_*.json"
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", default="", help="策略链 report JSON 路径（不传则自动找 latest/最新一份）")
    ap.add_argument("--out", default="", help="输出 strategy_pack.json 路径")
    args = ap.parse_args()

    report_path = _resolve_report_path(args.report)
    report = json.loads(report_path.read_text(encoding="utf-8"))
    pack = pack_from_strategy_chain_report(report)

    out = str(args.out or "").strip()
    if not out:
        out = str((_ROOT / "state_live" / "strategy_pack.json"))
    path = write_strategy_pack(pack, out)
    print(json.dumps({"ok": True, "report": str(report_path), "out": path, "pack": pack.__dict__}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
