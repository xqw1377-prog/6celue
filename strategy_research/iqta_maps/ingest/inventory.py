"""R0 read-only audit: what exists, what writes where — does not modify live."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from strategy_research.iqta_maps.contracts import research_output_envelope
from strategy_research.iqta_maps.isolation import forbidden_write_prefixes, repo_root


# Documented strategy-chain scripts and whether they write live (for human review, not auto-restore).
_STRATEGY_CHAIN_SCRIPT_AUDIT: list[dict[str, Any]] = [
    {
        "script": "scripts/run_strategy_chain_daily_pipeline.py",
        "exists_check": True,
        "writes_state_live": False,
        "writes_outputs": True,
        "spawns_children": True,
        "notes": "Orchestrator only; child scripts must be audited individually before enable.",
    },
    {
        "script": "scripts/run_daily_kline_factor_library.py",
        "exists_check": True,
        "writes_state_live": False,
        "writes_outputs": True,
        "notes": "Missing in repo → do not auto-restore without side-effect review.",
    },
    {
        "script": "scripts/run_coin_optimize_30d.py",
        "exists_check": True,
        "writes_state_live": "conditional_strategy_paths",
        "notes": "EXCLUDED from Module 05 phase 1 — no production param writeback.",
    },
]


def _file_meta(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"exists": False}
    st = path.stat()
    return {
        "exists": True,
        "size_bytes": st.st_size,
        "mtime_utc": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
    }


def build_r0_inventory(*, state_dir: Path | None = None) -> dict[str, Any]:
    root = repo_root()
    state = Path(state_dir).expanduser().resolve() if state_dir else (root / "state_live")

    read_sources = {
        "run_env.json": _file_meta(state / "run_env.json"),
        "trades.jsonl": _file_meta(state / "trades.jsonl"),
        "exchange_trade_book.jsonl": _file_meta(state / "exchange_trade_book.jsonl"),
        "wallet_day_ledger.json": _file_meta(state / "wallet_day_ledger.json"),
        "execution_events.jsonl": _file_meta(state / "execution_events.jsonl"),
    }

    scripts: list[dict[str, Any]] = []
    for rec in _STRATEGY_CHAIN_SCRIPT_AUDIT:
        p = root / str(rec["script"])
        row = dict(rec)
        row["exists"] = p.exists()
        scripts.append(row)

    return research_output_envelope(
        schema="r0_inventory_v1",
        generated_at_utc=datetime.now(timezone.utc).isoformat(),
        main_trading_chain_touched=False,
        isolation={
            "forbidden_write_prefixes": [str(p) for p in forbidden_write_prefixes()],
            "research_output_root": str(root / "research_state" / "iqta_maps"),
            "live_imports_iqta_maps": False,
        },
        read_only_state_dir=str(state),
        data_sources=read_sources,
        strategy_chain_script_audit=scripts,
        isolation_gate_script="scripts/strategy_research_isolation_gate.py",
        rulings_doc="docs/strategy_research/MODULE05_RULINGS_AND_CONTRACT_V1.md",
    )
