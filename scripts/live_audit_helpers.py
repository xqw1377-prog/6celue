"""Shared read-only helpers for MR resume / exec-safety acceptance scripts."""
from __future__ import annotations

import re
import time
from datetime import datetime
from typing import Any

_LOG_TS = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")


def parse_live_log_line_ts(line: str) -> float | None:
    m = _LOG_TS.match(line)
    if not m:
        return None
    try:
        dt = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
        return time.mktime(dt.timetuple())
    except ValueError:
        return None


def local_open_symbols(state_doc: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for sym, ag in (state_doc.get("agents") or {}).items():
        if not isinstance(ag, dict):
            continue
        qty = float(ag.get("position_qty") or 0.0)
        if ag.get("position_open") and abs(qty) > 1e-12:
            out.append(str(ag.get("symbol") or sym).upper())
    return sorted(set(out))


def cached_exchange_open_symbols(state_doc: dict[str, Any]) -> list[str]:
    eps = state_doc.get("exchange_positions") or {}
    if not isinstance(eps, dict):
        return []
    syms: list[str] = []
    for sym, ep in eps.items():
        if not isinstance(ep, dict):
            continue
        try:
            qty = abs(float(ep.get("quantity", ep.get("positionAmt", 0)) or 0.0))
        except (TypeError, ValueError):
            qty = 0.0
        if qty > 1e-12:
            syms.append(str(sym).upper())
    return sorted(set(syms))


def reconcile_local_exchange(
    state_doc: dict[str, Any],
    *,
    exchange_symbols: list[str] | None,
    exchange_error: str = "",
    boot_wall_ts: float = 0.0,
    warmup_grace_s: float = 900.0,
) -> dict[str, Any]:
    """PASS when local open set matches exchange (API or authoritative cache)."""
    local = local_open_symbols(state_doc)
    book = str(state_doc.get("positions_book_status") or "")
    ex = sorted(set(s.upper() for s in (exchange_symbols or []) if s))
    boot = float(boot_wall_ts or 0.0)
    now = time.time()
    book_ts = float(state_doc.get("positions_book_ts") or 0.0)

    def _warmup_pending(target: list[str]) -> bool:
        if local or not target:
            return False
        if boot <= 0:
            return False
        if now - boot <= float(warmup_grace_s):
            return True
        if book_ts > 0 and book_ts < boot - 1.0:
            return True
        return False

    if ex:
        ok = local == ex
        if not ok and _warmup_pending(ex):
            return {
                "status": "WARMUP",
                "method": "live_api",
                "local_opens": local,
                "exchange_symbols": ex,
                "aligned": False,
                "note": "post_boot_sequential_adoption",
            }
        return {
            "status": "PASS" if ok else "FAIL",
            "method": "live_api",
            "local_opens": local,
            "exchange_symbols": ex,
            "aligned": ok,
        }

    cached = cached_exchange_open_symbols(state_doc)
    if book == "AUTHORITATIVE" and cached:
        ok = local == cached
        if not ok and _warmup_pending(cached):
            return {
                "status": "WARMUP",
                "method": "state_cache_authoritative",
                "local_opens": local,
                "exchange_symbols": cached,
                "aligned": False,
                "exchange_error": exchange_error[:200] if exchange_error else "",
                "note": "post_boot_sequential_adoption",
            }
        return {
            "status": "PASS" if ok else "FAIL",
            "method": "state_cache_authoritative",
            "local_opens": local,
            "exchange_symbols": cached,
            "aligned": ok,
            "exchange_error": exchange_error[:200] if exchange_error else "",
        }

    if not local and not ex and not cached:
        return {
            "status": "PASS",
            "method": "flat",
            "local_opens": local,
            "exchange_symbols": [],
            "aligned": True,
        }

    return {
        "status": "FAIL" if local else "NOT_EVALUATED",
        "method": "exchange_unavailable",
        "local_opens": local,
        "exchange_symbols": [],
        "aligned": False,
        "exchange_error": exchange_error[:200] if exchange_error else "no_api_or_cache",
    }


def event_mode_gate(es: dict[str, Any], run_env: dict[str, Any]) -> dict[str, Any]:
    mode = str(es.get("mode") or "").upper()
    dno = bool((run_env.get("risk_flags") or {}).get("disable_new_opens"))
    if mode == "NORMAL" and not dno:
        return {
            "status": "PASS",
            "mode": mode,
            "disable_new_opens": dno,
            "contract": "production_opens_allowed",
        }
    if mode == "REDUCE_ONLY":
        return {
            "status": "NOT_EVALUATED",
            "mode": mode,
            "disable_new_opens": dno,
            "contract": "pre_resume_reduce_only_hold",
            "note": "Skipped in aggregate while MR resume already in NORMAL",
        }
    return {
        "status": "FAIL",
        "mode": mode,
        "disable_new_opens": dno,
        "contract": "unsafe_or_blocked",
    }


def count_positions_unknown_log_lines_since_boot(
    log_paths: list[Any],
    boot_wall_ts: float,
) -> int:
    unknown = 0
    for lp in log_paths:
        try:
            f = lp.open(encoding="utf-8", errors="replace")
        except OSError:
            continue
        with f:
            for line in f:
                if "POSITIONS_UNKNOWN reason=" not in line:
                    continue
                ts = parse_live_log_line_ts(line)
                if ts is None or ts < boot_wall_ts - 5:
                    continue
                unknown += 1
    return unknown
