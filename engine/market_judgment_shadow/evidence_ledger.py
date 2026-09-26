"""JQ1 four-domain evidence ledger. No composite score."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

DOMAINS = ("PRESSURE", "FLOW", "STRUCTURE", "PHASE")
DOWN_PATHS = (
    "LOWER_HIGH",
    "FAILED_UP_RECLAIM",
    "SUPPORT_TEST_DECAY",
    "BELOW_SUPPORT_COMPRESSION",
)
UP_PATHS = (
    "HIGHER_LOW",
    "FAILED_DOWN_BREAK",
    "RESISTANCE_TEST_DECAY",
    "ABOVE_RESISTANCE_COMPRESSION",
)


def _s(v: Any, default: str = "NONE") -> str:
    return str(v or default).upper()


def _i(v: Any, default: int = 0) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class DomainRecord:
    domain: str
    side: str = "UNKNOWN"
    status: str = "UNKNOWN"
    occurrence_time: int | None = None
    confirmation_time: int | None = None
    valid_until: int | None = None
    supporting_facts: tuple[str, ...] = ()
    contradictions: tuple[str, ...] = ()
    hard_veto: tuple[str, ...] = ()
    source_as_of: int = 0
    facts: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["supporting_facts"] = list(self.supporting_facts)
        d["contradictions"] = list(self.contradictions)
        d["hard_veto"] = list(self.hard_veto)
        assert "score" not in d
        return d


@dataclass(frozen=True)
class EvidenceLedger:
    as_of_ms: int
    pressure: DomainRecord
    flow: DomainRecord
    structure: DomainRecord
    phase: DomainRecord
    grants_entry_permission: bool = False
    execution_order_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = {
            "as_of_ms": self.as_of_ms,
            "pressure": self.pressure.to_dict(),
            "flow": self.flow.to_dict(),
            "structure": self.structure.to_dict(),
            "phase": self.phase.to_dict(),
            "grants_entry_permission": False,
            "execution_order_id": "",
        }
        assert "score" not in d
        return d


def _pressure(inp: dict[str, Any], as_of: int) -> DomainRecord:
    daily = _s(inp.get("daily_confirmed_side"))
    h4 = _s(inp.get("h4_confirmed_side"))
    if daily in {"UP", "DOWN"} and daily == h4:
        side, status, facts = daily, "ALIGNED", (f"DAILY_AND_4H_{daily}",)
    elif daily in {"UP", "DOWN"}:
        side, status, facts = daily, "BIASED", (f"DAILY_{daily}",)
    elif h4 in {"UP", "DOWN"}:
        side, status, facts = h4, "BIASED", (f"4H_{h4}",)
    else:
        side, status, facts = "NONE", "NONE", ()
    contra: tuple[str, ...] = ()
    if daily in {"UP", "DOWN"} and h4 in {"UP", "DOWN"} and daily != h4:
        status, contra = "CONFLICT", (f"4H_{h4}",)
    return DomainRecord(
        "PRESSURE", side, status,
        occurrence_time=_i(inp.get("pressure_occurrence_ms")) or None,
        confirmation_time=_i(inp.get("pressure_confirm_ms")) or None,
        valid_until=_i(inp.get("pressure_valid_until")) or None,
        supporting_facts=facts, contradictions=contra, source_as_of=as_of,
        facts={"daily_confirmed": daily, "h4_confirmed": h4,
               "daily_developing": _s(inp.get("daily_developing_side")),
               "h4_developing": _s(inp.get("h4_developing_side")),
               "pressure_duration": _i(inp.get("pressure_duration_ms")),
               "pressure_velocity": inp.get("pressure_velocity")},
    )


def _flow(inp: dict[str, Any], as_of: int) -> DomainRecord:
    n_valid = _i(inp.get("n_valid") or inp.get("valid_symbol_count"))
    fresh = bool(inp.get("fresh", True))
    if (not fresh) or n_valid < 16:
        return DomainRecord(
            "FLOW", "NONE", "STALE", hard_veto=("STALE_OR_THIN_SAMPLE",), source_as_of=as_of,
            facts={"valid_symbol_count": n_valid},
        )
    side = _s(inp.get("direction") or inp.get("flow_side"))
    share = float(inp.get("direction_ratio") or 0.0)
    support: list[str] = []
    contra: list[str] = []
    veto: list[str] = []
    status = "NONE"
    if side in {"UP", "DOWN"} and share >= 0.70:
        status = "ALIGNED"
        support.append(f"BREADTH_{side}")
    elif side in {"UP", "DOWN"} and share >= 0.55:
        status = "BIASED"
        support.append(f"BREADTH_WEAK_{side}")
    btc = str(inp.get("btc_role") or "")
    if btc == "SUPPORT":
        support.append("BTC_SUPPORT")
    elif btc == "STRONG_REVERSE_HOLD":
        contra.append("BTC_STRONG_REVERSE")
        veto.append("BTC_STRONG_REVERSE")
    if inp.get("breadth_reversing"):
        contra.append("BREADTH_FAST_REVERSE")
        veto.append("BREADTH_FAST_REVERSE")
    return DomainRecord(
        "FLOW", side if side in {"UP", "DOWN", "NONE"} else "NONE", status,
        occurrence_time=_i(inp.get("flow_occurrence_ms")) or None,
        confirmation_time=_i(inp.get("flow_confirm_ms")) or None,
        valid_until=_i(inp.get("flow_valid_until")) or None,
        supporting_facts=tuple(support), contradictions=tuple(contra),
        hard_veto=tuple(veto), source_as_of=as_of,
        facts={
            "rolling_30m_breadth": inp.get("rolling_30m_breadth"),
            "rolling_1h_breadth": inp.get("rolling_1h_breadth"),
            "rolling_4h_breadth": inp.get("rolling_4h_breadth"),
            "median_return": inp.get("median_return"),
            "core_pool_side": inp.get("core_pool_side"),
            "core_pool_sync": inp.get("core_pool_sync"),
            "breadth_velocity": inp.get("breadth_velocity"),
            "valid_symbol_count": n_valid,
            "direction_ratio": share,
            "btc_role": btc,
        },
    )


def _structure(inp: dict[str, Any], as_of: int) -> DomainRecord:
    path = str(inp.get("structure_path") or "")
    side = _s(inp.get("structure_side"))
    if path in DOWN_PATHS:
        side = "DOWN"
    elif path in UP_PATHS:
        side = "UP"
    veto: tuple[str, ...] = ()
    contra: tuple[str, ...] = ()
    status = "UNKNOWN"
    if inp.get("structure_invalidated"):
        status, contra, veto = "CONFLICT", ("STRUCTURE_RECLAIMED",), ("STRUCTURE_RECLAIMED",)
    elif path:
        status = "ALIGNED"
    elif side in {"UP", "DOWN"}:
        status = "BIASED"
    elif inp.get("structure_known") is False:
        status, side = "UNKNOWN", "UNKNOWN"
    else:
        status, side = "NONE", "NONE"
    return DomainRecord(
        "STRUCTURE", side, status,
        occurrence_time=_i(inp.get("structure_occurrence_ms")) or None,
        confirmation_time=_i(inp.get("structure_confirm_ms")) or None,
        valid_until=_i(inp.get("structure_valid_until")) or None,
        supporting_facts=(path,) if path else (),
        contradictions=contra, hard_veto=veto, source_as_of=as_of,
        facts={
            "path": path,
            "registered_level": inp.get("registered_level"),
            "invalidation_price": inp.get("invalidation_price"),
            "no_sign_flip": True,
        },
    )


def _phase(inp: dict[str, Any], as_of: int) -> DomainRecord:
    from engine.market_judgment_shadow.phase_classifier import classify_phase

    ph = classify_phase(inp)
    return DomainRecord(
        "PHASE", _s(inp.get("phase_side") or inp.get("direction") or "NONE"),
        "BIASED" if ph["phase"] not in {"UNKNOWN", "ACCUMULATING"} else "NONE",
        occurrence_time=_i(inp.get("impulse_start")) or None,
        confirmation_time=_i(inp.get("phase_confirm_ms")) or None,
        supporting_facts=tuple(ph.get("supporting_facts") or ()),
        contradictions=tuple(ph.get("contradictions") or ()),
        hard_veto=tuple(ph.get("hard_veto") or ()),
        source_as_of=as_of,
        facts={
            "phase": ph["phase"],
            "impulse_start": inp.get("impulse_start"),
            "distance_from_structure_atr": inp.get("distance_from_structure_atr"),
            "distance_from_vwap_atr": inp.get("distance_from_vwap_atr"),
            "path_travel_atr": inp.get("path_travel_atr") or inp.get("atr_traveled"),
            "local_extension": inp.get("local_extension"),
            "macro_stretch": inp.get("macro_stretch"),
            "pullback_confirmed": inp.get("pullback_confirmed"),
            "compression_confirmed": inp.get("compression_confirmed"),
        },
    )


def build_evidence_ledger(inp: dict[str, Any], *, as_of_ms: int = 0) -> EvidenceLedger:
    as_of = _i(as_of_ms or inp.get("as_of_ms"))
    return EvidenceLedger(
        as_of_ms=as_of,
        pressure=_pressure(inp, as_of),
        flow=_flow(inp, as_of),
        structure=_structure(inp, as_of),
        phase=_phase(inp, as_of),
    )
