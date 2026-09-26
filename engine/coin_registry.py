"""
Canonical coin/symbol registry for backtest, live trading, and data sync.

Single source of truth — do not duplicate COIN_MAP / DEFAULT_SYMBOLS elsewhere.
"""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STRATEGIES_DIR = ROOT / "config" / "strategies"
DATA_DIR = ROOT / "data"

# Legacy backtest coins that may not have a live golden config yet.
_EXTRA_COIN_MAP: dict[str, tuple[str, str]] = {
    "ZEC": ("zec02_golden.json", "zec_futures_3m_4y.parquet"),
    "ENJ": ("enj02_golden.json", "enj_futures_3m_4y.parquet"),
    "ATOM": ("atom02_golden.json", "atom_futures_3m_4y.parquet"),
    "XLM": ("xlm02_golden.json", "xlm_futures_3m_4y.parquet"),
    "DASH": ("dash02_golden.json", "dash_futures_3m_4y.parquet"),
}

# Preferred live-trading symbol order (matches production pool).
DEFAULT_SYMBOLS_ORDER: list[str] = [
    "HYPEUSDT",
    "ENAUSDT",
    "NEARUSDT",
    "TAOUSDT",
    "LINKUSDT",
    "AAVEUSDT",
    "DOGEUSDT",
    "ADAUSDT",
    "XMRUSDT",
    "SUIUSDT",
    "FETUSDT",
    "ORDIUSDT",
    "SOLUSDT",
    "ETHUSDT",
    "XRPUSDT",
    "LTCUSDT",
    "AVAXUSDT",
    "WLDUSDT",
    "BNBUSDT",
    "OPUSDT",
    "TIAUSDT",
    "RENDERUSDT",
    "BTCUSDT",
    "BCHUSDT",
]


def _coin_from_strategy_filename(name: str) -> str | None:
    stem = Path(name).stem
    if not stem.endswith("02_golden"):
        return None
    return stem.replace("02_golden", "").upper()


def _parquet_name(coin: str) -> str:
    return f"{coin.lower()}_futures_3m_4y.parquet"


def discover_coin_map(*, include_missing_configs: bool = True) -> dict[str, tuple[str, str]]:
    """Build coin -> (strategy_json, parquet_file) from config/strategies/."""
    result: dict[str, tuple[str, str]] = {}
    if STRATEGIES_DIR.is_dir():
        for path in sorted(STRATEGIES_DIR.glob("*02_golden.json")):
            coin = _coin_from_strategy_filename(path.name)
            if not coin:
                continue
            result[coin] = (path.name, _parquet_name(coin))
    if include_missing_configs:
        for coin, pair in _EXTRA_COIN_MAP.items():
            result.setdefault(coin, pair)
    return result


COIN_MAP: dict[str, tuple[str, str]] = discover_coin_map()


def coin_to_symbol(coin: str) -> str:
    return f"{str(coin).upper().strip()}USDT"


def symbol_to_coin(symbol: str) -> str:
    s = str(symbol).upper().strip()
    if s.endswith("USDT"):
        return s[:-4]
    return s


def default_symbols_usdt(*, only_with_config: bool = True) -> list[str]:
    """Return DEFAULT_SYMBOLS list for live trading."""
    raw = str(os.environ.get("V5_SYMBOL_ORDER", "") or "").strip()
    if raw:
        ordered = [s.strip().upper() for s in raw.split(",") if s.strip()]
    else:
        ordered = list(DEFAULT_SYMBOLS_ORDER)
    out: list[str] = []
    seen: set[str] = set()
    for sym in ordered:
        sym_u = sym if sym.endswith("USDT") else coin_to_symbol(sym)
        if sym_u in seen:
            continue
        coin = symbol_to_coin(sym_u)
        if only_with_config:
            cfg_name = COIN_MAP.get(coin, ("", ""))[0]
            if not cfg_name or not (STRATEGIES_DIR / cfg_name).exists():
                continue
        seen.add(sym_u)
        out.append(sym_u)
    if out:
        return out
    return sorted(coin_to_symbol(c) for c in COIN_MAP if (STRATEGIES_DIR / COIN_MAP[c][0]).exists())


def sync_default_symbols() -> list[str]:
    """Symbols for fetch_coin_data / daily sync (USDT pairs)."""
    raw = str(os.environ.get("V5_SYNC_SYMBOLS", "") or "").strip()
    if raw:
        return [s.strip().upper() if s.strip().upper().endswith("USDT") else coin_to_symbol(s.strip()) for s in raw.split(",") if s.strip()]
    return default_symbols_usdt(only_with_config=True)


def strategy_path(coin: str) -> Path:
    coin_u = str(coin).upper().strip()
    if coin_u not in COIN_MAP:
        raise KeyError(f"Unknown coin: {coin_u}")
    return STRATEGIES_DIR / COIN_MAP[coin_u][0]


def data_path(coin: str) -> Path:
    coin_u = str(coin).upper().strip()
    if coin_u not in COIN_MAP:
        raise KeyError(f"Unknown coin: {coin_u}")
    return DATA_DIR / COIN_MAP[coin_u][1]
