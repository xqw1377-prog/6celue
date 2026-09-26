"""Full-slot waitlist — bookkeeping only; candidates expire each 3m generation."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any


@dataclass
class WaitlistCandidate:
    candidate_id: str
    symbol: str
    side: str
    generation: int
    created_as_of_ms: int
    expires_as_of_ms: int
    signal_id: str = ""
    intent_id: str = ""
    payload_hash: str = ""
    status: str = "WAITING"  # WAITING | EXPIRED | CONSUMED

    def expired(self, now_ms: int | None = None) -> bool:
        now = int(now_ms if now_ms is not None else time.time() * 1000)
        return now >= int(self.expires_as_of_ms or 0)

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "symbol": self.symbol,
            "side": self.side,
            "generation": self.generation,
            "created_as_of_ms": self.created_as_of_ms,
            "expires_as_of_ms": self.expires_as_of_ms,
            "signal_id": self.signal_id,
            "intent_id": self.intent_id,
            "payload_hash": self.payload_hash,
            "status": self.status,
        }


class WaitlistBook:
    """No order intents or risk reservations."""

    def __init__(self, *, bar_ttl_ms: int = 180_000) -> None:
        self._bar_ttl_ms = max(60_000, int(bar_ttl_ms))
        self._generation = 0
        self._rows: dict[str, WaitlistCandidate] = {}

    @property
    def generation(self) -> int:
        return self._generation

    def advance_bar(self, as_of_ms: int | None = None) -> int:
        """Expire prior generation; bump bar counter."""
        now = int(as_of_ms if as_of_ms is not None else time.time() * 1000)
        for c in self._rows.values():
            if c.status == "WAITING" and c.expired(now):
                c.status = "EXPIRED"
        self._generation += 1
        return self._generation

    def offer(
        self,
        *,
        symbol: str,
        side: str,
        signal_id: str = "",
        intent_id: str = "",
        payload_hash: str = "",
        as_of_ms: int | None = None,
    ) -> WaitlistCandidate:
        """Register candidate for current generation; replaces same symbol+side waiting row."""
        now = int(as_of_ms if as_of_ms is not None else time.time() * 1000)
        sym = str(symbol or "").upper().strip()
        sd = str(side or "").upper().strip()
        key = f"{sym}|{sd}"
        for old in list(self._rows.values()):
            if old.status == "WAITING" and old.expired(now):
                old.status = "EXPIRED"
        cid = str(uuid.uuid4())
        cand = WaitlistCandidate(
            candidate_id=cid,
            symbol=sym,
            side=sd,
            generation=self._generation,
            created_as_of_ms=now,
            expires_as_of_ms=now + self._bar_ttl_ms,
            signal_id=str(signal_id or ""),
            intent_id=str(intent_id or ""),
            payload_hash=str(payload_hash or ""),
            status="WAITING",
        )
        self._rows[key] = cand
        return cand

    def active_candidates(self, as_of_ms: int | None = None) -> list[WaitlistCandidate]:
        now = int(as_of_ms if as_of_ms is not None else time.time() * 1000)
        out: list[WaitlistCandidate] = []
        for c in self._rows.values():
            if c.status != "WAITING":
                continue
            if c.expired(now):
                c.status = "EXPIRED"
                continue
            out.append(c)
        return out

    def consume(self, symbol: str, side: str) -> WaitlistCandidate | None:
        key = f"{str(symbol).upper()}|{str(side).upper()}"
        c = self._rows.get(key)
        if c is None or c.status != "WAITING":
            return None
        c.status = "CONSUMED"
        return c

    def metrics(self) -> dict[str, Any]:
        waiting = sum(1 for c in self._rows.values() if c.status == "WAITING")
        expired = sum(1 for c in self._rows.values() if c.status == "EXPIRED")
        consumed = sum(1 for c in self._rows.values() if c.status == "CONSUMED")
        return {
            "generation": self._generation,
            "waiting": waiting,
            "expired": expired,
            "consumed": consumed,
            "expiry_rate": (expired / max(1, expired + consumed + waiting)),
        }
