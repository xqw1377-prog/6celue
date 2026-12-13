"""离线评估。只读事件文件，只写本地研究结果，不连接交易所。"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from shadow_exit_overlay.config import load_config
from shadow_exit_overlay.overlay import Book, evaluate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="shadow_exit_overlay")
    sub = parser.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="离线重放脱敏事件，写出账本和日摘要")
    run.add_argument("--events", required=True, help="JSONL 事件文件")
    run.add_argument("--out", required=True, help="输出目录")
    run.add_argument("--state", default=None, help="状态文件，默认为 OUT/state.json")
    run.add_argument("--synthetic", action="store_true", help="强制把本次输入标成示例，不能当实盘")
    run.add_argument("--funding-coverage", choices=("auto", "none_expected"), default="auto")
    run.add_argument("--collection-started-at", default=None, help="采集开始的带时区时间。不传则没有 forward")
    run.add_argument("--code-sha", default=None, help="运行者实际执行的代码 SHA。库不会自己声称已部署")

    sub.add_parser("hash", help="打印冻结配置哈希")

    args = parser.parse_args(argv)
    if args.cmd == "hash":
        config = load_config()
        json.dump(
            {
                "version": config.version,
                "config_hash": config.config_hash,
                "rules_frozen_at": config.rules_frozen_at,
                "forward_effective": False,
                "collection_started_at": None,
            },
            sys.stdout,
            ensure_ascii=False,
            sort_keys=True,
        )
        sys.stdout.write("\n")
        return 0
    try:
        written = run_files(
            events_path=Path(args.events),
            out_dir=Path(args.out),
            state_path=Path(args.state) if args.state else None,
            synthetic=bool(args.synthetic),
            funding_mode=args.funding_coverage,
            collection_started_at=args.collection_started_at,
            code_sha=args.code_sha,
        )
    except ValueError as exc:
        sys.stderr.write(str(exc) + "\n")
        return 2
    json.dump(
        {
            "ok": True,
            "config_hash": written["config_hash"],
            "sample_role": written["sample_role"],
            "positions": written["coverage"]["positions"],
            "validated_edge_claim": None,
            "improvement_pct": None,
            "forward_effective": written["forward_effective"],
            "out": str(Path(args.out)),
        },
        sys.stdout,
        ensure_ascii=False,
        sort_keys=True,
    )
    sys.stdout.write("\n")
    return 0


def run_files(
    *,
    events_path: Path,
    out_dir: Path,
    state_path: Path | None,
    synthetic: bool,
    funding_mode: str,
    collection_started_at: str | None,
    code_sha: str | None,
) -> dict[str, Any]:
    raw = events_path.read_bytes()
    text = raw.decode("utf-8")
    stripped = text.lstrip()
    if stripped.startswith("["):
        raise ValueError("只接受 JSONL。不要用 JSON 数组，避免和别的导出混在一起。")
    events = _load_jsonl(text)
    digest = hashlib.sha256(raw).hexdigest()
    config = load_config()
    out_dir.mkdir(parents=True, exist_ok=True)
    path = state_path or (out_dir / "state.json")
    state: dict[str, Any] | None = None
    if path.exists():
        state = json.loads(path.read_text(encoding="utf-8"))
        if state.get("config_hash") != config.config_hash:
            raise ValueError("state_config_hash_mismatch")
        if state.get("funding_mode") != funding_mode:
            raise ValueError("funding_mode_mismatch")
        if (state.get("collection_started_at") or None) != (collection_started_at or None):
            raise ValueError("collection_start_mismatch")
    book, summary = evaluate(
        events,
        state=state,
        config=config,
        synthetic=synthetic,
        funding_mode=funding_mode,
        collection_started_at=collection_started_at,
        code_sha=code_sha,
        input_sha256=digest,
    )
    _write_outputs(out_dir, path, book, summary)
    return summary


def _load_jsonl(text: str) -> list[Any]:
    events: list[Any] = []
    for index, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            digest = hashlib.sha256(line.encode("utf-8")).hexdigest()[:16]
            events.append(
                {
                    "event_id": f"malformed-{index}-{digest}",
                    "event_type": "malformed",
                    "line": index,
                }
            )
    return events


def _write_outputs(out_dir: Path, state_path: Path, book: Book, summary: dict[str, Any]) -> None:
    _dump_json(out_dir / "daily_summary.json", summary)
    _dump_jsonl(out_dir / "position_ledger.jsonl", book.rows())
    _dump_jsonl(out_dir / "event_audit.jsonl", book.audits)
    _dump_jsonl(out_dir / "equity_curve.jsonl", book.equity)
    _dump_json(state_path, book.to_dict())


def _dump_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def _dump_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    body = "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows)
    path.write_text(body, encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
