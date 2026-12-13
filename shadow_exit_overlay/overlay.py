"""影子账户。系统入场保留；影子提前离场后保持现金，直到该笔 baseline 结束。"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from shadow_exit_overlay.config import Config, load_config, parse_iso_ms
from shadow_exit_overlay.metrics import summarize
from shadow_exit_overlay.pricing import (
    conservative_stop_price,
    execution_window,
    intra_bar_order,
    price_pnl,
    stop_touched,
)
from shadow_exit_overlay.rules import evaluate_rules
from shadow_exit_overlay.schema import TYPE_PRIORITY, Event, parse_event

_STALE = {"stale", "disconnected", "missing", "halted"}


def q(value: float | None, nd: int = 8) -> float | None:
    if value is None:
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return round(float(value), nd)


@dataclass
class LegPath:
    max_high: float | None = None
    min_low: float | None = None

    def note(self, price: float) -> None:
        self.max_high = price if self.max_high is None else max(self.max_high, price)
        self.min_low = price if self.min_low is None else min(self.min_low, price)

    def note_bar_extremes(self, bar: Event) -> None:
        assert bar.high is not None and bar.low is not None
        self.note(bar.high)
        self.note(bar.low)


@dataclass
class Position:
    position_id: str
    symbol: str
    side: str
    entry_ts: int
    entry_price: float
    qty: float
    entry_fee: float | None
    entry_source: str
    hard_stop: float | None
    favorable_level: float | None
    sample_synthetic: bool
    baseline_status: str = "open"
    shadow_status: str = "open"
    baseline_fills: list[dict[str, Any]] = field(default_factory=list)
    shadow_exit: dict[str, Any] | None = None
    pending_close_ts: int | None = None
    pending_rules: list[str] = field(default_factory=list)
    pending_evidence: dict[str, Any] = field(default_factory=dict)
    funding_baseline: float = 0.0
    funding_shadow: float = 0.0
    funding_events: int = 0
    flags: set[str] = field(default_factory=set)
    baseline_path: LegPath = field(default_factory=LegPath)
    shadow_path: LegPath = field(default_factory=LegPath)
    post_shadow_favorable: float | None = None
    last_mark: float | None = None
    exit_reason: str = ""
    decision_basis: str = ""
    decision_ts_ms: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "position_id": self.position_id,
            "symbol": self.symbol,
            "side": self.side,
            "entry_ts": self.entry_ts,
            "entry_price": self.entry_price,
            "qty": self.qty,
            "entry_fee": self.entry_fee,
            "entry_source": self.entry_source,
            "hard_stop": self.hard_stop,
            "favorable_level": self.favorable_level,
            "sample_synthetic": self.sample_synthetic,
            "baseline_status": self.baseline_status,
            "shadow_status": self.shadow_status,
            "baseline_fills": self.baseline_fills,
            "shadow_exit": self.shadow_exit,
            "pending_close_ts": self.pending_close_ts,
            "pending_rules": self.pending_rules,
            "pending_evidence": self.pending_evidence,
            "funding_baseline": self.funding_baseline,
            "funding_shadow": self.funding_shadow,
            "funding_events": self.funding_events,
            "flags": sorted(self.flags),
            "baseline_path": {"max_high": self.baseline_path.max_high, "min_low": self.baseline_path.min_low},
            "shadow_path": {"max_high": self.shadow_path.max_high, "min_low": self.shadow_path.min_low},
            "post_shadow_favorable": self.post_shadow_favorable,
            "last_mark": self.last_mark,
            "exit_reason": self.exit_reason,
            "decision_basis": self.decision_basis,
            "decision_ts_ms": self.decision_ts_ms,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Position":
        pos = cls(
            position_id=raw["position_id"],
            symbol=raw["symbol"],
            side=raw["side"],
            entry_ts=int(raw["entry_ts"]),
            entry_price=float(raw["entry_price"]),
            qty=float(raw["qty"]),
            entry_fee=raw["entry_fee"],
            entry_source=raw["entry_source"],
            hard_stop=raw["hard_stop"],
            favorable_level=raw["favorable_level"],
            sample_synthetic=bool(raw["sample_synthetic"]),
        )
        pos.baseline_status = raw["baseline_status"]
        pos.shadow_status = raw["shadow_status"]
        pos.baseline_fills = list(raw["baseline_fills"])
        pos.shadow_exit = raw["shadow_exit"]
        pos.pending_close_ts = raw["pending_close_ts"]
        pos.pending_rules = list(raw["pending_rules"])
        pos.pending_evidence = dict(raw["pending_evidence"])
        pos.funding_baseline = float(raw["funding_baseline"])
        pos.funding_shadow = float(raw["funding_shadow"])
        pos.funding_events = int(raw["funding_events"])
        pos.flags = set(raw["flags"])
        pos.baseline_path.max_high = raw["baseline_path"]["max_high"]
        pos.baseline_path.min_low = raw["baseline_path"]["min_low"]
        pos.shadow_path.max_high = raw["shadow_path"]["max_high"]
        pos.shadow_path.min_low = raw["shadow_path"]["min_low"]
        pos.post_shadow_favorable = raw["post_shadow_favorable"]
        pos.last_mark = raw["last_mark"]
        pos.exit_reason = raw.get("exit_reason") or ""
        pos.decision_basis = raw.get("decision_basis") or ""
        pos.decision_ts_ms = raw.get("decision_ts_ms")
        return pos


@dataclass
class Book:
    config: Config
    synthetic: bool = False
    funding_mode: str = "auto"
    collection_started_at: str | None = None
    collection_started_at_ms: int | None = None
    code_sha: str | None = None
    applied_ids: set[str] = field(default_factory=set)
    watermark_ts_ms: int | None = None
    positions: dict[str, Position] = field(default_factory=dict)
    bars: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    intervals: dict[str, list[int]] = field(default_factory=dict)
    equity: list[dict[str, Any]] = field(default_factory=list)
    audits: list[dict[str, Any]] = field(default_factory=list)
    coverage: dict[str, int] = field(default_factory=dict)
    input_not_sorted: bool = False
    any_synthetic: bool = False
    bar_quality_seen: bool = False
    seen_funding: bool = False
    orphans: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.collection_started_at:
            self.collection_started_at_ms = parse_iso_ms(self.collection_started_at)
        base = {
            "events_seen": 0,
            "events_accepted": 0,
            "events_rejected": 0,
            "duplicates": 0,
            "late_ignored": 0,
            "bars_accepted": 0,
            "open_bars_ignored": 0,
            "invalid_ohlc": 0,
            "duplicate_bars": 0,
            "duplicate_bar_conflicts": 0,
            "signals_fired": 0,
            "hard_stops": 0,
            "exec_window_missed": 0,
            "same_bar_refused": 0,
            "stale_bars": 0,
            "funding_events": 0,
            "funding_unattributed": 0,
        }
        for key, value in base.items():
            self.coverage.setdefault(key, value)

    def to_dict(self) -> dict[str, Any]:
        return {
            "state_schema": "shadow_exit_overlay_state_v1",
            "config_hash": self.config.config_hash,
            "version": self.config.version,
            "synthetic": self.synthetic,
            "funding_mode": self.funding_mode,
            "collection_started_at": self.collection_started_at,
            "code_sha": self.code_sha,
            "applied_ids": sorted(self.applied_ids),
            "watermark_ts_ms": self.watermark_ts_ms,
            "positions": {k: v.to_dict() for k, v in sorted(self.positions.items())},
            "bars": self.bars,
            "intervals": self.intervals,
            "equity": self.equity,
            "audits": self.audits,
            "coverage": self.coverage,
            "input_not_sorted": self.input_not_sorted,
            "any_synthetic": self.any_synthetic,
            "bar_quality_seen": self.bar_quality_seen,
            "seen_funding": self.seen_funding,
            "orphans": self.orphans,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any], config: Config) -> "Book":
        if raw.get("config_hash") != config.config_hash:
            raise ValueError("state_config_hash_mismatch")
        book = cls(
            config=config,
            synthetic=bool(raw.get("synthetic")),
            funding_mode=str(raw.get("funding_mode") or "auto"),
            collection_started_at=raw.get("collection_started_at"),
            code_sha=raw.get("code_sha"),
        )
        book.applied_ids = set(raw.get("applied_ids") or [])
        book.watermark_ts_ms = raw.get("watermark_ts_ms")
        book.positions = {k: Position.from_dict(v) for k, v in (raw.get("positions") or {}).items()}
        book.bars = raw.get("bars") or {}
        book.intervals = raw.get("intervals") or {}
        book.equity = list(raw.get("equity") or [])
        book.audits = list(raw.get("audits") or [])
        book.coverage.update(raw.get("coverage") or {})
        book.input_not_sorted = bool(raw.get("input_not_sorted"))
        book.any_synthetic = bool(raw.get("any_synthetic"))
        book.bar_quality_seen = bool(raw.get("bar_quality_seen"))
        book.seen_funding = bool(raw.get("seen_funding"))
        book.orphans = list(raw.get("orphans") or [])
        return book

    def apply_events(self, raw_events: list[Any]) -> None:
        order_ts: list[int] = []
        queued: list[tuple] = []
        for index, raw in enumerate(raw_events):
            self.coverage["events_seen"] += 1
            if isinstance(raw, dict) and raw.get("sample_role") == "synthetic_example":
                self.any_synthetic = True
            ev, err = parse_event(raw)
            if err or ev is None:
                event_id = str(raw.get("event_id") or f"malformed-{index}") if isinstance(raw, dict) else f"malformed-{index}"
                ts_ms = 0
                if isinstance(raw, dict):
                    try:
                        ts_ms = int(raw.get("ts_ms") or 0)
                    except (TypeError, ValueError):
                        ts_ms = 0
                queued.append((ts_ms, 8, index, event_id, "reject", err or "bad_event", raw if isinstance(raw, dict) else {"index": index}))
                continue
            order_ts.append(ev.ts_ms)
            queued.append((ev.ts_ms, TYPE_PRIORITY.get(ev.event_type, 9), ev.seq, ev.event_id, "event", ev, None))
        if order_ts != sorted(order_ts):
            self.input_not_sorted = True
        queued.sort(key=lambda item: item[:4])
        for ts_ms, _priority, _seq, event_id, kind, payload, extra in queued:
            if kind == "reject":
                if event_id in self.applied_ids:
                    self.coverage["duplicates"] += 1
                    continue
                if self.watermark_ts_ms is not None and ts_ms < self.watermark_ts_ms:
                    self.coverage["late_ignored"] += 1
                    self.applied_ids.add(event_id)
                    continue
                self._reject(event_id, str(payload), extra if isinstance(extra, dict) else {"index": event_id})
                if self.watermark_ts_ms is None or ts_ms >= self.watermark_ts_ms:
                    self.watermark_ts_ms = ts_ms
                continue
            ev = payload
            assert isinstance(ev, Event)
            if ev.sample_role == "synthetic_example":
                self.any_synthetic = True
            if ev.event_id in self.applied_ids:
                self.coverage["duplicates"] += 1
                self._audit(ev, "duplicate_ignored")
                continue
            if self.watermark_ts_ms is not None and ev.ts_ms < self.watermark_ts_ms:
                self.coverage["late_ignored"] += 1
                self.applied_ids.add(ev.event_id)
                self._audit(ev, "late_ignored")
                self._flag_late(ev)
                continue
            self._apply_one(ev)
            self.applied_ids.add(ev.event_id)
            self.watermark_ts_ms = ev.ts_ms

    def rows(self) -> list[dict[str, Any]]:
        body = [self._row(pos) for pos in sorted(self.positions.values(), key=lambda p: (p.entry_ts, p.position_id))]
        return body + list(self.orphans)

    def summary(self, *, input_sha256: str | None = None) -> dict[str, Any]:
        meta = {
            "input_sha256": input_sha256,
            "input_not_sorted": self.input_not_sorted,
            "watermark_ts_ms": self.watermark_ts_ms,
            "funding_mode": self.funding_mode,
            "collection_started_at": self.collection_started_at,
            "code_sha": self.code_sha,
            "any_synthetic": self.any_synthetic or self.synthetic,
            "bar_quality_seen": self.bar_quality_seen,
            "seen_funding": self.seen_funding,
            "coverage": dict(self.coverage),
        }
        return summarize(self.rows(), self.equity, self.config, meta)

    def _reject(self, event_id: str, reason: str, raw: dict[str, Any]) -> None:
        if event_id and event_id in self.applied_ids:
            self.coverage["duplicates"] += 1
            return
        self.coverage["events_rejected"] += 1
        if reason == "invalid_ohlc":
            self.coverage["invalid_ohlc"] += 1
            self._flag_invalid_bar(raw)
        if reason == "funding_unattributed":
            self.coverage["funding_unattributed"] += 1
        if event_id:
            self.applied_ids.add(event_id)
        self.audits.append(
            {
                "event_id": event_id,
                "disposition": "rejected",
                "reason": reason,
                "symbol": str(raw.get("symbol") or "") if isinstance(raw, dict) else "",
                "ts_ms": raw.get("ts_ms") if isinstance(raw, dict) else None,
            }
        )

    def _audit(self, ev: Event, disposition: str, **extra: Any) -> None:
        row = {
            "event_id": ev.event_id,
            "disposition": disposition,
            "event_type": ev.event_type,
            "symbol": ev.symbol,
            "ts_ms": ev.ts_ms,
            "position_id": ev.position_id,
        }
        row.update(extra)
        self.audits.append(row)

    def _flag_invalid_bar(self, raw: dict[str, Any]) -> None:
        symbol = str(raw.get("symbol") or "").upper()
        for pos in self.positions.values():
            if pos.symbol == symbol and pos.baseline_status == "open":
                pos.flags.add("invalid_ohlc_during_hold")

    def _flag_late(self, ev: Event) -> None:
        for pos in self.positions.values():
            if pos.symbol != ev.symbol:
                continue
            end = pos.baseline_fills[-1]["ts_ms"] if pos.baseline_fills and pos.baseline_status == "closed" else None
            if end is None or ev.ts_ms <= end:
                if ev.ts_ms >= pos.entry_ts:
                    pos.flags.add("tape_late_bar")

    def _apply_one(self, ev: Event) -> None:
        self.coverage["events_accepted"] += 1
        if ev.event_type == "market_bar":
            self._on_bar(ev)
        elif ev.event_type == "entry":
            self._on_entry(ev)
        elif ev.event_type == "exit":
            self._on_exit(ev)
        elif ev.event_type == "funding":
            self._on_funding(ev)
        else:
            self._audit(ev, "ignored_unsupported")

    def _symbol_bars(self, symbol: str) -> list[Event]:
        events: list[Event] = []
        for raw in self.bars.get(symbol, []):
            ev, err = parse_event(raw)
            if ev is not None and err is None:
                events.append(ev)
        return events

    def _duration_state(self, symbol: str) -> str:
        gaps = self.intervals.get(symbol) or []
        if len(gaps) < 3:
            return "unconfirmed"
        return "ok" if self._duration_ok(symbol) else "mismatch"

    def _duration_ok(self, symbol: str) -> bool:
        gaps = self.intervals.get(symbol) or []
        if len(gaps) < 3:
            return False
        ordered = sorted(gaps)
        mid = len(ordered) // 2
        if len(ordered) % 2:
            med = ordered[mid]
        else:
            med = (ordered[mid - 1] + ordered[mid]) / 2
        expected = self.config.bar_duration_ms
        tol = float(self.config.param("bar_duration_tolerance"))
        return abs(med - expected) / expected <= tol

    def _slack(self) -> int:
        return max(1, int(self.config.bar_duration_ms * float(self.config.param("bar_duration_tolerance"))))

    def _on_bar(self, ev: Event) -> None:
        if ev.quality:
            self.bar_quality_seen = True
        if ev.closed is not True:
            self.coverage["open_bars_ignored"] += 1
            self._audit(ev, "open_bar_ignored")
            return
        if ev.quality in _STALE:
            self.coverage["stale_bars"] += 1
            for pos in self._open_positions(ev.symbol):
                pos.flags.add("stale_bar")
                pos.flags.add("hard_stop_unverified_stale")
            self._audit(ev, "stale_bar_ignored")
            return
        series = self.bars.setdefault(ev.symbol, [])
        if series:
            prev_close = int(series[-1]["close_ts_ms"])
            assert ev.open_ts_ms is not None and ev.close_ts_ms is not None
            delta = ev.close_ts_ms - prev_close
            self.intervals.setdefault(ev.symbol, []).append(delta)
            hole = ev.open_ts_ms - prev_close
            if hole > self._slack():
                for pos in self._open_positions(ev.symbol):
                    overlap = ev.open_ts_ms - max(prev_close, pos.entry_ts)
                    if overlap > self._slack():
                        pos.flags.add("gap_stop_unverified")
        if any(int(item["close_ts_ms"]) == ev.close_ts_ms for item in series):
            prior = next(item for item in series if int(item["close_ts_ms"]) == ev.close_ts_ms)
            same = all(math.isclose(float(prior[k]), float(getattr(ev, k)), rel_tol=0, abs_tol=1e-9) for k in ("open", "high", "low", "close"))
            if same:
                self.coverage["duplicate_bars"] += 1
                self._audit(ev, "duplicate_bar")
            else:
                self.coverage["duplicate_bar_conflicts"] += 1
                for pos in self._open_positions(ev.symbol):
                    pos.flags.add("duplicate_bar_conflict")
                self._audit(ev, "duplicate_bar_conflict")
            return
        series.append(ev.raw)
        self.coverage["bars_accepted"] += 1
        self._audit(ev, "bar_accepted")
        for pos in self._open_positions(ev.symbol):
            self._on_bar_position(pos, ev)
        self._snapshot(ev.close_ts_ms)

    def _open_positions(self, symbol: str) -> list[Position]:
        return [pos for pos in self.positions.values() if pos.symbol == symbol and pos.baseline_status == "open"]

    def _on_bar_position(self, pos: Position, bar: Event) -> None:
        if pos.hard_stop is None:
            pos.flags.add("hard_stop_missing")
        if pos.shadow_status == "pending":
            self._fill_pending(pos, bar)
        elif pos.shadow_status == "open":
            if pos.hard_stop is not None and stop_touched(pos.side, bar, pos.hard_stop, float(self.config.param("level_touch_eps"))):
                self._exit_hard_stop(pos, bar)
            elif "gap_stop_unverified" not in pos.flags and "hard_stop_missing" not in pos.flags and "stale_bar" not in pos.flags:
                self._maybe_signal(pos, bar)
        if pos.baseline_status == "open":
            pos.baseline_path.note_bar_extremes(bar)
            pos.last_mark = bar.close
            if (
                pos.shadow_status == "flat"
                and pos.shadow_exit is not None
                and pos.shadow_exit.get("ts_ms") is not None
                and bar.close_ts_ms is not None
                and bar.close_ts_ms > int(pos.shadow_exit["ts_ms"])
            ):
                self._note_post_shadow(pos, bar)
        if pos.shadow_status in {"open", "pending"}:
            pos.shadow_path.note_bar_extremes(bar)
            pos.last_mark = bar.close

    def _maybe_signal(self, pos: Position, bar: Event) -> None:
        duration_state = self._duration_state(pos.symbol)
        if duration_state == "mismatch":
            pos.flags.add("bar_duration_not_v1")
            return
        if duration_state != "ok":
            return
        bars = self._symbol_bars(pos.symbol)
        decision = evaluate_rules(
            side=pos.side,
            entry_price=pos.entry_price,
            entry_ts=pos.entry_ts,
            bars=bars,
            decision=bar,
            config=self.config,
            duration_ok=True,
            gap_blocked="gap_stop_unverified" in pos.flags,
        )
        if not decision.fired:
            return
        assert bar.close_ts_ms is not None
        pos.shadow_status = "pending"
        pos.pending_close_ts = bar.close_ts_ms
        pos.pending_rules = list(decision.rules)
        pos.pending_evidence = dict(decision.evidence)
        self.coverage["signals_fired"] += 1
        pos.flags.add("shadow_signal")

    def _fill_pending(self, pos: Position, bar: Event) -> None:
        assert pos.pending_close_ts is not None and bar.open is not None and bar.open_ts_ms is not None
        window = execution_window(
            pos.pending_close_ts,
            bar,
            self.config.bar_duration_ms,
            float(self.config.param("bar_duration_tolerance")),
        )
        if window == "ok":
            raw = float(bar.open)
            kind = "next_open"
            reason = "+".join(pos.pending_rules)
            if pos.hard_stop is not None and stop_touched(pos.side, bar, pos.hard_stop, float(self.config.param("level_touch_eps"))):
                # 开盘已经穿过止损时，成交仍是开盘（跳空），不是更有利的止损价。
                if (pos.side == "LONG" and bar.open <= pos.hard_stop) or (pos.side == "SHORT" and bar.open >= pos.hard_stop):
                    raw = float(bar.open)
                    kind = "next_open_gap_through_stop"
                    reason = "hard_stop_gap"
            self._set_shadow_exit(
                pos,
                ts_ms=bar.open_ts_ms,
                raw_price=raw,
                exec_kind=kind,
                reason=reason,
                rules=list(pos.pending_rules),
                evidence=dict(pos.pending_evidence),
                decision_close_ts=pos.pending_close_ts,
            )
            pos.flags.add("shadow_early_exit")
            self._snapshot(bar.open_ts_ms)
            return
        if window in {"same_bar", "open_before_decision"}:
            self.coverage["same_bar_refused"] += 1
            pos.flags.add("same_bar_price_refused")
            return
        self.coverage["exec_window_missed"] += 1
        decision_close_ts = pos.pending_close_ts
        pos.shadow_status = "unpriced"
        pos.pending_close_ts = None
        pos.flags.add("shadow_exec_unpriced")
        pos.shadow_exit = {
            "ts_ms": None,
            "price": None,
            "raw_price": None,
            "qty": pos.qty,
            "exec_kind": "unpriced",
            "reason": "exec_window_missed",
            "rules": list(pos.pending_rules),
            "decision_close_ts": decision_close_ts,
        }

    def _exit_hard_stop(self, pos: Position, bar: Event) -> None:
        assert pos.hard_stop is not None and bar.open_ts_ms is not None and bar.close_ts_ms is not None
        order = intra_bar_order(
            pos.side,
            bar,
            pos.hard_stop,
            pos.favorable_level,
            float(self.config.param("level_touch_eps")),
        )
        raw, how = conservative_stop_price(pos.side, bar, pos.hard_stop)
        if order == "unorderable":
            pos.flags.add("same_bar_unorderable")
        ts = bar.open_ts_ms if how == "gap_open" else bar.close_ts_ms
        self._set_shadow_exit(
            pos,
            ts_ms=ts,
            raw_price=raw,
            exec_kind=f"hard_stop_{how}",
            reason="hard_stop",
            rules=["HARD_STOP"],
            evidence={"ohlc_known_at_bar_close": True, "intra_bar_order": order, "stop": pos.hard_stop},
            decision_close_ts=None,
        )
        pos.flags.add("hard_stop_exit")
        pos.flags.add("ohlc_stop_reconstructed")
        self.coverage["hard_stops"] += 1
        # 止损价本身计入不利极值，但不用同一根更有利的影线给影子加 MFE。
        pos.shadow_path.note(raw)

    def _set_shadow_exit(
        self,
        pos: Position,
        *,
        ts_ms: int,
        raw_price: float,
        exec_kind: str,
        reason: str,
        rules: list[str],
        evidence: dict[str, Any],
        decision_close_ts: int | None,
    ) -> None:
        if decision_close_ts is not None and ts_ms < decision_close_ts:
            raise RuntimeError("exec_before_decision")
        if exec_kind == "next_open" and decision_close_ts is not None and ts_ms < decision_close_ts:
            raise RuntimeError("same_bar_exec")
        pos.shadow_status = "flat"
        pos.pending_close_ts = None
        pos.shadow_exit = {
            "ts_ms": int(ts_ms),
            "price": q(raw_price),
            "raw_price": q(raw_price),
            "qty": q(pos.qty),
            "exec_kind": exec_kind,
            "reason": reason,
            "rules": rules,
            "evidence": evidence,
            "decision_close_ts": decision_close_ts,
            "fee_source": None,
        }
        pos.shadow_path.note(raw_price)
        pos.post_shadow_favorable = raw_price
        if pos.side == "LONG":
            pos.post_shadow_favorable = raw_price
        else:
            pos.post_shadow_favorable = raw_price

    def _note_post_shadow(self, pos: Position, bar: Event) -> None:
        assert pos.shadow_exit is not None and bar.high is not None and bar.low is not None
        if pos.side == "LONG":
            price = bar.high
            pos.post_shadow_favorable = price if pos.post_shadow_favorable is None else max(pos.post_shadow_favorable, price)
        else:
            price = bar.low
            pos.post_shadow_favorable = price if pos.post_shadow_favorable is None else min(pos.post_shadow_favorable, price)

    def _on_entry(self, ev: Event) -> None:
        assert ev.price is not None and ev.qty is not None
        if ev.position_id in self.positions:
            self.positions[ev.position_id].flags.add("add_or_reentry_forbidden")
            self._audit(ev, "rejected_add_or_duplicate_entry")
            return
        qty = abs(ev.qty)
        if ev.qty < 0:
            # 记录在审计里；仓位对象在创建后补旗标。
            negative = True
        else:
            negative = False
        pos = Position(
            position_id=ev.position_id,
            symbol=ev.symbol,
            side=ev.side,
            entry_ts=ev.ts_ms,
            entry_price=ev.price,
            qty=qty,
            entry_fee=ev.fee_usd,
            entry_source=ev.source,
            hard_stop=ev.hard_stop,
            favorable_level=ev.favorable_level,
            sample_synthetic=ev.sample_role == "synthetic_example" or self.synthetic,
        )
        pos.baseline_path.note(ev.price)
        pos.shadow_path.note(ev.price)
        pos.last_mark = ev.price
        if ev.hard_stop is None:
            pos.flags.add("hard_stop_missing")
        if negative:
            pos.flags.add("qty_sign_normalized")
        if ev.fee_usd is None:
            pos.flags.add("fee_missing")
        if ev.quality == "source_unrecognized":
            pos.flags.add("source_unrecognized")
        if ev.source not in {"system", "manual", "external", "unknown"}:
            pos.flags.add("source_unrecognized")
        self.positions[ev.position_id] = pos
        self._audit(ev, "entry_accepted")
        self._snapshot(ev.ts_ms)

    def _on_exit(self, ev: Event) -> None:
        pos = self.positions.get(ev.position_id)
        if pos is None:
            self._audit(ev, "exit_without_entry")
            self._orphan_exit(ev)
            return
        if pos.baseline_status == "closed":
            pos.flags.add("duplicate_exit_ignored")
            self._audit(ev, "duplicate_exit_ignored")
            return
        assert ev.price is not None and ev.qty is not None
        fill_qty = abs(ev.qty)
        pos.baseline_fills.append(
            {
                "event_id": ev.event_id,
                "ts_ms": ev.ts_ms,
                "price": ev.price,
                "qty": fill_qty,
                "fee_usd": ev.fee_usd,
                "realized_pnl_usd": ev.realized_pnl_usd,
                "source": ev.source,
                "exit_reason": ev.exit_reason,
                "decision_basis": ev.decision_basis,
                "decision_ts_ms": ev.decision_ts_ms,
            }
        )
        pos.exit_reason = ev.exit_reason or pos.exit_reason
        pos.decision_basis = ev.decision_basis or pos.decision_basis
        pos.decision_ts_ms = ev.decision_ts_ms if ev.decision_ts_ms is not None else pos.decision_ts_ms
        filled = sum(float(item["qty"]) for item in pos.baseline_fills)
        if filled + 1e-9 < pos.qty * (1.0 - float(self.config.param("qty_match_tol"))):
            pos.flags.add("baseline_exit_incomplete")
            self._audit(ev, "baseline_exit_partial")
            return
        pos.flags.discard("baseline_exit_incomplete")
        if filled > pos.qty * (1.0 + float(self.config.param("qty_match_tol"))):
            pos.flags.add("baseline_overfill")
        if abs(filled - pos.qty) / pos.qty > float(self.config.param("qty_match_tol")):
            pos.flags.add("qty_mismatch")
        pos.baseline_status = "closed"
        if ev.source == "manual":
            pos.flags.add("manual_close")
        if ev.fee_usd is None or pos.entry_fee is None:
            pos.flags.add("fee_missing")
        self._mark_same_bar_exit(pos, ev)
        self._reconcile_realized(pos)
        if pos.shadow_status == "open":
            self._copy_baseline_exit(pos)
        elif pos.shadow_status == "pending":
            pos.flags.add("shadow_pending_at_baseline_exit")
        self._audit(ev, "baseline_exit_accepted", shadow_status=pos.shadow_status)
        self._snapshot(ev.ts_ms)

    def _orphan_exit(self, ev: Event) -> None:
        # 没有入场就不能配对照，也不用未来收盘编一个入场价。保留在 external/unknown。
        self.coverage.setdefault("exit_without_entry", 0)
        self.coverage["exit_without_entry"] = int(self.coverage.get("exit_without_entry", 0)) + 1
        coll = self.collection_started_at_ms
        forward_ok = (
            coll is not None
            and coll >= self.config.rules_frozen_at_ms
            and ev.ts_ms >= max(self.config.rules_frozen_at_ms, coll)
        )
        if self.synthetic or self.any_synthetic or ev.sample_role == "synthetic_example":
            role = "synthetic_example"
        elif forward_ok:
            role = "forward"
        else:
            role = "exploratory_replay"
        self.orphans.append(
            {
                "position_id": ev.position_id,
                "symbol": ev.symbol,
                "side": ev.side,
                "group": "external_unknown",
                "sample_role": role,
                "status": "exit_without_entry",
                "entry": None,
                "baseline_exit": {
                    "ts_ms": ev.ts_ms,
                    "price": q(ev.price),
                    "qty": q(abs(ev.qty or 0.0)),
                    "fee_usd": q(ev.fee_usd),
                    "source": ev.source,
                    "exit_reason": ev.exit_reason,
                },
                "shadow_exit": None,
                "pnl_price_baseline": None,
                "pnl_price_shadow": None,
                "paired_price_diff_usd": None,
                "paired_counterfactual_net_diff_usd": None,
                "paired_realized_net_diff_usd": None,
                "flags": ["exit_without_entry"],
                "eligibility_blockers": ["exit_without_entry"],
                "config_hash": self.config.config_hash,
                "rules_version": self.config.version,
            }
        )

    def _copy_baseline_exit(self, pos: Position) -> None:
        notional_px = _vwap(pos.baseline_fills)
        ts = int(pos.baseline_fills[-1]["ts_ms"])
        pos.shadow_status = "flat"
        pos.shadow_exit = {
            "ts_ms": ts,
            "price": q(notional_px),
            "raw_price": q(notional_px),
            "qty": q(pos.qty),
            "exec_kind": "baseline_fill",
            "reason": "kept_baseline_exit",
            "rules": [],
            "evidence": {},
            "decision_close_ts": None,
            "fee_source": "actual_fill",
        }
        pos.flags.add("kept_baseline_exit")
        pos.shadow_path.note(notional_px)

    def _mark_same_bar_exit(self, pos: Position, ev: Event) -> None:
        bar = self._bar_containing(pos.symbol, ev.ts_ms)
        if bar is None or bar.open is None or bar.close is None or ev.price is None:
            pos.flags.add("c01_decision_ts_not_provided" if not ev.decision_basis and ev.decision_ts_ms is None else "exit_bar_found")
            if not ev.decision_basis and ev.decision_ts_ms is None:
                pos.flags.add("c01_decision_ts_not_provided")
            return
        eps = float(self.config.param("level_touch_eps"))
        near_open = abs(ev.price - bar.open) / bar.open <= eps
        open_better = (pos.side == "LONG" and bar.open > bar.close) or (pos.side == "SHORT" and bar.open < bar.close)
        close_decision = ev.decision_basis == "bar_close" or (
            ev.decision_ts_ms is not None and bar.close_ts_ms is not None and ev.decision_ts_ms >= bar.close_ts_ms
        )
        if near_open and open_better and (close_decision or not ev.decision_basis):
            pos.flags.add("same_bar_open_fill_suspected")
        order = intra_bar_order(pos.side, bar, pos.hard_stop, pos.favorable_level, eps)
        if order == "unorderable" and ev.decision_basis != "exchange_fill":
            # 有真实成交价时 baseline 盈亏仍用成交价；影子若也要在这根上选边，则排除主指标。
            pos.flags.add("same_bar_unorderable")

    def _bar_containing(self, symbol: str, ts_ms: int) -> Event | None:
        for bar in self._symbol_bars(symbol):
            assert bar.open_ts_ms is not None and bar.close_ts_ms is not None
            if bar.open_ts_ms <= ts_ms <= bar.close_ts_ms:
                return bar
        return None

    def _reconcile_realized(self, pos: Position) -> None:
        realized = [item["realized_pnl_usd"] for item in pos.baseline_fills if item["realized_pnl_usd"] is not None]
        if not realized:
            return
        reported = sum(float(item) for item in realized)
        vwap = _vwap(pos.baseline_fills)
        computed = price_pnl(pos.side, pos.entry_price, vwap, pos.qty)
        tol = max(1e-6, float(self.config.param("pnl_reconcile_tol_frac")) * pos.entry_price * pos.qty)
        if abs(reported - computed) > tol:
            pos.flags.add("baseline_realized_mismatch")

    def _on_funding(self, ev: Event) -> None:
        self.seen_funding = True
        self.coverage["funding_events"] += 1
        pos = self.positions.get(ev.position_id)
        if pos is None or ev.cash_usd is None:
            self._audit(ev, "funding_unmatched")
            return
        if ev.ts_ms <= pos.entry_ts:
            pos.flags.add("funding_outside_hold")
            self._audit(ev, "funding_before_entry")
            return
        baseline_end = int(pos.baseline_fills[-1]["ts_ms"]) if pos.baseline_status == "closed" and pos.baseline_fills else None
        if baseline_end is not None and ev.ts_ms > baseline_end:
            self._audit(ev, "funding_after_baseline_exit")
            return
        if pos.baseline_status == "open" or (baseline_end is not None and ev.ts_ms <= baseline_end):
            pos.funding_baseline += ev.cash_usd
        shadow_end = int(pos.shadow_exit["ts_ms"]) if pos.shadow_status == "flat" and pos.shadow_exit and pos.shadow_exit.get("ts_ms") else None
        if pos.shadow_status in {"open", "pending"} or (shadow_end is not None and pos.entry_ts < ev.ts_ms <= shadow_end):
            pos.funding_shadow += ev.cash_usd
        pos.funding_events += 1
        self._audit(ev, "funding_applied")
        self._snapshot(ev.ts_ms)

    def _cash(self) -> tuple[float, float]:
        baseline = 0.0
        shadow = 0.0
        for pos in self.positions.values():
            baseline += pos.funding_baseline
            shadow += pos.funding_shadow
            if pos.baseline_status == "closed":
                baseline += _leg_price_pnl(pos, "baseline")
                fee = _baseline_exit_fee(pos)
                if pos.entry_fee is not None:
                    baseline -= pos.entry_fee
                if fee is not None:
                    baseline -= fee
            if pos.shadow_status == "flat" and pos.shadow_exit and pos.shadow_exit.get("price") is not None:
                shadow += _leg_price_pnl(pos, "shadow")
                if pos.entry_fee is not None:
                    shadow -= pos.entry_fee
                shadow_fee, _, _ = _shadow_fee(pos)
                if shadow_fee is not None:
                    shadow -= shadow_fee
        return baseline, shadow

    def _snapshot(self, ts_ms: int) -> None:
        base_cash, shadow_cash = self._cash()
        # 已实现部分在 _cash 里；未实现只加仍在场的仓。已平仓的已从现金计入，不能再加未实现。
        # _cash 对已平仓加了价格盈亏。未平仓不加。这里补未实现。
        b_exp = 0.0
        s_exp = 0.0
        b_u = 0.0
        s_u = 0.0
        for pos in self.positions.values():
            mark = pos.last_mark if pos.last_mark is not None else pos.entry_price
            if pos.baseline_status == "open":
                b_u += price_pnl(pos.side, pos.entry_price, mark, pos.qty)
                b_exp += abs(pos.qty * mark)
            if pos.shadow_status in {"open", "pending"}:
                s_u += price_pnl(pos.side, pos.entry_price, mark, pos.qty)
                s_exp += abs(pos.qty * mark)
        self.equity.append(
            {
                "ts_ms": int(ts_ms),
                "baseline_equity_usd": q(base_cash + b_u),
                "shadow_equity_usd": q(shadow_cash + s_u),
                "baseline_exposure_usd": q(b_exp),
                "shadow_exposure_usd": q(s_exp),
            }
        )

    def _sample_role(self, pos: Position) -> str:
        if self.synthetic or self.any_synthetic or pos.sample_synthetic:
            return "synthetic_example"
        if pos.entry_ts < self.config.rules_frozen_at_ms:
            return "exploratory_replay"
        coll = self.collection_started_at_ms
        if coll is None or coll < self.config.rules_frozen_at_ms:
            return "exploratory_replay"
        if pos.entry_ts >= coll:
            return "forward"
        return "exploratory_replay"

    def _funding_status(self, pos: Position) -> str:
        if pos.funding_events > 0:
            return "provided"
        if self.funding_mode == "none_expected":
            return "assumed_none"
        return "not_provided"

    def _row(self, pos: Position) -> dict[str, Any]:
        group = _group(pos)
        b_price = _exit_price(pos.baseline_fills) if pos.baseline_status == "closed" else None
        b_ts = int(pos.baseline_fills[-1]["ts_ms"]) if pos.baseline_status == "closed" and pos.baseline_fills else None
        b_fee = _baseline_exit_fee(pos) if pos.baseline_status == "closed" else None
        b_qty = sum(float(item["qty"]) for item in pos.baseline_fills) if pos.baseline_fills else None
        pnl_b = price_pnl(pos.side, pos.entry_price, b_price, pos.qty) if b_price is not None else None
        s_exit = pos.shadow_exit or {}
        s_price = s_exit.get("price")
        pnl_s = price_pnl(pos.side, pos.entry_price, float(s_price), pos.qty) if s_price is not None else None
        fee_s, fee_source, fee_actual = _shadow_fee(pos) if pos.shadow_status == "flat" else (None, None, False)
        if s_exit:
            s_exit = dict(s_exit)
            s_exit["fee_usd"] = q(fee_s)
            s_exit["fee_source"] = fee_source
            s_exit["fee_is_actual_fill"] = fee_actual
        funding_status = self._funding_status(pos)
        net_b = _net(pnl_b, pos.entry_fee, b_fee, pos.funding_baseline if funding_status != "not_provided" else None)
        net_s = _net(pnl_s, pos.entry_fee, fee_s, pos.funding_shadow if funding_status != "not_provided" else None)
        notional = q(pos.entry_price * pos.qty)
        price_diff = None if pnl_b is None or pnl_s is None else q(pnl_s - pnl_b)
        net_diff = None if net_b is None or net_s is None else q(net_s - net_b)
        realized_ok = (
            pos.baseline_status == "closed"
            and s_exit.get("exec_kind") == "baseline_fill"
            and fee_actual
            and pos.entry_fee is not None
            and b_fee is not None
            and funding_status == "provided"
            and net_diff is not None
        )
        mfe_b, mae_b = _excursions(pos.side, pos.entry_price, pos.qty, pos.baseline_path)
        mfe_s, mae_s = _excursions(pos.side, pos.entry_price, pos.qty, pos.shadow_path)
        runup = None
        if pos.shadow_status == "flat" and s_price is not None and pos.post_shadow_favorable is not None:
            if pos.side == "LONG":
                runup = max(0.0, pos.post_shadow_favorable - float(s_price)) * pos.qty
            else:
                runup = max(0.0, float(s_price) - pos.post_shadow_favorable) * pos.qty
        blockers = _blockers(pos, pnl_b, pnl_s)
        if len(self.intervals.get(pos.symbol) or []) < 3:
            blockers.append("bar_duration_unconfirmed")
        status = _status(pos)
        return {
            "position_id": pos.position_id,
            "symbol": pos.symbol,
            "side": pos.side,
            "group": group,
            "sample_role": self._sample_role(pos),
            "status": status,
            "entry": {
                "ts_ms": pos.entry_ts,
                "price": q(pos.entry_price),
                "qty": q(pos.qty),
                "fee_usd": q(pos.entry_fee),
                "source": pos.entry_source,
                "hard_stop": q(pos.hard_stop),
            },
            "baseline_exit": None
            if pos.baseline_status != "closed"
            else {
                "ts_ms": b_ts,
                "price": q(b_price),
                "qty": q(b_qty),
                "fee_usd": q(b_fee),
                "source": pos.baseline_fills[-1]["source"],
                "exit_reason": pos.exit_reason,
                "decision_basis": pos.decision_basis,
                "realized_pnl_usd": q(sum(float(item["realized_pnl_usd"]) for item in pos.baseline_fills if item["realized_pnl_usd"] is not None))
                if any(item["realized_pnl_usd"] is not None for item in pos.baseline_fills)
                else None,
            },
            "shadow_exit": s_exit or None,
            "pnl_price_baseline": q(pnl_b),
            "pnl_price_shadow": q(pnl_s),
            "paired_price_diff_usd": price_diff,
            "pnl_counterfactual_net_baseline": q(net_b) if funding_status != "not_provided" else None,
            "pnl_counterfactual_net_shadow": q(net_s) if funding_status != "not_provided" else None,
            "paired_counterfactual_net_diff_usd": net_diff if funding_status != "not_provided" else None,
            "counterfactual_realized_profit": False if s_exit.get("exec_kind") != "baseline_fill" else bool(realized_ok),
            "funding_status": funding_status,
            "funding_baseline_usd": q(pos.funding_baseline),
            "funding_shadow_usd": q(pos.funding_shadow),
            "paired_realized_net_diff_usd": net_diff if realized_ok else None,
            "return_denominator": "entry_notional_usd",
            "annualized": False,
            "entry_notional_usd": notional,
            "paired_price_diff_on_entry_notional": None if price_diff is None or not notional else q(price_diff / notional),
            "mae_usd_baseline": q(mae_b),
            "mfe_usd_baseline": q(mfe_b),
            "mae_usd_shadow": q(mae_s),
            "mfe_usd_shadow": q(mfe_s),
            "post_shadow_favorable_runup_usd": q(runup),
            "flags": sorted(pos.flags),
            "eligibility_blockers": blockers,
            "config_hash": self.config.config_hash,
            "rules_version": self.config.version,
            "hard_stop_unchanged": q(pos.hard_stop),
        }


def evaluate(
    events: list[Any],
    *,
    state: dict[str, Any] | Book | None = None,
    config: Config | None = None,
    synthetic: bool = False,
    funding_mode: str = "auto",
    collection_started_at: str | None = None,
    code_sha: str | None = None,
    input_sha256: str | None = None,
) -> tuple[Book, dict[str, Any]]:
    cfg = config or load_config()
    if isinstance(state, Book):
        book = state
    elif isinstance(state, dict):
        book = Book.from_dict(state, cfg)
    else:
        book = Book(
            config=cfg,
            synthetic=synthetic,
            funding_mode=funding_mode,
            collection_started_at=collection_started_at,
            code_sha=code_sha,
        )
    if book.funding_mode != funding_mode:
        raise ValueError("funding_mode_mismatch")
    if (book.collection_started_at or None) != (collection_started_at or None):
        raise ValueError("collection_start_mismatch")
    if synthetic:
        book.synthetic = True
        book.any_synthetic = True
    if code_sha and not book.code_sha:
        book.code_sha = code_sha
    book.apply_events(events)
    return book, book.summary(input_sha256=input_sha256)


def _group(pos: Position) -> str:
    if pos.baseline_status != "closed":
        return "open"
    exit_source = pos.baseline_fills[-1]["source"] if pos.baseline_fills else "unknown"
    if pos.entry_source == "system" and exit_source == "system":
        return "system_open_system_close"
    if pos.entry_source == "system" and exit_source == "manual":
        return "system_open_manual_close"
    return "external_unknown"


def _status(pos: Position) -> str:
    if pos.baseline_status != "closed":
        return "open"
    if pos.shadow_status == "pending":
        return "baseline_closed_shadow_pending"
    if pos.shadow_status == "unpriced":
        return "shadow_unpriced"
    return "closed"


def _vwap(fills: list[dict[str, Any]]) -> float:
    qty = sum(float(item["qty"]) for item in fills)
    if qty <= 0:
        return 0.0
    return sum(float(item["price"]) * float(item["qty"]) for item in fills) / qty


def _exit_price(fills: list[dict[str, Any]]) -> float | None:
    if not fills:
        return None
    return _vwap(fills)


def _baseline_exit_fee(pos: Position) -> float | None:
    if any(item["fee_usd"] is None for item in pos.baseline_fills):
        return None
    return sum(float(item["fee_usd"]) for item in pos.baseline_fills)


def _shadow_fee(pos: Position) -> tuple[float | None, str | None, bool]:
    if not pos.shadow_exit or pos.shadow_exit.get("price") is None:
        return None, None, False
    baseline_fee = _baseline_exit_fee(pos) if pos.baseline_status == "closed" else None
    if pos.shadow_exit.get("exec_kind") == "baseline_fill":
        return baseline_fee, "actual_fill", baseline_fee is not None
    if baseline_fee is None:
        return None, "missing", False
    exit_notional = sum(float(item["price"]) * float(item["qty"]) for item in pos.baseline_fills)
    if exit_notional <= 0:
        return None, "missing", False
    rate = baseline_fee / exit_notional
    fee = rate * float(pos.shadow_exit["price"]) * pos.qty
    return fee, "transferred_observed_rate", False


def _leg_price_pnl(pos: Position, arm: str) -> float:
    if arm == "baseline":
        price = _exit_price(pos.baseline_fills)
    else:
        price = None if not pos.shadow_exit else pos.shadow_exit.get("price")
    if price is None:
        return 0.0
    return price_pnl(pos.side, pos.entry_price, float(price), pos.qty)


def _net(pnl: float | None, entry_fee: float | None, exit_fee: float | None, funding: float | None) -> float | None:
    if pnl is None or entry_fee is None or exit_fee is None or funding is None:
        return None
    return pnl - entry_fee - exit_fee + funding


def _excursions(side: str, entry: float, qty: float, path: LegPath) -> tuple[float | None, float | None]:
    if path.max_high is None or path.min_low is None:
        return None, None
    if side == "LONG":
        mfe = max(0.0, path.max_high - entry) * qty
        mae = max(0.0, entry - path.min_low) * qty
    else:
        mfe = max(0.0, entry - path.min_low) * qty
        mae = max(0.0, path.max_high - entry) * qty
    return mfe, mae


_TAPE_FLAGS = {
    "tape_late_bar",
    "duplicate_bar_conflict",
    "gap_stop_unverified",
    "hard_stop_missing",
    "hard_stop_unverified_stale",
    "stale_bar",
    "same_bar_unorderable",
    "same_bar_open_fill_suspected",
    "same_bar_price_refused",
    "shadow_exec_unpriced",
    "qty_mismatch",
    "baseline_overfill",
    "baseline_realized_mismatch",
    "bar_duration_not_v1",
    "add_or_reentry_forbidden",
    "baseline_exit_incomplete",
    "invalid_ohlc_during_hold",
}


def _blockers(pos: Position, pnl_b: float | None, pnl_s: float | None) -> list[str]:
    """只挡住价格对照。缺费用、缺资金费、影子不是真实成交，都另行标示，不把价格差写成 0。"""
    reasons = sorted(flag for flag in pos.flags if flag in _TAPE_FLAGS)
    if pos.baseline_status != "closed":
        reasons.append("baseline_open")
    if pos.shadow_status in {"pending", "unpriced"}:
        reasons.append("shadow_not_priced")
    if pnl_b is None or pnl_s is None:
        reasons.append("price_pnl_missing")
    return reasons
