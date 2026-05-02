from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from engine.hermes_auditor import hermes_chat_completion

DecisionType = Literal["KEEP", "EXIT"]


@dataclass(frozen=True)
class TakeProfitAuditDecision:
    audit_id: str
    step_pct: float
    best_roi_pct: float
    current_roi_pct: float
    drawdown_pct: float
    score: float
    decision: DecisionType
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
    v = os.environ.get(key, default)
    return str(v or "").strip().lower() in {"1", "true", "yes", "y", "on"}


def _now_state_dir() -> Path:
    raw = str(os.environ.get("V5_STATE_DIR", "") or "").strip()
    if raw:
        return Path(raw)
    return Path("state_live")


def _append_jsonl(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def _audit_id(*, coin: str, pos_id: str, step_pct: float, bar_ts_ms: int, snapshot: dict[str, Any]) -> str:
    base = f"{coin}|{pos_id}|{int(step_pct)}|{int(bar_ts_ms)}"
    h = hashlib.sha256(json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    return f"HTPA_{base}_{h}"[:96]


def _llm_prompt(snapshot: dict[str, Any], *, step_pct: float) -> str:
    return json.dumps(
        {
            "task": "take_profit_audit",
            "step_pct": float(step_pct),
            "snapshot": snapshot,
            "output_schema": {"score": "0-100", "decision": "KEEP|EXIT", "reason": "string"},
        },
        ensure_ascii=False,
    )


def _rule_score(snapshot: dict[str, Any]) -> tuple[float, str]:
    dd = _safe_float(snapshot.get("drawdown_pct"), 0.0)
    best = _safe_float(snapshot.get("best_roi_pct"), 0.0)
    bias = str(snapshot.get("symbol_bias") or "FLAT").upper()
    side = str(snapshot.get("side") or "").upper()
    adverse = (side == "LONG" and bias in {"BEARISH", "STRONG_BEARISH"}) or (side == "SHORT" and bias in {"BULLISH", "STRONG_BULLISH"})
    if dd >= 20.0:
        return 0.0, "DRAWDOWN_GE_20"
    if dd >= 15.0:
        return 10.0, "DRAWDOWN_GE_15"
    if dd >= 10.0 and adverse:
        return 15.0, "ADVERSE_TREND"
    if best >= 60.0 and dd >= 10.0:
        return 20.0, "BIG_WIN_PULLBACK"
    return 70.0, "OK"


def maybe_takeprofit_audit(
    *,
    coin: str,
    side: str,
    pos_id: str,
    best_roi_pct: float,
    current_roi_pct: float,
    drawdown_step_pct: float,
    drawdown_pct: float,
    hold_bars: int,
    bar_ts_ms: int,
    now_ts: float,
    policy_llm_enabled: bool,
    snapshot_extra: dict[str, Any] | None = None,
) -> TakeProfitAuditDecision | None:
    if not _env_flag("V5_HERMES_TAKEPROFIT_ENABLE", "0"):
        return None
    if float(best_roi_pct or 0.0) < float(os.environ.get("V5_HERMES_TP_MIN_BEST_ROI_PCT", "20") or 20.0):
        return None
    if float(drawdown_step_pct or 0.0) <= 0.0:
        return None

    snapshot: dict[str, Any] = {
        "coin": str(coin),
        "side": str(side).upper(),
        "best_roi_pct": _safe_float(best_roi_pct),
        "current_roi_pct": _safe_float(current_roi_pct),
        "drawdown_pct": _safe_float(drawdown_pct),
        "drawdown_step_pct": _safe_float(drawdown_step_pct),
        "hold_bars": int(hold_bars or 0),
        "bar_ts_ms": int(bar_ts_ms or 0),
    }
    if snapshot_extra:
        snapshot.update(dict(snapshot_extra))

    score_rule, reason_rule = _rule_score(snapshot)
    score = score_rule
    decision: DecisionType = "KEEP" if score_rule >= 50.0 else "EXIT"
    model_used = ""
    reason = reason_rule

    if policy_llm_enabled:
        task_type = "DEEP_AUDIT" if float(drawdown_pct or 0.0) >= 15.0 else "FAST_AUDIT"
        model = str(os.environ.get("V5_HERMES_TAKEPROFIT_MODEL", "") or "").strip()
        timeout_sec = int(float(os.environ.get("V5_HERMES_TAKEPROFIT_TIMEOUT_SEC", "12") or 12))
        res = hermes_chat_completion(
            user_prompt=_llm_prompt(snapshot, step_pct=float(drawdown_step_pct)),
            system_prompt=None,
            model=model,
            task_type=task_type,
            timeout_sec=timeout_sec,
        )
        model_used = str(res.get("model_used") or "")
        if res.get("ok"):
            try:
                obj = json.loads(str(res.get("content") or "{}"))
            except Exception:
                obj = {}
            s2 = _safe_float(obj.get("score"), score_rule)
            d2 = str(obj.get("decision") or "").strip().upper()
            r2 = str(obj.get("reason") or "").strip()
            if 0.0 <= s2 <= 100.0:
                score = s2
            if d2 in {"KEEP", "EXIT"}:
                decision = d2  # type: ignore[assignment]
            else:
                decision = "KEEP" if score >= 50.0 else "EXIT"
            if r2:
                reason = r2
        else:
            reason = str(res.get("error") or reason_rule)

    if float(drawdown_pct or 0.0) >= float(os.environ.get("V5_HERMES_TP_FORCE_EXIT_DD_PCT", "20") or 20.0):
        decision = "EXIT"
        if not reason:
            reason = "FORCE_EXIT"

    audit_id = _audit_id(coin=coin, pos_id=pos_id, step_pct=float(drawdown_step_pct), bar_ts_ms=bar_ts_ms, snapshot=snapshot)
    out = TakeProfitAuditDecision(
        audit_id=audit_id,
        step_pct=float(drawdown_step_pct),
        best_roi_pct=float(best_roi_pct),
        current_roi_pct=float(current_roi_pct),
        drawdown_pct=float(drawdown_pct),
        score=float(score),
        decision=decision,
        model_used=model_used,
        reason=reason,
        snapshot=snapshot,
    )

    st_dir = _now_state_dir()
    log_path = st_dir / "hermes_audit" / "takeprofit_audit.jsonl"
    _append_jsonl(
        log_path,
        {
            "ts": time.time(),
            "audit_id": out.audit_id,
            "policy_version": "v8_takeprofit_audit_v0_1",
            "coin": coin,
            "side": str(side).upper(),
            "step_pct": out.step_pct,
            "best_roi_pct": out.best_roi_pct,
            "current_roi_pct": out.current_roi_pct,
            "drawdown_pct": out.drawdown_pct,
            "score": out.score,
            "decision": out.decision,
            "model_used": out.model_used,
            "reason": out.reason,
            "snapshot": out.snapshot,
        },
    )
    return out

