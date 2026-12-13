"""Hermes take-profit audit: peak ROI drawdown → KEEP / TIGHTEN / EXIT."""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from engine.exception_tracker import EXCEPTION_LOG
from engine.hermes_auditor import hermes_chat_completion
from engine.hermes_async import submit as _async_submit
from engine.v5_state_dir import resolve_v5_state_dir

DecisionType = Literal["KEEP", "TIGHTEN", "EXIT"]


@dataclass(frozen=True)
class TakeProfitAuditDecision:
    audit_id: str
    best_roi_pct: float
    current_roi_pct: float
    drawdown_pct: float
    score: float
    decision: DecisionType
    tighten_pct: float
    model_used: str
    reason: str
    snapshot: dict[str, Any]


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
        if x != x:
            return default
        return x
    except Exception:
        return default


def _env_flag(key: str, default: str = "0") -> bool:
    return str(os.environ.get(key, default) or "").strip().lower() in {"1", "true", "yes", "y", "on"}


def _min_best_roi_pct() -> float:
    try:
        return float(os.environ.get("V5_HERMES_TP_MIN_BEST_ROI_PCT", "20") or 20)
    except Exception:
        return 20.0


def _audit_dd_pct() -> float:
    """Drawdown (margin-ROI points from peak) that starts Hermes TP audit."""
    try:
        return float(os.environ.get("V5_HERMES_TP_AUDIT_DD_PCT", "10") or 10)
    except Exception:
        return 10.0


def _force_exit_dd_pct() -> float:
    """Hard drawdown cap (margin-ROI points from peak) → force close."""
    try:
        return float(os.environ.get("V5_HERMES_TP_FORCE_EXIT_DD_PCT", "20") or 20)
    except Exception:
        return 20.0


def _append_jsonl(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def _audit_id(*, coin: str, pos_id: str, dd: float, bar_ts_ms: int, snapshot: dict[str, Any]) -> str:
    base = f"{coin}|{pos_id}|dd{int(dd)}|{int(bar_ts_ms)}"
    h = hashlib.sha256(json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    return f"HTP_{base}_{h}"[:96]


def _rule_score(snapshot: dict[str, Any]) -> tuple[float, str]:
    side = str(snapshot.get("side") or "").upper()
    btc_bias = str(snapshot.get("btc_trend_bias") or "FLAT").upper()
    sym_bias = str(snapshot.get("symbol_bias") or "FLAT").upper()
    omega = _safe_float(snapshot.get("omega"), 0.0)
    best = _safe_float(snapshot.get("best_roi_pct"), 0.0)
    dd = _safe_float(snapshot.get("drawdown_pct"), 0.0)

    score = 70.0
    tags: list[str] = []
    bullish = {"BULLISH", "STRONG_BULLISH"}
    bearish = {"BEARISH", "STRONG_BEARISH"}

    adverse_btc = (side == "LONG" and btc_bias in bearish) or (side == "SHORT" and btc_bias in bullish)
    adverse_sym = (side == "LONG" and sym_bias in bearish) or (side == "SHORT" and sym_bias in bullish)

    if adverse_sym:
        score -= 22.0
        tags.append("SYMBOL_ADVERSE")
    if adverse_btc:
        score -= 18.0
        tags.append("BTC_ADVERSE")
    if omega >= 2.8:
        score += 6.0
        tags.append("OMEGA_STRONG")
    elif 0 < omega <= 1.4:
        score -= 8.0
        tags.append("OMEGA_WEAK")
    if best >= 60.0 and dd >= 10.0:
        score -= 20.0
        tags.append("BIG_WIN_PULLBACK")
    elif dd >= 10.0 and (adverse_btc or adverse_sym):
        score -= 16.0
        tags.append("ADVERSE_PULLBACK")

    score = max(0.0, min(100.0, float(score)))
    return score, "|".join(tags) if tags else "OK"


def _min_bank_roi_pct() -> float:
    """Do not flat a winner until locked margin-ROI covers one full stop.

    October stops averaged about 1.0% of notional while takes averaged 0.4%.
    Banking a 10–20% margin-ROI pullback is smaller than the 50% margin stop.
    """
    try:
        raw = os.environ.get("V5_HERMES_TP_MIN_BANK_ROI_PCT", "")
        if str(raw or "").strip():
            v = float(raw)
        else:
            from engine.hermes_stoploss_audit import _absolute_exit_margin_loss_pct

            v = float(_absolute_exit_margin_loss_pct())
    except Exception:
        v = 50.0
    if v <= 0:
        v = 50.0
    return float(v)


def _decision(score: float, *, dd: float, snapshot: dict[str, Any]) -> tuple[DecisionType, float, str]:
    current = _safe_float(snapshot.get("current_roi_pct"), 0.0)
    floor = _min_bank_roi_pct()

    def _bank(decision: DecisionType, tighten: float, reason: str) -> tuple[DecisionType, float, str]:
        if decision == "EXIT" and current + 1e-9 < floor:
            return "TIGHTEN", 0.05, f"{reason}|PROFIT_BELOW_STOP_SIZE"
        return decision, tighten, reason

    force_dd = _force_exit_dd_pct()
    audit_dd = _audit_dd_pct()
    if dd >= force_dd - 1e-9:
        return _bank("EXIT", 0.0, f"FORCE_EXIT_DD_{int(force_dd)}")

    omega = _safe_float(snapshot.get("omega"), 0.0)
    side = str(snapshot.get("side") or "").upper()
    btc_bias = str(snapshot.get("btc_trend_bias") or "FLAT").upper()
    sym_bias = str(snapshot.get("symbol_bias") or "FLAT").upper()
    bullish = {"BULLISH", "STRONG_BULLISH"}
    bearish = {"BEARISH", "STRONG_BEARISH"}
    adverse_btc = (side == "LONG" and btc_bias in bearish) or (side == "SHORT" and btc_bias in bullish)
    adverse_sym = (side == "LONG" and sym_bias in bearish) or (side == "SHORT" and sym_bias in bullish)

    if dd >= audit_dd - 1e-9 and adverse_btc and (omega > 0 and omega <= 1.4):
        return _bank("EXIT", 0.0, "DD10_BTC_ADVERSE_WEAK_OMEGA")
    if dd >= audit_dd - 1e-9 and adverse_sym and (omega > 0 and omega <= 1.2):
        return _bank("EXIT", 0.0, "DD10_SYMBOL_ADVERSE_WEAK_OMEGA")

    s = float(score)
    if s >= 65.0:
        return "KEEP", 0.0, "SCORE_KEEP"
    if s >= 45.0:
        return "TIGHTEN", 0.05, "SCORE_TIGHTEN"
    return _bank("EXIT", 0.0, "SCORE_EXIT")


def maybe_takeprofit_audit(
    *,
    coin: str,
    side: str,
    pos_id: str,
    entry_price: float,
    mark_price: float,
    stop_loss: float,
    best_roi_pct: float,
    current_roi_pct: float,
    hold_bars: int,
    bar_ts_ms: int,
    now_ts: float,
    leverage: float,
    last_dd_step: float,
    last_audit_ts: float,
    policy_llm_enabled: bool,
    snapshot_extra: dict[str, Any] | None = None,
) -> TakeProfitAuditDecision | None:
    if not _env_flag("V5_HERMES_TAKEPROFIT_ENABLE", "0"):
        return None
    ep = float(entry_price or 0.0)
    mp = float(mark_price or 0.0)
    lev = float(leverage or 0.0)
    if ep <= 0 or mp <= 0 or lev <= 0:
        return None

    best = max(0.0, float(best_roi_pct or 0.0))
    cur = float(current_roi_pct or 0.0)
    if best < _min_best_roi_pct() - 1e-9:
        return None
    # Drawdown in margin-ROI percentage points from peak.
    dd = max(0.0, best - cur)
    audit_dd = _audit_dd_pct()
    if dd < audit_dd - 1e-9 and dd < _force_exit_dd_pct() - 1e-9:
        return None

    # Step latch: re-audit when dd crosses next 10pt band or force-exit band.
    dd_step = 0.0
    if dd >= _force_exit_dd_pct() - 1e-9:
        dd_step = float(_force_exit_dd_pct())
    elif dd >= 10.0:
        dd_step = 10.0 * int(dd // 10.0)
    if dd_step <= 0:
        return None
    if dd_step <= float(last_dd_step or 0.0) + 1e-9:
        # Allow periodic re-audit on same step after cooldown.
        try:
            cd = float(os.environ.get("V5_HERMES_TAKEPROFIT_COOLDOWN_SEC", "120") or 120)
        except Exception:
            cd = 120.0
        if float(now_ts or 0.0) - float(last_audit_ts or 0.0) < cd:
            return None

    snapshot: dict[str, Any] = {
        "coin": str(coin),
        "side": str(side).upper(),
        "pos_id": str(pos_id),
        "entry_price": float(ep),
        "mark_price": float(mp),
        "stop_loss": _safe_float(stop_loss),
        "best_roi_pct": float(best),
        "current_roi_pct": float(cur),
        "drawdown_pct": float(dd),
        "dd_step": float(dd_step),
        "hold_bars": int(hold_bars or 0),
        "bar_ts_ms": int(bar_ts_ms or 0),
        "now_ts": float(now_ts or time.time()),
        "leverage": float(lev),
    }
    if snapshot_extra:
        snapshot.update(dict(snapshot_extra))

    audit_id = _audit_id(coin=coin, pos_id=pos_id, dd=float(dd_step), bar_ts_ms=bar_ts_ms, snapshot=snapshot)
    score_rule, reason_rule = _rule_score(snapshot)
    decision, tighten_pct, reason_dec = _decision(score_rule, dd=dd, snapshot=snapshot)
    score = float(score_rule)
    reason = f"{reason_rule}|{reason_dec}" if reason_rule else reason_dec
    model_used = ""

    if policy_llm_enabled and decision != "EXIT":
        async_enable = _env_flag("V5_HERMES_AUDIT_ASYNC_ENABLE", "1")
        model = str(os.environ.get("V5_HERMES_TAKEPROFIT_MODEL", "") or "").strip()
        timeout_sec = int(float(os.environ.get("V5_HERMES_TAKEPROFIT_TIMEOUT_SEC", "15") or 15))
        prompt = json.dumps(
            {
                "task": "takeprofit_audit",
                "snapshot": snapshot,
                "output_schema": {"score": "0-100", "decision": "KEEP|TIGHTEN|EXIT", "tighten_pct": "0-0.2", "reason": "string"},
            },
            ensure_ascii=False,
        )
        if async_enable:
            submitted = _async_submit(
                audit_id,
                hermes_chat_completion,
                user_prompt=prompt,
                system_prompt=None,
                model=model,
                task_type="FAST_AUDIT",
                timeout_sec=timeout_sec,
            )
            model_used = "ASYNC_PENDING" if submitted else ""
        else:
            res = hermes_chat_completion(
                user_prompt=prompt,
                system_prompt=None,
                model=model,
                task_type="FAST_AUDIT",
                timeout_sec=timeout_sec,
            )
            model_used = str(res.get("model_used") or "")
            if res.get("ok"):
                try:
                    obj = json.loads(str(res.get("content") or "{}"))
                except Exception as e:
                    EXCEPTION_LOG.record("hermes_takeprofit_audit.llm_parse", e)
                    obj = {}
                s2 = _safe_float(obj.get("score"), score)
                d2 = str(obj.get("decision") or "").strip().upper()
                tp2 = _safe_float(obj.get("tighten_pct"), tighten_pct)
                r2 = str(obj.get("reason") or "").strip()
                if 0.0 <= s2 <= 100.0:
                    score = float(s2)
                if d2 in {"KEEP", "TIGHTEN", "EXIT"} and dd < _force_exit_dd_pct() - 1e-9:
                    decision = d2  # type: ignore[assignment]
                if 0.0 <= float(tp2) <= 0.2:
                    tighten_pct = float(tp2)
                if r2:
                    reason = r2

    if decision == "EXIT" and cur + 1e-9 < _min_bank_roi_pct():
        decision = "TIGHTEN"
        tighten_pct = max(float(tighten_pct or 0.0), 0.05)
        if "PROFIT_BELOW_STOP_SIZE" not in reason:
            reason = f"{reason}|PROFIT_BELOW_STOP_SIZE"

    out = TakeProfitAuditDecision(
        audit_id=audit_id,
        best_roi_pct=float(best),
        current_roi_pct=float(cur),
        drawdown_pct=float(dd),
        score=float(score),
        decision=decision,
        tighten_pct=float(tighten_pct or 0.0),
        model_used=model_used,
        reason=reason,
        snapshot=snapshot,
    )
    st_dir = resolve_v5_state_dir()
    _append_jsonl(
        st_dir / "hermes_audit" / "takeprofit_audit.jsonl",
        {
            "ts": time.time(),
            "audit_id": out.audit_id,
            "policy_version": "v8_takeprofit_audit_v1",
            "coin": coin,
            "side": str(side).upper(),
            "best_roi_pct": out.best_roi_pct,
            "current_roi_pct": out.current_roi_pct,
            "drawdown_pct": out.drawdown_pct,
            "score": out.score,
            "decision": out.decision,
            "tighten_pct": out.tighten_pct,
            "model_used": out.model_used,
            "reason": out.reason,
            "snapshot": out.snapshot,
        },
    )
    return out
