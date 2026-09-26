"""Per-symbol / side / batch PositionDirective. Tighten-only.

Classification change must not auto-EXIT.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from engine.orthogonal.constants import (
    DIRECTIVE_RANK,
    DIR_EXIT,
    DIR_HOLD,
    DIR_PROTECT,
    RULE_VERSION,
)


def _rank(d: str) -> int:
    return int(DIRECTIVE_RANK.get(str(d or DIR_HOLD).upper(), 0))


@dataclass(frozen=True)
class DirectiveKey:
    symbol: str
    side: str
    batch: str = "0"

    def as_str(self) -> str:
        return f"{self.symbol}|{self.side}|{self.batch}"

    @classmethod
    def parse(cls, s: str) -> "DirectiveKey":
        parts = str(s or "").split("|")
        return cls(
            symbol=parts[0] if parts else "",
            side=parts[1] if len(parts) > 1 else "",
            batch=parts[2] if len(parts) > 2 else "0",
        )


@dataclass
class DirectiveState:
    symbol: str
    side: str
    batch: str = "0"
    directive: str = DIR_HOLD
    reason: str = ""
    rule_version: str = RULE_VERSION

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class PositionDirectiveBook:
    def __init__(self) -> None:
        self._rows: dict[str, DirectiveState] = {}

    def get(self, symbol: str, side: str, batch: str = "0") -> DirectiveState:
        k = DirectiveKey(str(symbol).upper(), str(side).upper(), str(batch or "0")).as_str()
        return self._rows.get(k) or DirectiveState(
            symbol=str(symbol).upper(), side=str(side).upper(), batch=str(batch or "0"),
        )

    def tighten(
        self,
        symbol: str,
        side: str,
        new_dir: str,
        *,
        batch: str = "0",
        reason: str = "",
    ) -> DirectiveState:
        key = DirectiveKey(str(symbol).upper(), str(side).upper(), str(batch or "0"))
        cur = self._rows.get(key.as_str())
        nxt = str(new_dir or DIR_HOLD).upper()
        if nxt not in DIRECTIVE_RANK:
            nxt = DIR_HOLD
        if cur is None:
            row = DirectiveState(symbol=key.symbol, side=key.side, batch=key.batch,
                                 directive=nxt, reason=reason)
            self._rows[key.as_str()] = row
            return row
        if _rank(nxt) >= _rank(cur.directive):
            row = DirectiveState(symbol=key.symbol, side=key.side, batch=key.batch,
                                 directive=nxt, reason=reason or cur.reason)
            self._rows[key.as_str()] = row
            return row
        return cur

    def clear(self, symbol: str, side: str, batch: str = "0") -> None:
        k = DirectiveKey(str(symbol).upper(), str(side).upper(), str(batch or "0")).as_str()
        self._rows.pop(k, None)

    def on_classify_change(self, symbol: str, side: str, batch: str = "0") -> DirectiveState:
        """Classify change is not an exit. Leave / HOLD."""
        self.clear(symbol, side, batch)
        return self.get(symbol, side, batch)

    def apply_shock_protect(self, symbol: str, side: str, batch: str = "0") -> DirectiveState:
        return self.tighten(symbol, side, DIR_PROTECT, batch=batch, reason="btc_shock_protect")

    def to_persist(self) -> dict[str, Any]:
        return {k: v.to_dict() for k, v in self._rows.items()}

    def load_persist(self, d: dict[str, Any] | None) -> None:
        self._rows = {}
        for k, v in (d or {}).items():
            key = DirectiveKey.parse(k)
            directive = str((v or {}).get("directive") or DIR_HOLD)
            reason = str((v or {}).get("reason") or "")
            # One-bar probe-reject EXIT must not survive restart / gap recovery.
            if directive == DIR_EXIT and "fast_probe_rejected_exit" in reason:
                continue
            self._rows[key.as_str()] = DirectiveState(
                symbol=str((v or {}).get("symbol") or key.symbol),
                side=str((v or {}).get("side") or key.side),
                batch=str((v or {}).get("batch") or key.batch),
                directive=directive,
                reason=reason,
                rule_version=str((v or {}).get("rule_version") or RULE_VERSION),
            )
