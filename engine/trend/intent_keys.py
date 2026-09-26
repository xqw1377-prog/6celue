"""Durable Trend Intent keys. trend_engine.json is a projection, not the source of truth."""
from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Any

_LOCK = threading.RLock()
_KEYS_NAME = "trend_intent_keys.json"
_EVENTS_NAME = "trend_action_events.json"


def trend_intent_key(
    *,
    trend_event_id: str,
    symbol: str,
    direction: str,
    capital_stage: str,
    decision_revision: str = "",
) -> str:
    return "|".join(
        [
            str(trend_event_id or "").strip(),
            str(symbol or "").upper().strip(),
            str(direction or "").upper().strip(),
            str(capital_stage or "").strip(),
            str(decision_revision or "").strip(),
        ]
    )


def trend_client_order_id(
    key: str,
    *,
    symbol: str = "",
    direction: str = "",
    stage: str = "",
) -> str:
    """Stable 36-char COID. Never prefix-truncate the raw event key.

    Format: TRD + base[:4] + L|S + stage[0] + sha256(full_key)[:16]
    so ETH/SOL/BNB (and stage/revision) cannot collapse into one id.
    """
    raw = str(key or "").strip()
    parts = raw.split("|")
    if len(parts) >= 4:
        symbol = symbol or parts[1]
        direction = direction or parts[2]
        stage = stage or parts[3]
    base = "".join(ch for ch in str(symbol or "").upper() if ch.isalnum())
    if base.endswith("USDT"):
        base = base[:-4]
    base = (base or "X")[:4]
    side = "S" if str(direction or "").upper() in {"SHORT", "SELL"} else "L"
    st = "".join(ch for ch in str(stage or "") if ch.isalnum())[:1].upper() or "X"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return f"TRD{base}{side}{st}{digest}"[:36]


def action_event_key(
    kind: str,
    *,
    trend_event_id: str,
    from_level: str = "",
    to_level: str = "",
    symbol: str = "",
) -> str:
    return "|".join(
        [
            str(kind or "").upper().strip(),
            str(trend_event_id or "").strip(),
            str(from_level or "").upper().strip(),
            str(to_level or "").upper().strip(),
            str(symbol or "").upper().strip(),
        ]
    )


def _load_set(path: Path) -> set[str]:
    if not path.exists():
        return set()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return set()
    rows = raw.get("keys") if isinstance(raw, dict) else raw
    if not isinstance(rows, list):
        return set()
    return {str(x) for x in rows if x}


def _save_set(path: Path, keys: set[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps({"keys": sorted(keys)}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    tmp.replace(path)


def claim_key(state_dir: Path | str | None, key: str) -> bool:
    """Return True if this is the first claim. False if already persisted."""
    if not state_dir or not key:
        return False
    path = Path(state_dir) / _KEYS_NAME
    with _LOCK:
        keys = _load_set(path)
        if key in keys:
            return False
        keys.add(key)
        _save_set(path, keys)
        return True


def has_key(state_dir: Path | str | None, key: str) -> bool:
    if not state_dir or not key:
        return False
    return key in _load_set(Path(state_dir) / _KEYS_NAME)


def release_key(state_dir: Path | str | None, key: str) -> bool:
    """Drop a claimed key after persist failure so the leg can retry."""
    if not state_dir or not key:
        return False
    path = Path(state_dir) / _KEYS_NAME
    with _LOCK:
        keys = _load_set(path)
        if key not in keys:
            return False
        keys.discard(key)
        _save_set(path, keys)
        return True


def claim_action(state_dir: Path | str | None, key: str, *, payload: dict[str, Any] | None = None) -> bool:
    if not state_dir or not key:
        return False
    path = Path(state_dir) / _EVENTS_NAME
    with _LOCK:
        raw: dict[str, Any] = {}
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    raw = loaded
            except Exception:
                raw = {}
        events = raw.get("events") if isinstance(raw.get("events"), dict) else {}
        if key in events:
            return False
        events[key] = dict(payload or {})
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(
            json.dumps({"events": events}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        tmp.replace(path)
        return True


def has_action(state_dir: Path | str | None, key: str) -> bool:
    if not state_dir or not key:
        return False
    path = Path(state_dir) / _EVENTS_NAME
    if not path.exists():
        return False
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return False
    events = raw.get("events") if isinstance(raw, dict) else {}
    return isinstance(events, dict) and key in events
