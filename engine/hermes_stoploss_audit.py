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
    latch_step: bool = True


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

def _absolute_exit_margin_loss_pct() -> float:
    """Hermes soft-hard exit: at this margin-loss%, decision is forced EXIT (default 50%)."""
    try:
        raw = os.environ.get("V5_HERMES_HARD_EXIT_PCT", None)
        if raw is None or str(raw).strip() == "":
            raw = os.environ.get("V5_HERMES_STOPLOSS_ABSOLUTE_EXIT_PCT", "50")
        v = float(raw or 50)
    except Exception:
        v = 50.0
    if v <= 0:
        v = 50.0
    return float(v)


def _append_jsonl(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


LATCH_FILE = "stoploss_latch.json"


def _latch_path() -> Path:
    return resolve_v5_state_dir() / "hermes_audit" / LATCH_FILE


def _latch_key(coin: str, side: str) -> str:
    return f"{str(coin or '').upper().strip()}|{str(side or '').upper().strip()}"


def _read_latch_file() -> dict[str, Any]:
    path = _latch_path()
    if not path.exists():
        return {}
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return obj if isinstance(obj, dict) else {}


def persist_stoploss_latch(
    *,
    coin: str,
    side: str,
    step_pct: float,
    ts: float,
    pos_id: str = "",
) -> None:
    key = _latch_key(coin, side)
    if not key.strip("|"):
        return
    data = _read_latch_file()
    data[key] = {
        "coin": str(coin or "").upper(),
        "side": str(side or "").upper(),
        "step_pct": float(step_pct or 0.0),
        "ts": float(ts or time.time()),
        "pos_id": str(pos_id or ""),
    }
    path = _latch_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def clear_stoploss_latch(*, coin: str, side: str) -> None:
    key = _latch_key(coin, side)
    data = _read_latch_file()
    if key not in data:
        return
    data.pop(key, None)
    path = _latch_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def load_stoploss_latch(*, coin: str, side: str) -> float:
    rec = _read_latch_file().get(_latch_key(coin, side))
    if not isinstance(rec, dict):
        return 0.0
    return _safe_float(rec.get("step_pct"), 0.0)


def restore_stoploss_last_step(*, coin: str, side: str, entry_time: float = 0.0) -> float:
    """Highest Hermes SL step already taken for this coin/side (latch file, then audit jsonl)."""
    rec = _read_latch_file().get(_latch_key(coin, side))
    latched = 0.0
    entry = float(entry_time or 0.0)
    if isinstance(rec, dict):
        rec_ts = _safe_float(rec.get("ts"), 0.0)
        if entry <= 0 or rec_ts <= 0 or rec_ts + 60.0 >= entry:
            latched = _safe_float(rec.get("step_pct"), 0.0)
    scanned = _scan_audit_last_step(coin=coin, side=side, entry_time=entry_time)
    return max(float(latched or 0.0), float(scanned or 0.0))


def _scan_audit_last_step(*, coin: str, side: str, entry_time: float = 0.0) -> float:
    path = resolve_v5_state_dir() / "hermes_audit" / "stoploss_audit.jsonl"
    if not path.exists():
        return 0.0
    want_coin = str(coin or "").upper().strip()
    want_side = str(side or "").upper().strip()
    entry = float(entry_time or 0.0)
    best = 0.0
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return 0.0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict) or obj.get("llm_async_result"):
            continue
        if str(obj.get("coin") or "").upper().strip() != want_coin:
            continue
        if str(obj.get("side") or "").upper().strip() != want_side:
            continue
        ts = _safe_float(obj.get("ts"), 0.0)
        if entry > 0 and ts > 0 and ts + 60.0 < entry:
            continue
        step = _safe_float(obj.get("step_pct"), 0.0)
        if step > best:
            best = step
    return float(best)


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
    """Latch steps: 10 → 20 → 50 (Hermes hard) → 60 (system force)."""
    hard_exit = _absolute_exit_margin_loss_pct()  # default 50
    try:
        force_exit = float(os.environ.get("V5_HERMES_STOPLOSS_FORCE_EXIT_STEP", "60") or 60)
    except Exception:
        force_exit = 60.0
    if force_exit <= 0:
        force_exit = 60.0
    if loss_pct >= float(force_exit) - 1e-9:
        return float(force_exit)
    if loss_pct >= float(hard_exit) - 1e-9:
        return float(hard_exit)
    if loss_pct >= 20.0:
        return 20.0
    if loss_pct >= 10.0:
        return 10.0
    return 0.0


def _cooldown_sec(step_pct: float) -> float:
    if 35.0 <= step_pct < 50.0:
        try:
            return float(os.environ.get("V5_HERMES_STOPLOSS_COOLDOWN_35_50_SEC", "120") or 120)
        except Exception:
            return 120.0
    if 50.0 <= step_pct < 70.0:
        try:
            return float(os.environ.get("V5_HERMES_STOPLOSS_COOLDOWN_50_70_SEC", "60") or 60)
        except Exception:
            return 60.0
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


def _adverse_pressure(snapshot: dict[str, Any]) -> tuple[bool, bool]:
    side = str(snapshot.get("side") or "").upper()
    btc_bias = str(snapshot.get("btc_trend_bias") or "FLAT").upper()
    sym_bias = str(snapshot.get("symbol_bias") or "FLAT").upper()

    bullish = {"BULLISH", "STRONG_BULLISH"}
    bearish = {"BEARISH", "STRONG_BEARISH"}

    btc_adverse = False
    sym_adverse = False
    if side == "LONG":
        btc_adverse = btc_bias in bearish
        sym_adverse = sym_bias in bearish
    elif side == "SHORT":
        btc_adverse = btc_bias in bullish
        sym_adverse = sym_bias in bullish
    return bool(btc_adverse), bool(sym_adverse)


def _decision_for_step(step_pct: float, score: float) -> tuple[DecisionType, float]:
    s = float(score)
    hard_exit = _absolute_exit_margin_loss_pct()  # 50%: Hermes forced EXIT
    try:
        force_exit = float(os.environ.get("V5_HERMES_STOPLOSS_FORCE_EXIT_STEP", "60") or 60)
    except Exception:
        force_exit = 60.0
    if force_exit <= 0:
        force_exit = 60.0
    # 60%: absolute system force exit
    if step_pct >= float(force_exit) - 1e-9:
        return "EXIT", 0.0
    # 50%: Hermes hard exit (no KEEP)
    if step_pct >= float(hard_exit) - 1e-9:
        return "EXIT", 0.0
    if step_pct >= 20.0:
        if s >= 65.0:
            return "KEEP", 0.0
        if s >= 45.0:
            return "TIGHTEN", 0.04
        return "EXIT", 0.0
    if step_pct >= 10.0:
        if s >= 50.0:
            return "KEEP", 0.0
        if s >= 30.0:
            return "TIGHTEN", 0.035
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

    audit_id = _audit_id(coin=coin, pos_id=pos_id, step_pct=float(step_pct), bar_ts_ms=bar_ts_ms, snapshot=snapshot)
    score_rule, reason_rule = _rule_score(snapshot)
    score = float(score_rule)
    decision, tighten_pct = _decision_for_step(step_pct, score)
    model_used = ""
    reason = reason_rule
    latch_step = True
    indicators_trusted = bool(snapshot.get("indicators_trusted", True))
    adopt_exit_blocked = bool(snapshot.get("adopt_exit_blocked", False))
    live_exit_blocked = (not indicators_trusted) or adopt_exit_blocked
    btc_adverse, sym_adverse = _adverse_pressure(snapshot)
    adverse_override_reason = ""
    omega0 = _safe_float(snapshot.get("omega"), 0.0)
    vol0 = _safe_float(snapshot.get("vol_ratio"), 0.0)
    if not live_exit_blocked:
        if step_pct >= 10.0 and btc_adverse:
            decision = "EXIT"
            tighten_pct = 0.0
            adverse_override_reason = "BTC_ADVERSE_EXIT"
        elif step_pct >= 10.0 and (omega0 > 0 and omega0 <= 0.8) and (vol0 > 0 and vol0 <= 0.8):
            decision = "EXIT"
            tighten_pct = 0.0
            adverse_override_reason = "ENTRY_WEAK_EXIT"
        elif step_pct >= 10.0 and btc_adverse and sym_adverse:
            decision = "EXIT"
            tighten_pct = 0.0
            adverse_override_reason = "BTC_SYMBOL_ADVERSE_EXIT"

    if policy_llm_enabled:
        async_enable = _env_flag("V5_HERMES_AUDIT_ASYNC_ENABLE", "1")
        model = str(os.environ.get("V5_HERMES_STOPLOSS_MODEL", "") or "").strip()
        timeout_sec = int(float(os.environ.get("V5_HERMES_STOPLOSS_TIMEOUT_SEC", "15") or 15))
        task_type = "DEEP_AUDIT" if step_pct >= 35.0 else "FAST_AUDIT"
        if async_enable:
            submitted = _async_submit(
                audit_id,
                hermes_chat_completion,
                user_prompt=_llm_prompt(snapshot, step_pct=float(step_pct)),
                system_prompt=None,
                model=model,
                task_type=task_type,
                timeout_sec=timeout_sec,
            )
            model_used = "ASYNC_PENDING" if submitted else ""
            if not submitted:
                reason = str(reason or "").strip()
        else:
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
                except Exception as e:
                    EXCEPTION_LOG.record("hermes_stoploss_audit.llm_parse", e)
                    obj = {}
                s2 = _safe_float(obj.get("score"), score_rule)
                d2 = str(obj.get("decision") or "").strip().upper()
                tp2 = _safe_float(obj.get("tighten_pct"), tighten_pct)
                r2 = str(obj.get("reason") or "").strip()
                if 0.0 <= s2 <= 100.0:
                    score = float(s2)
                if d2 in {"KEEP", "TIGHTEN", "EXIT"} and not adverse_override_reason and not live_exit_blocked:
                    decision = d2  # type: ignore[assignment]
                if not adverse_override_reason and not live_exit_blocked:
                    tighten_pct = float(tp2) if 0.0 <= float(tp2) <= 0.2 else float(tighten_pct)
                if r2:
                    reason = r2
            else:
                reason = str(res.get("error") or reason_rule)

    if adverse_override_reason:
        reason = f"{reason}|{adverse_override_reason}" if reason else adverse_override_reason

    try:
        force_exit_step = float(os.environ.get("V5_HERMES_STOPLOSS_FORCE_EXIT_STEP", "60") or 60.0)
    except Exception:
        force_exit_step = 60.0
    if force_exit_step <= 0:
        force_exit_step = 60.0
    hermes_hard = float(_absolute_exit_margin_loss_pct())
    hard_exit = False
    if step_pct >= float(force_exit_step):
        decision = "EXIT"
        tighten_pct = 0.0
        hard_exit = True
        if not reason:
            reason = f"FORCE_EXIT_{int(force_exit_step)}"
    elif step_pct >= hermes_hard - 1e-9:
        decision = "EXIT"
        tighten_pct = 0.0
        hard_exit = True
        if not reason:
            reason = f"HERMES_HARD_EXIT_{int(hermes_hard)}"

    if live_exit_blocked and not hard_exit:
        latch_step = False
        if decision in {"EXIT", "TIGHTEN"}:
            decision = "KEEP"
            tighten_pct = 0.0
            reason = f"{reason}|HERMES_EXIT_BLOCKED_UNTRUSTED" if reason else "HERMES_EXIT_BLOCKED_UNTRUSTED"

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
        latch_step=bool(latch_step),
    )

    st_dir = resolve_v5_state_dir()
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
            "llm_async": bool(policy_llm_enabled and out.model_used == "ASYNC_PENDING"),
            "market_context": {
                "btc_trend_bias": snapshot.get("btc_trend_bias"),
                "btc_omega": snapshot.get("btc_omega"),
                "symbol_bias": snapshot.get("symbol_bias"),
                "omega": snapshot.get("omega"),
                "vol_ratio": snapshot.get("vol_ratio"),
            },
            "snapshot": out.snapshot,
            "latch_step": bool(out.latch_step),
        },
    )
    if out.latch_step:
        try:
            persist_stoploss_latch(
                coin=coin,
                side=str(side).upper(),
                step_pct=float(out.step_pct),
                ts=float(now_ts or time.time()),
                pos_id=str(pos_id or ""),
            )
        except Exception as e:
            EXCEPTION_LOG.record("hermes_stoploss_audit.persist_latch", e)
    return out


def append_stoploss_llm_result(
    *,
    audit_id: str,
    llm_result: dict[str, Any],
    applied_bar: int,
    applied_ts: float,
    coin: str,
    side: str,
) -> None:
    st_dir = resolve_v5_state_dir()
    log_path = st_dir / "hermes_audit" / "stoploss_audit.jsonl"
    rec: dict[str, Any] = {
        "ts": float(applied_ts),
        "audit_id": str(audit_id or ""),
        "policy_version": "v8_stoploss_audit_v0_2",
        "coin": str(coin or ""),
        "side": str(side or "").upper(),
        "llm_async_result": True,
        "applied_bar": int(applied_bar or 0),
        "llm_ok": bool(llm_result.get("ok")),
        "llm_model_used": str(llm_result.get("model_used") or ""),
        "llm_error": str(llm_result.get("error") or ""),
        "llm_content": str(llm_result.get("content") or "")[:8000],
    }
    _append_jsonl(log_path, rec)
