"""Persist confirm-queue across process restart.

Restore from completed 3m bars. Do not reset the confirm timer.
Ownership: WAITING → CONFIRMED → CLAIMED → INTENT_CREATED → SUBMITTING
→ FILLED → CONSUMED. Restart after CLAIMED must resume the same intent,
never call _try_open again.
"""
from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_STATE_DIR: Path | None = None
_QUEUE_NAME = "confirm_queue.json"
_BAR_MS = 180_000
_IO_LOCK = threading.Lock()

REQUIRED_FIELDS = (
    "signal_id",
    "origin_engine",
    "created_at",
    "created_bar_ts",
    "required_confirm_bars",
    "confirmed_bars",
    "expires_at",
    "portfolio_snapshot_version",
    "status",
)

EXTRA_FIELDS = (
    "entry_mode",
    "entry_source",
    "impulse_switch_side",
    "sizing_source",
    "rs_fill",
    "pending_ref_price",
    "pending_ref_atr",
    "zone_low",
    "zone_high",
    "intent_id",
    "client_order_id",
    "claimed_at",
    "worker_id",
    "consumed_at",
    "consume_reason",
    "confirmed_ready_at",
)

# Restored into trader pending — may call _try_open once after CONFIRMED.
RESTORABLE = frozenset({"", "CREATED", "WAITING", "SUSPENDED", "CONFIRMED"})
# Restart must NOT call _try_open. Resume the same intent / reconcile.
NO_REOPEN = frozenset({
    "CLAIMED",
    "INTENT_CREATED",
    "SUBMITTING",
    "UNKNOWN",
    "RECONCILING",
    "FILLED",
    "CONSUMED",
    "FAILED",
    "NOT_FOUND",
})
TERMINAL = frozenset({"EXPIRED", "CONSUMED", "FAILED", "NOT_FOUND"})
INFLIGHT = frozenset({"CLAIMED", "INTENT_CREATED", "SUBMITTING", "UNKNOWN", "RECONCILING", "FILLED"})
# Already through confirm — last-mile fail must not burn the 4h candidate.
_CONFIRMED_READY = frozenset({"CONFIRMED", "CLAIMED", "INTENT_CREATED", "SUBMITTING"})
_RELEASEABLE_INFLIGHT = frozenset({"CLAIMED", "INTENT_CREATED", "SUBMITTING"})


def _confirm_retry_ttl_s() -> float:
    try:
        return max(60.0, float(os.environ.get("V5_CONFIRM_RETRY_TTL_S", "1800") or 1800))
    except (TypeError, ValueError):
        return 1800.0


def _confirmed_signal_max_age_s() -> float:
    """Hard wall-clock lifetime for any unsubmitted entry candidate."""
    try:
        return max(300.0, float(os.environ.get("V5_CONFIRM_SIGNAL_MAX_AGE_S", "1800") or 1800))
    except (TypeError, ValueError):
        return 1800.0


def _stale_confirmed_reason(item: dict[str, Any], now: float) -> str:
    """Final wall-clock checks used both during restore and atomic claim."""
    st = str(item.get("status") or "").upper()
    if st not in {"CREATED", "WAITING", "SUSPENDED", "CONFIRMED"}:
        return ""
    try:
        expires_at = float(item.get("expires_at") or 0.0)
    except (TypeError, ValueError):
        expires_at = 0.0
    if expires_at > 0 and float(now) > expires_at:
        return "SIGNAL_TTL_EXPIRED"
    try:
        created = float(item.get("created_at") or 0.0)
    except (TypeError, ValueError):
        created = 0.0
    basis = created
    # Confirm itself can take longer than the submit window (need bars × 3m).
    # Age a CONFIRMED claim from the moment it became claimable, not from arm.
    if st == "CONFIRMED":
        try:
            ready = float(item.get("confirmed_ready_at") or 0.0)
        except (TypeError, ValueError):
            ready = 0.0
        if ready > 0:
            basis = ready
    if basis > 0 and float(now) - basis > _confirmed_signal_max_age_s():
        return "SIGNAL_MAX_AGE"
    return ""


def _already_confirmed(item: dict[str, Any] | None) -> bool:
    if not isinstance(item, dict):
        return False
    st = str(item.get("status") or "").upper()
    if st in _CONFIRMED_READY:
        return True
    try:
        req = int(item.get("required_confirm_bars") or 0)
        confirmed = int(item.get("confirmed_bars") or 0)
    except (TypeError, ValueError):
        return False
    return req > 0 and confirmed >= req


def _intent_was_submitted(intent: Any) -> bool:
    if intent is None:
        return False
    try:
        return bool(intent.submit_attempted())
    except Exception:
        sat = getattr(intent, "submit_attempted_at", None)
        os_ = str(getattr(intent, "order_state", "") or "").upper()
        return sat not in (None, "") or os_ in {"SUBMITTING", "UNKNOWN"}


def _lookup_intent(item: dict[str, Any], state_dir: Path | str | None = None) -> Any:
    sid = str(item.get("signal_id") or "").strip()
    coid = str(item.get("client_order_id") or "").strip()
    try:
        from engine.live.order_intent import get_store
        store = get_store(state_dir)
        intent = store.get_by_coid(coid) if coid else None
        if intent is None and sid:
            intent = store.get_by_signal(sid)
            if intent is None:
                # Terminal intents are invisible to get_by_signal; scan by sid.
                for cur in store.all():
                    if str(getattr(cur, "signal_id", "") or "") == sid:
                        return cur
        return intent
    except Exception:
        return None


def _replace_item(item: dict[str, Any], state_dir: Path | str | None = None) -> None:
    """Write status even when moving off NO_REOPEN (upsert_item would latch)."""
    norm = _norm_item(item)
    if norm is None:
        return
    items = load_items(state_dir)
    sid = norm["signal_id"]
    found = False
    for i, cur in enumerate(items):
        if cur.get("signal_id") == sid:
            items[i] = norm
            found = True
            break
    if not found:
        items.append(norm)
    save_items(items, state_dir)


def _extend_confirm_expires(item: dict[str, Any], now: float) -> None:
    prev = float(item.get("expires_at") or 0.0)
    item["expires_at"] = max(prev, float(now) + _confirm_retry_ttl_s())


def worker_id() -> str:
    try:
        host = socket.gethostname() or "host"
    except Exception:
        host = "host"
    return f"{host}:{os.getpid()}"


def configure(state_dir: Path | str | None) -> None:
    global _STATE_DIR
    if state_dir is None or str(state_dir).strip() == "":
        return
    _STATE_DIR = Path(state_dir)


def queue_path(state_dir: Path | str | None = None) -> Path | None:
    d = Path(state_dir) if state_dir else _STATE_DIR
    if d is None:
        return None
    return Path(d) / _QUEUE_NAME


def _load(path: Path | None) -> dict[str, Any]:
    if path is None or not path.exists():
        return {"version": 1, "items": []}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"version": 1, "items": []}
    if not isinstance(raw, dict):
        return {"version": 1, "items": []}
    items = raw.get("items")
    if not isinstance(items, list):
        raw["items"] = []
    return raw


def _dump(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(path)


def _norm_item(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    sid = str(raw.get("signal_id") or "").strip()
    if not sid:
        return None
    try:
        req = int(raw.get("required_confirm_bars") or 0)
    except (TypeError, ValueError):
        req = 0
    try:
        confirmed = int(raw.get("confirmed_bars") or 0)
    except (TypeError, ValueError):
        confirmed = 0
    try:
        created_bar_ts = int(raw.get("created_bar_ts") or 0)
    except (TypeError, ValueError):
        created_bar_ts = 0
    try:
        created_at = float(raw.get("created_at") or 0.0)
    except (TypeError, ValueError):
        created_at = 0.0
    try:
        expires_at = float(raw.get("expires_at") or 0.0)
    except (TypeError, ValueError):
        expires_at = 0.0
    status = str(raw.get("status") or "").strip().upper() or "CREATED"
    out = {
        "signal_id": sid,
        "symbol": str(raw.get("symbol") or "").upper().strip(),
        "side": str(raw.get("side") or "").upper().strip(),
        "origin_engine": str(raw.get("origin_engine") or "MR").upper().strip() or "MR",
        "created_at": created_at,
        "created_bar_ts": created_bar_ts,
        "required_confirm_bars": max(0, req),
        "confirmed_bars": max(0, confirmed),
        "expires_at": expires_at,
        "portfolio_snapshot_version": str(raw.get("portfolio_snapshot_version") or ""),
        "status": status,
    }
    for key in EXTRA_FIELDS:
        if key in raw and raw.get(key) not in {None, ""}:
            out[key] = raw.get(key)
    return out


def load_items(state_dir: Path | str | None = None) -> list[dict[str, Any]]:
    data = _load(queue_path(state_dir))
    out: list[dict[str, Any]] = []
    for raw in data.get("items") or []:
        item = _norm_item(raw if isinstance(raw, dict) else None)
        if item:
            out.append(item)
    return out


def save_items(items: list[dict[str, Any]], state_dir: Path | str | None = None) -> None:
    path = queue_path(state_dir)
    if path is None:
        return
    clean = []
    for raw in items:
        item = _norm_item(raw)
        if item:
            clean.append(item)
    with _IO_LOCK:
        _dump(path, {"version": 2, "updated_at": time.time(), "items": clean})


def expire_stale_confirmed(
    state_dir: Path | str | None = None,
    *,
    now: float | None = None,
) -> int:
    """Atomically expire every stale unsubmitted candidate in the queue."""
    path = queue_path(state_dir)
    if path is None:
        return 0
    current = float(now if now is not None else time.time())
    changed = 0
    with _IO_LOCK:
        data = _load(path)
        items: list[dict[str, Any]] = []
        for raw in data.get("items") or []:
            item = _norm_item(raw if isinstance(raw, dict) else None)
            if item is None:
                continue
            stale = _stale_confirmed_reason(item, current)
            if stale:
                item["status"] = "EXPIRED"
                item["consume_reason"] = f"STALE_CONFIRMED:{stale}"
                changed += 1
            items.append(item)
        if changed:
            _dump(path, {"version": 2, "updated_at": current, "items": items})
    if changed:
        logger.warning("confirm_queue bulk expired stale confirmed count=%d", changed)
    return changed


def bars_elapsed_from_completed(created_bar_ts_ms: int, last_completed_bar_ts_ms: int) -> int:
    """Count completed 3m bars after the signal bar. Never negative."""
    try:
        created = int(created_bar_ts_ms or 0)
        last = int(last_completed_bar_ts_ms or 0)
    except (TypeError, ValueError):
        return 0
    if created <= 0 or last <= 0 or last <= created:
        return 0
    return max(0, (last - created) // _BAR_MS)


def apply_completed_bars(item: dict[str, Any], last_completed_bar_ts_ms: int) -> dict[str, Any]:
    """Advance confirmed_bars from wall-clock completed 3m bars. Do not reset created_at."""
    out = dict(item)
    elapsed = bars_elapsed_from_completed(int(out.get("created_bar_ts") or 0), last_completed_bar_ts_ms)
    prev = int(out.get("confirmed_bars") or 0)
    # Restore must not reset the timer: take the max of persisted and elapsed.
    confirmed = max(prev, elapsed)
    req = int(out.get("required_confirm_bars") or 0)
    out["confirmed_bars"] = confirmed
    st = str(out.get("status") or "").upper()
    if st in TERMINAL or st in NO_REOPEN:
        return out
    if req > 0 and confirmed >= req:
        out["status"] = "CONFIRMED"
    elif st in {"", "CREATED"}:
        out["status"] = "WAITING"
    return out


def upsert_item(item: dict[str, Any], state_dir: Path | str | None = None) -> None:
    norm = _norm_item(item)
    if norm is None:
        return
    items = load_items(state_dir)
    sid = norm["signal_id"]
    found = False
    prev_status = ""
    for i, cur in enumerate(items):
        if cur.get("signal_id") == sid:
            prev_status = str(cur.get("status") or "").upper()
            # Preserve original created_at / created_bar_ts if already persisted.
            if float(cur.get("created_at") or 0.0) > 0 and float(norm.get("created_at") or 0.0) <= 0:
                norm["created_at"] = cur["created_at"]
            if int(cur.get("created_bar_ts") or 0) > 0 and int(norm.get("created_bar_ts") or 0) <= 0:
                norm["created_bar_ts"] = cur["created_bar_ts"]
            # Never let a WAITING upsert clobber CLAIMED+ ownership.
            cur_st = prev_status
            new_st = str(norm.get("status") or "").upper()
            if cur_st in NO_REOPEN and new_st in RESTORABLE:
                for key in EXTRA_FIELDS:
                    if key in cur and key not in norm:
                        norm[key] = cur[key]
                norm["status"] = cur_st
            else:
                for key in EXTRA_FIELDS:
                    if key in cur and (key not in norm or norm.get(key) in {None, "", 0, 0.0}):
                        norm[key] = cur[key]
            items[i] = norm
            found = True
            break
    new_status = str(norm.get("status") or "").upper()
    if (
        found
        and new_status == "CONFIRMED"
        and prev_status not in {"CONFIRMED", "CLAIMED", "INTENT_CREATED", "SUBMITTING"}
    ):
        norm["confirmed_ready_at"] = time.time()
    if not found:
        items.append(norm)
    save_items(items, state_dir)


def drop_item(signal_id: str, state_dir: Path | str | None = None) -> None:
    sid = str(signal_id or "").strip()
    if not sid:
        return
    items = [it for it in load_items(state_dir) if it.get("signal_id") != sid]
    save_items(items, state_dir)


def _pending_side_value(trader: Any) -> str:
    side = getattr(trader, "_pending_signal_side", None)
    return str(getattr(side, "value", side) or "").upper()


def item_from_trader(trader: Any) -> dict[str, Any] | None:
    if trader is None:
        return None
    if int(getattr(trader, "_pending_signal_bar", -1) or -1) < 0:
        return None
    sid = str(getattr(trader, "_pending_signal_id", "") or "").strip()
    if not sid:
        return None
    coin = str(getattr(trader, "coin", "") or "").upper()
    symbol = coin if coin.endswith("USDT") else (f"{coin}USDT" if coin else "")
    need = int(getattr(trader, "_pending_required_confirm_bars", 0) or 0)
    if need <= 0:
        try:
            need = int(trader._execution_confirm_bars())
        except Exception:
            need = int(getattr(trader, "confirm_bars", 1) or 1)
    waited = max(0, int(getattr(trader, "_bar_idx", 0) or 0) - int(getattr(trader, "_pending_signal_bar", 0) or 0))
    # SUSPENDED_REGIME：确认进度单独计数（暂停期间不推进），优先于绝对 bar 差
    try:
        waited = int(getattr(trader, "_pending_confirm_count", waited) or waited)
    except (TypeError, ValueError):
        pass
    created_at = float(getattr(trader, "_pending_created_at", 0.0) or 0.0)
    if created_at <= 0:
        created_at = time.time()
    expires_at = float(getattr(trader, "_pending_expires_at", 0.0) or 0.0)
    if expires_at <= 0:
        expires_at = created_at + max(need, 1) * 180.0 + 8 * 180.0
    row = {
        "signal_id": sid,
        "symbol": symbol,
        "side": _pending_side_value(trader),
        "origin_engine": str(getattr(trader, "_pending_origin_engine", "") or "MR"),
        "entry_mode": str(getattr(trader, "_pending_entry_mode", "") or "MR_EDGE"),
        "entry_source": str(getattr(trader, "_pending_entry_source", "") or ""),
        "impulse_switch_side": str(getattr(trader, "_pending_impulse_switch_side", "") or ""),
        "created_at": created_at,
        "created_bar_ts": int(getattr(trader, "_pending_bar_ts_ms", 0) or 0),
        "required_confirm_bars": need,
        "confirmed_bars": waited,
        "expires_at": expires_at,
        "portfolio_snapshot_version": str(getattr(trader, "_pending_portfolio_snapshot_version", "") or ""),
        "status": str(getattr(trader, "_pending_stage", "") or "CREATED"),
        "pending_ref_price": float(getattr(trader, "_pending_ref_price", 0.0) or 0.0),
        "pending_ref_atr": float(getattr(trader, "_pending_ref_atr", 0.0) or 0.0),
        "zone_low": float(getattr(trader, "_pending_zone_low", 0.0) or 0.0),
        "zone_high": float(getattr(trader, "_pending_zone_high", 0.0) or 0.0),
        "intent_id": str(getattr(trader, "_pending_intent_id", "") or ""),
        "client_order_id": str(getattr(trader, "_pending_client_order_id", "") or ""),
    }
    sizing = str(getattr(trader, "_pending_sizing_source", "") or "")
    if sizing:
        row["sizing_source"] = sizing
    if bool(getattr(trader, "_pending_rs_fill", False)):
        row["rs_fill"] = True
    return row


def upsert_from_trader(trader: Any, state_dir: Path | str | None = None) -> None:
    item = item_from_trader(trader)
    if item is None:
        return
    upsert_item(item, state_dir)


def reconcile_inflight_item(
    item: dict[str, Any],
    state_dir: Path | str | None = None,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Resolve stale queue ownership from the durable OrderIntent store.

    A queue row must never remain INTENT_CREATED forever.  Terminal intents
    propagate to the queue, and a clientOrderId owned by another signal is a
    hard ownership failure rather than a permanent no-reopen latch.
    """
    out = dict(item or {})
    st = str(out.get("status") or "").upper()
    if st not in INFLIGHT:
        return out
    sid = str(out.get("signal_id") or "").strip()
    intent = _lookup_intent(out, state_dir)

    if intent is not None:
        intent_sid = str(getattr(intent, "signal_id", "") or "").strip()
        intent_st = str(getattr(intent, "status", "") or "").upper()
        if intent_sid and sid and intent_sid != sid:
            out["status"] = "FAILED"
            out["consume_reason"] = f"COID_OWNERSHIP_MISMATCH:{intent_sid}"[:400]
        elif intent_st == "ACK":
            if _intent_was_submitted(intent):
                out["status"] = "CONSUMED"
                out["consumed_at"] = float(now if now is not None else time.time())
                out["consume_reason"] = "ORDER_INTENT_ACK"
            elif _already_confirmed(out):
                current = float(now if now is not None else time.time())
                out["status"] = "CONFIRMED"
                out["consume_reason"] = "RELEASE_UNSUBMITTED:FALSE_ACK"
                _extend_confirm_expires(out, current)
            else:
                out["status"] = "FAILED"
                out["consume_reason"] = "ORDER_INTENT_ACK_UNSUBMITTED"
        elif intent_st in {"FAILED", "CANCELLED", "NOT_FOUND"}:
            if _intent_was_submitted(intent):
                out["status"] = "FAILED" if intent_st == "CANCELLED" else intent_st
                out["consume_reason"] = f"ORDER_INTENT_{intent_st}"
            elif _already_confirmed(out):
                current = float(now if now is not None else time.time())
                out["status"] = "CONFIRMED"
                out["consume_reason"] = f"RELEASE_UNSUBMITTED:{intent_st}"[:400]
                _extend_confirm_expires(out, current)
            else:
                out["status"] = "FAILED" if intent_st == "CANCELLED" else intent_st
                out["consume_reason"] = f"ORDER_INTENT_{intent_st}"

    current = float(now if now is not None else time.time())
    expires_at = float(out.get("expires_at") or 0.0)
    st_now = str(out.get("status") or "").upper()
    if st_now in INFLIGHT and expires_at > 0 and current > expires_at:
        if (not _intent_was_submitted(intent)) and _already_confirmed(out):
            out["status"] = "CONFIRMED"
            out["consume_reason"] = "RELEASE_UNSUBMITTED:STALE_INFLIGHT"
            _extend_confirm_expires(out, current)
        else:
            out["status"] = "FAILED"
            out["consume_reason"] = "STALE_INFLIGHT_EXPIRED"

    if out != item:
        _replace_item(out, state_dir)
    return out


def restore_into_trader(
    trader: Any,
    *,
    symbol: str,
    last_completed_bar_ts_ms: int = 0,
    state_dir: Path | str | None = None,
) -> dict[str, Any] | None:
    """Restore unique confirm candidate. Timer continues from completed 3m bars."""
    if trader is None:
        return None
    if int(getattr(trader, "_pending_signal_bar", -1) or -1) >= 0:
        return None
    if getattr(trader, "_position", None) is not None:
        return None
    want = str(symbol or "").upper().strip()
    now = time.time()
    expire_stale_confirmed(state_dir, now=now)
    picked: dict[str, Any] | None = None
    for item in load_items(state_dir):
        if str(item.get("symbol") or "").upper() != want:
            continue
        if str(item.get("origin_engine") or "MR").upper() not in {"MR", ""}:
            continue
        item = reconcile_inflight_item(item, state_dir, now=now)
        st = str(item.get("status") or "").upper()
        if st in TERMINAL:
            continue
        if st in NO_REOPEN:
            logger.info(
                "confirm_queue skip_reopen symbol=%s signal_id=%s status=%s",
                want,
                item.get("signal_id"),
                st,
            )
            continue
        exp = float(item.get("expires_at") or 0.0)
        if exp > 0 and now > exp:
            item["status"] = "EXPIRED"
            item["consume_reason"] = "STALE_CONFIRMED:SIGNAL_TTL_EXPIRED"
            upsert_item(item, state_dir)
            continue
        stale = _stale_confirmed_reason(item, now)
        if stale:
            item["status"] = "EXPIRED"
            item["consume_reason"] = f"STALE_CONFIRMED:{stale}"
            upsert_item(item, state_dir)
            logger.warning(
                "confirm_queue expire_stale symbol=%s signal_id=%s reason=%s created_at=%.3f confirmed=%s/%s",
                want,
                item.get("signal_id"),
                stale,
                float(item.get("created_at") or 0.0),
                item.get("confirmed_bars"),
                item.get("required_confirm_bars"),
            )
            continue
        picked = apply_completed_bars(item, last_completed_bar_ts_ms)
        stale_after = _stale_confirmed_reason(picked, now)
        if stale_after:
            picked["status"] = "EXPIRED"
            picked["consume_reason"] = f"STALE_CONFIRMED:{stale_after}"
            upsert_item(picked, state_dir)
            logger.warning(
                "confirm_queue expire_stale_after_bars symbol=%s signal_id=%s reason=%s confirmed=%s/%s",
                want,
                picked.get("signal_id"),
                stale_after,
                picked.get("confirmed_bars"),
                picked.get("required_confirm_bars"),
            )
            picked = None
            continue
        break
    if picked is None:
        return None
    pause_action = ""
    try:
        from engine.live.impulse_switch_pause import candidate_action
        pause_action = candidate_action(
            str(picked.get("entry_source") or ""),
            str(picked.get("side") or ""),
            str(picked.get("impulse_switch_side") or ""),
        )
    except Exception:
        logger.exception("confirm_queue impulse switch pause check failed")
        pause_action = ""
    if pause_action == "would_pause":
        try:
            from engine.live.impulse_switch_pause import record_pause
            record_pause(
                signal_id=str(picked.get("signal_id") or ""),
                symbol=str(picked.get("symbol") or ""),
                side=str(picked.get("side") or ""),
                entry_source=str(picked.get("entry_source") or ""),
                switch_side=str(picked.get("impulse_switch_side") or ""),
                path="restore",
                state_dir=state_dir,
                would_pause=True,
            )
        except Exception:
            logger.exception("confirm_queue would_pause shadow failed")
    if pause_action == "pause":
        try:
            from engine.live.impulse_switch_pause import record_pause
            record_pause(
                signal_id=str(picked.get("signal_id") or ""),
                symbol=str(picked.get("symbol") or ""),
                side=str(picked.get("side") or ""),
                entry_source=str(picked.get("entry_source") or ""),
                switch_side=str(picked.get("impulse_switch_side") or ""),
                path="restore",
                state_dir=state_dir,
            )
        except Exception:
            logger.exception("confirm_queue impulse switch pause shadow failed")
        drop_item(str(picked.get("signal_id") or ""), state_dir)
        return None
    try:
        from engine.trader import Side
    except Exception:
        Side = None  # type: ignore
    side_s = str(picked.get("side") or "").upper()
    side_obj = None
    if Side is not None and side_s in {"LONG", "SHORT"}:
        side_obj = Side.LONG if side_s == "LONG" else Side.SHORT
    req = max(1, int(picked.get("required_confirm_bars") or 1))
    confirmed = int(picked.get("confirmed_bars") or 0)
    bar_idx = int(getattr(trader, "_bar_idx", 0) or 0)
    trader._pending_signal_id = str(picked.get("signal_id") or "")
    trader._pending_signal_side = side_obj
    trader._pending_signal_bar = max(0, bar_idx - confirmed)
    trader._pending_stage = str(picked.get("status") or "WAITING")
    # SUSPENDED_REGIME：恢复时进度来自队列持久化的 confirmed 计数
    try:
        trader._pending_confirm_count = int(confirmed)
    except (TypeError, ValueError):
        trader._pending_confirm_count = int(confirmed)
    trader._pending_suspended_bars = 0
    trader._pending_suspend_reason = ""
    trader._pending_bar_ts_ms = int(picked.get("created_bar_ts") or 0)
    trader._pending_created_at = float(picked.get("created_at") or 0.0)
    trader._pending_origin_engine = str(picked.get("origin_engine") or "MR")
    trader._pending_entry_mode = str(picked.get("entry_mode") or "MR_EDGE")
    trader._pending_entry_source = str(picked.get("entry_source") or "")
    trader._pending_impulse_switch_side = str(picked.get("impulse_switch_side") or "")
    trader._pending_sizing_source = str(picked.get("sizing_source") or "")
    trader._pending_rs_fill = bool(picked.get("rs_fill"))
    trader._pending_required_confirm_bars = req
    trader._pending_expires_at = float(picked.get("expires_at") or 0.0)
    trader._pending_portfolio_snapshot_version = str(picked.get("portfolio_snapshot_version") or "")
    try:
        trader._pending_ref_price = float(picked.get("pending_ref_price") or 0.0)
        trader._pending_ref_atr = float(picked.get("pending_ref_atr") or 0.0)
        trader._pending_zone_low = float(picked.get("zone_low") or 0.0)
        trader._pending_zone_high = float(picked.get("zone_high") or 0.0)
        trader._pending_intent_id = str(picked.get("intent_id") or "")
        trader._pending_client_order_id = str(picked.get("client_order_id") or "")
    except Exception:
        pass
    if trader._pending_stage not in {"CONFIRMED"} and confirmed >= req:
        trader._pending_stage = "CONFIRMED"
    upsert_item(picked, state_dir)
    logger.info(
        "confirm_queue restore symbol=%s signal_id=%s status=%s confirmed=%s/%s created_at=%.3f",
        want,
        picked.get("signal_id"),
        trader._pending_stage,
        confirmed,
        req,
        float(picked.get("created_at") or 0.0),
    )
    return picked


def inflight_items(symbol: str = "", state_dir: Path | str | None = None) -> list[dict[str, Any]]:
    want = str(symbol or "").upper().strip()
    out: list[dict[str, Any]] = []
    for item in load_items(state_dir):
        if want and str(item.get("symbol") or "").upper() != want:
            continue
        st = str(item.get("status") or "").upper()
        if st not in INFLIGHT:
            continue
        item = reconcile_inflight_item(item, state_dir)
        st = str(item.get("status") or "").upper()
        if st not in INFLIGHT:
            continue
        out.append(item)
    return out


def _patch_item(signal_id: str, **fields: Any) -> dict[str, Any] | None:
    sid = str(signal_id or "").strip()
    if not sid:
        return None
    items = load_items()
    found = None
    for i, cur in enumerate(items):
        if str(cur.get("signal_id") or "") != sid:
            continue
        nxt = dict(cur)
        nxt.update({k: v for k, v in fields.items() if v is not None})
        items[i] = nxt
        found = nxt
        break
    if found is None:
        return None
    save_items(items)
    return found


def release_unsubmitted_claim(
    signal_id: str,
    *,
    reason: str = "PRE_SUBMIT_FAIL",
    now: float | None = None,
    state_dir: Path | str | None = None,
) -> dict[str, Any] | None:
    """Return CLAIMED/INTENT_CREATED to CONFIRMED when no order was placed.

    Pre-REST failures (BALANCE_UNKNOWN, etc.) must not latch the 4h signal.
    Never release after SUBMIT_ATTEMPT — that path belongs to reconcile.
    """
    sid = str(signal_id or "").strip()
    if not sid:
        return None
    current = float(now if now is not None else time.time())
    items = load_items(state_dir)
    found = None
    for i, cur in enumerate(items):
        if str(cur.get("signal_id") or "") != sid:
            continue
        st = str(cur.get("status") or "").upper()
        if st == "CONFIRMED":
            return cur
        if st not in _RELEASEABLE_INFLIGHT:
            return None
        intent = _lookup_intent(cur, state_dir)
        if _intent_was_submitted(intent):
            logger.info(
                "confirm_queue keep inflight signal_id=%s status=%s reason=submit_attempted",
                sid,
                st,
            )
            return None
        nxt = dict(cur)
        nxt["status"] = "CONFIRMED"
        nxt["consume_reason"] = str(reason or "PRE_SUBMIT_FAIL")[:400]
        nxt.pop("claimed_at", None)
        nxt.pop("worker_id", None)
        _extend_confirm_expires(nxt, current)
        items[i] = nxt
        found = nxt
        break
    if found is None:
        return None
    save_items(items, state_dir)
    logger.info(
        "confirm_queue released_unsubmitted signal_id=%s reason=%s expires_at=%.3f",
        sid,
        found.get("consume_reason"),
        float(found.get("expires_at") or 0.0),
    )
    return found


def claim_confirmed(
    signal_id: str,
    *,
    intent_id: str = "",
    client_order_id: str = "",
    worker: str = "",
    state_dir: Path | str | None = None,
) -> dict[str, Any] | None:
    """Atomic CLAIMED. Only CONFIRMED may be claimed. One winner."""
    sid = str(signal_id or "").strip()
    if not sid:
        return None
    try:
        for cur in load_items(state_dir):
            if str(cur.get("signal_id") or "") != sid:
                continue
            reconcile_inflight_item(cur, state_dir)
            break
    except Exception:
        logger.exception("confirm_queue claim reconcile failed signal_id=%s", sid)
    with _IO_LOCK:
        items = load_items(state_dir)
        for i, cur in enumerate(items):
            if str(cur.get("signal_id") or "") != sid:
                continue
            st = str(cur.get("status") or "").upper()
            if st == "CLAIMED" and str(cur.get("worker_id") or "") == str(worker or worker_id()):
                return cur
            if st != "CONFIRMED":
                logger.warning("confirm_queue claim denied signal_id=%s status=%s", sid, st)
                return None
            now = time.time()
            stale = _stale_confirmed_reason(cur, now)
            if stale:
                nxt = dict(cur)
                nxt["status"] = "EXPIRED"
                nxt["consume_reason"] = f"STALE_CONFIRMED:{stale}"
                items[i] = nxt
                path = queue_path(state_dir)
                if path is not None:
                    _dump(path, {"version": 2, "updated_at": now, "items": items})
                logger.warning(
                    "confirm_queue claim expired signal_id=%s reason=%s",
                    sid,
                    stale,
                )
                return None
            nxt = dict(cur)
            nxt["status"] = "CLAIMED"
            nxt["claimed_at"] = now
            nxt["worker_id"] = str(worker or worker_id())
            if intent_id:
                nxt["intent_id"] = str(intent_id)
            if client_order_id:
                nxt["client_order_id"] = str(client_order_id)
            items[i] = nxt
            path = queue_path(state_dir)
            if path is not None:
                _dump(path, {"version": 2, "updated_at": time.time(), "items": items})
            logger.info("confirm_queue CLAIMED signal_id=%s worker=%s", sid, nxt["worker_id"])
            return nxt
    return None


def mark_status(
    signal_id: str,
    status: str,
    *,
    intent_id: str = "",
    client_order_id: str = "",
    consume_reason: str = "",
    state_dir: Path | str | None = None,
) -> dict[str, Any] | None:
    sid = str(signal_id or "").strip()
    st = str(status or "").upper().strip()
    if not sid or not st:
        return None
    items = load_items(state_dir)
    found = None
    for i, cur in enumerate(items):
        if str(cur.get("signal_id") or "") != sid:
            continue
        nxt = dict(cur)
        nxt["status"] = st
        if intent_id:
            nxt["intent_id"] = str(intent_id)
        if client_order_id:
            nxt["client_order_id"] = str(client_order_id)
        if st == "CONSUMED":
            nxt["consumed_at"] = time.time()
            nxt["consume_reason"] = str(consume_reason or "FILLED")
        found = nxt
        items[i] = nxt
        break
    if found is None:
        return None
    save_items(items, state_dir)
    return found


def mark_consumed(
    signal_id: str,
    *,
    reason: str = "FILLED",
    client_order_id: str = "",
    state_dir: Path | str | None = None,
) -> dict[str, Any] | None:
    return mark_status(
        signal_id,
        "CONSUMED",
        client_order_id=client_order_id,
        consume_reason=reason,
        state_dir=state_dir,
    )
