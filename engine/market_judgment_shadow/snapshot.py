"""15s decision snapshots vs independent market episodes."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Iterable


@dataclass(frozen=True)
class DecisionSnapshot:
    as_of_ms: int
    observed_side: str = "NONE"
    observed_level: str = "L1"
    committed_side: str = "NONE"
    committed_level: str = "L1"
    committed_state: str = "L1_RANGE"
    state_since_ms: int = 0
    evidence_since_ms: int = 0
    transition_reason: str = ""
    truth_evaluation_pending: bool = True
    market_episode_id: str = ""
    macro_regime_id: str = ""
    suggested_entry_engine: str = "NONE"
    grants_entry_permission: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class MarketEpisode:
    market_episode_id: str
    macro_regime_id: str
    committed_state: str
    committed_side: str
    committed_level: str
    first_as_of_ms: int
    last_as_of_ms: int
    snapshot_count: int
    evaluation_as_of_ms: int
    split: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def group_episodes(snaps: Iterable[DecisionSnapshot | dict[str, Any]]) -> list[MarketEpisode]:
    """One episode per contiguous committed_state run. Evaluate at first commit."""
    rows: list[DecisionSnapshot] = []
    for raw in snaps:
        if isinstance(raw, DecisionSnapshot):
            rows.append(raw)
        else:
            rows.append(
                DecisionSnapshot(
                    as_of_ms=int(raw.get("as_of_ms") or 0),
                    observed_side=str(raw.get("observed_side") or "NONE"),
                    observed_level=str(raw.get("observed_level") or "L1"),
                    committed_side=str(raw.get("committed_side") or raw.get("side") or "NONE"),
                    committed_level=str(raw.get("committed_level") or raw.get("level") or "L1"),
                    committed_state=str(raw.get("committed_state") or raw.get("machine_state") or "L1_RANGE"),
                    state_since_ms=int(raw.get("state_since_ms") or 0),
                    evidence_since_ms=int(raw.get("evidence_since_ms") or 0),
                    transition_reason=str(raw.get("transition_reason") or ""),
                    truth_evaluation_pending=bool(raw.get("truth_evaluation_pending", True)),
                    market_episode_id=str(raw.get("market_episode_id") or ""),
                    macro_regime_id=str(raw.get("macro_regime_id") or ""),
                )
            )
    rows.sort(key=lambda s: int(s.as_of_ms))
    out: list[MarketEpisode] = []
    cur: list[DecisionSnapshot] = []
    for snap in rows:
        if cur and snap.committed_state != cur[-1].committed_state:
            out.append(_flush(cur))
            cur = [snap]
        else:
            cur.append(snap)
    if cur:
        out.append(_flush(cur))
    return out


def _flush(cur: list[DecisionSnapshot]) -> MarketEpisode:
    first = cur[0]
    eid = first.market_episode_id or f"{first.committed_state}_{first.as_of_ms}"
    return MarketEpisode(
        market_episode_id=eid,
        macro_regime_id=first.macro_regime_id or "",
        committed_state=first.committed_state,
        committed_side=first.committed_side,
        committed_level=first.committed_level,
        first_as_of_ms=int(first.as_of_ms),
        last_as_of_ms=int(cur[-1].as_of_ms),
        snapshot_count=len(cur),
        evaluation_as_of_ms=int(first.as_of_ms),
    )
