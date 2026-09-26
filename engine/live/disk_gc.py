"""Live disk GC: drop stale tmp files and cap append-only traces.

The live process fills the disk with (1) leftover atomic-write temps after
failed replace, (2) unbounded jsonl traces, (3) old redirected live_*.log
files. This module is safe to call from heartbeat: it never deletes
state.json / event_state / trades ledger / current live log / market data.
"""
from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_PROTECTED_NAMES = {
    "state.json",
    "event_state.json",
    "live.pid",
    "kill_switch.json",
    "kill_switch.flag",
    "strategy_paths.json",
    "open_allow_symbols.json",
}

_LAST_RUN_TS = 0.0

_JSONL_CAP_MB = {
    "execution_events.jsonl": 8.0,
    "regime_trace.jsonl": 4.0,
    "orthogonal_shadow.jsonl": 4.0,
    "portfolio_regime_shadow.jsonl": 4.0,
    "regime_router_shadow.jsonl": 4.0,
    "regime_router_trend_shadow.jsonl": 2.0,
    "capital_opportunity_shadow.jsonl": 2.0,
    "trend_continuation_shadow.jsonl": 2.0,
    "p0_j1_disagreement.jsonl": 2.0,
    "signals.jsonl": 8.0,
    "mr_premise_ledger.jsonl": 4.0,
    "open_permission_shadow.jsonl": 4.0,
    "wallet_day_ledger.jsonl": 4.0,
    "equity_snapshots.jsonl": 8.0,
    "exit_audit_live.jsonl": 4.0,
    "exit_audit_replay.jsonl": 2.0,
    "stoploss_audit.jsonl": 4.0,
    "takeprofit_audit.jsonl": 2.0,
    "entry_audit.jsonl": 4.0,
    "trend_book.jsonl": 8.0,
    "trend_latency.jsonl": 4.0,
    "fill_ledger.jsonl": 16.0,
    "exchange_trade_book.jsonl": 16.0,
    "trades.jsonl": 32.0,
    "alerts.jsonl": 4.0,
}


def _truthy(name: str, default: str = "1") -> bool:
    return str(os.environ.get(name, default) or default).strip().lower() in {
        "1", "true", "yes", "y", "on",
    }


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)) or default)
    except (TypeError, ValueError):
        return float(default)


def _env_int(name: str, default: int) -> int:
    try:
        return int(float(os.environ.get(name, str(default)) or default))
    except (TypeError, ValueError):
        return int(default)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _is_stale_tmp_name(name: str) -> bool:
    n = str(name or "")
    if n in _PROTECTED_NAMES:
        return False
    if n.endswith(".lock"):
        return False
    if n.startswith(".writetest."):
        return True
    if ".tmp." in n:
        return True
    if n.endswith(".tmp") or n.endswith(".gctmp"):
        return True
    return False


def _unlink(path: Path) -> bool:
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def _sweep_stale_tmps(root: Path, *, now: float, min_age_s: float) -> dict[str, Any]:
    removed = 0
    bytes_freed = 0
    if not root.is_dir():
        return {"removed": 0, "bytes": 0}
    for p in root.rglob("*"):
        try:
            if not p.is_file():
                continue
            if not _is_stale_tmp_name(p.name):
                continue
            age = now - float(p.stat().st_mtime)
            if age < min_age_s:
                continue
            size = int(p.stat().st_size or 0)
            if _unlink(p):
                removed += 1
                bytes_freed += size
        except OSError:
            continue
    return {"removed": removed, "bytes": bytes_freed}


def _trim_jsonl_to_bytes(path: Path, max_bytes: int) -> int:
    """Keep the tail of an append-only jsonl. Returns bytes removed."""
    try:
        size = int(path.stat().st_size or 0)
    except OSError:
        return 0
    if size <= max_bytes or max_bytes <= 0:
        return 0
    try:
        with open(path, "rb") as f:
            f.seek(max(0, size - int(max_bytes)))
            data = f.read()
    except OSError:
        return 0
    nl = data.find(b"\n")
    if 0 <= nl < len(data) - 1:
        data = data[nl + 1 :]
    tmp = path.parent / f"{path.name}.gctmp"
    try:
        tmp.write_bytes(data)
        os.replace(str(tmp), str(path))
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return 0
    return max(0, size - len(data))


def _cap_jsonl_files(state_dir: Path) -> dict[str, Any]:
    trimmed = 0
    bytes_freed = 0
    default_mb = max(1.0, _env_float("V5_DISK_GC_JSONL_MAX_MB", 8.0))
    for p in state_dir.rglob("*.jsonl"):
        try:
            if not p.is_file():
                continue
            cap_mb = float(_JSONL_CAP_MB.get(p.name, default_mb))
            if p.name == "trades.jsonl":
                cap_mb = max(cap_mb, 16.0)
            max_bytes = int(cap_mb * 1024 * 1024)
            freed = _trim_jsonl_to_bytes(p, max_bytes)
            if freed > 0:
                trimmed += 1
                bytes_freed += freed
        except OSError:
            continue
    return {"trimmed": trimmed, "bytes": bytes_freed}


def _sweep_old_live_logs(logs_dir: Path, *, now: float, keep_days: float) -> dict[str, Any]:
    removed = 0
    bytes_freed = 0
    if not logs_dir.is_dir():
        return {"removed": 0, "bytes": 0}
    files = [p for p in logs_dir.glob("live_*.log") if p.is_file()]
    if not files:
        return {"removed": 0, "bytes": 0}
    newest = max(files, key=lambda p: p.stat().st_mtime)
    keep_names = {newest.name}
    if newest.name.endswith(".out.log"):
        keep_names.add(newest.name.replace(".out.log", ".err.log"))
    elif newest.name.endswith(".err.log"):
        keep_names.add(newest.name.replace(".err.log", ".out.log"))
    keep_s = max(0.0, float(keep_days)) * 86400.0
    for p in files:
        try:
            if p.name in keep_names:
                continue
            age = now - float(p.stat().st_mtime)
            if age < keep_s:
                continue
            size = int(p.stat().st_size or 0)
            if _unlink(p):
                removed += 1
                bytes_freed += size
        except OSError:
            continue
    return {"removed": removed, "bytes": bytes_freed}


def _sweep_rotated_python_logs(log_dir: Path, *, keep_backups: int) -> dict[str, Any]:
    removed = 0
    bytes_freed = 0
    if not log_dir.is_dir():
        return {"removed": 0, "bytes": 0}
    keep_n = max(1, int(keep_backups))
    for p in log_dir.glob("trading_system.log.*"):
        try:
            suffix = p.name.rsplit(".", 1)[-1]
            n = int(suffix)
        except (TypeError, ValueError):
            continue
        if n <= keep_n:
            continue
        try:
            size = int(p.stat().st_size or 0)
            if _unlink(p):
                removed += 1
                bytes_freed += size
        except OSError:
            continue
    return {"removed": removed, "bytes": bytes_freed}


def run_disk_gc(state_dir: Path | str, *, now: float | None = None, force: bool = False) -> dict[str, Any]:
    """Run one GC pass. `force` ignores the interval throttle."""
    global _LAST_RUN_TS
    ts = float(now if now is not None else time.time())
    interval = max(15.0, _env_float("V5_DISK_GC_INTERVAL_S", 60.0))
    if (not force) and _LAST_RUN_TS > 0 and (ts - _LAST_RUN_TS) < interval:
        return {"skipped": True, "reason": "throttled"}
    if not _truthy("V5_DISK_GC_ENABLE", "1"):
        return {"skipped": True, "reason": "disabled"}
    root = Path(state_dir)
    if not str(root):
        return {"skipped": True, "reason": "no_state_dir"}
    tmp_age = max(30.0, _env_float("V5_DISK_GC_TMP_AGE_S", 120.0))
    keep_days = max(0.25, _env_float("V5_DISK_GC_LIVE_LOG_DAYS", 2.0))
    keep_backups = max(1, _env_int("V5_DISK_GC_LOG_BACKUPS", 2))
    tmp = _sweep_stale_tmps(root, now=ts, min_age_s=tmp_age)
    jsonl = _cap_jsonl_files(root)
    live_logs = _sweep_old_live_logs(root / "logs", now=ts, keep_days=keep_days)
    py_logs = _sweep_rotated_python_logs(_repo_root() / "logs", keep_backups=keep_backups)
    _LAST_RUN_TS = ts
    bytes_freed = int(tmp["bytes"] + jsonl["bytes"] + live_logs["bytes"] + py_logs["bytes"])
    out = {
        "skipped": False,
        "tmp": tmp,
        "jsonl": jsonl,
        "live_logs": live_logs,
        "python_logs": py_logs,
        "bytes_freed": bytes_freed,
    }
    if bytes_freed > 0 or int(tmp["removed"] or 0) > 0:
        logger.warning(
            "[DISK_GC] freed=%.1fMB tmp=%s jsonl=%s live_logs=%s py_logs=%s",
            bytes_freed / (1024 * 1024),
            tmp["removed"],
            jsonl["trimmed"],
            live_logs["removed"],
            py_logs["removed"],
        )
    return out


def maybe_run_disk_gc(state_dir: Path | str) -> dict[str, Any]:
    try:
        return run_disk_gc(state_dir, force=False)
    except Exception as e:
        logger.warning("[DISK_GC] failed: %s", e)
        return {"skipped": True, "reason": f"error:{type(e).__name__}"}


def reset_disk_gc_throttle() -> None:
    global _LAST_RUN_TS
    _LAST_RUN_TS = 0.0
