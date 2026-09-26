"""Static isolation gates: import graph, protected-file hashes, idle import."""

from __future__ import annotations

import ast
import hashlib
import os
import socket
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from strategy_research.iqta_maps.contracts import research_output_envelope
from strategy_research.iqta_maps.isolation import (
    LIVE_SCAN_ROOTS,
    PROTECTED_MAIN_CHAIN_REL,
    RESEARCH_BLOCKED_IMPORTS,
    repo_root,
)


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def protected_file_hashes(*, root: Path | None = None) -> dict[str, dict[str, Any]]:
    base = root or repo_root()
    out: dict[str, dict[str, Any]] = {}
    for rel in PROTECTED_MAIN_CHAIN_REL:
        p = base / rel
        if not p.exists():
            out[rel] = {"exists": False, "sha256": None, "size_bytes": 0}
            continue
        out[rel] = {
            "exists": True,
            "sha256": sha256_file(p),
            "size_bytes": p.stat().st_size,
        }
    return out


def hashes_match(a: dict[str, dict[str, Any]], b: dict[str, dict[str, Any]]) -> bool:
    if set(a) != set(b):
        return False
    for k, va in a.items():
        vb = b.get(k) or {}
        if va.get("sha256") != vb.get("sha256"):
            return False
    return True


def _iter_py_files(path: Path) -> list[Path]:
    if path.is_file() and path.suffix == ".py":
        return [path]
    if path.is_file():
        return []
    if not path.exists():
        return []
    return [p for p in path.rglob("*.py") if p.is_file()]


def _imported_names(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(str(alias.name or ""))
        elif isinstance(node, ast.ImportFrom):
            mod = str(node.module or "")
            if mod:
                names.add(mod)
    return names


def _hits_prefix(name: str, prefixes: tuple[str, ...]) -> str | None:
    for prefix in prefixes:
        if name == prefix or name.startswith(prefix + "."):
            return prefix
    return None


def scan_live_must_not_import_research(*, root: Path | None = None) -> list[dict[str, str]]:
    base = root or repo_root()
    hits: list[dict[str, str]] = []
    for rel in LIVE_SCAN_ROOTS:
        p = base / rel
        if rel.endswith(".ps1"):
            txt = p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""
            if "strategy_research" in txt:
                hits.append({"file": rel, "import": "strategy_research", "kind": "ps1_text"})
            continue
        for py in _iter_py_files(p):
            try:
                tree = ast.parse(py.read_text(encoding="utf-8", errors="replace"))
            except SyntaxError:
                continue
            for name in _imported_names(tree):
                if name == "strategy_research" or name.startswith("strategy_research."):
                    hits.append(
                        {
                            "file": str(py.relative_to(base)).replace("\\", "/"),
                            "import": name,
                            "kind": "python",
                        }
                    )
    return hits


def scan_research_must_not_import_execution(*, root: Path | None = None) -> list[dict[str, str]]:
    base = root or repo_root()
    pkg = base / "strategy_research"
    hits: list[dict[str, str]] = []
    for py in _iter_py_files(pkg):
        try:
            tree = ast.parse(py.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        for name in _imported_names(tree):
            hit = _hits_prefix(name, RESEARCH_BLOCKED_IMPORTS)
            if hit:
                hits.append(
                    {
                        "file": str(py.relative_to(base)).replace("\\", "/"),
                        "import": name,
                        "blocked": hit,
                    }
                )
    return hits


class _SocketProbe(Exception):
    pass


def assert_import_idle() -> dict[str, Any]:
    """Import research package; threads and sockets must not start."""
    before = {t.ident for t in threading.enumerate()}
    orig = socket.socket

    def _blocked(*_a, **_k):  # type: ignore[no-untyped-def]
        raise _SocketProbe("research import attempted a network socket")

    socket.socket = _blocked  # type: ignore[assignment]
    try:
        import importlib

        importlib.invalidate_caches()
        import strategy_research.iqta_maps as pkg  # noqa: F401
        import strategy_research.iqta_maps.profit_ledger.build as _b  # noqa: F401
        import strategy_research.iqta_maps.daily_profiles.build as _d  # noqa: F401
    finally:
        socket.socket = orig  # type: ignore[assignment]
    after = {t.ident for t in threading.enumerate()}
    spawned = after - before
    if spawned:
        raise RuntimeError(f"research import started threads: {spawned}")
    return {"threads_before": len(before), "threads_after": len(after), "socket_blocked": True}


def build_isolation_gate_report(
    *,
    start_hashes: dict[str, dict[str, Any]] | None = None,
    end_hashes: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    live_hits = scan_live_must_not_import_research()
    research_hits = scan_research_must_not_import_execution()
    current = protected_file_hashes()
    start = start_hashes or current
    end = end_hashes or current
    idle: dict[str, Any] = {}
    idle_err = ""
    try:
        idle = assert_import_idle()
    except Exception as exc:
        idle_err = str(exc)
    return research_output_envelope(
        schema="r0_isolation_gate_v1",
        generated_at_utc=datetime.now(timezone.utc).isoformat(),
        live_import_research_hits=live_hits,
        research_import_execution_hits=research_hits,
        live_import_research_ok=len(live_hits) == 0,
        research_import_execution_ok=len(research_hits) == 0,
        import_idle=idle,
        import_idle_ok=not idle_err,
        import_idle_error=idle_err or None,
        protected_hashes_start=start,
        protected_hashes_end=end,
        protected_hashes_match=hashes_match(start, end),
        pid=os.getpid(),
        note="zero_reference_is_not_proof_of_unmodified; hashes are the unmodified evidence",
    )
