"""Durable OrderIntent store: persist before any open REST.

PERMISSION -> INTENT_CREATED (this module) -> worker claims -> SUBMIT_ATTEMPT.
Same signal_id has at most one valid Intent. Same client_order_id has at most
one exchange order.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

logger = logging.getLogger(__name__)


class CoidCollisionError(ValueError):
    """Same clientOrderId already bound to a different signal/symbol."""

    def __init__(
        self,
        coid: str,
        *,
        existing_signal: str = "",
        existing_symbol: str = "",
        requested_signal: str = "",
        requested_symbol: str = "",
    ) -> None:
        self.coid = str(coid or "")
        self.existing_signal = str(existing_signal or "")
        self.existing_symbol = str(existing_symbol or "")
        self.requested_signal = str(requested_signal or "")
        self.requested_symbol = str(requested_symbol or "")
        super().__init__(
            f"COID_COLLISION coid={self.coid} existing={self.existing_symbol}/{self.existing_signal} "
            f"requested={self.requested_symbol}/{self.requested_signal}"
        )


INTENT_FILE = "order_intents.json"
DEFAULT_TTL_S = 600.0

# ACK is terminal (filled). Reusing it as "valid" blocked every later
# FAST_PROBE that persisted as EventType.OPEN_LONG after WLD ACK'd.
VALID_ACTIVE = frozenset({"PENDING", "CLAIMED", "SUBMITTING", "UNKNOWN"})
INFLIGHT = frozenset({"PENDING", "CLAIMED", "SUBMITTING", "UNKNOWN"})
TERMINAL = frozenset({"ACK", "FAILED", "CANCELLED", "NOT_FOUND", "SHADOW"})
RESUME_EXECUTE = frozenset({"PENDING", "CLAIMED"})
RESUME_RECONCILE = frozenset({"SUBMITTING", "UNKNOWN"})
ORDER_STATES = frozenset({"NONE", "SUBMITTING", "ACK", "FAILED", "CANCELLED", "UNKNOWN", "SHADOW"})

PersistFn = Callable[..., None]


def _now() -> float:
    return float(time.time())


def _state_dir(state_dir: Path | str | None = None) -> Path:
    if state_dir is not None and str(state_dir).strip():
        return Path(state_dir)
    env = str(os.environ.get("V5_STATE_DIR", "") or "").strip()
    if env:
        return Path(env)
    return Path("state_live")


def intent_path(state_dir: Path | str | None = None) -> Path:
    return _state_dir(state_dir) / INTENT_FILE


def _atomic_write(path: Path, payload: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(path)


def new_intent_id() -> str:
    return f"OI{uuid.uuid4().hex[:20]}"


def permission_snapshot_version(
    *,
    bar_ts_ms: int = 0,
    permit_reason: str = "OK",
    existing: str = "",
) -> str:
    if str(existing or "").strip():
        return str(existing).strip()
    raw = f"{int(bar_ts_ms or 0)}|{str(permit_reason or 'OK')}"
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
    return f"{int(bar_ts_ms or 0)}|{digest}"


@dataclass
class OrderIntent:
    intent_id: str
    signal_id: str
    client_order_id: str
    symbol: str
    side: str
    quantity: float
    origin_engine: str
    entry_mode: str
    permission_snapshot_version: str
    created_at: float
    expires_at: float
    status: str = "PENDING"
    submit_attempted_at: float | None = None
    order_state: str = "NONE"
    reservation_owned: bool = True
    claimer: str = ""
    claimed_at: float | None = None
    risk_usd: float = 0.0
    evt_snapshot: dict[str, Any] = field(default_factory=dict)

    def is_valid(self) -> bool:
        return str(self.status or "").upper() in VALID_ACTIVE

    def submit_attempted(self) -> bool:
        if self.submit_attempted_at is not None:
            return True
        # ACK without a submit timestamp is a worker false-positive
        # (phase returned / stale position_open). Do not treat as placed.
        return str(self.order_state or "").upper() in {"SUBMITTING", "UNKNOWN"}

    def is_terminal(self) -> bool:
        return str(self.status or "").upper() in TERMINAL

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        return d

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "OrderIntent | None":
        if not isinstance(raw, dict):
            return None
        try:
            created_at = float(raw.get("created_at") or 0.0)
        except (TypeError, ValueError):
            created_at = 0.0
        try:
            expires_at = float(raw.get("expires_at") or 0.0)
        except (TypeError, ValueError):
            expires_at = 0.0
        sat = raw.get("submit_attempted_at")
        try:
            submit_attempted_at = float(sat) if sat not in (None, "") else None
        except (TypeError, ValueError):
            submit_attempted_at = None
        try:
            claimed_at = float(raw.get("claimed_at")) if raw.get("claimed_at") not in (None, "") else None
        except (TypeError, ValueError):
            claimed_at = None
        try:
            qty = float(raw.get("quantity") or 0.0)
        except (TypeError, ValueError):
            qty = 0.0
        try:
            risk_usd = float(raw.get("risk_usd") or 0.0)
        except (TypeError, ValueError):
            risk_usd = 0.0
        snap = raw.get("evt_snapshot")
        if not isinstance(snap, dict):
            snap = {}
        iid = str(raw.get("intent_id") or "").strip()
        sid = str(raw.get("signal_id") or "").strip()
        coid = str(raw.get("client_order_id") or "").strip()
        if not iid or not sid or not coid:
            return None
        st = str(raw.get("status") or "PENDING").upper().strip() or "PENDING"
        os_ = str(raw.get("order_state") or "NONE").upper().strip() or "NONE"
        if os_ not in ORDER_STATES:
            os_ = "NONE"
        return cls(
            intent_id=iid,
            signal_id=sid,
            client_order_id=coid,
            symbol=str(raw.get("symbol") or "").upper().strip(),
            side=str(raw.get("side") or "").upper().strip(),
            quantity=qty,
            origin_engine=str(raw.get("origin_engine") or "MR").upper().strip() or "MR",
            entry_mode=str(raw.get("entry_mode") or ""),
            permission_snapshot_version=str(raw.get("permission_snapshot_version") or ""),
            created_at=created_at,
            expires_at=expires_at,
            status=st,
            submit_attempted_at=submit_attempted_at,
            order_state=os_,
            reservation_owned=bool(raw.get("reservation_owned", True)),
            claimer=str(raw.get("claimer") or ""),
            claimed_at=claimed_at,
            risk_usd=risk_usd,
            evt_snapshot=snap,
        )


class OrderIntentStore:
    """Process-local durable store. Atomic rewrite of order_intents.json."""

    def __init__(self, state_dir: Path | str | None = None, persist: PersistFn | None = None) -> None:
        self.state_dir = _state_dir(state_dir)
        self._persist = persist
        self._lock = threading.RLock()
        self._items: dict[str, OrderIntent] = {}
        self.load()

    def set_persist(self, persist: PersistFn | None) -> None:
        self._persist = persist

    def emit(self, **kwargs: Any) -> None:
        fn = self._persist
        if fn is None:
            return
        try:
            fn(**kwargs)
        except Exception:
            logger.exception("order_intent persist event failed")

    def path(self) -> Path:
        return intent_path(self.state_dir)

    def load(self) -> list[OrderIntent]:
        path = self.path()
        items: dict[str, OrderIntent] = {}
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                raw = {}
            rows = raw.get("intents") if isinstance(raw, dict) else None
            if isinstance(rows, list):
                for row in rows:
                    it = OrderIntent.from_dict(row if isinstance(row, dict) else None)
                    if it is not None:
                        items[it.intent_id] = it
        with self._lock:
            self._items = items
            restored = list(self._items.values())
        try:
            from engine.live.position_caps import restore_liability_reservations

            restore_liability_reservations(restored)
        except Exception:
            logger.exception("restore_liability_reservations after intent load failed")
        return restored

    def _save_unlocked(self) -> None:
        rows = [it.to_dict() for it in self._items.values()]
        payload = json.dumps({"version": 1, "intents": rows}, ensure_ascii=False, indent=2)
        _atomic_write(self.path(), payload)

    def save(self) -> None:
        with self._lock:
            self._save_unlocked()

    def all(self) -> list[OrderIntent]:
        with self._lock:
            return [OrderIntent.from_dict(it.to_dict()) for it in self._items.values() if it]

    def get(self, intent_id: str) -> OrderIntent | None:
        with self._lock:
            it = self._items.get(str(intent_id or "").strip())
            return OrderIntent.from_dict(it.to_dict()) if it else None

    def get_by_signal(self, signal_id: str) -> OrderIntent | None:
        sid = str(signal_id or "").strip()
        if not sid:
            return None
        with self._lock:
            for it in self._items.values():
                if it.signal_id == sid and it.is_valid():
                    return OrderIntent.from_dict(it.to_dict())
        return None

    def get_by_coid(self, client_order_id: str) -> OrderIntent | None:
        coid = str(client_order_id or "").strip()
        if not coid:
            return None
        with self._lock:
            for it in self._items.values():
                if it.client_order_id == coid:
                    return OrderIntent.from_dict(it.to_dict())
        return None

    def valid_for_signal(self, signal_id: str) -> OrderIntent | None:
        return self.get_by_signal(signal_id)

    def create(
        self,
        *,
        signal_id: str,
        client_order_id: str,
        symbol: str,
        side: str,
        quantity: float = 0.0,
        origin_engine: str = "MR",
        entry_mode: str = "",
        permission_snapshot_version: str = "",
        ttl_s: float = DEFAULT_TTL_S,
        evt_snapshot: dict[str, Any] | None = None,
        reservation_owned: bool = True,
        emit_event: bool = True,
    ) -> OrderIntent:
        """Create PENDING intent. Duplicate signal_id is a no-op returning the existing valid one."""
        sid = str(signal_id or "").strip()
        coid = str(client_order_id or "").strip()
        if not sid:
            raise ValueError("signal_id_required")
        if not coid:
            raise ValueError("client_order_id_required")
        existing = self.get_by_signal(sid)
        if existing is not None:
            return existing
        existing_coid = self.get_by_coid(coid)
        if existing_coid is not None:
            req_sym = str(symbol or "").upper().strip()
            exist_sym = str(existing_coid.symbol or "").upper().strip()
            same_signal = str(existing_coid.signal_id or "") == sid
            same_symbol = (not req_sym) or (exist_sym == req_sym)
            if not same_signal or not same_symbol:
                raise CoidCollisionError(
                    coid,
                    existing_signal=str(existing_coid.signal_id or ""),
                    existing_symbol=exist_sym,
                    requested_signal=sid,
                    requested_symbol=req_sym,
                )
            # One coid == one exchange order after SUBMIT/ACK. A pre-submit
            # FAILED/CANCELLED intent must be recycled so the same 4h signal
            # can retry (stable coid is derived from signal_id).
            if existing_coid.submit_attempted():
                return existing_coid
            if existing_coid.is_terminal():
                recycled = self.recycle_unsubmitted(
                    existing_coid.intent_id,
                    ttl_s=ttl_s,
                    evt_snapshot=evt_snapshot,
                )
                if recycled is not None:
                    return recycled
            return existing_coid
        now = _now()
        snap = dict(evt_snapshot or {})
        if float(snap.get("ts") or 0.0) <= 0:
            snap["ts"] = now
        risk_usd = _snapshot_risk_usd(snap, quantity=float(quantity or 0.0))
        if risk_usd > 0:
            snap["risk_usd"] = risk_usd
        it = OrderIntent(
            intent_id=new_intent_id(),
            signal_id=sid,
            client_order_id=coid,
            symbol=str(symbol or "").upper().strip(),
            side=str(side or "").upper().strip(),
            quantity=float(quantity or 0.0),
            origin_engine=str(origin_engine or "MR").upper().strip() or "MR",
            entry_mode=str(entry_mode or ""),
            permission_snapshot_version=str(permission_snapshot_version or ""),
            created_at=now,
            expires_at=now + float(ttl_s or DEFAULT_TTL_S),
            status="PENDING",
            submit_attempted_at=None,
            order_state="NONE",
            reservation_owned=bool(reservation_owned),
            risk_usd=risk_usd,
            evt_snapshot=snap,
        )
        with self._lock:
            again = None
            for cur in self._items.values():
                if cur.signal_id == sid and cur.is_valid():
                    again = cur
                    break
            if again is not None:
                return OrderIntent.from_dict(again.to_dict())  # type: ignore[return-value]
            self._items[it.intent_id] = it
            self._save_unlocked()
        if emit_event:
            self.emit(
                stage="signal",
                event="INTENT_CREATED",
                reason=sid or "gates_passed",
                side=it.side,
                client_order_id=it.client_order_id,
                symbol=it.symbol,
            )
        return OrderIntent.from_dict(it.to_dict())  # type: ignore[return-value]

    def recycle_unsubmitted(
        self,
        intent_id: str,
        *,
        ttl_s: float = DEFAULT_TTL_S,
        evt_snapshot: dict[str, Any] | None = None,
    ) -> OrderIntent | None:
        """Reset a never-submitted terminal intent so the same coid can retry."""
        iid = str(intent_id or "").strip()
        if not iid:
            return None
        with self._lock:
            it = self._items.get(iid)
            if it is None:
                return None
            if it.submit_attempted():
                return None
            if str(it.status or "").upper() == "SHADOW":
                return None
            if not it.is_terminal():
                return OrderIntent.from_dict(it.to_dict())
            it.status = "PENDING"
            it.order_state = "NONE"
            it.submit_attempted_at = None
            it.claimer = ""
            it.claimed_at = None
            it.reservation_owned = True
            it.expires_at = _now() + float(ttl_s or DEFAULT_TTL_S)
            if evt_snapshot:
                it.evt_snapshot = dict(evt_snapshot)
            self._save_unlocked()
            return OrderIntent.from_dict(it.to_dict())

    def update(self, intent_id: str, **fields: Any) -> OrderIntent | None:
        iid = str(intent_id or "").strip()
        with self._lock:
            it = self._items.get(iid)
            if it is None:
                return None
            for k, v in fields.items():
                if hasattr(it, k):
                    setattr(it, k, v)
            self._save_unlocked()
            return OrderIntent.from_dict(it.to_dict())

    def claim(self, intent_id: str, claimer: str) -> OrderIntent | None:
        """Exclusive claim. Returns None if already claimed by another owner or terminal."""
        iid = str(intent_id or "").strip()
        who = str(claimer or "").strip() or "worker"
        with self._lock:
            it = self._items.get(iid)
            if it is None:
                return None
            st = str(it.status or "").upper()
            if st in TERMINAL:
                return None
            if st == "CLAIMED" and it.claimer and it.claimer != who:
                return None
            if st in {"SUBMITTING", "UNKNOWN"}:
                # already past place; caller must reconcile, not re-execute
                it.claimer = who
                it.claimed_at = _now()
                self._save_unlocked()
                return OrderIntent.from_dict(it.to_dict())
            it.status = "CLAIMED"
            it.claimer = who
            it.claimed_at = _now()
            self._save_unlocked()
            return OrderIntent.from_dict(it.to_dict())

    def mark_submit_attempt(self, intent_id: str = "", *, client_order_id: str = "", emit_event: bool = True) -> OrderIntent | None:
        """Record SUBMIT_ATTEMPT immediately before place_market_order. Never after."""
        with self._lock:
            it = None
            if intent_id:
                it = self._items.get(str(intent_id).strip())
            if it is None and client_order_id:
                coid = str(client_order_id).strip()
                for cur in self._items.values():
                    if cur.client_order_id == coid:
                        it = cur
                        break
            if it is None:
                return None
            if it.submit_attempted_at is None:
                it.submit_attempted_at = _now()
            it.status = "SUBMITTING"
            it.order_state = "SUBMITTING"
            if float(getattr(it, "risk_usd", 0.0) or 0.0) <= 0:
                it.risk_usd = _snapshot_risk_usd(it.evt_snapshot, quantity=float(it.quantity or 0.0))
            if it.risk_usd > 0:
                snap = dict(it.evt_snapshot or {})
                snap["risk_usd"] = float(it.risk_usd)
                if float(snap.get("ts") or 0.0) <= 0:
                    snap["ts"] = float(it.submit_attempted_at or _now())
                it.evt_snapshot = snap
            # Disk first: crash between save and in-memory hold must still restore.
            self._save_unlocked()
            out = OrderIntent.from_dict(it.to_dict())
        if out is not None:
            try:
                from engine.live.position_caps import hold_open_slot

                hold_open_slot(out.symbol, out.side, risk_usd=float(out.risk_usd or 0.0))
            except Exception:
                logger.exception("hold_open_slot after submit_attempt failed symbol=%s", out.symbol)
        if emit_event and out is not None:
            self.emit(
                stage="order",
                event="ORDER_SUBMIT_ATTEMPT",
                reason="pre_place",
                side=out.side,
                client_order_id=out.client_order_id,
                symbol=out.symbol,
            )
        return out

    def mark_status(
        self,
        intent_id: str,
        status: str,
        *,
        order_state: str | None = None,
        reservation_owned: bool | None = None,
        emit_event: str = "",
        reason: str = "",
    ) -> OrderIntent | None:
        fields: dict[str, Any] = {"status": str(status or "").upper()}
        if order_state is not None:
            fields["order_state"] = str(order_state).upper()
        if reservation_owned is not None:
            fields["reservation_owned"] = bool(reservation_owned)
        out = self.update(intent_id, **fields)
        if out is not None and emit_event:
            self.emit(
                stage="order",
                event=str(emit_event),
                reason=str(reason or out.status),
                side=out.side,
                client_order_id=out.client_order_id,
                symbol=out.symbol,
            )
        return out

    def resume_rows(self) -> list[OrderIntent]:
        """Intents the worker must consider on process start."""
        now = _now()
        out: list[OrderIntent] = []
        for it in self.all():
            if it.is_terminal():
                continue
            if it.expires_at and it.expires_at < now and not it.submit_attempted():
                self.mark_status(it.intent_id, "CANCELLED", order_state="CANCELLED", emit_event="CANCELLED", reason="expired")
                try:
                    from engine.live.position_caps import release_open_slot

                    release_open_slot(it.symbol)
                except Exception:
                    logger.exception("release_open_slot on unsubmitted expiry failed symbol=%s", it.symbol)
                continue
            out.append(it)
        return out


_STORE: OrderIntentStore | None = None
_STORE_LOCK = threading.Lock()


def get_store(state_dir: Path | str | None = None, persist: PersistFn | None = None) -> OrderIntentStore:
    global _STORE
    with _STORE_LOCK:
        if _STORE is None:
            _STORE = OrderIntentStore(state_dir=state_dir, persist=persist)
        elif persist is not None:
            _STORE.set_persist(persist)
        if state_dir is not None and Path(state_dir) != _STORE.state_dir:
            _STORE = OrderIntentStore(state_dir=state_dir, persist=persist or _STORE._persist)
        return _STORE


def reset_store() -> None:
    global _STORE
    with _STORE_LOCK:
        _STORE = None


def symbol_has_inflight_open(
    symbol: str,
    *,
    now: float | None = None,
    state_dir: Path | str | None = None,
) -> bool:
    """True while a non-ACK Intent is still being claimed/submitted."""
    sym = str(symbol or "").upper().strip()
    if not sym:
        return False
    ts = float(now if now is not None else _now())
    try:
        store = get_store(state_dir)
    except Exception:
        return False
    for it in store.all():
        if str(getattr(it, "symbol", "") or "").upper().strip() != sym:
            continue
        st = str(getattr(it, "status", "") or "").upper()
        if st not in INFLIGHT:
            continue
        exp = float(getattr(it, "expires_at", 0.0) or 0.0)
        if exp > 0 and exp < ts and not it.submit_attempted():
            continue
        return True
    return False


def _snapshot_risk_usd(snap: dict[str, Any] | None, *, quantity: float = 0.0) -> float:
    d = snap if isinstance(snap, dict) else {}
    try:
        stored = float(d.get("risk_usd") or 0.0)
    except (TypeError, ValueError):
        stored = 0.0
    if stored > 0.0:
        return stored
    try:
        entry = float(d.get("entry_price") or 0.0)
        stop = float(d.get("stop_loss") or 0.0)
        qty = abs(float(quantity or d.get("quantity") or 0.0))
    except (TypeError, ValueError):
        return 0.0
    if entry > 0 and stop > 0 and qty > 0:
        return abs(entry - stop) * qty
    return 0.0


def snapshot_trade_event(evt: Any, *, evt_side: str = "") -> dict[str, Any]:
    if evt is None:
        return {}
    d: dict[str, Any] = {}
    if hasattr(evt, "to_dict"):
        try:
            raw = evt.to_dict()
            if isinstance(raw, dict):
                d = dict(raw)
                if evt_side and not d.get("side"):
                    d["side"] = evt_side
        except Exception:
            d = {}
    if not d:
        side = evt_side or str(getattr(getattr(evt, "side", None), "value", getattr(evt, "side", "")) or "")
        d = {
            "event": str(getattr(getattr(evt, "event", None), "value", getattr(evt, "event", "")) or ""),
            "coin": str(getattr(evt, "coin", "") or ""),
            "timestamp": str(getattr(evt, "timestamp", "") or ""),
            "bar_index": int(getattr(evt, "bar_index", 0) or 0),
            "side": side,
            "entry_price": float(getattr(evt, "entry_price", 0.0) or 0.0),
            "entry_price_raw": float(getattr(evt, "entry_price_raw", 0.0) or 0.0),
            "stop_loss": float(getattr(evt, "stop_loss", 0.0) or 0.0),
            "risk_distance": float(getattr(evt, "risk_distance", 0.0) or 0.0),
            "atr_value": float(getattr(evt, "atr_value", 0.0) or 0.0),
            "position_risk_pct": float(getattr(evt, "position_risk_pct", 0.0) or 0.0),
            "omega": float(getattr(evt, "omega", 0.0) or 0.0),
            "engine_source": str(getattr(evt, "engine_source", "") or ""),
            "entry_mode": str(getattr(evt, "entry_mode", "") or ""),
            "signal_tier": str(getattr(evt, "signal_tier", "") or ""),
            "regime": str(getattr(evt, "regime", "") or ""),
            "breakout_price": float(getattr(evt, "breakout_price", 0.0) or 0.0),
            "target_leverage": int(float(getattr(evt, "target_leverage", 0) or 0) or 0),
            "target_notional_usd": float(getattr(evt, "target_notional_usd", 0.0) or 0.0),
            "target_quantity": float(getattr(evt, "target_quantity", 0.0) or 0.0),
            "sizing_source": str(getattr(evt, "sizing_source", "") or ""),
            "entry_source": str(getattr(evt, "entry_source", "") or ""),
            "impulse_switch_side": str(getattr(evt, "impulse_switch_side", "") or ""),
            "rs_fill": bool(getattr(evt, "rs_fill", False)),
            "trend_event_id": str(getattr(evt, "trend_event_id", "") or ""),
            "decision_revision": str(getattr(evt, "decision_revision", "") or ""),
        }
    if not d.get("entry_source"):
        d["entry_source"] = str(getattr(evt, "entry_source", "") or "")
    if not d.get("impulse_switch_side"):
        d["impulse_switch_side"] = str(getattr(evt, "impulse_switch_side", "") or "")
    if not d.get("rs_fill"):
        d["rs_fill"] = bool(getattr(evt, "rs_fill", False))
    try:
        qty = float(d.get("quantity") or getattr(evt, "quantity", 0.0) or getattr(evt, "position_qty", 0.0) or 0.0)
    except (TypeError, ValueError):
        qty = 0.0
    if qty > 0 and not d.get("quantity"):
        d["quantity"] = qty
    risk = _snapshot_risk_usd(d, quantity=qty)
    if risk > 0:
        d["risk_usd"] = risk
    if str(d.get("engine_source") or "").upper() == "TREND":
        shadow_on = str(os.environ.get("V5_TREND_SHADOW", "1") or "1").strip().lower() in {
            "1", "true", "yes", "y", "on",
        }
        entry_on = str(
            os.environ.get("V5_FAST_TREND_ENTRY_ENABLE", "0") or "0"
        ).strip().lower() in {"1", "true", "yes", "y", "on"}
        opens_on = str(os.environ.get("V5_REGIME_ROUTER_TREND_OPENS", "0") or "0").strip().lower() in {
            "1", "true", "yes", "y", "on",
        }
        live_executable = bool(entry_on and opens_on and not shadow_on)
        d["live_executable"] = live_executable
        if not live_executable:
            d["shadow"] = True
            d["shadow_mode"] = "TREND"
    if float(d.get("ts") or 0.0) <= 0:
        d["ts"] = _now()
    return d


def reconstruct_trade_event(snapshot: dict[str, Any] | None) -> Any:
    from engine.trader import EventType, Side, TradeEvent

    snap = snapshot if isinstance(snapshot, dict) else {}
    side_s = str(snap.get("side") or "").upper()
    side = Side.LONG if side_s in {"LONG", "BUY"} else Side.SHORT
    ev_s = str(snap.get("event") or "").upper()
    if ev_s in {"OPEN_SHORT", "SHORT"}:
        ev = EventType.OPEN_SHORT
    else:
        ev = EventType.OPEN_LONG
    return TradeEvent(
        event=ev,
        coin=str(snap.get("coin") or ""),
        timestamp=str(snap.get("timestamp") or ""),
        bar_index=int(snap.get("bar_index") or 0),
        side=side,
        entry_price=float(snap.get("entry_price") or 0.0),
        entry_price_raw=float(snap.get("entry_price_raw") or 0.0),
        stop_loss=float(snap.get("stop_loss") or 0.0),
        risk_distance=float(snap.get("risk_distance") or 0.0),
        atr_value=float(snap.get("atr_value") or 0.0),
        position_risk_pct=float(snap.get("position_risk_pct") or 0.0),
        omega=float(snap.get("omega") or 0.0),
        engine_source=str(snap.get("engine_source") or ""),
        entry_mode=str(snap.get("entry_mode") or ""),
        signal_tier=str(snap.get("signal_tier") or ""),
        regime=str(snap.get("regime") or ""),
        breakout_price=float(snap.get("breakout_price") or 0.0),
        target_leverage=int(float(snap.get("target_leverage") or 0) or 0),
        target_notional_usd=float(snap.get("target_notional_usd") or 0.0),
        target_quantity=float(snap.get("target_quantity") or 0.0),
        sizing_source=str(snap.get("sizing_source") or ""),
        trend_event_id=str(snap.get("trend_event_id") or ""),
        decision_revision=str(snap.get("decision_revision") or ""),
        entry_source=str(snap.get("entry_source") or ""),
        impulse_switch_side=str(snap.get("impulse_switch_side") or ""),
        rs_fill=bool(snap.get("rs_fill")),
    )
