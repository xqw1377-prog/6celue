"""MARKET JUDGMENT ROUTER V1 — J1 read-only 15s snapshot.

15-second audit ≠ 15-second flip.
Persistence is market time, not call count, not process uptime.
Does not place orders. Does not consume as live routing (J2) or exit overlay (J3).

J1 emits L1/L2/L3/TRANSITION/STALE only. STRONG labels never mint L4/L5.
Shadow suggestions are not live authority.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

from engine.orthogonal.constants import (
    ENGINE_MR,
    ENGINE_NONE,
    ENGINE_TREND,
    env_int,
    env_truthy,
)
from engine.orthogonal.directional_guard import (
    GUARD_DOWN,
    GUARD_LOCK,
    GUARD_STALE,
    GUARD_UP,
    GuardSnapshot,
    last_directional_guard,
)

logger = logging.getLogger("engine.orthogonal.judgment_router")

J1_VERSION = "judgment-router-j1r-20260912"
AUDIT_MS = 15_000
ROUTER_VERSION = J1_VERSION
PERSIST_NAME = "judgment_router_j1.json"
DISAGREE_NAME = "p0_j1_disagreement.jsonl"
GAP_STALE_MS_DEFAULT = 120_000

SIDE_UP = "UP"
SIDE_DOWN = "DOWN"
SIDE_NONE = "NONE"

L1 = "L1"
L2 = "L2"
L3 = "L3"
L4 = "L4"
L5 = "L5"

PHASE_RANGE = "RANGE"
PHASE_ACCUMULATING = "ACCUMULATING"
PHASE_FRESH = "FRESH"
PHASE_EXTENDED = "EXTENDED"
PHASE_PULLBACK = "PULLBACK"
PHASE_RELOAD = "RELOAD"
PHASE_EXHAUSTED = "EXHAUSTED"
PHASE_UNKNOWN = "UNKNOWN"

ST_RANGE = "L1_RANGE"
ST_TRANSITION = "TRANSITION"
ST_STALE = "STALE"

E0_NATIVE = "E0_NATIVE"
E1_DEFENSE = "E1_DEFENSE"
E2_DIRECTIONAL_EXIT = "E2_DIRECTIONAL_EXIT"
E3_FORCE_EXIT = "E3_FORCE_EXIT"
E4_TRANSITION_LOCK = "E4_TRANSITION_LOCK"

DISPLAY = {L1: "弱", L2: "偏弱", L3: "一般", L4: "偏强", L5: "强势"}

OPEN_PHASES = frozenset({PHASE_FRESH, PHASE_RELOAD})


def router_enabled() -> bool:
    return env_truthy("V5_JUDGMENT_ROUTER", "1")


def route_enabled() -> bool:
    """J2. Default off."""
    return env_truthy("V5_JUDGMENT_ROUTER_ROUTE", "0")


def exit_overlay_enabled() -> bool:
    """J3. Default off. E2 must stay shadow until replayed."""
    return env_truthy("V5_JUDGMENT_ROUTER_EXIT", "0")


def audit_bucket_ms(as_of_ms: int) -> int:
    ms = max(0, int(as_of_ms or 0))
    return (ms // AUDIT_MS) * AUDIT_MS


def machine_state(side: str, level: str, *, stale: bool = False, lock: bool = False) -> str:
    if stale:
        return ST_STALE
    if lock:
        return ST_TRANSITION
    if level == L1 or side not in {SIDE_UP, SIDE_DOWN}:
        return ST_RANGE
    tag = {"L2": "BIASED", "L3": "DIRECTIONAL", "L4": "TREND", "L5": "STRONG"}[level]
    return f"{level}_{tag}_{side}"


def display_name(level: str) -> str:
    return DISPLAY.get(level, "弱")


@dataclass(frozen=True)
class RouterFacts:
    as_of_ms: int = 0
    fresh: bool = True
    n_valid: int = 0
    direction: str = SIDE_NONE
    direction_ratio: float = 0.0
    median_return: float = 0.0
    guard_state: str = GUARD_STALE
    btc_role: str = ""
    core_aligned: bool = False
    shock_dir: str = ""
    shock_level: str = ""
    reversal_state: str = ""
    htf_pressure_side: str = SIDE_NONE
    htf_pressure_windows: int = 0
    structure_path: str = ""
    phase_hint: str = ""
    coin_strong: bool = False
    breadth_accelerating: bool = False
    quality_inputs: dict = field(default_factory=dict)

    def input_hash(self) -> str:
        payload = {
            "as_of": audit_bucket_ms(self.as_of_ms),
            "fresh": bool(self.fresh),
            "n_valid": int(self.n_valid or 0),
            "direction": str(self.direction or ""),
            "direction_ratio": round(float(self.direction_ratio or 0.0), 4),
            "median_return": round(float(self.median_return or 0.0), 6),
            "guard_state": str(self.guard_state or ""),
            "btc_role": str(self.btc_role or ""),
            "core_aligned": bool(self.core_aligned),
            "shock_dir": str(self.shock_dir or ""),
            "shock_level": str(self.shock_level or ""),
            "reversal_state": str(self.reversal_state or ""),
            "htf_pressure_side": str(self.htf_pressure_side or ""),
            "htf_pressure_windows": int(self.htf_pressure_windows or 0),
            "structure_path": str(self.structure_path or ""),
            "phase_hint": str(self.phase_hint or ""),
            "coin_strong": bool(self.coin_strong),
            "breadth_accelerating": bool(self.breadth_accelerating),
        }
        # quality_inputs are evidence facts, not identity of the 15s bucket.
        blob = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(blob).hexdigest()[:16]


@dataclass(frozen=True)
class JudgmentSnapshot:
    as_of_ms: int = 0
    input_hash: str = ""
    result_hash: str = ""
    data_freshness: str = "STALE"
    observed_side: str = SIDE_NONE
    observed_level: str = L1
    observed_state: str = ST_STALE
    committed_side: str = SIDE_NONE
    committed_level: str = L1
    committed_state: str = ST_STALE
    side: str = SIDE_NONE
    level: str = L1
    phase: str = PHASE_RANGE
    display_name: str = "弱"
    machine_state: str = ST_STALE
    confidence_state: str = "UNKNOWN"
    contradiction_state: str = "NONE"
    suggested_entry_engine: str = ENGINE_NONE
    suggested_allowed_side: str = "NONE"
    suggested_blocked_side: str = "BOTH"
    suggested_exit_overlay: str = E0_NATIVE
    grants_entry_permission: bool = False
    order_intent_id: str = ""
    risk_tier: str = "ZERO"
    max_new_positions: int = 0
    transition_from: str = ""
    transition_to: str = ""
    transition_reason: str = "UNTICKED"
    transition_event: bool = False
    state_since_ms: int = 0
    evidence_since_ms: int = 0
    persist_market_ms: int = 0
    call_count_ignored: int = 0
    live_route: bool = False
    live_exit_overlay: bool = False
    grants_trend_from_strong: bool = False
    authority: str = "NO_AUTHORITY"
    restore_status: str = "NONE"
    j1_version: str = J1_VERSION
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


_SNAP_FIELD_NAMES = {f.name for f in fields(JudgmentSnapshot)}


def result_hash_for(snap: JudgmentSnapshot) -> str:
    payload = {
        "as_of_ms": int(snap.as_of_ms or 0),
        "input_hash": str(snap.input_hash or ""),
        "j1_version": str(snap.j1_version or ""),
        "observed_side": str(snap.observed_side or ""),
        "observed_level": str(snap.observed_level or ""),
        "committed_side": str(snap.committed_side or ""),
        "committed_level": str(snap.committed_level or ""),
        "committed_state": str(snap.committed_state or ""),
        "suggested_entry_engine": str(snap.suggested_entry_engine or ""),
        "suggested_allowed_side": str(snap.suggested_allowed_side or ""),
        "suggested_blocked_side": str(snap.suggested_blocked_side or ""),
        "state_since_ms": int(snap.state_since_ms or 0),
        "evidence_since_ms": int(snap.evidence_since_ms or 0),
        "persist_market_ms": int(snap.persist_market_ms or 0),
        "data_freshness": str(snap.data_freshness or ""),
        "transition_reason": str(snap.transition_reason or ""),
        "grants_entry_permission": False,
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:16]


def _with_hash(snap: JudgmentSnapshot) -> JudgmentSnapshot:
    d = asdict(snap)
    d["result_hash"] = ""
    hashed = JudgmentSnapshot(**d)
    d["result_hash"] = result_hash_for(hashed)
    return JudgmentSnapshot(**d)


def _empty(as_of_ms: int, reason: str, *, restore_status: str = "NONE") -> JudgmentSnapshot:
    bucket = audit_bucket_ms(as_of_ms)
    return _with_hash(
        JudgmentSnapshot(
            as_of_ms=bucket,
            data_freshness="STALE",
            observed_state=ST_STALE,
            committed_state=ST_STALE,
            machine_state=ST_STALE,
            suggested_entry_engine=ENGINE_NONE,
            suggested_allowed_side="NONE",
            suggested_blocked_side="BOTH",
            grants_entry_permission=False,
            order_intent_id="",
            risk_tier="ZERO",
            transition_reason=reason,
            state_since_ms=bucket,
            evidence_since_ms=bucket,
            authority="NO_AUTHORITY",
            restore_status=restore_status,
        )
    )


def facts_from_guard(snap: GuardSnapshot | None, *, as_of_ms: int, extra: dict | None = None) -> RouterFacts:
    snap = snap or last_directional_guard()
    extra = extra or {}
    direction = str(getattr(snap, "market_direction", "") or SIDE_NONE).upper()
    if direction not in {SIDE_UP, SIDE_DOWN}:
        direction = SIDE_NONE
    gs = str(getattr(snap, "guard_state", "") or GUARD_STALE)
    if gs == GUARD_DOWN:
        direction = SIDE_DOWN
    elif gs == GUARD_UP:
        direction = SIDE_UP
    return RouterFacts(
        as_of_ms=int(as_of_ms or 0),
        fresh=gs not in {GUARD_STALE} and bool(getattr(snap, "valid_count", 0) or 0) >= 16,
        n_valid=int(getattr(snap, "valid_count", 0) or 0),
        direction=direction,
        direction_ratio=float(getattr(snap, "direction_ratio", 0.0) or 0.0),
        median_return=float(getattr(snap, "median_return", 0.0) or 0.0),
        guard_state=gs,
        btc_role=str(getattr(snap, "btc_role", "") or ""),
        core_aligned=str(getattr(snap, "btc_role", "") or "") == "SUPPORT",
        shock_dir=str(extra.get("shock_dir") or ""),
        shock_level=str(extra.get("shock_level") or ""),
        reversal_state=str(extra.get("reversal_state") or ""),
        htf_pressure_side=str(extra.get("htf_pressure_side") or SIDE_NONE),
        htf_pressure_windows=int(extra.get("htf_pressure_windows") or 0),
        structure_path=str(extra.get("structure_path") or ""),
        phase_hint=str(extra.get("phase_hint") or ""),
        coin_strong=bool(extra.get("coin_strong") or False),
        breadth_accelerating=bool(extra.get("breadth_accelerating") or False),
        quality_inputs=dict(extra),
    )


def _candidate(facts: RouterFacts) -> tuple[str, str, str, str]:
    """Return side, level, contradiction, freshness. L4/L5 not from STRONG."""
    if (not facts.fresh) or int(facts.n_valid or 0) < 16:
        return SIDE_NONE, L1, "STALE", "STALE"
    gs = str(facts.guard_state or "")
    if gs == GUARD_LOCK:
        side = facts.direction if facts.direction in {SIDE_UP, SIDE_DOWN} else SIDE_NONE
        return side, L3, "TRANSITION_LOCK", "FRESH"
    if gs == GUARD_DOWN:
        return SIDE_DOWN, L3, "NONE", "FRESH"
    if gs == GUARD_UP:
        return SIDE_UP, L3, "NONE", "FRESH"

    side = SIDE_NONE
    if facts.htf_pressure_side in {SIDE_UP, SIDE_DOWN} and int(facts.htf_pressure_windows or 0) >= 1:
        side = facts.htf_pressure_side
    elif facts.direction in {SIDE_UP, SIDE_DOWN} and float(facts.direction_ratio or 0.0) >= 0.55:
        side = facts.direction
    if side in {SIDE_UP, SIDE_DOWN}:
        return side, L2, "NONE", "FRESH"
    return SIDE_NONE, L1, "NONE", "FRESH"


def _phase_for(level: str, facts: RouterFacts, contradiction: str) -> str:
    hint = str(facts.phase_hint or "").upper()
    if contradiction == "TRANSITION_LOCK":
        return PHASE_EXHAUSTED
    if level == L1:
        return PHASE_RANGE
    if hint in {PHASE_FRESH, PHASE_EXTENDED, PHASE_PULLBACK, PHASE_RELOAD, PHASE_EXHAUSTED, PHASE_ACCUMULATING}:
        return hint
    if level in {L4, L5}:
        return PHASE_UNKNOWN
    return PHASE_ACCUMULATING


def _route(side: str, level: str, phase: str, contradiction: str, freshness: str) -> tuple[str, str, str, str, str, int]:
    """Advisory mapping table. J1 does not consume this live. L5 EXTENDED → NONE."""
    if freshness == "STALE" or contradiction == "STALE":
        return ENGINE_NONE, "NONE", "BOTH", E0_NATIVE, "ZERO", 0
    if contradiction == "TRANSITION_LOCK":
        return ENGINE_NONE, "NONE", "BOTH", E4_TRANSITION_LOCK, "ZERO", 0
    if level == L1:
        return ENGINE_MR, "BOTH", "NONE", E0_NATIVE, "MR_NATIVE", 7
    if level == L2:
        return ENGINE_MR, "BOTH", "NONE", E0_NATIVE, "MR_NATIVE", 7
    if level == L3:
        aligned = "SHORT" if side == SIDE_DOWN else "LONG"
        blocked = "LONG" if side == SIDE_DOWN else "SHORT"
        return ENGINE_MR, aligned, blocked, E1_DEFENSE, "MR_ALIGNED", 7
    if phase not in OPEN_PHASES:
        overlay = E2_DIRECTIONAL_EXIT if level == L4 else E3_FORCE_EXIT
        return ENGINE_NONE, "NONE", "BOTH", overlay, "ZERO", 0
    aligned = "SHORT" if side == SIDE_DOWN else "LONG"
    blocked = "LONG" if side == SIDE_DOWN else "SHORT"
    overlay = E2_DIRECTIONAL_EXIT if level == L4 else E3_FORCE_EXIT
    return ENGINE_TREND, aligned, blocked, overlay, "TREND_NORMAL", 4


def _suggest(side: str, level: str, *, lock: bool, stale: bool, freshness: str) -> tuple[str, str, str, str, str, int]:
    if stale or freshness == "STALE":
        return ENGINE_NONE, "NONE", "BOTH", E0_NATIVE, "ZERO", 0
    if lock:
        return ENGINE_NONE, "NONE", "BOTH", E4_TRANSITION_LOCK, "ZERO", 0
    engine, allowed, blocked, overlay, risk, vmax = _route(side, level, PHASE_ACCUMULATING, "NONE", freshness)
    if engine == ENGINE_TREND:
        return ENGINE_NONE, "NONE", "BOTH", overlay, "ZERO", 0
    return engine, allowed, blocked, overlay, risk, vmax


def _jq1_payload(facts: RouterFacts, bucket: int) -> dict[str, Any]:
    from engine.orthogonal.judgment_quality import evaluate_evidence_matrix, inputs_from_router_facts

    matrix = evaluate_evidence_matrix(inputs_from_router_facts(facts), as_of_ms=bucket)
    payload = matrix.to_dict()
    payload["grants_entry_permission"] = False
    payload["live_consume"] = False
    payload["forward_labels"] = "NOT_IN_LIVE_SNAPSHOT"
    return payload


def _side_of_state(state: str) -> str:
    if str(state).endswith("_DOWN"):
        return SIDE_DOWN
    if str(state).endswith("_UP"):
        return SIDE_UP
    return SIDE_NONE


class JudgmentRouter:
    _instance: JudgmentRouter | None = None
    _lock = threading.Lock()

    def __init__(self) -> None:
        self._mu = threading.Lock()
        self._last: JudgmentSnapshot = _empty(0, "UNTICKED")
        self._last_as_of = -1
        self._calls_same_bucket = 0
        self._state = ST_STALE
        self._state_since_ms = 0
        self._cand = (SIDE_NONE, L1, "STALE")
        self._cand_since_ms = 0
        self._restored = False
        self._restore_status = "NONE"
        self._last_disagree_as_of = -1

    @classmethod
    def get(cls) -> JudgmentRouter:
        with cls._lock:
            if cls._instance is None:
                cls._instance = JudgmentRouter()
            return cls._instance

    @classmethod
    def reset(cls) -> None:
        with cls._lock:
            cls._instance = JudgmentRouter()

    def snapshot(self) -> JudgmentSnapshot:
        with self._mu:
            return self._last

    def persist_blob(self) -> dict[str, Any]:
        with self._mu:
            return {
                "j1_version": J1_VERSION,
                "committed_state": self._state,
                "state_since_ms": int(self._state_since_ms or 0),
                "cand": list(self._cand),
                "cand_since_ms": int(self._cand_since_ms or 0),
                "last_as_of": int(self._last_as_of),
                "result_hash": self._last.result_hash,
            }

    def dump_dict(self) -> dict[str, Any]:
        with self._mu:
            obj = self._last.to_dict()
            obj["name"] = "MARKET_JUDGMENT_ROUTER_V1_J1"
            obj["live_consume"] = False
            obj["authority"] = "NO_AUTHORITY"
            obj["grants_entry_permission"] = False
            obj["order_intent_id"] = ""
            obj["persist"] = {
                "j1_version": J1_VERSION,
                "committed_state": self._state,
                "state_since_ms": int(self._state_since_ms or 0),
                "cand": list(self._cand),
                "cand_since_ms": int(self._cand_since_ms or 0),
                "last_as_of": int(self._last_as_of),
                "result_hash": self._last.result_hash,
            }
            obj["first_screen_lines"] = j1_first_screen_lines(self._last)
            return obj

    def restore_from_dir(self, state_dir: str | Path, *, now_ms: int) -> str:
        path = Path(state_dir) / PERSIST_NAME
        with self._mu:
            if self._restored:
                return self._restore_status
            self._restored = True
            if not path.exists():
                self._restore_status = "COLD_START"
                return self._restore_status
            try:
                obj = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                self._restore_status = "UNREADABLE"
                self._state = ST_STALE
                self._last = _empty(now_ms, "UNREADABLE", restore_status="UNREADABLE")
                return self._restore_status
            return self._restore_obj_unlocked(obj if isinstance(obj, dict) else {}, now_ms=int(now_ms or 0))

    def restore_from_obj(self, obj: dict[str, Any], *, now_ms: int) -> str:
        with self._mu:
            if self._restored:
                return self._restore_status
            self._restored = True
            return self._restore_obj_unlocked(obj, now_ms=int(now_ms or 0))

    def _restore_obj_unlocked(self, obj: dict[str, Any], *, now_ms: int) -> str:
        persist = obj.get("persist") if isinstance(obj.get("persist"), dict) else obj
        version = str((persist or {}).get("j1_version") or obj.get("j1_version") or "")
        if version != J1_VERSION:
            self._restore_status = "VERSION_MISMATCH"
            self._state = ST_STALE
            self._last = _empty(now_ms, "VERSION_MISMATCH", restore_status="VERSION_MISMATCH")
            return self._restore_status
        if bool(obj.get("grants_entry_permission")) or bool(obj.get("live_route")):
            self._restore_status = "POISON_AUTHORITY"
            self._state = ST_STALE
            self._last = _empty(now_ms, "POISON_AUTHORITY", restore_status="POISON_AUTHORITY")
            return self._restore_status
        last_as = int((persist or {}).get("last_as_of") or obj.get("as_of_ms") or 0)
        gap_ms = max(AUDIT_MS, env_int("V5_J1_GAP_STALE_MS", GAP_STALE_MS_DEFAULT))
        now_bucket = audit_bucket_ms(now_ms)
        if last_as > 0 and now_bucket - last_as > gap_ms:
            self._restore_status = "GAP_STALE"
            self._state = ST_STALE
            self._state_since_ms = now_bucket
            self._cand = (SIDE_NONE, L1, "STALE")
            self._cand_since_ms = now_bucket
            self._last_as_of = -1
            self._last = _empty(now_ms, "GAP_STALE", restore_status="GAP_STALE")
            return self._restore_status
        snap = _snapshot_from_dict(obj)
        if snap is None:
            self._restore_status = "UNREADABLE"
            self._last = _empty(now_ms, "UNREADABLE", restore_status="UNREADABLE")
            return self._restore_status
        self._state = str((persist or {}).get("committed_state") or snap.committed_state or ST_STALE)
        self._state_since_ms = int((persist or {}).get("state_since_ms") or snap.state_since_ms or 0)
        cand = (persist or {}).get("cand") or []
        if isinstance(cand, (list, tuple)) and len(cand) == 3:
            self._cand = (str(cand[0]), str(cand[1]), str(cand[2]))
        else:
            self._cand = (snap.observed_side, snap.observed_level, snap.contradiction_state)
        self._cand_since_ms = int((persist or {}).get("cand_since_ms") or snap.evidence_since_ms or 0)
        self._last_as_of = last_as
        restored = asdict(snap)
        restored["restore_status"] = "RESTORED"
        restored["transition_event"] = False
        restored["transition_from"] = snap.committed_state
        restored["transition_to"] = ""
        restored["authority"] = "NO_AUTHORITY"
        restored["grants_entry_permission"] = False
        restored["order_intent_id"] = ""
        restored["live_route"] = False
        restored["live_exit_overlay"] = False
        self._last = _with_hash(JudgmentSnapshot(**{k: restored[k] for k in _SNAP_FIELD_NAMES}))
        self._restore_status = "RESTORED"
        return self._restore_status

    def note(self, facts: RouterFacts) -> JudgmentSnapshot:
        bucket = audit_bucket_ms(facts.as_of_ms)
        digest = facts.input_hash()
        l2_need = max(AUDIT_MS, env_int("V5_J1_L2_HOLD_MS", 30_000))
        l3_off = max(AUDIT_MS, env_int("V5_J1_L3_OFF_MS", 30_000))
        with self._mu:
            if bucket < self._last_as_of:
                return self._last
            if bucket == self._last_as_of:
                self._calls_same_bucket += 1
                return self._last

            self._calls_same_bucket = 0
            side_c, level_c, contra, freshness = _candidate(facts)
            if level_c in {L4, L5}:
                level_c = L3
            cand_key = (side_c, level_c, contra)
            if cand_key != self._cand:
                self._cand = cand_key
                self._cand_since_ms = bucket
            cand_age = bucket - int(self._cand_since_ms or bucket)

            prev_state = self._state
            want_lock = contra == "TRANSITION_LOCK"
            want_stale = freshness == "STALE"
            want = machine_state(side_c, level_c, stale=want_stale, lock=want_lock)
            observed_side, observed_level, _, _ = _parse_state(want)
            if want_lock:
                observed_side, observed_level = side_c if side_c in {SIDE_UP, SIDE_DOWN} else SIDE_NONE, L3

            applied = False
            prev_side = _side_of_state(self._state)
            obs_side = _side_of_state(want)
            side_conflict = (
                prev_side in {SIDE_UP, SIDE_DOWN}
                and obs_side in {SIDE_UP, SIDE_DOWN}
                and prev_side != obs_side
                and self._state not in {ST_STALE, ST_RANGE}
            )
            if want_stale:
                self._state = ST_STALE
                applied = True
            elif want_lock or side_conflict:
                self._state = ST_TRANSITION
                applied = True
            elif self._state == ST_TRANSITION:
                if want.startswith("L3_") and cand_age + 1 >= l2_need:
                    self._state = want
                    applied = True
                elif (not want.startswith("L3_")) and cand_age + 1 >= l3_off:
                    self._state = want
                    applied = True
            elif self._state == ST_STALE and not want.startswith("L3_"):
                self._state = ST_RANGE
                applied = True
            elif want != self._state:
                upgrading = _rank(want) > _rank(self._state)
                if want.startswith("L3_"):
                    self._state = want
                    applied = True
                elif upgrading and cand_age + 1 >= l2_need:
                    self._state = want
                    applied = True
                elif (not upgrading) and cand_age + 1 >= l3_off:
                    self._state = want
                    applied = True

            if applied and self._state != prev_state:
                self._state_since_ms = bucket

            side, level, lock, stale = _parse_state(self._state)
            phase = _phase_for(level, facts, "TRANSITION_LOCK" if lock else contra if stale else "NONE")
            if stale:
                freshness = "STALE"
            engine, allowed, blocked, overlay, risk, vmax = _suggest(
                side, level, lock=lock, stale=stale, freshness=freshness,
            )
            persist = bucket - int(self._state_since_ms or bucket)
            pending = want != self._state
            reason = "EVIDENCE_DURATION_PENDING" if pending else "OK"
            if facts.coin_strong and level in {L1, L2, L3}:
                reason = (reason + "|STRONG_NOT_L4").strip("|")
            if stale:
                reason = "STALE"
            elif lock:
                reason = "TRANSITION_LOCK" if not pending else "EVIDENCE_DURATION_PENDING"
            snap = _with_hash(
                JudgmentSnapshot(
                    as_of_ms=bucket,
                    input_hash=digest,
                    data_freshness=freshness,
                    observed_side=observed_side,
                    observed_level=observed_level,
                    observed_state=want,
                    committed_side=side,
                    committed_level=level,
                    committed_state=self._state,
                    side=side,
                    level=level,
                    phase=phase,
                    display_name=display_name(level),
                    machine_state=self._state,
                    confidence_state="HELD" if pending else "CONFIRMED",
                    contradiction_state="TRANSITION_LOCK" if lock else ("STALE" if stale else "NONE"),
                    suggested_entry_engine=engine,
                    suggested_allowed_side=allowed,
                    suggested_blocked_side=blocked,
                    suggested_exit_overlay=overlay,
                    grants_entry_permission=False,
                    order_intent_id="",
                    risk_tier=risk,
                    max_new_positions=vmax,
                    transition_from=prev_state,
                    transition_to=self._state if self._state != prev_state else "",
                    transition_reason=reason,
                    transition_event=self._state != prev_state,
                    state_since_ms=int(self._state_since_ms or bucket),
                    evidence_since_ms=int(self._cand_since_ms or bucket),
                    persist_market_ms=persist,
                    call_count_ignored=0,
                    live_route=False,
                    live_exit_overlay=False,
                    grants_trend_from_strong=False,
                    authority="NO_AUTHORITY",
                    restore_status=self._restore_status,
                    extra={
                        "candidate": want,
                        "candidate_age_ms": cand_age,
                        "coin_strong": bool(facts.coin_strong),
                        "structure_path": facts.structure_path or "",
                        "j2_route_flag": route_enabled(),
                        "j3_exit_flag": exit_overlay_enabled(),
                        "judgment_quality": (
                            {"replay_skip_jq1_embed": True, "forward_labels": "NOT_IN_LIVE_SNAPSHOT"}
                            if (facts.quality_inputs or {}).get("replay_skip_jq1_embed")
                            else _jq1_payload(facts, bucket)
                        ),
                        "forward_labels": "NOT_IN_LIVE_SNAPSHOT",
                        "intrabar_timing": "INTRABAR_TIMING_NOT_HISTORICALLY_VALIDATED",
                    },
                )
            )
            self._last_as_of = bucket
            self._last = snap
            if snap.transition_event:
                logger.info(
                    "J1 as_of=%s committed=%s observed=%s/%s suggested=%s reason=%s",
                    bucket, snap.committed_state, snap.observed_side, snap.observed_level,
                    snap.suggested_entry_engine, snap.transition_reason,
                )
            return snap


def _rank(state: str) -> int:
    if state == ST_STALE:
        return -1
    if state == ST_TRANSITION:
        return 3
    if state == ST_RANGE or state.startswith("L1"):
        return 1
    if state.startswith("L2"):
        return 2
    if state.startswith("L3"):
        return 3
    if state.startswith("L4"):
        return 4
    if state.startswith("L5"):
        return 5
    return 0


def _parse_state(state: str) -> tuple[str, str, bool, bool]:
    if state == ST_STALE:
        return SIDE_NONE, L1, False, True
    if state == ST_TRANSITION:
        return SIDE_NONE, L3, True, False
    if state == ST_RANGE:
        return SIDE_NONE, L1, False, False
    parts = str(state or "").split("_")
    level = parts[0] if parts and parts[0] in {L1, L2, L3, L4, L5} else L1
    side = parts[-1] if parts and parts[-1] in {SIDE_UP, SIDE_DOWN} else SIDE_NONE
    return side, level, False, False


def _snapshot_from_dict(obj: dict[str, Any]) -> JudgmentSnapshot | None:
    raw = {k: obj.get(k) for k in _SNAP_FIELD_NAMES if k in obj}
    try:
        base = asdict(_empty(int(obj.get("as_of_ms") or 0), "RESTORE"))
        base.update({k: v for k, v in raw.items() if v is not None})
        extra = obj.get("extra") if isinstance(obj.get("extra"), dict) else {}
        base["extra"] = extra
        return JudgmentSnapshot(**{k: base[k] for k in _SNAP_FIELD_NAMES})
    except Exception:
        return None


def tick(facts: RouterFacts) -> JudgmentSnapshot:
    return JudgmentRouter.get().note(facts)


def tick_from_guard(*, as_of_ms: int, extra: dict | None = None) -> JudgmentSnapshot:
    return tick(facts_from_guard(last_directional_guard(), as_of_ms=as_of_ms, extra=extra))


def last_judgment() -> JudgmentSnapshot:
    return JudgmentRouter.get().snapshot()


def _norm_block(side: str) -> str:
    s = str(side or "NONE").upper()
    if s in {"BOTH", "ALL"}:
        return "BOTH"
    if s in {"LONG", "UP"}:
        return "LONG"
    if s in {"SHORT", "DOWN"}:
        return "SHORT"
    return "NONE"


def disagreement_with_p0(j1: JudgmentSnapshot, p0: GuardSnapshot | None = None) -> dict[str, Any]:
    """Record only. Never lets J1 override P0."""
    p0 = p0 or last_directional_guard()
    p0_block = _norm_block(getattr(p0, "blocked_side", "NONE"))
    gs = str(getattr(p0, "guard_state", "") or GUARD_STALE)
    if gs == GUARD_STALE:
        p0_block = "BOTH"
    j1_block = _norm_block(j1.suggested_blocked_side)
    disagree = p0_block != j1_block
    return {
        "code": "P0_J1_DISAGREEMENT" if disagree else "",
        "p0_authority": True,
        "j1_overrides_p0": False,
        "p0_guard_state": gs,
        "p0_blocked_side": p0_block,
        "j1_committed_state": j1.committed_state,
        "j1_suggested_blocked_side": j1_block,
        "j1_suggested_entry_engine": j1.suggested_entry_engine,
        "live_trading_authority": "P0_ONLY",
    }


def j1_first_screen_lines(snap: JudgmentSnapshot | None = None) -> list[str]:
    snap = snap or last_judgment()
    return [
        "权威：NO AUTHORITY",
        f"观察：{snap.observed_side}/{snap.observed_level}",
        f"提交：{snap.committed_side}/{snap.committed_level} · {snap.committed_state}",
        (
            f"建议：{snap.suggested_entry_engine} "
            f"允许{snap.suggested_allowed_side} 禁止{snap.suggested_blocked_side}"
        ),
        f"原因：{snap.transition_reason} · 新鲜度：{snap.data_freshness}",
    ]


def j1r_metrics(
    snaps: list[JudgmentSnapshot],
    *,
    first_counter_mr_ms: int | None = None,
    disagreement_ms: int = 0,
) -> dict[str, Any]:
    l3_ms = None
    stale_ms = None
    flips = 0
    prev = ""
    for s in snaps:
        if (
            l3_ms is None
            and s.committed_level == L3
            and s.committed_state not in {ST_TRANSITION, ST_STALE}
        ):
            l3_ms = int(s.as_of_ms)
        if stale_ms is None and s.data_freshness == "STALE":
            stale_ms = int(s.as_of_ms)
        if prev and s.committed_state != prev:
            flips += 1
        prev = s.committed_state
    lead = None
    if l3_ms is not None and first_counter_mr_ms is not None:
        lead = (int(first_counter_mr_ms) - int(l3_ms)) / 60_000.0
    return {
        "L3到达时间": l3_ms,
        "第一笔逆向MR时间": first_counter_mr_ms,
        "guard_lead_minutes": lead,
        "状态翻转次数": flips,
        "STALE响应时间": stale_ms,
        "P0_J1分歧时长": disagreement_ms,
    }


def append_disagreement(state_dir: str | Path, payload: dict[str, Any], *, as_of_ms: int) -> None:
    if not payload.get("code"):
        return
    router = JudgmentRouter.get()
    with router._mu:
        if int(as_of_ms) == int(router._last_disagree_as_of):
            return
        router._last_disagree_as_of = int(as_of_ms)
    path = Path(state_dir) / DISAGREE_NAME
    row = dict(payload)
    row["as_of_ms"] = int(as_of_ms)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
