"""Live trading runtime constants."""

from __future__ import annotations

import os
from pathlib import Path

from engine.coin_registry import default_symbols_usdt

DEFAULT_LEVERAGE = int(os.environ.get("V5_DEFAULT_LEVERAGE", "8") or 8)
HEARTBEAT_INTERVAL_S = 10

LIVE_ENABLE_GRM = True
LIVE_GRM_NOTIONAL_CAP_USD = 0.0
LIVE_GRM_LEVERAGE_CAP = 0

ROOT = Path(__file__).resolve().parent.parent.parent
_ROOT = ROOT

DEFAULT_SYMBOLS = default_symbols_usdt(only_with_config=True)

EVENT_ACTIONABLE_MODES = {"PANIC_EXIT", "FORCE_LONG", "FORCE_SHORT", "MARK_PARITY_WINDOW"}
EVENT_ENTRY_NOTIONAL_USD = float(os.environ.get("EVENT_ENTRY_NOTIONAL_USD", "25") or 25)
EVENT_ENTRY_MAX_SYMBOLS = 2
EVENT_STOP_BUFFER_PCT = float(os.environ.get("EVENT_STOP_BUFFER_PCT", "0.01") or 0.01)
STRATEGY_PARITY_MODE = str(os.environ.get("V5_STRATEGY_PARITY_MODE", "0") or "0").strip().lower() in {
    "1",
    "true",
    "yes",
    "y",
    "on",
}
DISABLE_NEW_OPENS = str(os.environ.get("DISABLE_NEW_OPENS", "0") or "0").strip().lower() in {
    "1",
    "true",
    "yes",
    "y",
    "on",
}
DISABLE_TRADECHAIN_RISK = str(
    os.environ.get("V5_DISABLE_TRADECHAIN_RISK", os.environ.get("V5_EXECUTE_STRATEGY_ONLY", "0")) or "0"
).strip().lower() in {"1", "true", "yes", "y", "on"}
PURE_EXECUTOR_MODE = str(os.environ.get("V5_PURE_EXECUTOR", "0") or "0").strip().lower() in {
    "1",
    "true",
    "yes",
    "y",
    "on",
}
_DISABLE_NEW_OPENS_SYMBOLS_RAW = str(os.environ.get("DISABLE_NEW_OPENS_SYMBOLS", "") or "").strip().upper()
if _DISABLE_NEW_OPENS_SYMBOLS_RAW:
    _disable_new_opens_symbols = {s.strip() for s in _DISABLE_NEW_OPENS_SYMBOLS_RAW.split(",") if s.strip()}
else:
    _disable_new_opens_symbols = set()

_OPEN_ALLOW_CACHE_PATH: Path | None = None
_OPEN_ALLOW_CACHE_MTIME: float = 0.0
_OPEN_ALLOW_CACHE_SYMBOLS: set[str] | None = None

MAX_CONCURRENT_POSITIONS = int(os.environ.get("V5_MAX_CONCURRENT_POSITIONS", "6") or 6)
DAILY_LOSS_LIMIT_PCT = float(os.environ.get("V5_DAILY_LOSS_LIMIT_PCT", "3.0") or 3.0)
_DAILY_LOSS_BREAKER_ACTIVATED_DATE: str = ""


def get_daily_loss_breaker_date() -> str:
    """CST date the daily-loss breaker latched. Shared across live modules."""
    return str(_DAILY_LOSS_BREAKER_ACTIVATED_DATE or "")


def set_daily_loss_breaker_date(value: str) -> None:
    """Write the latch on this module so importers cannot each keep a stale copy."""
    global _DAILY_LOSS_BREAKER_ACTIVATED_DATE
    _DAILY_LOSS_BREAKER_ACTIVATED_DATE = str(value or "")

_ACTIVE_SYMBOLS = str(os.environ.get("V5_ACTIVE_SYMBOLS", "") or "").strip().upper()
_DISABLED_SYMBOLS = str(os.environ.get("V5_DISABLED_SYMBOLS", "") or "").strip().upper()

if _ACTIVE_SYMBOLS:
    _allowed = {s.strip() for s in _ACTIVE_SYMBOLS.split(",") if s.strip()}
    DEFAULT_SYMBOLS = [
        s for s in DEFAULT_SYMBOLS if s.upper() in _allowed or s.upper().replace("USDT", "") in _allowed
    ]
elif _DISABLED_SYMBOLS:
    _blocked = {s.strip() for s in _DISABLED_SYMBOLS.split(",") if s.strip()}
    DEFAULT_SYMBOLS = [
        s for s in DEFAULT_SYMBOLS if s.upper() not in _blocked and s.upper().replace("USDT", "") not in _blocked
    ]
