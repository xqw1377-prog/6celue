"""R0: path guards and import hygiene for research processes."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]

_FORBIDDEN_WRITE_REL = (
    "state_live",
    "config/strategies",
    "outputs/strategy_paths",
)

_ALLOW_FORBIDDEN_TEST = "IQTA_MAPS_ALLOW_FORBIDDEN_WRITE_TEST"

PROTECTED_MAIN_CHAIN_REL = (
    "engine/live/agent.py",
    "engine/live/orchestrator.py",
    "engine/live/order_worker.py",
    "engine/live/exec_submit.py",
    "engine/trader.py",
    "engine/capital_opportunity.py",
    "scripts/start_live14.ps1",
    "dashboard/app.py",
    "main_v5.py",
)

LIVE_SCAN_ROOTS = (
    "engine/live",
    "engine/trader.py",
    "engine/capital_opportunity.py",
    "main_v5.py",
    "scripts/start_live14.ps1",
)

RESEARCH_BLOCKED_IMPORTS = (
    "engine.live.agent",
    "engine.live.order_worker",
    "engine.live.exec_submit",
    "engine.live.orchestrator",
    "exchange.binance_client",
    "exchange.client",
)


def repo_root() -> Path:
    return _REPO_ROOT


def research_state_root() -> Path:
    custom = os.environ.get("IQTA_MAPS_RESEARCH_STATE_DIR", "").strip()
    if custom:
        return Path(custom).expanduser().resolve()
    return (_REPO_ROOT / "research_state" / "iqta_maps").resolve()


def forbidden_write_prefixes() -> tuple[Path, ...]:
    root = repo_root()
    return tuple((root / rel).resolve() for rel in _FORBIDDEN_WRITE_REL)


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def assert_research_write_path(path: Path | str) -> Path:
    """Research writes must resolve inside research_state/iqta_maps (follows symlinks)."""
    if os.environ.get(_ALLOW_FORBIDDEN_TEST, "").strip().lower() in ("1", "true", "yes"):
        return Path(path).expanduser().resolve()
    target = Path(path).expanduser().resolve()
    allow = research_state_root()
    if not _is_relative_to(target, allow):
        raise PermissionError(
            f"research write blocked: {target} is outside allowed root {allow}"
        )
    for forbidden in forbidden_write_prefixes():
        if _is_relative_to(target, forbidden):
            raise PermissionError(
                f"research write blocked: {target} is under forbidden prefix {forbidden}"
            )
    return target


def assert_read_only_mount(path: Path | str, label: str = "data_mount") -> Path:
    del label
    return Path(path).expanduser().resolve()


def check_no_live_execution_import(module_name: str) -> None:
    name = str(module_name or "")
    for prefix in RESEARCH_BLOCKED_IMPORTS:
        if name == prefix or name.startswith(prefix + "."):
            raise ImportError(f"research import blocked: {name}")


def write_research_json(rel: str | Path, payload: dict[str, Any]) -> Path:
    """Atomic JSON write under research_state/iqta_maps only."""
    rel_path = Path(rel)
    target = rel_path if rel_path.is_absolute() else (research_state_root() / rel_path)
    target = assert_research_write_path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = assert_research_write_path(target.with_name(target.name + ".tmp"))
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)
    return target
