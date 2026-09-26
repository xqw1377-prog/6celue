"""P3 trend-recognition and entry-candidate diagnostics.

Pure shadow analysis. It emits ENTRY_CANDIDATE records, never permissions,
orders, or production intents. Liquidity, liquidation, and portfolio risk are
not available in the historical fixture, so execution is always
EXECUTION_NOT_EVALUATED.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field
from statistics import median
from typing import Any, Iterable

from engine.three_early_shadow.pressure import PressureSnapshot

P3_VERSION = "three-early-p3-diagnostic-v1-20260911"
ENTRY_CANDIDATE = "ENTRY_CANDIDATE"
NO_CANDIDATE = "NO_CANDIDATE"
EXECUTION_NOT_EVALUATED = "EXECUTION_NOT_EVALUATED"


def _clamp(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, float(value)))


def _hash(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CrossMarketBar:
    symbol: str
    open_time_ms: int
    close_time_ms: int
    arrival_time_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    arrival_mode: str = "DELAY_ASSUMPTION_REPLAY"

    @classmethod
    def from_dict(cls, row: dict[str, Any]) -> "CrossMarketBar":
        return cls(
            symbol=str(row.get("symbol") or "").upper(),
            open_time_ms=int(row.get("open_time_ms") or 0),
            close_time_ms=int(row.get("close_time_ms") or 0),
            arrival_time_ms=int(row.get("arrival_time_ms") or 0),
            open=float(row.get("open") or 0.0),
            high=float(row.get("high") or 0.0),
            low=float(row.get("low") or 0.0),
            close=float(row.get("close") or 0.0),
            volume=float(row.get("volume") or 0.0),
            arrival_mode=str(row.get("arrival_mode") or "DELAY_ASSUMPTION_REPLAY"),
        )


@dataclass(frozen=True)
class CompactBar:
    start_ms: int
    end_ms: int
    available_at_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    count: int


@dataclass(frozen=True)
class Evidence:
    family: str
    side: str
    passed: bool
    raw_value: float
    reason_code: str
    counter_evidence: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class BuildSide:
    side: str
    score: float
    fast_velocity: float
    medium_velocity: float
    slow_velocity: float
    components: dict[str, float]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ExtensionDiagnostic:
    raw_score: float
    adjusted_score: float
    volatility_regime: str
    effective_atr: float
    squeeze_release_factor: float
    components: dict[str, float]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CandidateDiagnostic:
    status: str
    candidate_action: str
    candidate_time_ms: int
    invalidation_level: float | None
    shadow_intent_id: str
    execution_order_id: str
    execution_status: str
    block_reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["block_reasons"] = list(self.block_reasons)
        return out


@dataclass(frozen=True)
class P3Diagnostic:
    as_of_ms: int
    build_up: BuildSide
    build_down: BuildSide
    side: str
    strength: str
    phase: str
    extension: ExtensionDiagnostic
    evidence: tuple[Evidence, ...]
    evidence_complete: bool
    evidence_persistence: int
    arm_before: str
    arm_after: str
    arm_transitions: tuple[str, ...]
    candidate: CandidateDiagnostic
    registered_support: float | None
    registered_resistance: float | None
    operational_breakout: str
    input_hash: str
    replay_mode: str = "DELAY_ASSUMPTION_REPLAY"
    p3_version: str = P3_VERSION
    grants_entry_permission: bool = False

    def to_dict(self) -> dict[str, Any]:
        out = {
            **asdict(self),
            "build_up": self.build_up.to_dict(),
            "build_down": self.build_down.to_dict(),
            "extension": self.extension.to_dict(),
            "evidence": [item.to_dict() for item in self.evidence],
            "candidate": self.candidate.to_dict(),
            "grants_entry_permission": False,
        }
        out["arm_transitions"] = list(self.arm_transitions)
        return out


def aggregate_complete(
    bars: Iterable[CrossMarketBar],
    *,
    as_of_ms: int,
    width_ms: int,
) -> list[CompactBar]:
    groups: dict[int, list[CrossMarketBar]] = {}
    for row in bars:
        if row.arrival_time_ms > as_of_ms:
            continue
        start = (row.open_time_ms // width_ms) * width_ms
        groups.setdefault(start, []).append(row)
    expected = width_ms // (3 * 60 * 1000)
    output: list[CompactBar] = []
    for start in sorted(groups):
        chunk = sorted(groups[start], key=lambda item: item.open_time_ms)
        end = start + width_ms
        if (
            len(chunk) != expected
            or chunk[0].open_time_ms != start
            or chunk[-1].open_time_ms != end - 3 * 60 * 1000
            or end > as_of_ms
        ):
            continue
        output.append(
            CompactBar(
                start_ms=start,
                end_ms=end,
                available_at_ms=max(item.arrival_time_ms for item in chunk),
                open=chunk[0].open,
                high=max(item.high for item in chunk),
                low=min(item.low for item in chunk),
                close=chunk[-1].close,
                volume=sum(item.volume for item in chunk),
                count=len(chunk),
            )
        )
    return output


def _returns_by_symbol(
    rows_by_symbol: dict[str, tuple[CrossMarketBar, ...]],
    *,
    as_of_ms: int,
    lookback_ms: int,
) -> dict[str, float]:
    result: dict[str, float] = {}
    for symbol, rows in rows_by_symbol.items():
        visible = [row for row in rows if row.arrival_time_ms <= as_of_ms]
        if not visible:
            continue
        now = visible[-1].close
        cutoff = as_of_ms - lookback_ms
        prior = next((row.close for row in reversed(visible) if row.close_time_ms <= cutoff), None)
        if prior and prior > 0 and now > 0:
            result[symbol] = now / prior - 1.0
    return result


def _norm_return(value: float, scale: float) -> tuple[float, float]:
    signed = math.tanh(value / max(scale, 1e-9))
    return max(signed, 0.0), max(-signed, 0.0)


def _pressure_component(level: float) -> float:
    return _clamp(level / 100.0)


def _structure_context(btc15: list[CompactBar], atr: float, threshold_atr: float) -> dict[str, Any]:
    if len(btc15) < 18:
        return {
            "support": None, "resistance": None, "breakout": "NONE",
            "up": False, "down": False, "lower_high": False, "higher_low": False,
        }
    history = btc15[-17:-1]
    current = btc15[-1]
    support = min(bar.low for bar in history)
    resistance = max(bar.high for bar in history)
    down_break = current.close < support - threshold_atr * atr
    up_break = current.close > resistance + threshold_atr * atr
    last3 = btc15[-4:-1]
    lower_high = len(last3) == 3 and last3[0].high > last3[1].high > last3[2].high
    higher_low = len(last3) == 3 and last3[0].low < last3[1].low < last3[2].low
    breakout = "DOWN" if down_break else "UP" if up_break else "NONE"
    return {
        "support": support,
        "resistance": resistance,
        "breakout": breakout,
        "up": up_break or higher_low,
        "down": down_break or lower_high,
        "lower_high": lower_high,
        "higher_low": higher_low,
    }


def _atr_context(btc15: list[CompactBar], floor_ratio: float) -> tuple[float, float, str]:
    if len(btc15) < 3:
        return 1.0, 1.0, "UNKNOWN"
    ranges = [max(bar.high - bar.low, abs(bar.close - bar.open)) for bar in btc15[-33:]]
    current = sum(ranges[-4:]) / min(4, len(ranges))
    med = median(ranges)
    effective = max(current, med * floor_ratio, 1e-9)
    ratio = current / max(med, 1e-9)
    regime = "SQUEEZE" if ratio < 0.70 else "HIGH_VOL" if ratio > 1.50 else "NORMAL"
    return current, effective, regime


def _extension(
    *,
    btc15: list[CompactBar],
    btc3: list[CrossMarketBar],
    breadth_up: float,
    breadth_down: float,
    effective_atr: float,
    volatility_regime: str,
    breakout_age: int | None,
    params: dict[str, Any],
) -> ExtensionDiagnostic:
    if not btc15:
        return ExtensionDiagnostic(0.0, 0.0, "UNKNOWN", effective_atr, 1.0, {})
    recent = btc15[-8:]
    closes = [bar.close for bar in recent]
    ema = sum(closes) / len(closes)
    current = recent[-1]
    distance = _clamp(abs(current.close - ema) / (3.0 * effective_atr))
    cumulative = _clamp(abs(current.close - recent[0].open) / (4.0 * effective_atr))
    last3 = [row for row in btc3 if row.arrival_time_ms <= current.available_at_ms][-10:]
    directional = 0
    sign = 0
    for row in reversed(last3):
        cur_sign = 1 if row.close > row.open else -1 if row.close < row.open else 0
        if sign == 0 and cur_sign:
            sign = cur_sign
        if cur_sign != sign or cur_sign == 0:
            break
        directional += 1
    consecutive = _clamp(directional / 6.0)
    breadth_extreme = _clamp(max(breadth_up, breadth_down))
    volumes = [bar.volume for bar in btc15[-17:-1]]
    vol_base = median(volumes) if volumes else max(current.volume, 1.0)
    volume_climax = _clamp((current.volume / max(vol_base, 1e-9) - 1.0) / 2.0)
    hi = max(bar.high for bar in recent)
    lo = min(bar.low for bar in recent)
    completion = 0.0 if hi <= lo else _clamp(abs(current.close - ema) / (hi - lo))
    components = {
        "distance_from_value": distance,
        "cumulative_move": cumulative,
        "consecutive_bars": consecutive,
        "breadth_extreme": breadth_extreme,
        "volume_climax": volume_climax,
        "market_completion": completion,
    }
    raw = 100.0 * (
        0.20 * distance + 0.20 * cumulative + 0.15 * consecutive
        + 0.15 * breadth_extreme + 0.15 * volume_climax + 0.15 * completion
    )
    release_n = int(params["squeeze_release_first_checkpoints"])
    factor = 1.0
    if volatility_regime == "SQUEEZE" and breakout_age is not None and breakout_age < release_n:
        factor = float(params["squeeze_release_extension_factor"])
    return ExtensionDiagnostic(
        raw_score=round(raw, 6),
        adjusted_score=round(raw * factor, 6),
        volatility_regime=volatility_regime,
        effective_atr=round(effective_atr, 8),
        squeeze_release_factor=factor,
        components={key: round(value, 8) for key, value in components.items()},
    )


def raw_diagnostic(
    *,
    as_of_ms: int,
    pressure: PressureSnapshot,
    rows_by_symbol: dict[str, tuple[CrossMarketBar, ...]],
    params: dict[str, Any],
    previous_scores: list[tuple[Any, ...]],
    prior_breakout: tuple[str, int] | None,
) -> dict[str, Any]:
    btc3 = list(rows_by_symbol.get("BTCUSDT", ()))
    btc15 = aggregate_complete(btc3, as_of_ms=as_of_ms, width_ms=15 * 60 * 1000)
    returns15 = _returns_by_symbol(rows_by_symbol, as_of_ms=as_of_ms, lookback_ms=15 * 60 * 1000)
    returns60 = _returns_by_symbol(rows_by_symbol, as_of_ms=as_of_ms, lookback_ms=60 * 60 * 1000)
    prior_returns15 = _returns_by_symbol(
        rows_by_symbol,
        as_of_ms=as_of_ms - 15 * 60 * 1000,
        lookback_ms=15 * 60 * 1000,
    )
    universe = [value for symbol, value in returns15.items() if symbol != "BTCUSDT"]
    breadth_up = sum(value > 0 for value in universe) / len(universe) if universe else 0.0
    breadth_down = sum(value < 0 for value in universe) / len(universe) if universe else 0.0
    prior_universe = [value for symbol, value in prior_returns15.items() if symbol != "BTCUSDT"]
    prior_up = sum(value > 0 for value in prior_universe) / len(prior_universe) if prior_universe else 0.0
    prior_down = sum(value < 0 for value in prior_universe) / len(prior_universe) if prior_universe else 0.0
    breadth_up_accel = breadth_up - prior_up
    breadth_down_accel = breadth_down - prior_down

    current_atr, effective_atr, vol_regime = _atr_context(
        btc15, float(params["effective_atr_median_floor"]),
    )
    structure = _structure_context(
        btc15, effective_atr, float(params["operational_breakout_atr"]),
    )
    breakout = str(structure["breakout"])
    breakout_age = None
    if breakout != "NONE":
        if prior_breakout and prior_breakout[0] == breakout:
            breakout_age = max(0, (as_of_ms - prior_breakout[1]) // (15 * 60 * 1000))
        else:
            breakout_age = 0
    elif prior_breakout:
        breakout_age = max(0, (as_of_ms - prior_breakout[1]) // (15 * 60 * 1000))

    btc15_ret = returns15.get("BTCUSDT", 0.0)
    btc60_ret = returns60.get("BTCUSDT", 0.0)
    ret_scale = effective_atr / max(btc15[-1].close if btc15 else 1.0, 1e-9)
    fast_up, fast_down = _norm_return(btc15_ret, max(ret_scale, 0.0005))
    medium_up, medium_down = _norm_return(btc60_ret, max(2.0 * ret_scale, 0.001))

    core_symbols = ("ETHUSDT", "SOLUSDT", "BNBUSDT")
    core = [returns15[symbol] for symbol in core_symbols if symbol in returns15]
    core_ret = median(core) if core else 0.0
    core_up, core_down = _norm_return(core_ret, max(ret_scale, 0.0005))

    p4c = pressure.four_hour.confirmed
    p4d = pressure.four_hour.developing or p4c
    p1d = pressure.daily.confirmed
    daily_up = _pressure_component(p1d.up_level)
    daily_down = _pressure_component(p1d.down_level)
    four_up = 0.7 * _pressure_component(p4c.up_level) + 0.3 * _pressure_component(p4d.up_level)
    four_down = 0.7 * _pressure_component(p4c.down_level) + 0.3 * _pressure_component(p4d.down_level)

    down_failed_rebound = False
    up_pullback_hold = False
    if len(btc15) >= 4:
        a, b, c = btc15[-3:]
        down_failed_rebound = b.high <= a.high and c.close < b.close
        up_pullback_hold = b.low >= a.low and c.close > b.close
    current15 = btc15[-1] if btc15 else None
    prior_volumes = [bar.volume for bar in btc15[-17:-1]]
    vol_ratio = current15.volume / max(median(prior_volumes), 1e-9) if current15 and prior_volumes else 1.0
    sell_efficiency = bool(current15 and current15.close < current15.open and vol_ratio >= 1.0)
    buy_efficiency = bool(current15 and current15.close > current15.open and vol_ratio >= 1.0)
    behavior_down = 1.0 if down_failed_rebound else 0.7 if sell_efficiency else fast_down * 0.4
    behavior_up = 1.0 if up_pullback_hold else 0.7 if buy_efficiency else fast_up * 0.4
    structure_down = 1.0 if structure["down"] else fast_down * 0.3
    structure_up = 1.0 if structure["up"] else fast_up * 0.3
    propagation_down = _clamp(0.65 * breadth_down + 0.20 * max(breadth_down_accel, 0.0) + 0.15 * core_down)
    propagation_up = _clamp(0.65 * breadth_up + 0.20 * max(breadth_up_accel, 0.0) + 0.15 * core_up)
    participation_down = _clamp(fast_down * min(vol_ratio, 2.0) / 2.0)
    participation_up = _clamp(fast_up * min(vol_ratio, 2.0) / 2.0)

    up_components = {
        "daily_pressure": daily_up,
        "four_hour_pressure": four_up,
        "medium_structure": medium_up,
        "breadth_propagation": propagation_up,
        "core_confirmation": core_up,
        "behavior": behavior_up,
        "participation": participation_up,
    }
    down_components = {
        "daily_pressure": daily_down,
        "four_hour_pressure": four_down,
        "medium_structure": medium_down,
        "breadth_propagation": propagation_down,
        "core_confirmation": core_down,
        "behavior": behavior_down,
        "participation": participation_down,
    }
    weights = {
        "daily_pressure": 0.15,
        "four_hour_pressure": 0.25,
        "medium_structure": 0.15,
        "breadth_propagation": 0.15,
        "core_confirmation": 0.10,
        "behavior": 0.10,
        "participation": 0.10,
    }
    score_up = 100.0 * sum(weights[key] * value for key, value in up_components.items())
    score_down = 100.0 * sum(weights[key] * value for key, value in down_components.items())

    side = "UP" if score_up >= score_down + 3.0 else "DOWN" if score_down >= score_up + 3.0 else "NONE"
    up_propagation_pass = breadth_up >= 0.55 and (breadth_up_accel > 0 or core_up >= 0.5)
    down_propagation_pass = breadth_down >= 0.55 and (breadth_down_accel > 0 or core_down >= 0.5)
    up_behavior_pass = up_pullback_hold or buy_efficiency
    down_behavior_pass = down_failed_rebound or sell_efficiency
    evidence = (
        Evidence("structure", "UP", bool(structure["up"]), structure_up,
                 "UP_STRUCTURE_PASS" if structure["up"] else "UP_STRUCTURE_MISSING",
                 "registered_resistance_holds" if not structure["up"] else ""),
        Evidence("propagation", "UP", up_propagation_pass, propagation_up,
                 "UP_PROPAGATION_PASS" if up_propagation_pass else "UP_PROPAGATION_MISSING",
                 "" if up_propagation_pass else "breadth_not_accelerating_up"),
        Evidence("behavior", "UP", up_behavior_pass, behavior_up,
                 "UP_BEHAVIOR_PASS" if up_behavior_pass else "UP_BEHAVIOR_MISSING",
                 "" if up_behavior_pass else "no_pullback_hold_or_buy_efficiency"),
        Evidence("structure", "DOWN", bool(structure["down"]), structure_down,
                 "DOWN_STRUCTURE_PASS" if structure["down"] else "DOWN_STRUCTURE_MISSING",
                 "registered_support_holds" if not structure["down"] else ""),
        Evidence("propagation", "DOWN", down_propagation_pass, propagation_down,
                 "DOWN_PROPAGATION_PASS" if down_propagation_pass else "DOWN_PROPAGATION_MISSING",
                 "" if down_propagation_pass else "breadth_not_accelerating_down"),
        Evidence("behavior", "DOWN", down_behavior_pass, behavior_down,
                 "DOWN_BEHAVIOR_PASS" if down_behavior_pass else "DOWN_BEHAVIOR_MISSING",
                 "" if down_behavior_pass else "no_failed_rebound_or_sell_efficiency"),
    )
    ext = _extension(
        btc15=btc15,
        btc3=btc3,
        breadth_up=breadth_up,
        breadth_down=breadth_down,
        effective_atr=effective_atr,
        volatility_regime=vol_regime,
        breakout_age=breakout_age,
        params=params,
    )
    input_payload = {
        "as_of_ms": as_of_ms,
        "pressure_hash": pressure.input_hash,
        "latest_cross_arrivals": {
            symbol: visible[-1].arrival_time_ms
            for symbol, rows in rows_by_symbol.items()
            if (visible := [row for row in rows if row.arrival_time_ms <= as_of_ms])
        },
        "params": params,
    }
    return {
        "score_up": score_up,
        "score_down": score_down,
        "components_up": up_components,
        "components_down": down_components,
        "side": side,
        "evidence": evidence,
        "extension": ext,
        "support": structure["support"],
        "resistance": structure["resistance"],
        "breakout": breakout,
        "breakout_age": breakout_age,
        "btc15_ret": btc15_ret,
        "current_atr": current_atr,
        "effective_atr": effective_atr,
        "input_hash": _hash(input_payload),
    }


def score_velocity(
    history: list[tuple[int, float, float]],
    current: tuple[float, float],
    *,
    as_of_ms: int,
    horizon_ms: int,
) -> tuple[float, float]:
    if not history:
        return 0.0, 0.0
    target = as_of_ms - horizon_ms
    prior = min(history, key=lambda item: abs(item[0] - target))
    elapsed = as_of_ms - prior[0]
    if elapsed <= 0 or elapsed < horizon_ms * 0.5:
        return 0.0, 0.0
    scale = horizon_ms / elapsed
    return (current[0] - prior[1]) * scale, (current[1] - prior[2]) * scale


def make_shadow_intent_id(*, as_of_ms: int, side: str, action: str, invalidation: float | None) -> str:
    return "SHD-" + _hash({
        "version": P3_VERSION,
        "as_of_ms": as_of_ms,
        "side": side,
        "action": action,
        "invalidation": invalidation,
    })[:24]
