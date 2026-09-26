"""Immutable open snapshot + mutable management state (POSITION CONTINUITY V1)."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

CONTRACT_VERSION = "position_continuity_v1"

OriginEngine = str  # "MR" | "TREND"
ManagementMode = str  # MR_NATIVE | TREND_NATIVE | TREND_HOLD | EXIT_PENDING | UNKNOWN

MR_NATIVE = "MR_NATIVE"
TREND_NATIVE = "TREND_NATIVE"
TREND_HOLD = "TREND_HOLD"
EXIT_PENDING = "EXIT_PENDING"
MODE_UNKNOWN = "UNKNOWN"


def initial_management_mode(origin_engine: str) -> str:
    o = str(origin_engine or "").upper().strip()
    if o == "TREND":
        return TREND_NATIVE
    if o == "MR":
        return MR_NATIVE
    return MODE_UNKNOWN


def _stable_hash(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class PositionContract:
    """Frozen at fill; must not be overwritten by market updates."""

    position_contract_id: str
    symbol: str
    side: str
    origin_engine: str
    entry_regime: str
    entry_phase: str
    entry_as_of_ms: int
    entry_price: float
    initial_invalidation_price: float
    initial_risk_usd: float
    initial_stop_distance_pct: float
    signal_id: str
    intent_id: str
    contract_version: str = CONTRACT_VERSION
    input_hash: str = ""

    @classmethod
    def mint(
        cls,
        *,
        symbol: str,
        side: str,
        origin_engine: str,
        entry_regime: str = "",
        entry_phase: str = "",
        entry_as_of_ms: int | None = None,
        entry_price: float = 0.0,
        initial_invalidation_price: float = 0.0,
        initial_risk_usd: float = 0.0,
        initial_stop_distance_pct: float = 0.0,
        signal_id: str = "",
        intent_id: str = "",
        input_payload: dict[str, Any] | None = None,
        position_contract_id: str = "",
    ) -> "PositionContract":
        sym = str(symbol or "").upper().strip()
        sd = str(side or "").upper().strip()
        orig = str(origin_engine or "MR").upper().strip() or "MR"
        as_ms = int(entry_as_of_ms if entry_as_of_ms is not None else time.time() * 1000)
        pid = str(position_contract_id or "").strip() or str(uuid.uuid4())
        ih = _stable_hash(input_payload or {"symbol": sym, "side": sd, "origin": orig, "as_ms": as_ms})
        return cls(
            position_contract_id=pid,
            symbol=sym,
            side=sd,
            origin_engine=orig,
            entry_regime=str(entry_regime or ""),
            entry_phase=str(entry_phase or ""),
            entry_as_of_ms=as_ms,
            entry_price=float(entry_price or 0.0),
            initial_invalidation_price=float(initial_invalidation_price or 0.0),
            initial_risk_usd=float(initial_risk_usd or 0.0),
            initial_stop_distance_pct=float(initial_stop_distance_pct or 0.0),
            signal_id=str(signal_id or ""),
            intent_id=str(intent_id or ""),
            contract_version=CONTRACT_VERSION,
            input_hash=ih,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "PositionContract | None":
        if not d:
            return None
        pid = str(d.get("position_contract_id") or "").strip()
        if not pid:
            return None
        return cls(
            position_contract_id=pid,
            symbol=str(d.get("symbol") or "").upper(),
            side=str(d.get("side") or "").upper(),
            origin_engine=str(d.get("origin_engine") or "MR").upper(),
            entry_regime=str(d.get("entry_regime") or ""),
            entry_phase=str(d.get("entry_phase") or ""),
            entry_as_of_ms=int(d.get("entry_as_of_ms") or 0),
            entry_price=float(d.get("entry_price") or 0.0),
            initial_invalidation_price=float(d.get("initial_invalidation_price") or 0.0),
            initial_risk_usd=float(d.get("initial_risk_usd") or 0.0),
            initial_stop_distance_pct=float(d.get("initial_stop_distance_pct") or 0.0),
            signal_id=str(d.get("signal_id") or ""),
            intent_id=str(d.get("intent_id") or ""),
            contract_version=str(d.get("contract_version") or CONTRACT_VERSION),
            input_hash=str(d.get("input_hash") or ""),
        )


@dataclass
class MutablePositionState:
    """Runtime fields; separate from immutable contract."""

    management_mode: str = MODE_UNKNOWN
    current_stop: float = 0.0
    best_price: float = 0.0
    best_r: float = 0.0
    handover_state: str = ""
    handover_as_of_ms: int = 0
    exit_pending_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "MutablePositionState":
        d = d or {}
        return cls(
            management_mode=str(d.get("management_mode") or MODE_UNKNOWN),
            current_stop=float(d.get("current_stop") or 0.0),
            best_price=float(d.get("best_price") or 0.0),
            best_r=float(d.get("best_r") or 0.0),
            handover_state=str(d.get("handover_state") or ""),
            handover_as_of_ms=int(d.get("handover_as_of_ms") or 0),
            exit_pending_reason=str(d.get("exit_pending_reason") or ""),
        )


@dataclass
class PositionContinuityRecord:
    """Persisted bundle for restart / claim flows."""

    contract: PositionContract
    state: MutablePositionState = field(default_factory=MutablePositionState)

    def to_dict(self) -> dict[str, Any]:
        return {"contract": self.contract.to_dict(), "state": self.state.to_dict()}

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "PositionContinuityRecord | None":
        if not d:
            return None
        c = PositionContract.from_dict(d.get("contract") if isinstance(d.get("contract"), dict) else d)
        if c is None:
            return None
        st = MutablePositionState.from_dict(d.get("state") if isinstance(d.get("state"), dict) else {})
        return cls(contract=c, state=st)


def bind_open_lot(
    *,
    symbol: str,
    side: str,
    origin_engine: str,
    entry_price: float,
    stop_price: float,
    risk_usd: float = 0.0,
    entry_regime: str = "",
    entry_phase: str = "",
    signal_id: str = "",
    intent_id: str = "",
    existing_contract_id: str = "",
) -> PositionContinuityRecord:
    """Create contract + initial management_mode at fill (does not mutate origin later)."""
    ep = float(entry_price or 0.0)
    inv = float(stop_price or 0.0)
    dist_pct = 0.0
    if ep > 0 and inv > 0:
        dist_pct = abs(ep - inv) / ep
    contract = PositionContract.mint(
        symbol=symbol,
        side=side,
        origin_engine=origin_engine,
        entry_regime=entry_regime,
        entry_phase=entry_phase,
        entry_price=ep,
        initial_invalidation_price=inv,
        initial_risk_usd=float(risk_usd or 0.0),
        initial_stop_distance_pct=dist_pct,
        signal_id=signal_id,
        intent_id=intent_id,
        position_contract_id=existing_contract_id,
    )
    mode = initial_management_mode(contract.origin_engine)
    state = MutablePositionState(management_mode=mode, current_stop=inv)
    return PositionContinuityRecord(contract=contract, state=state)
