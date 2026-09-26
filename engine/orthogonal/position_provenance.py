"""Per-lot origin tags. Restore from ledger; never re-infer from live labels."""
from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from engine.orthogonal.constants import (
    ENGINE_NONE,
    ENTRY_FAST_PROBE,
    ORIGIN_LEGACY,
    REASON_POSITION_PROVENANCE_UNKNOWN,
    RULE_VERSION,
    SIDE_NONE,
)

_LOCK = threading.Lock()


PROVENANCE_FIELDS = (
    "origin_engine",
    "entry_mode_at_open",
    "entry_direction",
    "permission_snapshot_id",
    "portfolio_regime_at_open",
    "confirmation_source_at_open",
    "strategy_version",
    "opened_at",
    "fast_transition_id",
)


@dataclass
class LotProvenance:
    symbol: str = ""
    batch: str = "0"
    origin_engine: str = ""
    entry_mode_at_open: str = ""
    entry_direction: str = ""
    permission_snapshot_id: str = ""
    portfolio_regime_at_open: str = ""
    confirmation_source_at_open: str = ""
    strategy_version: str = RULE_VERSION
    opened_at: float = 0.0
    fast_transition_id: str = ""
    current_position_mode: str = ""
    promoted_from: str = ""
    missing: bool = False
    reason: str = ""

    @property
    def is_legacy(self) -> bool:
        return self.missing or str(self.origin_engine or "") == ORIGIN_LEGACY

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "LotProvenance":
        d = d or {}
        return cls(
            symbol=str(d.get("symbol") or "").upper(),
            batch=str(d.get("batch") or "0"),
            origin_engine=str(d.get("origin_engine") or ""),
            entry_mode_at_open=str(d.get("entry_mode_at_open") or ""),
            entry_direction=str(d.get("entry_direction") or ""),
            permission_snapshot_id=str(d.get("permission_snapshot_id") or ""),
            portfolio_regime_at_open=str(d.get("portfolio_regime_at_open") or ""),
            confirmation_source_at_open=str(d.get("confirmation_source_at_open") or ""),
            strategy_version=str(d.get("strategy_version") or RULE_VERSION),
            opened_at=float(d.get("opened_at") or 0.0),
            fast_transition_id=str(d.get("fast_transition_id") or ""),
            current_position_mode=str(d.get("current_position_mode") or ""),
            promoted_from=str(d.get("promoted_from") or ""),
            missing=bool(d.get("missing")),
            reason=str(d.get("reason") or ""),
        )


def tags_present(d: dict[str, Any] | None) -> bool:
    d = d or {}
    eng = str(d.get("origin_engine") or d.get("engine_source") or "").strip()
    mode = str(d.get("entry_mode_at_open") or d.get("entry_mode") or "").strip()
    return bool(eng) and eng.upper() != ORIGIN_LEGACY and bool(mode or d.get("entry_direction"))


def legacy_unknown(symbol: str, batch: str = "0") -> LotProvenance:
    return LotProvenance(
        symbol=str(symbol or "").upper(),
        batch=str(batch or "0"),
        origin_engine=ORIGIN_LEGACY,
        entry_mode_at_open="",
        entry_direction=SIDE_NONE,
        missing=True,
        reason=REASON_POSITION_PROVENANCE_UNKNOWN,
    )


def from_existing_tags(symbol: str, d: dict[str, Any] | None, *, batch: str = "0") -> LotProvenance:
    d = d or {}
    if not tags_present(d):
        return legacy_unknown(symbol, batch)
    origin = str(d.get("origin_engine") or d.get("engine_source") or "").upper()
    mode = str(d.get("entry_mode_at_open") or d.get("entry_mode") or "")
    direction = str(d.get("entry_direction") or d.get("side") or "").upper()
    return LotProvenance(
        symbol=str(symbol or "").upper(),
        batch=str(d.get("batch") or batch or "0"),
        origin_engine=origin,
        entry_mode_at_open=mode,
        entry_direction=direction,
        permission_snapshot_id=str(d.get("permission_snapshot_id") or d.get("state_snapshot_version") or ""),
        portfolio_regime_at_open=str(d.get("portfolio_regime_at_open") or d.get("portfolio_regime") or ""),
        confirmation_source_at_open=str(d.get("confirmation_source_at_open") or d.get("confirmation_source") or ""),
        strategy_version=str(d.get("strategy_version") or RULE_VERSION),
        opened_at=float(d.get("opened_at") or d.get("entry_time") or 0.0),
        fast_transition_id=str(d.get("fast_transition_id") or ""),
        current_position_mode=str(d.get("current_position_mode") or mode),
        promoted_from=str(d.get("promoted_from") or ""),
        missing=False,
        reason="restored_ledger",
    )


def stamp_from_open(
    *,
    symbol: str,
    origin_engine: str,
    entry_mode: str,
    entry_direction: str,
    permission_snapshot_id: str = "",
    portfolio_regime: str = "",
    confirmation_source: str = "",
    fast_transition_id: str = "",
    opened_at: float = 0.0,
    batch: str = "0",
) -> LotProvenance:
    return LotProvenance(
        symbol=str(symbol or "").upper(),
        batch=str(batch or "0"),
        origin_engine=str(origin_engine or "").upper(),
        entry_mode_at_open=str(entry_mode or ""),
        entry_direction=str(entry_direction or "").upper(),
        permission_snapshot_id=str(permission_snapshot_id or ""),
        portfolio_regime_at_open=str(portfolio_regime or ""),
        confirmation_source_at_open=str(confirmation_source or ""),
        strategy_version=RULE_VERSION,
        opened_at=float(opened_at or time.time()),
        fast_transition_id=str(fast_transition_id or ""),
        current_position_mode=str(entry_mode or ""),
        missing=False,
        reason="stamped_open",
    )


class ProvenanceBook:
    def __init__(self) -> None:
        self._lots: dict[str, LotProvenance] = {}

    def _key(self, symbol: str, batch: str = "0") -> str:
        return f"{str(symbol or '').upper()}|{str(batch or '0')}"

    def get(self, symbol: str, batch: str = "0") -> LotProvenance | None:
        return self._lots.get(self._key(symbol, batch))

    def put(self, lot: LotProvenance) -> LotProvenance:
        self._lots[self._key(lot.symbol, lot.batch)] = lot
        return lot

    def restore(self, symbol: str, tags: dict[str, Any] | None = None, *, batch: str = "0") -> LotProvenance:
        existing = self.get(symbol, batch)
        if existing is not None and not existing.is_legacy:
            return existing
        if tags_present(tags):
            lot = from_existing_tags(symbol, tags, batch=batch)
            return self.put(lot)
        lot = legacy_unknown(symbol, batch)
        return self.put(lot)

    def apply_to_position(self, pos: Any, lot: LotProvenance) -> None:
        if pos is None:
            return
        for name in PROVENANCE_FIELDS:
            try:
                setattr(pos, name, getattr(lot, name))
            except Exception:
                pass
        try:
            if not getattr(pos, "engine_source", ""):
                pos.engine_source = lot.origin_engine
            if not getattr(pos, "entry_mode", ""):
                pos.entry_mode = lot.entry_mode_at_open
        except Exception:
            pass

    def to_persist(self) -> dict[str, Any]:
        return {k: v.to_dict() for k, v in self._lots.items()}

    def load_persist(self, d: dict[str, Any] | None) -> None:
        self._lots = {}
        for k, v in (d or {}).items():
            lot = LotProvenance.from_dict(v)
            if not lot.symbol and "|" in str(k):
                lot.symbol = str(k).split("|", 1)[0]
            self._lots[self._key(lot.symbol, lot.batch)] = lot


def attach_provenance_fields(pos: Any, lot: LotProvenance) -> None:
    ProvenanceBook().apply_to_position(pos, lot)


def extract_tags_from_obj(obj: Any) -> dict[str, Any]:
    if obj is None:
        return {}
    if isinstance(obj, dict):
        return dict(obj)
    out: dict[str, Any] = {}
    for name in PROVENANCE_FIELDS + ("engine_source", "entry_mode", "side", "entry_time"):
        if hasattr(obj, name):
            out[name] = getattr(obj, name)
    return out


def fast_probe_must_exit(lot: LotProvenance | None) -> bool:
    if lot is None:
        return False
    return str(lot.entry_mode_at_open or "").upper() == ENTRY_FAST_PROBE
