from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from engine.exception_tracker import EXCEPTION_LOG
from engine.hermes_auditor import hermes_chat_completion
from engine.hermes_async import submit as _async_submit
from engine.v5_state_dir import resolve_v5_state_dir


@dataclass(frozen=True)
class EntryAuditResult:
    audit_id: str
    score: float
    category: str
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


def _env_flag(key: str, default: str = "1") -> bool:
    v = os.environ.get(key, default)
    return str(v or "").strip().lower() in {"1", "true", "yes", "y", "on"}


def _append_jsonl(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def _audit_id(*, coin: str, pos_id: str, bar_ts_ms: int, snapshot: dict[str, Any]) -> str:
    base = f"{coin}|{pos_id}|{int(bar_ts_ms)}"
    h = hashlib.sha256(json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    return f"HEN_{base}_{h}"[:96]


def _llm_prompt(snapshot: dict[str, Any]) -> str:
    return json.dumps(
        {
            "task": "entry_audit",
            "snapshot": snapshot,
            "output_schema": {
                "score": "0-100",
                "category": "TREND_FOLLOW|COUNTER_TREND|RANGE_CHOP|BREAKOUT|UNKNOWN",
                "reason": "string",
            },
        },
        ensure_ascii=False,
    )


def _rule_score_category(snapshot: dict[str, Any]) -> tuple[float, str, str]:
    side = str(snapshot.get("side") or "").upper()
    btc_bias = str(snapshot.get("btc_trend_bias") or "FLAT").upper()
    sym_bias = str(snapshot.get("symbol_bias") or "FLAT").upper()
    omega = _safe_float(snapshot.get("omega"), 0.0)
    vol_ratio = _safe_float(snapshot.get("vol_ratio"), 0.0)
    mom_dir = str(snapshot.get("mom_dir") or "").upper()
    mom_score = _safe_float(snapshot.get("mom_score"), 0.0)

    bullish = {"BULLISH", "STRONG_BULLISH"}
    bearish = {"BEARISH", "STRONG_BEARISH"}

    score = 55.0
    tags: list[str] = []

    aligned = False
    if side in {"LONG", "BUY"}:
        if btc_bias in bullish:
            score += 6.0
            tags.append("BTC_SUPPORT")
        elif btc_bias in bearish:
            score -= 8.0
            tags.append("BTC_PRESSURE")
        if sym_bias in bullish:
            score += 10.0
            tags.append("SYMBOL_SUPPORT")
            aligned = True
        elif sym_bias in bearish:
            score -= 12.0
            tags.append("SYMBOL_PRESSURE")
    elif side in {"SHORT", "SELL"}:
        if btc_bias in bearish:
            score += 6.0
            tags.append("BTC_SUPPORT")
        elif btc_bias in bullish:
            score -= 8.0
            tags.append("BTC_PRESSURE")
        if sym_bias in bearish:
            score += 10.0
            tags.append("SYMBOL_SUPPORT")
            aligned = True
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
        score += 3.0
        tags.append("VOL_STRONG")
    elif 0 < vol_ratio <= 0.8:
        score -= 3.0
        tags.append("VOL_WEAK")

    try:
        if mom_score >= 70.0 and mom_dir in {"UP", "DOWN"}:
            aligned_mom = (side in {"LONG", "BUY"} and mom_dir == "UP") or (side in {"SHORT", "SELL"} and mom_dir == "DOWN")
            counter_mom = (side in {"LONG", "BUY"} and mom_dir == "DOWN") or (side in {"SHORT", "SELL"} and mom_dir == "UP")
            if aligned_mom:
                score += 6.0
                tags.append("MOMENTUM_SUPPORT")
            elif counter_mom:
                score -= 14.0
                tags.append("MOMENTUM_PRESSURE")
    except Exception:
        pass

    category = "UNKNOWN"
    if btc_bias in {"FLAT", "RANGE", "NEUTRAL"} and sym_bias in {"FLAT", "RANGE", "NEUTRAL"}:
        category = "RANGE_CHOP"
        tags.append("RANGE")
    elif aligned and (sym_bias in bullish.union(bearish)):
        category = "TREND_FOLLOW"
        tags.append("TREND_FOLLOW")
    elif (sym_bias in bullish.union(bearish)) and (not aligned):
        category = "COUNTER_TREND"
        tags.append("COUNTER_TREND")

    score = max(0.0, min(100.0, float(score)))
    return score, category, "|".join(tags) if tags else "OK"


def maybe_entry_audit(
    *,
    coin: str,
    side: str,
    pos_id: str,
    entry_price: float,
    leverage: float,
    bar_ts_ms: int,
    now_ts: float,
    policy_llm_enabled: bool,
    snapshot_extra: dict[str, Any] | None = None,
) -> EntryAuditResult | None:
    if not _env_flag("V5_HERMES_ENTRY_AUDIT_ENABLE", "1"):
        return None
    ep = float(entry_price or 0.0)
    lev = float(leverage or 0.0)
    if ep <= 0 or lev <= 0:
        return None

    snap: dict[str, Any] = {
        "coin": str(coin or "").upper(),
        "side": str(side or "").upper(),
        "entry_price": float(ep),
        "leverage": float(lev),
        "bar_ts_ms": int(bar_ts_ms or 0),
        "now_ts": float(now_ts or time.time()),
    }
    if snapshot_extra:
        for k, v in snapshot_extra.items():
            if k and v is not None:
                snap[str(k)] = v

    audit_id = _audit_id(coin=str(snap.get("coin") or ""), pos_id=str(pos_id or ""), bar_ts_ms=int(bar_ts_ms or 0), snapshot=snap)
    score, category, reason = _rule_score_category(snap)
    model_used = "RULE"

    if policy_llm_enabled and _env_flag("V5_HERMES_ENTRY_AUDIT_USE_LLM", "0"):
        async_enable = _env_flag("V5_HERMES_AUDIT_ASYNC_ENABLE", "1")
        model = str(os.environ.get("V5_HERMES_ENTRY_AUDIT_MODEL", "") or "").strip()
        timeout_sec = int(float(os.environ.get("V5_HERMES_ENTRY_AUDIT_TIMEOUT_SEC", "18") or 18))
        if async_enable:
            submitted = _async_submit(
                audit_id,
                hermes_chat_completion,
                user_prompt=_llm_prompt(snap),
                system_prompt=None,
                model=model,
                task_type="ENTRY_AUDIT",
                timeout_sec=timeout_sec,
            )
            if submitted:
                model_used = "ASYNC_PENDING"
        else:
            try:
                res = hermes_chat_completion(
                    user_prompt=_llm_prompt(snap),
                    system_prompt=None,
                    model=model,
                    task_type="ENTRY_AUDIT",
                    timeout_sec=timeout_sec,
                )
                if res.get("ok"):
                    try:
                        obj = json.loads(str(res.get("content") or "{}"))
                    except Exception as e:
                        EXCEPTION_LOG.record("hermes_entry_audit.llm_parse", e)
                        obj = {}
                    if isinstance(obj, dict):
                        score = float(_safe_float(obj.get("score"), score))
                        category = str(obj.get("category") or category).strip().upper() or category
                        reason = str(obj.get("reason") or reason).strip()[:300]
                        model_used = str(res.get("model_used") or "LLM")
                else:
                    model_used = str(res.get("model_used") or "")
                    rr = str(res.get("error") or "")
                    if rr:
                        reason = rr
            except Exception as e:
                EXCEPTION_LOG.record("hermes_entry_audit.llm_call", e)

    out = {
        "ts": float(now_ts or time.time()),
        "audit_id": audit_id,
        "policy_version": "ENTRY_AUDIT_V1",
        "coin": str(snap.get("coin") or ""),
        "side": str(snap.get("side") or ""),
        "entry_price": float(ep),
        "leverage": float(lev),
        "category": str(category or "UNKNOWN"),
        "score": float(score),
        "model_used": str(model_used),
        "reason": str(reason or "")[:600],
        "llm_async": bool(policy_llm_enabled and str(model_used) == "ASYNC_PENDING"),
        "snapshot": snap,
    }
    _append_jsonl(resolve_v5_state_dir() / "hermes_audit" / "entry_audit.jsonl", out)
    return EntryAuditResult(
        audit_id=str(audit_id),
        score=float(score),
        category=str(category or "UNKNOWN"),
        model_used=str(model_used),
        reason=str(reason or ""),
        snapshot=snap,
    )


def append_entry_llm_result(
    *,
    audit_id: str,
    llm_result: dict[str, Any],
    applied_ts: float,
    coin: str,
    side: str,
) -> None:
    log_path = resolve_v5_state_dir() / "hermes_audit" / "entry_audit.jsonl"
    rec: dict[str, Any] = {
        "ts": float(applied_ts),
        "audit_id": str(audit_id or ""),
        "policy_version": "ENTRY_AUDIT_V1",
        "coin": str(coin or "").upper(),
        "side": str(side or "").upper(),
        "llm_async_result": True,
        "llm_ok": bool(llm_result.get("ok")),
        "llm_model_used": str(llm_result.get("model_used") or ""),
        "llm_error": str(llm_result.get("error") or ""),
        "llm_content": str(llm_result.get("content") or "")[:8000],
    }
    _append_jsonl(log_path, rec)
