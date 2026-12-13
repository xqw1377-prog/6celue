"""Shared live risk guards: kill switch, drawdown, parity gap."""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from engine.kill_switch import KillSwitch

logger = logging.getLogger(__name__)

_KILL: KillSwitch | None = None
_KILL_DIR: str = ""


def _env_truthy(name: str, default: str = "0") -> bool:
    return str(os.environ.get(name, default) or default).strip().lower() in {
        "1", "true", "yes", "y", "on",
    }


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)) or default)
    except (TypeError, ValueError):
        return float(default)


def kill_switch_enabled() -> bool:
    return _env_truthy("V5_KILL_SWITCH_ENABLE", "1")


def risk_fail_closed() -> bool:
    return _env_truthy("V5_RISK_FAIL_CLOSED", "1")


def get_kill_switch(state_dir: Path | str) -> KillSwitch:
    global _KILL, _KILL_DIR
    sdir = str(Path(state_dir))
    if _KILL is None or _KILL_DIR != sdir:
        flag = Path(state_dir) / "STOP.flag"
        _KILL = KillSwitch(
            max_drawdown_pct=_env_float("V5_KILL_SWITCH_MAX_DRAWDOWN_PCT", 0.25),
            max_parity_gap_pct=_env_float("V5_KILL_SWITCH_MAX_PARITY_GAP_PCT", 0.15),
            stop_flag_path=str(flag),
        )
        _KILL_DIR = sdir
    return _KILL


def _hwm_path(state_dir: Path | str | None) -> Path | None:
    if not state_dir:
        return None
    try:
        return Path(state_dir) / "equity_hwm.json"
    except Exception:
        return None


def _read_equity_hwm_doc(state_dir: Path | str | None) -> dict[str, Any]:
    p = _hwm_path(state_dir)
    if p is None or not p.is_file():
        return {}
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _read_equity_hwm(state_dir: Path | str | None) -> float:
    try:
        return max(0.0, float(_read_equity_hwm_doc(state_dir).get("peak_equity") or 0.0))
    except (TypeError, ValueError):
        return 0.0


def _ledger_transfer(state_dir: Path | str | None) -> float:
    """Cumulative TRANSFER from the day ledger. Deposits +, withdrawals −."""
    if not state_dir:
        return 0.0
    try:
        p = Path(state_dir) / "wallet_day_ledger.json"
        if not p.is_file():
            return 0.0
        obj = json.loads(p.read_text(encoding="utf-8"))
        inc = obj.get("exchange_income") or {}
        return float(inc.get("transfer") or 0.0)
    except Exception:
        return 0.0


def _hwm_is_foreign_to_live_wallet(
    state_dir: Path | str | None, *, stored: float, wallet: float
) -> bool:
    """Reject stale/paper HWM only when the exchange day ledger proves identity.

    Compare wallet to wallet. Open-position mark-to-market is not a mismatch.
    A large real drawdown must remain fail-closed. Reset is permitted only when
    the authoritative day ledger is reconciled, its latest wallet matches the
    live wallet, and both anchors are grossly incompatible with the HWM.
    """
    if not state_dir or stored <= 0 or wallet <= 0:
        return False
    try:
        obj = json.loads((Path(state_dir) / "wallet_day_ledger.json").read_text(encoding="utf-8"))
        book = obj.get("wallet") or {}
        recon = obj.get("recon") or {}
        wallet0 = float(book.get("wallet0") or 0.0)
        wallet1 = float(book.get("wallet1") or 0.0)
        if wallet0 <= 0 or wallet1 <= 0 or recon.get("aligned") is not True:
            return False
        if abs(wallet1 - wallet) / max(wallet1, wallet) > 0.02:
            return False
        live_hi = max(wallet0, wallet1, wallet)
        live_lo = min(wallet0, wallet1, wallet)
        return stored > live_hi * 2.0 or stored < live_lo * 0.5
    except Exception:
        return False


def _equity_untrusted_vs_ledger(state_dir: Path | str | None, *, wallet: float) -> bool:
    """True when the reconciled day ledger disagrees with the live wallet.

    Wallet versus equity always differs by unrealized PnL. That gap must not
    freeze the drawdown meter. Dry-run / default $10000 must not raise a live
    HWM, and must not be used as the identity proof that later wipes a real peak.
    """
    if not state_dir or wallet <= 0:
        return False
    try:
        obj = json.loads((Path(state_dir) / "wallet_day_ledger.json").read_text(encoding="utf-8"))
        book = obj.get("wallet") or {}
        recon = obj.get("recon") or {}
        wallet1 = float(book.get("wallet1") or 0.0)
        if wallet1 <= 0 or recon.get("aligned") is not True:
            return False
        return abs(wallet1 - wallet) / max(wallet1, wallet) > 0.02
    except Exception:
        return False


def _write_equity_hwm(
    state_dir: Path | str | None,
    *,
    peak: float,
    last: float,
    transfer_adj: float = 0.0,
    init_boundary: bool = False,
) -> None:
    p = _hwm_path(state_dir)
    if p is None:
        return
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(
                {
                    "peak_equity": float(peak),
                    "last_equity": float(last),
                    "transfer_adj": float(transfer_adj),
                    "init_boundary": bool(init_boundary),
                    "updated_ts": time.time(),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        tmp.replace(p)
    except Exception as e:
        logger.warning("[KILL_SWITCH] persist equity HWM failed: %s", e)


def _equity_drawdown_pct(state_writer: Any, state_dir: Path | str | None = None) -> float:
    """Peak-to-current drawdown. Negative when underwater. Missing equity raises.

    Transfers are stripped from the peak so a withdrawal is not trading DD.
    First observation without a file tags init_boundary and uses current equity.
    """
    bal = getattr(getattr(state_writer, "_state", None), "balance", None)
    if bal is None:
        raise ValueError("EQUITY_UNKNOWN")
    try:
        total = float(getattr(bal, "total_balance", 0.0) or 0.0)
        upnl = float(getattr(bal, "unrealized_pnl", 0.0) or 0.0)
    except (TypeError, ValueError) as e:
        raise ValueError("EQUITY_UNKNOWN") from e
    equity = total + upnl
    if equity <= 0 and total <= 0:
        raise ValueError("EQUITY_UNKNOWN")
    doc = _read_equity_hwm_doc(state_dir)
    stored = 0.0
    stored_xfer = 0.0
    try:
        stored = max(0.0, float(doc.get("peak_equity") or 0.0))
        stored_xfer = float(doc.get("transfer_adj") or 0.0)
    except (TypeError, ValueError):
        stored = 0.0
        stored_xfer = 0.0
    xfer = _ledger_transfer(state_dir)
    dx = xfer - stored_xfer
    init_boundary = False
    if _equity_untrusted_vs_ledger(state_dir, wallet=total):
        logger.error(
            "[KILL_SWITCH] untrusted wallet ignored for HWM: wallet=%.2f equity=%.2f stored=%.2f",
            total,
            equity,
            stored,
        )
        if stored <= 0:
            raise ValueError("EQUITY_UNKNOWN")
        peak = max(float(stored) + dx, float(stored))
        if peak <= 0:
            raise ValueError("EQUITY_UNKNOWN")
        try:
            last_ok = max(0.0, float(doc.get("last_equity") or 0.0))
        except (TypeError, ValueError):
            last_ok = 0.0
        ref = last_ok if last_ok > 0 else float(stored)
        frozen = (ref - peak) / peak
        live = (equity - peak) / peak
        # A bad print must not hide a deeper loss, and must not raise the peak.
        return min(frozen, live)
    if _hwm_is_foreign_to_live_wallet(state_dir, stored=stored, wallet=total):
        logger.error(
            "[KILL_SWITCH] foreign equity HWM reset: stored=%.2f live=%.2f",
            stored,
            equity,
        )
        stored = 0.0
        stored_xfer = xfer
    if stored <= 0:
        peak = float(equity)
        init_boundary = True
    else:
        peak = max(float(stored) + dx, float(equity))
        init_boundary = bool(doc.get("init_boundary")) and abs(dx) < 1e-12 and abs(peak - stored) < 1e-12
    if peak <= 0:
        raise ValueError("EQUITY_UNKNOWN")
    _write_equity_hwm(
        state_dir,
        peak=peak,
        last=equity,
        transfer_adj=xfer,
        init_boundary=init_boundary,
    )
    return (equity - peak) / peak


def _parity_gap_pct(state_dir: Path | str) -> tuple[str, float]:
    """Wallet vs local realized gap as fraction of morning wallet.

    Returns (OK, gap) or (UNKNOWN, 0.0). Parse/missing must not look like zero risk.
    """
    try:
        p = Path(state_dir) / "wallet_day_ledger.json"
        if not p.is_file():
            return "OK", 0.0
        obj = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(obj, dict):
            return "UNKNOWN", 0.0
        w = obj.get("wallet") or {}
        if not isinstance(w, dict):
            return "UNKNOWN", 0.0
        w0 = float(w.get("wallet0") or 0.0)
        if w0 <= 0:
            return "UNKNOWN", 0.0
        recon = obj.get("recon") or {}
        if isinstance(recon, dict) and recon.get("residual_wallet_minus_income") is not None:
            return "OK", float(recon.get("residual_wallet_minus_income") or 0.0) / w0
        if w.get("wallet_delta") is None:
            return "UNKNOWN", 0.0
        local_doc = obj.get("local") or {}
        if not isinstance(local_doc, dict) or local_doc.get("net") is None:
            return "UNKNOWN", 0.0
        wallet_delta = float(w.get("wallet_delta") or 0.0)
        gap = float(wallet_delta) - float(local_doc.get("net"))
        return "OK", gap / w0
    except Exception:
        return "UNKNOWN", 0.0


def evaluate_kill_switch(*, state_writer: Any, state_dir: Path | str) -> tuple[bool, str]:
    if not kill_switch_enabled():
        return False, ""
    ks = get_kill_switch(state_dir)
    if ks.is_active:
        return True, str(ks.state.reason or "KILL_SWITCH_ACTIVE")
    dd = _equity_drawdown_pct(state_writer, state_dir)
    gap_status, pgap = _parity_gap_pct(state_dir)
    if gap_status == "UNKNOWN":
        logger.error("[KILL_SWITCH] PARITY_GAP_UNKNOWN — block new risk, do not treat as 0")
        return True, "PARITY_GAP_UNKNOWN"
    stop, reason = ks.check(current_drawdown=dd, parity_gap=pgap)
    if stop:
        logger.critical("[KILL_SWITCH] TRIGGERED: %s (dd=%.2f%% gap=%.2f%%)", reason, dd * 100, pgap * 100)
    return stop, reason


def kill_switch_blocks_opens(*, state_writer: Any, state_dir: Path | str) -> tuple[bool, str]:
    try:
        return evaluate_kill_switch(state_writer=state_writer, state_dir=state_dir)
    except Exception as e:
        logger.error("[KILL_SWITCH] evaluate failed: %s", e)
        if risk_fail_closed():
            return True, f"KillSwitchCheckFailed:{e}"
        return False, ""


def apply_protection_unknown_event_state(*, state_dir: Path | str, symbol: str) -> None:
    """Stop new opens when a live stop cannot be confirmed. Do not flatten."""
    try:
        from dashboard.state import read_event_state, write_event_state

        es = read_event_state(state_dir=Path(state_dir))
        if es.mode in {"PANIC_EXIT", "REDUCE_ONLY"}:
            return
        es.mode = "REDUCE_ONLY"
        es.reason = f"ProtectionBookUnknown:{symbol}"
        es.requested_by = "protection_book"
        es.updated_at = time.time()
        write_event_state(es, state_dir=Path(state_dir))
    except Exception as e:
        logger.warning("[PROTECTION] failed to write REDUCE_ONLY: %s", e)


def release_protection_unknown_event_state(*, state_dir: Path | str) -> None:
    """Clear only the protection-book REDUCE_ONLY after the book is confirmed again."""
    try:
        from dashboard.state import read_event_state, write_event_state

        es = read_event_state(state_dir=Path(state_dir))
        if str(es.mode or "") != "REDUCE_ONLY":
            return
        if str(es.requested_by or "") != "protection_book":
            return
        if not str(es.reason or "").startswith("ProtectionBookUnknown:"):
            return
        es.mode = "NORMAL"
        es.reason = "ProtectionBookUnknown:recovered"
        es.requested_by = "protection_book"
        es.updated_at = time.time()
        write_event_state(es, state_dir=Path(state_dir))
        logger.warning("[PROTECTION] book confirmed again — REDUCE_ONLY released")
    except Exception as e:
        logger.exception("[PROTECTION] failed to release REDUCE_ONLY: %s", e)


def apply_kill_switch_event_state(*, state_dir: Path | str, reason: str) -> None:
    try:
        from dashboard.state import read_event_state, write_event_state

        es = read_event_state(state_dir=Path(state_dir))
        if es.mode in {"PANIC_EXIT", "REDUCE_ONLY"} and "KillSwitch" in str(es.reason or ""):
            return
        es.mode = "REDUCE_ONLY"
        es.reason = f"KillSwitch:{reason}"
        es.requested_by = "risk_guards"
        es.updated_at = time.time()
        write_event_state(es, state_dir=Path(state_dir))
    except Exception as e:
        logger.warning("[KILL_SWITCH] failed to write event_state: %s", e)
