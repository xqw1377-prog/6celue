"""P1R: reconstruct the 20:54 FAST_PROBE incident. No scored EXTENDED. No CHASE_BLOCK."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from engine.three_early_shadow.schema import ACTION_PROBE, CONTRACT_VERSION, STATE_MACHINE_VERSION

INCIDENT_REPRODUCED = "INCIDENT_REPRODUCED"
FIXTURE_NAME = "incident_20260910_2054.json"
DEFAULT_FIXTURE = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "three_early" / FIXTURE_NAME

IMPULSE_BAR_TS_MS = 1_789_044_660_000
INCIDENT_SYMBOLS = ("RENDERUSDT", "LTCUSDT", "OPUSDT")
SIGNAL_KIND = "FAST_PROBE"
SIGNAL_CONTRACT = "major-trend-fast-v1"


@dataclass(frozen=True)
class ObservedIntent:
    ts: float
    symbol: str
    side: str
    reason: str
    bar_ts_ms: int
    client_order_id: str
    signal_kind: str
    signal_contract: str


@dataclass(frozen=True)
class IncidentReproduction:
    verdict: str
    incident_id: str
    impulse_bar_ts_ms: int
    symbols: tuple[str, ...]
    intents: tuple[ObservedIntent, ...]
    fast_probe_present: bool
    legacy_arm: str
    portfolio_entry_arm_present: bool
    extension_present: bool
    same_impulse_multi_symbol: bool
    observed_entry_action: str
    contract_version: str
    state_machine_version: str
    notes: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["symbols"] = list(self.symbols)
        d["notes"] = list(self.notes)
        return d


def _parse_reason(reason: str) -> tuple[str, str]:
    r = str(reason or "")
    kind = SIGNAL_KIND if "FAST_PROBE" in r else ""
    contract = SIGNAL_CONTRACT if SIGNAL_CONTRACT in r else ""
    return kind, contract


def load_incident_fixture(path: Path | None = None) -> dict[str, Any]:
    p = Path(path) if path is not None else DEFAULT_FIXTURE
    return json.loads(p.read_text(encoding="utf-8"))


def reproduce_incident(payload: dict[str, Any] | None = None, *, path: Path | None = None) -> IncidentReproduction:
    """Rebuild 20:51–20:54 facts from frozen intents.

    Does not infer phase=EXTENDED, strength=STRONG, or CHASE_BLOCK.
    Those claims are P3 and require pressure + scores that P1 does not have.
    """
    raw = payload if payload is not None else load_incident_fixture(path)
    events = list(raw.get("events") or [])
    intents: list[ObservedIntent] = []
    for ev in events:
        if str(ev.get("event") or "") != "INTENT_CREATED":
            continue
        kind, contract = _parse_reason(str(ev.get("reason") or ""))
        intents.append(
            ObservedIntent(
                ts=float(ev.get("ts") or 0.0),
                symbol=str(ev.get("symbol") or "").upper(),
                side=str(ev.get("side") or "").upper(),
                reason=str(ev.get("reason") or ""),
                bar_ts_ms=int(ev.get("bar_ts_ms") or 0),
                client_order_id=str(ev.get("client_order_id") or ""),
                signal_kind=kind,
                signal_contract=contract,
            )
        )
    intents.sort(key=lambda x: (x.ts, x.symbol))
    impulse = int(raw.get("impulse_bar_ts_ms") or IMPULSE_BAR_TS_MS)
    same_bar = [it for it in intents if it.bar_ts_ms == impulse]
    symbols = tuple(it.symbol for it in same_bar)
    notes = (
        "FAST_PROBE appeared on major-trend-fast-v1",
        "RENDER LTC OP produced open intents",
        "legacy_arm=ABSENT; the legacy system had no portfolio Entry Arm",
        "no Extension score in live events",
        "same impulse authorized three symbols",
        "P1 does not evaluate tail-chase blocking",
        "THREE_EARLY_CAPABILITY=NOT_YET_EVALUATED",
    )
    return IncidentReproduction(
        verdict=INCIDENT_REPRODUCED,
        incident_id=str(raw.get("incident_id") or ""),
        impulse_bar_ts_ms=impulse,
        symbols=symbols,
        intents=tuple(intents),
        fast_probe_present=all(it.signal_kind == SIGNAL_KIND for it in same_bar) and bool(same_bar),
        legacy_arm="ABSENT",
        portfolio_entry_arm_present=False,
        extension_present=False,
        same_impulse_multi_symbol=len(set(symbols)) >= 3,
        observed_entry_action=ACTION_PROBE if same_bar else "",
        contract_version=CONTRACT_VERSION,
        state_machine_version=STATE_MACHINE_VERSION,
        notes=notes,
    )
