"""v1 因果规则。只用决策时刻已经收盘的 K，不读未来。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from shadow_exit_overlay.config import Config
from shadow_exit_overlay.schema import Event


@dataclass
class RuleDecision:
    fired: bool
    rules: list[str] = field(default_factory=list)
    atr: float | None = None
    evidence: dict[str, Any] = field(default_factory=dict)
    suppressed: str | None = None


def true_ranges(bars: list[Event]) -> list[float]:
    out: list[float] = []
    prev_close: float | None = None
    for bar in bars:
        assert bar.high is not None and bar.low is not None and bar.close is not None
        if prev_close is None:
            tr = bar.high - bar.low
        else:
            tr = max(bar.high - bar.low, abs(bar.high - prev_close), abs(bar.low - prev_close))
        out.append(tr)
        prev_close = bar.close
    return out


def atr(bars: list[Event], lookback: int) -> float | None:
    if lookback <= 0 or len(bars) < lookback:
        return None
    ranges = true_ranges(bars)
    window = ranges[-lookback:]
    if len(window) < lookback:
        return None
    value = sum(window) / float(lookback)
    if value <= 0:
        return None
    return value


def _post_entry(bars: list[Event], entry_ts: int, decision_close_ts: int) -> list[Event]:
    kept: list[Event] = []
    for bar in bars:
        assert bar.close_ts_ms is not None and bar.open_ts_ms is not None
        if bar.close_ts_ms > decision_close_ts:
            raise RuntimeError("lookahead_bar")
        if bar.open_ts_ms >= entry_ts and bar.close_ts_ms <= decision_close_ts:
            kept.append(bar)
    return kept


def evaluate_rules(
    *,
    side: str,
    entry_price: float,
    entry_ts: int,
    bars: list[Event],
    decision: Event,
    config: Config,
    duration_ok: bool,
    gap_blocked: bool,
) -> RuleDecision:
    assert decision.close_ts_ms is not None and decision.close is not None
    for bar in bars:
        assert bar.close_ts_ms is not None
        if bar.close_ts_ms > decision.close_ts_ms:
            raise RuntimeError("lookahead_bar")
    if not duration_ok:
        return RuleDecision(False, suppressed="bar_duration_not_v1")
    if gap_blocked:
        return RuleDecision(False, suppressed="gap_stop_unverified")
    if decision.quality in {"stale", "disconnected", "missing", "halted"}:
        return RuleDecision(False, suppressed="stale_bar")
    post = _post_entry(bars, entry_ts, decision.close_ts_ms)
    min_bars = int(config.param("min_bars_after_entry"))
    if len(post) < min_bars or post[-1].close_ts_ms != decision.close_ts_ms:
        return RuleDecision(False, suppressed="min_bars_after_entry")
    vol = atr(bars, int(config.param("atr_lookback")))
    if vol is None:
        return RuleDecision(False, suppressed="atr_not_ready")
    evidence: dict[str, Any] = {"atr": vol, "decision_close_ts": decision.close_ts_ms}
    rules: list[str] = []
    if _reversal(side, post, decision, vol, config, evidence):
        rules.append("R_REV")
    if _giveback(side, entry_price, post, decision, vol, config, evidence):
        rules.append("R_GB")
    return RuleDecision(bool(rules), rules=rules, atr=vol, evidence=evidence)


def _body_adverse(side: str, bar: Event) -> float:
    assert bar.open is not None and bar.close is not None
    if side == "LONG":
        return bar.open - bar.close
    return bar.close - bar.open


def _reversal(side: str, post: list[Event], decision: Event, vol: float, config: Config, evidence: dict) -> bool:
    n_break = int(config.param("reversal_break_bars"))
    n_imp = int(config.param("impulse_window_bars"))
    if len(post) < n_break + 1 or len(post) < n_imp:
        return False
    prior = post[-(n_break + 1):-1]
    window = post[-n_imp:]
    assert decision.close is not None
    if side == "LONG":
        broken = decision.close < min(bar.low for bar in prior)  # type: ignore[type-var]
        favorable = max(bar.high for bar in window)  # type: ignore[type-var]
        adverse_move = float(favorable) - decision.close
    else:
        broken = decision.close > max(bar.high for bar in prior)  # type: ignore[type-var]
        favorable = min(bar.low for bar in window)  # type: ignore[type-var]
        adverse_move = decision.close - float(favorable)
    body = _body_adverse(side, decision)
    need_body = float(config.param("confirm_body_atr_frac")) * vol
    need_move = float(config.param("impulse_atr_mult")) * vol
    need_ret = float(config.param("impulse_min_return")) * decision.close
    evidence.update(
        {
            "structure_break": bool(broken),
            "adverse_move": adverse_move,
            "body_adverse": body,
            "need_adverse_move": max(need_move, need_ret),
        }
    )
    return bool(broken and body >= need_body and adverse_move >= need_move and adverse_move >= need_ret)


def _giveback(
    side: str,
    entry_price: float,
    post: list[Event],
    decision: Event,
    vol: float,
    config: Config,
    evidence: dict,
) -> bool:
    if len(post) < 2:
        return False
    assert decision.close is not None
    if side == "LONG":
        peak = max(bar.high for bar in post)  # type: ignore[type-var]
        mfe = float(peak) - entry_price
        giveback = float(peak) - decision.close
        one_bar = decision.close < float(post[-2].low)  # type: ignore[arg-type]
    else:
        peak = min(bar.low for bar in post)  # type: ignore[type-var]
        mfe = entry_price - float(peak)
        giveback = decision.close - float(peak)
        one_bar = decision.close > float(post[-2].high)  # type: ignore[arg-type]
    if mfe <= 0:
        return False
    frac = giveback / mfe
    body = _body_adverse(side, decision)
    ok = (
        mfe >= float(config.param("giveback_min_mfe_atr")) * vol
        and frac >= float(config.param("giveback_fraction"))
        and giveback >= float(config.param("giveback_min_distance_atr")) * vol
        and body >= float(config.param("confirm_body_atr_frac")) * vol
        and one_bar
    )
    evidence.update(
        {
            "mfe_price": mfe,
            "giveback_price": giveback,
            "giveback_fraction": frac,
            "giveback_one_bar_break": bool(one_bar),
        }
    )
    return bool(ok)
