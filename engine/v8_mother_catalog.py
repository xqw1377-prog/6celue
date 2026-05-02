from __future__ import annotations

import json
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from engine.v8_strategy import get_v8_mother_definition


def _get_in(d: dict[str, Any], path: list[str], default: Any = None) -> Any:
    cur: Any = d
    for k in path:
        if not isinstance(cur, dict):
            return default
        if k not in cur:
            return default
        cur = cur[k]
    return cur


def _normalize_symbol(sym: str) -> str:
    s = str(sym or "").strip().upper()
    if not s:
        return ""
    if not s.endswith("USDT") and s.isalpha():
        s = s + "USDT"
    return s


def list_strategy_configs(strategy_dir: str | Path) -> list[Path]:
    p = Path(strategy_dir)
    if not p.exists():
        return []
    return sorted([x for x in p.glob("*02_golden.json") if x.is_file()], key=lambda x: x.name.lower())


def read_strategy_config(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def v8_slot_specs() -> dict[str, dict[str, Any]]:
    return {
        "signal.omega_range": {"source": "per_coin_config", "path": ["signal", "omega_range"], "type": "range2_float"},
        "signal.edge_threshold": {"source": "per_coin_config", "path": ["signal", "edge_threshold"], "type": "float"},
        "signal.volume_ratio_max": {"source": "per_coin_config", "path": ["signal", "volume_ratio_max"], "type": "float"},
        "signal.kappa_direction_filter": {"source": "per_coin_config", "path": ["signal", "kappa_direction_filter"], "type": "bool"},
        "signal.adx_filter": {"source": "per_coin_config", "path": ["signal", "adx_filter"], "type": "bool"},
        "signal.adx_threshold": {"source": "per_coin_config", "path": ["signal", "adx_threshold"], "type": "float"},
        "exit_rules.atr_sl_multiplier": {"source": "per_coin_config", "path": ["exit_rules", "atr_sl_multiplier"], "type": "float"},
        "exit_rules.atr_period": {"source": "per_coin_config", "path": ["exit_rules", "atr_period"], "type": "int"},
        "exit_rules.trailing_step": {"source": "per_coin_config", "path": ["exit_rules", "trailing_step"], "type": "float"},
        "exit_rules.max_rr": {"source": "per_coin_config", "path": ["exit_rules", "max_rr"], "type": "float"},
        "exit_rules.cooldown_bars": {"source": "per_coin_config", "path": ["exit_rules", "cooldown_bars"], "type": "int"},
        "exit_rules.confirm_bars": {"source": "per_coin_config", "path": ["exit_rules", "confirm_bars"], "type": "int"},
        "exit_rules.max_hold_bars": {"source": "per_coin_config", "path": ["exit_rules", "max_hold_bars"], "type": "int"},
        "exit_rules.risk_pct": {"source": "per_coin_config", "path": ["exit_rules", "risk_pct"], "type": "float"},
        "vpe_profile.*": {"source": "offline_env", "path": [], "type": "namespace"},
        "offline_env.*": {"source": "offline_env", "path": [], "type": "namespace"},
    }


def pack_field_specs() -> dict[str, dict[str, Any]]:
    return {
        "allow_tiers": {"source": "strategy_pack", "type": "enum", "values": ["S", "SA", "SAB"]},
        "signal_tier_s_omega": {"source": "strategy_pack", "type": "float"},
        "signal_tier_a_omega": {"source": "strategy_pack", "type": "float"},
        "daily_top_n": {"source": "strategy_pack", "type": "int"},
        "enable_btc_master_gate": {"source": "strategy_pack", "type": "bool"},
        "enable_grm": {"source": "strategy_pack", "type": "bool"},
        "wallet_balance_usd": {"source": "strategy_pack", "type": "float"},
        "default_leverage": {"source": "strategy_pack", "type": "int"},
        "max_notional_usd_per_trade": {"source": "strategy_pack", "type": "float"},
        "strategy_only_execution": {"source": "strategy_pack", "type": "bool"},
        "reference_bar_max_lag_bars": {"source": "strategy_pack", "type": "int"},
    }


def extract_per_coin_slot_values(strategy_dir: str | Path) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    specs = v8_slot_specs()
    for fp in list_strategy_configs(strategy_dir):
        cfg = read_strategy_config(fp)
        coin = str(cfg.get("strategy_id") or fp.stem).split("_")[0].replace("02", "")
        sym = _normalize_symbol(coin)
        if not sym:
            continue
        row: dict[str, Any] = {}
        for slot, spec in specs.items():
            if str(spec.get("source")) != "per_coin_config":
                continue
            path = spec.get("path") or []
            row[slot] = _get_in(cfg, list(path), None)
        out[sym] = row
    return out


def _as_num(x: Any) -> float | None:
    try:
        v = float(x)
    except Exception:
        return None
    if v != v:
        return None
    if v == float("inf") or v == float("-inf"):
        return None
    return v


def aggregate_slot_ranges(per_coin: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    specs = v8_slot_specs()
    all_slots = [k for k, v in specs.items() if str(v.get("source")) == "per_coin_config"]
    out: dict[str, dict[str, Any]] = {}
    for slot in all_slots:
        spec = specs[slot]
        tp = str(spec.get("type") or "")
        vals: list[Any] = []
        for sym, row in per_coin.items():
            if slot in row:
                vals.append(row.get(slot))
        if tp == "range2_float":
            lo_vals: list[float] = []
            hi_vals: list[float] = []
            samples: list[dict[str, Any]] = []
            for sym, row in per_coin.items():
                v = row.get(slot)
                if not isinstance(v, list) or len(v) != 2:
                    continue
                lo = _as_num(v[0])
                hi = _as_num(v[1])
                if lo is None or hi is None:
                    continue
                lo_vals.append(lo)
                hi_vals.append(hi)
                if len(samples) < 8:
                    samples.append({"symbol": sym, "value": [lo, hi]})
            out[slot] = {
                "type": tp,
                "source": "per_coin_config",
                "count": len(lo_vals),
                "min": [min(lo_vals) if lo_vals else None, min(hi_vals) if hi_vals else None],
                "max": [max(lo_vals) if lo_vals else None, max(hi_vals) if hi_vals else None],
                "samples": samples,
            }
            continue
        if tp in {"float", "int"}:
            nums: list[float] = []
            samples2: list[dict[str, Any]] = []
            for sym, row in per_coin.items():
                v = row.get(slot)
                n = _as_num(v)
                if n is None:
                    continue
                nums.append(n)
                if len(samples2) < 8:
                    samples2.append({"symbol": sym, "value": v})
            out[slot] = {
                "type": tp,
                "source": "per_coin_config",
                "count": len(nums),
                "min": min(nums) if nums else None,
                "max": max(nums) if nums else None,
                "samples": samples2,
            }
            continue
        if tp == "bool":
            uniq = set()
            samples3: list[dict[str, Any]] = []
            for sym, row in per_coin.items():
                v = row.get(slot)
                if isinstance(v, bool):
                    uniq.add(v)
                    if len(samples3) < 8:
                        samples3.append({"symbol": sym, "value": v})
            out[slot] = {
                "type": tp,
                "source": "per_coin_config",
                "count": sum(1 for v in vals if isinstance(v, bool)),
                "values": sorted(list(uniq), key=lambda x: str(x)),
                "samples": samples3,
            }
            continue
        out[slot] = {"type": tp, "source": "per_coin_config", "count": len(vals)}
    return out


def fixed_mother_specs() -> dict[str, Any]:
    m = get_v8_mother_definition()
    return {
        "mother": asdict(m),
        "data_contract": {
            "bar_interval": "3m",
            "bar_fields": ["ts_ms", "open", "high", "low", "close", "volume"],
            "time_base": "bar_ts_ms",
            "timezone": "UTC",
            "data_source": "data/<coin>_futures_3m_4y.parquet",
        },
        "run_contract": {
            "btc_master_symbol": "BTCUSDT",
            "btc_trade_policy": "master_only",
        },
        "generated_at": time.time(),
    }


def build_v8_mother_catalog(strategy_dir: str | Path) -> dict[str, Any]:
    per_coin = extract_per_coin_slot_values(strategy_dir)
    return {
        "fixed": fixed_mother_specs(),
        "floating": {
            "slot_specs": v8_slot_specs(),
            "slot_ranges": aggregate_slot_ranges(per_coin),
            "pack_field_specs": pack_field_specs(),
            "per_coin_values": per_coin,
        },
    }

