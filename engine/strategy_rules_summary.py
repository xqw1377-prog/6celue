from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class StrategyBaselineRow:
    symbol: str
    strategy_id: str
    version: int
    status: str
    data_range: str
    omega_low: float | None
    omega_high: float | None
    edge_threshold: float | None
    volume_ratio_max: float | None
    atr_sl_multiplier: float | None
    trailing_step: float | None
    max_rr: float | None
    cooldown_bars: int | None
    confirm_bars: int | None
    max_hold_bars: int | None
    risk_pct: float | None
    trades_per_year: float | None
    win_rate: float | None
    profit_factor: float | None
    max_consec_loss: int | None
    exit_rules_key_dup_count: int


def _num(x: Any) -> float | None:
    try:
        v = float(x)
        if v != v:
            return None
        return v
    except Exception:
        return None


def _int(x: Any) -> int | None:
    try:
        return int(x)
    except Exception:
        return None


def _count_key_occurrences(raw: str, key: str) -> int:
    token = f"\"{key}\""
    return raw.count(token)


def load_strategy_baselines(strategy_dir: str) -> list[StrategyBaselineRow]:
    base = Path(strategy_dir)
    rows: list[StrategyBaselineRow] = []
    for p in sorted(base.glob("*02_golden.json")):
        raw = p.read_text(encoding="utf-8", errors="ignore")
        exit_rules_dup = max(0, _count_key_occurrences(raw, "exit_rules") - 1)
        try:
            cfg = json.loads(raw)
        except Exception:
            continue
        sym = p.stem.replace("02_golden", "").upper() + "USDT"
        sig = cfg.get("signal") or {}
        ex = cfg.get("exit_rules") or {}
        omega_range = sig.get("omega_range") or []
        omega_low = _num(omega_range[0]) if isinstance(omega_range, list) and len(omega_range) >= 2 else None
        omega_high = _num(omega_range[1]) if isinstance(omega_range, list) and len(omega_range) >= 2 else None
        m = (cfg.get("backtest_metrics_rmultiple") or {}) if isinstance(cfg.get("backtest_metrics_rmultiple"), dict) else {}
        rows.append(
            StrategyBaselineRow(
                symbol=sym,
                strategy_id=str(cfg.get("strategy_id") or ""),
                version=int(cfg.get("version") or 0),
                status=str(cfg.get("status") or ""),
                data_range=str(((cfg.get("lineage") or {}) if isinstance(cfg.get("lineage"), dict) else {}).get("data_range") or ""),
                omega_low=omega_low,
                omega_high=omega_high,
                edge_threshold=_num(sig.get("edge_threshold")),
                volume_ratio_max=_num(sig.get("volume_ratio_max")),
                atr_sl_multiplier=_num(ex.get("atr_sl_multiplier")),
                trailing_step=_num(ex.get("trailing_step")),
                max_rr=_num(ex.get("max_rr")),
                cooldown_bars=_int(ex.get("cooldown_bars")),
                confirm_bars=_int(ex.get("confirm_bars")),
                max_hold_bars=_int(ex.get("max_hold_bars")),
                risk_pct=_num(ex.get("risk_pct")),
                trades_per_year=_num(m.get("trades_per_year")),
                win_rate=_num(m.get("win_rate")),
                profit_factor=_num(m.get("profit_factor")),
                max_consec_loss=_int(m.get("max_consec_loss")),
                exit_rules_key_dup_count=int(exit_rules_dup),
            )
        )
    return rows


def summarize_common_rules(rows: list[StrategyBaselineRow]) -> list[dict[str, Any]]:
    if not rows:
        return []
    fields = [
        ("omega_low", "omega_low"),
        ("omega_high", "omega_high"),
        ("edge_threshold", "edge_threshold"),
        ("volume_ratio_max", "volume_ratio_max"),
        ("atr_sl_multiplier", "atr_sl_multiplier"),
        ("trailing_step", "trailing_step"),
        ("max_rr", "max_rr"),
        ("cooldown_bars", "cooldown_bars"),
        ("confirm_bars", "confirm_bars"),
        ("max_hold_bars", "max_hold_bars"),
        ("risk_pct", "risk_pct"),
    ]
    out = []
    n = len(rows)
    for label, attr in fields:
        vals = []
        for r in rows:
            v = getattr(r, attr)
            if v is None:
                continue
            vals.append(v)
        if not vals:
            continue
        common = max(set(vals), key=lambda x: (vals.count(x), x))
        same = sum(1 for v in vals if v == common)
        out.append(
            {
                "rule": label,
                "common_value": common,
                "coverage": f"{same}/{n}",
                "deviation": int(n - same),
            }
        )
    return out

