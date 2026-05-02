from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from engine.hermes_auditor import hermes_chat_completion

DecisionType = Literal["KEEP", "TIGHTEN", "EXIT"]


@dataclass(frozen=True)
class StopLossAuditDecision:
    audit_id: str
    step_pct: float
    margin_loss_pct: float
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
    return f"HSL_{base}_{h}"[:96]


def _llm_prompt(snapshot: dict[str, Any], *, step_pct: float) -> str:
    return json.dumps(
        {
            "task": "stoploss_audit",
            "step_pct": float(step_pct),
            "snapshot": snapshot,
            "output_schema": {"score": "0-100", "decision": "KEEP|TIGHTEN|EXIT", "tighten_pct": "0-0.2", "reason": "string"},
        },
        ensure_ascii=False,
    )


def _step_from_loss_pct(loss_pct: float) -> float:
    if loss_pct >= 70.0:
        return 70.0
    if loss_pct >= 50.0:
        return 50.0
    if loss_pct >= 35.0:
        return 35.0
    if loss_pct >= 20.0:
        return 20.0
    if loss_pct >= 10.0:
        return 10.0
    return 0.0


def _cooldown_sec(step_pct: float) -> float:
    if 35.0 <= step_pct < 50.0:
        return 12.0 * 3600.0
    if 50.0 <= step_pct < 70.0:
        return 24.0 * 3600.0
    return 0.0


def _rule_score(snapshot: dict[str, Any]) -> tuple[float, str]:
    side = str(snapshot.get("side") or "").upper()
    btc_bias = str(snapshot.get("btc_trend_bias") or "FLAT").upper()
    sym_bias = str(snapshot.get("symbol_bias") or "FLAT").upper()
    omega = _safe_float(snapshot.get("omega"), 0.0)
    vol_ratio = _safe_float(snapshot.get("vol_ratio"), 0.0)
    loss = _safe_float(snapshot.get("margin_loss_pct"), 0.0)

    score = 55.0
    tags: list[str] = []

    bullish = {"BULLISH", "STRONG_BULLISH"}
    bearish = {"BEARISH", "STRONG_BEARISH"}

    if side == "LONG":
        if btc_bias in bullish:
            score += 8.0
            tags.append("BTC_SUPPORT")
        elif btc_bias in bearish:
            score -= 10.0
            tags.append("BTC_PRESSURE")
        if sym_bias in bullish:
            score += 10.0
            tags.append("SYMBOL_SUPPORT")
        elif sym_bias in bearish:
            score -= 12.0
            tags.append("SYMBOL_PRESSURE")
    elif side == "SHORT":
        if btc_bias in bearish:
            score += 8.0
            tags.append("BTC_SUPPORT")
        elif btc_bias in bullish:
            score -= 10.0
            tags.append("BTC_PRESSURE")
        if sym_bias in bearish:
            score += 10.0
            tags.append("SYMBOL_SUPPORT")
        elif sym_bias in bullish:
            score -= 12.0
            tags.append("SYMBOL_PRESSURE")

    if omega >= 2.8:
        score += 8.0
        tags.append("OMEGA_STRONG")
    elif omega <= 1.4:
        score -= 8.0
        tags.append("OMEGA_WEAK")

    if vol_ratio >= 1.2:
        score += 4.0
        tags.append("VOL_OK")
    elif 0 < vol_ratio <= 0.8:
        score -= 4.0
        tags.append("VOL_WEAK")

    if loss >= 50.0:
        score -= 8.0
        tags.append("DEEP_ZONE")

    score = max(0.0, min(100.0, float(score)))
    return score, "|".join(tags) if tags else "OK"


def _decision_for_step(step_pct: float, score: float) -> tuple[DecisionType, float]:
    s = float(score)
    if step_pct >= 70.0:
        return "EXIT", 0.0
    if step_pct >= 50.0:
        return ("TIGHTEN", 0.05) if s >= 60.0 else ("EXIT", 0.0)
    if step_pct >= 35.0:
        return ("KEEP", 0.0) if s >= 75.0 else ("EXIT", 0.0)
    if step_pct >= 20.0:
        if s >= 55.0:
            return "KEEP", 0.0
        if s >= 35.0:
            return "TIGHTEN", 0.035
        return "EXIT", 0.0
    if step_pct >= 10.0:
        if s >= 40.0:
            return "KEEP", 0.0
        if s >= 25.0:
            return "TIGHTEN", 0.03
        return "EXIT", 0.0
    return "KEEP", 0.0


def maybe_stoploss_audit(
    *,
    coin: str,
    side: str,
    pos_id: str,
    entry_price: float,
    mark_price: float,
    stop_loss: float,
    initial_stop_loss: float,
    best_r: float,
    best_gain_pct: float,
    hold_bars: int,
    bar_ts_ms: int,
    now_ts: float,
    leverage: float,
    last_step_pct: float,
    last_audit_ts: float,
    policy_llm_enabled: bool,
    snapshot_extra: dict[str, Any] | None = None,
) -> StopLossAuditDecision | None:
    if not _env_flag("V5_HERMES_STOPLOSS_ENABLE", "0"):
        return None
    ep = float(entry_price or 0.0)
    mp = float(mark_price or 0.0)
    lev = float(leverage or 0.0)
    if ep <= 0 or mp <= 0 or lev <= 0:
        return None

    margin_loss_pct = abs(mp - ep) * lev / ep * 100.0
    step_pct = _step_from_loss_pct(margin_loss_pct)
    if step_pct <= 0.0:
        return None

    should = False
    if step_pct >= 80.0:
        should = True
    elif step_pct > float(last_step_pct or 0.0) + 1e-9:
        should = True
    else:
        cd = _cooldown_sec(step_pct)
        if cd > 0 and float(now_ts or 0.0) - float(last_audit_ts or 0.0) >= cd:
            should = True
    if not should:
        return None

    snapshot: dict[str, Any] = {
        "coin": str(coin),
        "side": str(side).upper(),
        "pos_id": str(pos_id),
        "entry_price": float(ep),
        "mark_price": float(mp),
        "stop_loss": _safe_float(stop_loss),
        "initial_stop_loss": _safe_float(initial_stop_loss),
        "margin_loss_pct": float(margin_loss_pct),
        "step_pct": float(step_pct),
        "best_r": _safe_float(best_r),
        "best_gain_pct": _safe_float(best_gain_pct),
        "hold_bars": int(hold_bars or 0),
        "bar_ts_ms": int(bar_ts_ms or 0),
        "now_ts": float(now_ts or time.time()),
        "leverage": float(lev),
    }
    if snapshot_extra:
        snapshot.update(dict(snapshot_extra))

    score_rule, reason_rule = _rule_score(snapshot)
    score = float(score_rule)
    decision, tighten_pct = _decision_for_step(step_pct, score)
    model_used = ""
    reason = reason_rule

    if policy_llm_enabled:
        model = str(os.environ.get("V5_HERMES_STOPLOSS_MODEL", "") or "").strip()
        timeout_sec = int(float(os.environ.get("V5_HERMES_STOPLOSS_TIMEOUT_SEC", "15") or 15))
        task_type = "DEEP_AUDIT" if step_pct >= 35.0 else "FAST_AUDIT"
        res = hermes_chat_completion(
            user_prompt=_llm_prompt(snapshot, step_pct=float(step_pct)),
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
            tp2 = _safe_float(obj.get("tighten_pct"), tighten_pct)
            r2 = str(obj.get("reason") or "").strip()
            if 0.0 <= s2 <= 100.0:
                score = float(s2)
            if d2 in {"KEEP", "TIGHTEN", "EXIT"}:
                decision = d2  # type: ignore[assignment]
            tighten_pct = float(tp2) if 0.0 <= float(tp2) <= 0.2 else float(tighten_pct)
            if r2:
                reason = r2
        else:
            reason = str(res.get("error") or reason_rule)

    if step_pct >= 80.0:
        decision = "EXIT"
        tighten_pct = 0.0
        if not reason:
            reason = "FORCE_EXIT_80"
    if step_pct >= 35.0 and decision != "EXIT":
        if float(score) < 75.0:
            decision = "EXIT"
            tighten_pct = 0.0

    audit_id = _audit_id(coin=coin, pos_id=pos_id, step_pct=float(step_pct), bar_ts_ms=bar_ts_ms, snapshot=snapshot)
    out = StopLossAuditDecision(
        audit_id=audit_id,
        step_pct=float(step_pct),
        margin_loss_pct=float(margin_loss_pct),
        score=float(score),
        decision=decision,
        tighten_pct=float(tighten_pct or 0.0),
        model_used=model_used,
        reason=reason,
        snapshot=snapshot,
    )

    st_dir = _now_state_dir()
    log_path = st_dir / "hermes_audit" / "stoploss_audit.jsonl"
    _append_jsonl(
        log_path,
        {
            "ts": time.time(),
            "audit_id": out.audit_id,
            "policy_version": "v8_stoploss_audit_v0_2",
            "coin": coin,
            "side": str(side).upper(),
            "trigger_pnl": -float(step_pct),
            "actual_pnl": -float(margin_loss_pct),
            "step_pct": out.step_pct,
            "margin_loss_pct": out.margin_loss_pct,
            "score": out.score,
            "decision": out.decision,
            "tighten_pct": out.tighten_pct,
            "model_used": out.model_used,
            "reason": out.reason,
            "market_context": {
                "btc_trend_bias": snapshot.get("btc_trend_bias"),
                "btc_omega": snapshot.get("btc_omega"),
                "symbol_bias": snapshot.get("symbol_bias"),
                "omega": snapshot.get("omega"),
                "vol_ratio": snapshot.get("vol_ratio"),
            },
            "snapshot": out.snapshot,
        },
    )
    return out
