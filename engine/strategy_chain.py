from __future__ import annotations

import json
import os
import time
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np

from engine.backtest import calc_metrics, precompute
from engine.direction_fuse import DirectionFuse
from engine.regime_trace import RegimeBarSeriesOverlay, regime_trace_env_params
from engine.strategy_chain_lab import collect_open_factors, coerce_float
from engine.trader import Bar, EventType, TradeEvent, V4LiveTrader
from engine.trend_regime_gate import RegimeAssessment, classify_regime, should_block_countertrend
from engine.field_policy import evaluate_field_policy
from engine.market_regime_engine import MarketRegime, classify_market_regime, should_block_entry, get_regime_policy
from engine.trend_breakout_engine import generate_breakout_signal
from engine.signal_arbiter import arbitrate
from engine.regime_transition import predict_transition, TransitionPrediction
from engine.execution_intelligence import compute_breakout_quality, check_fake_breakout, evaluate_execution
from engine.market_direction_guard import classify_market_direction, get_omega_mult, compute_lagging_priority
from engine.alpha_override import BTCDirectionManager
from engine.breadth_manager import BreadthManager
from engine.momentum_manager import MomentumManager, MomentumPoint, SymbolMomentum, compute_symbol_momentum
from run_v5 import load_data


@dataclass
class StrategyChainEvent:
    ts_ms: int
    symbol: str
    event: str
    action: str
    side: str = ""
    tier: str = ""
    omega: float = 0.0
    entry_price: float = 0.0
    entry_price_requested: float = 0.0
    signal_ts_ms: int = 0
    fill_ts_ms: int = 0
    trend_alignment: str = ""
    bias_at_open: str = ""
    signal_bias: str = ""
    trend_bias_lab: str = ""
    trend_alignment_lab: str = ""
    open_v_ratio: float = 0.0
    open_k_ratio: float = 0.0
    open_e_ratio: float = 0.0
    open_vol_ratio: float = 0.0
    open_kappa_mom5: float = 0.0
    open_atr: float = 0.0
    open_adx: float = 0.0
    open_pdi: float = 0.0
    open_mdi: float = 0.0
    open_ema50: float = 0.0
    open_ema200: float = 0.0
    open_ema200_slope_pct: float = 0.0
    open_h_max_4h: float = 0.0
    open_l_min_4h: float = 0.0
    open_is_event: bool = False
    open_vpe_decision: str = ""
    open_regime: str = ""
    open_regime_trend_score: float = 0.0
    open_regime_chop_score: float = 0.0
    open_regime_breadth_mode: str = ""
    open_regime_momentum_dir: str = ""
    open_regime_score: float = 0.0
    open_regime_velocity: float = 0.0
    open_regime_acceleration: float = 0.0
    open_field_policy_action: str = ""
    open_field_policy_state: str = ""
    open_field_policy_mult: float = 0.0
    close_price: float = 0.0
    realized_pnl_usd: float = 0.0
    pnl_r: float = 0.0
    reason: str = ""
    notional: float = 0.0
    leverage: int = 0
    quantity: float = 0.0
    close_ratio: float = 0.0


def _coin_from_symbol(sym: str) -> str:
    s = str(sym or "").upper()
    return s[:-4] if s.endswith("USDT") else s


def _fmt_utc_ms(ts_ms: int) -> str:
    return datetime.fromtimestamp(int(ts_ms) / 1000.0, tz=timezone.utc).isoformat()


def _parse_utc_ms(s: str) -> int:
    txt = str(s or "").strip()
    if txt.endswith("Z"):
        txt = txt[:-1] + "+00:00"
    dt = datetime.fromisoformat(txt)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _bar_from_row(row: dict[str, Any]) -> Bar:
    return Bar(
        timestamp=int(float(row.get("timestamp", 0) or 0)),
        open=float(row.get("open", 0.0) or 0.0),
        high=float(row.get("high", 0.0) or 0.0),
        low=float(row.get("low", 0.0) or 0.0),
        close=float(row.get("close", 0.0) or 0.0),
        volume=float(row.get("volume", 0.0) or 0.0),
    )


def _rows_from_df(df: Any) -> list[dict[str, Any]]:
    try:
        return df.sort("timestamp").to_dicts()
    except Exception:
        return []


def _empty_symbol_summary() -> dict[str, Any]:
    return {
        "executed_opens": 0,
        "trend_follow_opens": 0,
        "countertrend_opens": 0,
        "rejected_opens": 0,
        "close_events": 0,
        "full_close_events": 0,
        "partial_close_events": 0,
        "realized_pnl_usd": 0.0,
    }


def _resolve_strategy_chain_state_dir() -> Path:
    raw = str(os.environ.get("V5_STATE_DIR", "") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path(__file__).resolve().parents[1] / "state_live"


def _load_strategy_chain_open_allow_symbols(state_dir: Path) -> set[str] | None:
    path = Path(state_dir) / "open_allow_symbols.json"
    try:
        if not path.exists():
            return None
        from engine.json_io import load_json

        obj = load_json(path)
        if isinstance(obj, dict):
            items = obj.get("symbols") or obj.get("allow") or obj.get("items") or []
        elif isinstance(obj, list):
            items = obj
        else:
            items = []
        out: set[str] = set()
        for it in items:
            s = str(it or "").strip().upper()
            if not s:
                continue
            if not s.endswith("USDT") and s.isalpha():
                s = f"{s}USDT"
            out.add(s)
        return out or None
    except Exception:
        return None


def _prime_btc_master_neutral_ready_state() -> None:
    state = BTCDirectionManager.get_instance()
    state.price = 1.0
    state.ema_50 = 1.0
    state.ema_200 = 1.0
    state.valid_bar_count = max(int(BTCDirectionManager.N_READY_BARS), 200)


def _normalize_open_block_bucket(reason: str) -> str:
    """将 V4LiveTrader._last_open_block_reason 归一到可聚合的桶（忽略无边缘触发的噪声）。"""
    r = str(reason or "").strip()
    if not r or r == "No_Edge_Trigger":
        return ""
    if r.startswith("TrendGate"):
        return "TrendGate"
    if r.startswith("BTCMasterGate") or r.startswith("BTC_Master_Block_"):
        return "BTCMasterGate"
    if r.startswith("BreadthGate") or r.startswith("BreadthDifficulty:"):
        return "BreadthGate"
    if r.startswith("MomentumGate") or r.startswith("MomentumDifficulty:"):
        return "MomentumGate"
    if "BTC_MASTER_NOT_READY" in r or r.startswith("BTC_MASTER_NOT_READY"):
        return "BTC_MASTER_NOT_READY"
    if r.startswith("BTC_MASTER_ONLY"):
        return "BTC_MASTER_ONLY"
    if r.startswith("FUSE_PROTECT") or r.startswith("DirectionFuse_Protected_"):
        return "DirectionFuse"
    if r.startswith("VPE_") or "VPE_" in r[:32]:
        return "VPE"
    if r.startswith("Cooldown"):
        return "Cooldown"
    if r.startswith("Omega_"):
        return "OmegaBand"
    if r.startswith("Volume_Ratio") or r.startswith("Vol_Ratio_Above_Max"):
        return "VolRatio"
    if r.startswith("4H_"):
        return "FourH_Setup"
    if r.startswith("Kappa_Filter") or r.startswith("KappaFilter_"):
        return "KappaFilter"
    if r == "RVR_Event_Detected":
        return "RVR"
    if "Alpha_Override" in r or "ENTRY_BLOCKED" in r or r.startswith("AlphaOverride_Block_"):
        return "AlphaOverride"
    if r.startswith("SymbolBias_Block_"):
        return "SymbolBias"
    if r.startswith("AlreadyHasPosition"):
        return "AlreadyHasPosition"
    if r.startswith("ForceFlatten") or r.startswith("FlattenCooldown"):
        return "FlattenGuard"
    if r.startswith("NoSide"):
        return "NoSide"
    if r.startswith("ATR_NotReady"):
        return "ATR_NotReady"
    if r.startswith("EntryPriceInvalid") or r.startswith("StopDistanceTooSmall"):
        return "EntryInvalid"
    if r.startswith("RegimeOverlay"):
        return "RegimeOverlay"
    return "Other"


def _to_gate_metrics(prs: list[float], years_total: float, risk_pct: float) -> dict[str, Any]:
    arr = np.asarray([float(x) for x in prs], dtype=np.float64)
    m = calc_metrics(arr, years_total if years_total > 0 else 1.0, float(risk_pct or 0.05))
    if not m:
        return {"trades": 0}
    nt = int(m.get("n_trades", 0) or 0)
    wins = int(np.sum(arr > 0.0)) if nt > 0 else 0
    losses = int(nt - wins)
    return {
        "trades": nt,
        "wins": wins,
        "losses": losses,
        "wr_pct": round(float(m.get("wr", 0.0) or 0.0) * 100.0, 2),
        "pf": float(m.get("pf", 0.0) or 0.0),
        "max_consec_losses": int(m.get("max_cl", 99) or 99),
        "ann_return_pct": float(m.get("ann_pct", 0.0) or 0.0),
        "max_dd_pct": float(m.get("dd_pct", 0.0) or 0.0),
        "r_over_dd": float(m.get("r_dd", 0.0) or 0.0),
        "total_R": float(m.get("total_R", 0.0) or 0.0),
        "avg_R": float(m.get("avg_R", 0.0) or 0.0),
        "trades_per_year": float(m.get("n_yr", 0.0) or 0.0),
        "years": float(years_total),
    }


def run_strategy_chain(
    *,
    replay_feed_dir: str = "",
    window_start_utc: str,
    window_end_utc: str,
    strategy_dir: str = "config/strategies",
    strategy_paths: dict[str, str] | None = None,
    warmup_bars: int = 480,
    allow_tiers: str = "SAB",
    daily_top_n: int = 0,
    enable_btc_master_gate: bool = True,
    enable_grm: bool = True,
    wallet_balance_usd: float = 2000.0,
    wallet_rolling: bool = True,
    default_leverage: int = 50,
    max_notional_usd_per_trade: float = 0.0,
    signal_tier_s_omega: float = 2.0,
    signal_tier_a_omega: float = 1.0,
    emit_events: bool = False,
    strict_live_parity: bool = True,
    enable_order_matching: bool = False,
    order_ttl_bars: int = 3,
    symbols: list[str] | None = None,
    progress_cb: Callable[[str, int, int], None] | None = None,
    enable_regime_overlay_enforce: bool = False,
    regime_ref_symbol: str = "",
    state_dir: str = "",
    enforce_open_allowlist: bool = True,
    enable_trend_regime_gate: bool = True,
    enable_field_policy: bool = True,
    gray_release_scale: float = 1.0,
    enable_portfolio_gates: bool = True,
) -> dict[str, Any]:
    start_ms = _parse_utc_ms(window_start_utc)
    end_ms = _parse_utc_ms(window_end_utc)
    symbols = [str(s).upper() for s in (symbols or []) if str(s).strip()]
    if not symbols:
        symbols = ["BTCUSDT"]
    if enable_btc_master_gate and "BTCUSDT" not in set(symbols):
        symbols = ["BTCUSDT"] + symbols

    DirectionFuse.reset()
    BTCDirectionManager.reset()
    V4LiveTrader._btc_block_new_entry = False
    V4LiveTrader._btc_block_entry_until = 0.0
    if not enable_btc_master_gate:
        _prime_btc_master_neutral_ready_state()
    MomentumManager.get_instance().update(ts=time.time(), ref_midnight_ms=0, symbols={})
    state_dir_path = Path(str(state_dir or "")).expanduser() if str(state_dir or "").strip() else _resolve_strategy_chain_state_dir()
    open_allow_symbols = _load_strategy_chain_open_allow_symbols(state_dir_path) if enforce_open_allowlist else None
    from engine.portfolio_gates import PortfolioOpenGate

    portfolio_gate = PortfolioOpenGate.from_env(allow_tiers=str(allow_tiers or "SAB"))

    # Read gray release config if not explicitly provided
    if gray_release_scale >= 1.0:
        _gray_file = state_dir_path / "spev2_gray_release.json"
        if _gray_file.exists():
            try:
                _gray_cfg = json.loads(_gray_file.read_text(encoding="utf-8-sig"))
                if _gray_cfg.get("enabled", False):
                    gray_release_scale = float(_gray_cfg.get("position_scale", 1.0))
                    enable_field_policy = bool(_gray_cfg.get("field_policy_enabled", True))
                    enable_trend_regime_gate = bool(_gray_cfg.get("trend_regime_gate_enabled", False))
            except Exception:
                pass

    traders: dict[str, V4LiveTrader] = {}
    series_by_symbol: dict[str, list[dict[str, Any]]] = {}
    by_symbol: dict[str, dict[str, Any]] = {}
    prs_by_symbol: dict[str, list[float]] = {}
    prs_portfolio: list[float] = []
    events: list[StrategyChainEvent] = []
    reason_counter: dict[str, int] = {}
    tier_counter: dict[str, int] = {"S": 0, "A": 0, "B": 0, "": 0}
    positions: dict[str, dict[str, Any]] = {}
    executed = 0
    rejected = 0
    closes = 0
    realized_total = 0.0
    order_submitted = 0
    order_filled = 0
    order_canceled = 0
    trend_follow_opens_total = 0
    countertrend_opens_total = 0
    data_load_skips: list[str] = []
    config_load_errors: list[str] = []

    total_syms = len(symbols)
    root = Path(__file__).resolve().parents[1]
    strategy_base = Path(str(strategy_dir or "")).expanduser()
    if not strategy_base.is_absolute():
        strategy_base = (root / strategy_base).resolve()
    for idx, sym in enumerate(symbols, start=1):
        if progress_cb is not None:
            progress_cb("load", idx, total_syms)
        by_symbol.setdefault(sym, _empty_symbol_summary())
        coin = _coin_from_symbol(sym)
        override_path = (strategy_paths or {}).get(str(sym).upper())
        cfg_path = Path(str(override_path)).expanduser() if override_path else (strategy_base / f"{coin.lower()}02_golden.json")
        if not cfg_path.is_absolute():
            cfg_path = (root / cfg_path).resolve()
        try:
            traders[sym] = V4LiveTrader.from_config(str(cfg_path), coin=coin)
        except Exception as exc:
            config_load_errors.append(f"{sym}:{type(exc).__name__}:{exc}")
            continue
        try:
            df = load_data(coin)
            rows = _rows_from_df(df)
            series_by_symbol[sym] = rows
        except Exception as exc:
            data_load_skips.append(f"{sym}:{type(exc).__name__}:{exc}")

    regime_overlay_requested = bool(enable_regime_overlay_enforce)
    regime_ref = str(regime_ref_symbol or os.environ.get("V5_REGIME_REF_SYMBOL", "BTCUSDT") or "BTCUSDT").strip().upper()
    regime_ctx: RegimeBarSeriesOverlay | None = None
    regime_conservative_bars_in_window = 0
    if regime_overlay_requested:
        ref_coin = _coin_from_symbol(regime_ref)
        try:
            ref_df = load_data(ref_coin)
            ref_rows_sorted = _rows_from_df(ref_df)
            ind_ref = precompute(ref_df)
            c_arr = np.asarray(ind_ref["c"], dtype=np.float64)
            o_arr = np.asarray(ind_ref["omega"], dtype=np.float64)
            ts_arr = np.asarray(
                [int(float(r.get("timestamp", 0) or 0)) for r in ref_rows_sorted],
                dtype=np.int64,
            )
            m = int(min(len(ts_arr), len(c_arr), len(o_arr)))
            if m < 8:
                data_load_skips.append(f"{regime_ref}:regime_overlay:insufficient_bars({m})")
            else:
                rp = regime_trace_env_params()
                regime_ctx = RegimeBarSeriesOverlay(
                    ts_arr[:m],
                    c_arr[:m],
                    o_arr[:m],
                    short_n=int(rp["short_n"]),
                    long_n=int(rp["long_n"]),
                    vol_ratio_trigger=float(rp["vol_ratio_trigger"]),
                    omega_disp_trigger=float(rp["omega_disp_trigger"]),
                )
        except Exception as exc:
            regime_ctx = None
            data_load_skips.append(f"{regime_ref}:regime_overlay:{type(exc).__name__}:{exc}")

    timeline = sorted(
        {
            int(float(r.get("timestamp", 0) or 0))
            for rows in series_by_symbol.values()
            for r in rows
            if start_ms - int(warmup_bars) * 180000 <= int(float(r.get("timestamp", 0) or 0)) < end_ms
        }
    )
    total_ts = len(timeline)
    row_index: dict[str, dict[int, dict[str, Any]]] = {
        sym: {int(float(r.get("timestamp", 0) or 0)): r for r in rows}
        for sym, rows in series_by_symbol.items()
    }

    reject_bucket_by_symbol: dict[str, Counter] = {s: Counter() for s in symbols}
    reject_raw_by_symbol: dict[str, Counter] = {s: Counter() for s in symbols}
    pending_orders: dict[str, dict[str, Any]] = {}
    last_close_by_symbol: dict[str, float] = {}
    portfolio_curve: list[dict[str, Any]] = []
    try:
        sample_minutes = float(os.environ.get("STRATEGY_CHAIN_PORTFOLIO_SAMPLE_MINUTES", "120") or 120)
    except Exception:
        sample_minutes = 120.0
    sample_interval_ms = int(max(0.0, sample_minutes) * 60_000.0)
    last_sample_ms = 0
    peak_equity_usd = float(wallet_balance_usd or 0.0)
    max_dd_usd = 0.0
    max_dd_pct = 0.0
    ending_equity_usd = float(wallet_balance_usd or 0.0)
    ending_unrealized_usd = 0.0
    max_gross_exposure_usd = 0.0
    max_net_exposure_usd = 0.0
    max_positions_open = 0

    def _cn_midnight_ms(ts_ms: int) -> int:
        dt_utc = datetime.fromtimestamp(float(ts_ms) / 1000.0, tz=timezone.utc)
        dt_cn = dt_utc + timedelta(hours=8)
        dt_cn_mid = datetime(dt_cn.year, dt_cn.month, dt_cn.day, tzinfo=timezone.utc)
        dt_mid_utc = dt_cn_mid - timedelta(hours=8)
        return int(dt_mid_utc.timestamp() * 1000)

    def _points_1h_from_3m(rows: list[dict[str, Any]]) -> list[MomentumPoint]:
        pts: list[MomentumPoint] = []
        step = 20
        for i in range(0, len(rows), step):
            r = rows[i]
            try:
                ts = int(float(r.get("timestamp", 0) or 0))
                c = float(r.get("close", 0.0) or 0.0)
            except Exception:
                continue
            if ts <= 0 or c <= 0:
                continue
            pts.append(MomentumPoint(ts_ms=ts, close=c))
        return pts

    points_1h_by_symbol: dict[str, list[MomentumPoint]] = {
        sym: _points_1h_from_3m(series_by_symbol.get(sym) or []) for sym in symbols
    }
    mom_cache: dict[int, dict[str, SymbolMomentum]] = {}
    last_mom_midnight_ms: int | None = None
    last_breadth_midnight_ms: int | None = None
    breadth_midnight_px: dict[str, float] = {}

    def _current_sizing_balance_usd() -> float:
        base = float(wallet_balance_usd or 0.0)
        if not wallet_rolling:
            return max(0.0, base)
        return max(0.0, base + float(realized_total or 0.0))

    def _resolve_strategy_sizing(evt: TradeEvent, entry_px: float, stop_loss: float) -> tuple[float, float, str]:
        strategy_qty = float(getattr(evt, "target_quantity", 0.0) or 0.0)
        strategy_notional = float(getattr(evt, "target_notional_usd", 0.0) or 0.0)
        strategy_risk_pct = float(getattr(evt, "position_risk_pct", 0.0) or 0.0)
        stop_distance = abs(float(entry_px or 0.0) - float(stop_loss or 0.0))
        if strategy_qty > 0.0:
            qty = float(strategy_qty)
            return qty, float(qty * entry_px), "strategy_quantity"
        if strategy_notional > 0.0 and entry_px > 0.0:
            notional = float(strategy_notional)
            return float(notional / entry_px), notional, "strategy_notional"
        if strategy_risk_pct > 0.0:
            balance_for_sizing = _current_sizing_balance_usd()
            if balance_for_sizing > 0.0 and stop_distance > 0.0 and entry_px > 0.0:
                risk_budget_usd = float(balance_for_sizing) * float(strategy_risk_pct)
                qty = float(risk_budget_usd / stop_distance)
                return qty, float(qty * entry_px), "strategy_risk_pct"
            return 0.0, 0.0, "BalanceUnavailableForStrategyRiskSizing"
        if not strict_live_parity:
            legacy_notional = float(max_notional_usd_per_trade or 0.0)
            if legacy_notional > 0.0 and entry_px > 0.0:
                return float(legacy_notional / entry_px), legacy_notional, "legacy_max_notional"
        return 0.0, 0.0, "MissingStrategySizingInstruction"

    for i, ts_ms in enumerate(timeline, start=1):
        if progress_cb is not None:
            progress_cb("simulate", i, total_ts)
        breadth_midnight_changed = False
        if int(ts_ms) >= int(start_ms):
            cur_midnight_ms = _cn_midnight_ms(int(ts_ms))
            if last_breadth_midnight_ms is None or int(cur_midnight_ms) != int(last_breadth_midnight_ms):
                last_breadth_midnight_ms = int(cur_midnight_ms)
                breadth_midnight_changed = True
            if last_mom_midnight_ms is None or int(cur_midnight_ms) != int(last_mom_midnight_ms):
                mm_syms = mom_cache.get(int(cur_midnight_ms))
                if mm_syms is None:
                    mm_syms = {}
                    for sym in symbols:
                        pts = points_1h_by_symbol.get(sym) or []
                        if not pts:
                            continue
                        start_need = int(cur_midnight_ms) - int(30 * 86400 * 1000)
                        pts0 = [p for p in pts if start_need <= int(p.ts_ms) < int(cur_midnight_ms)]
                        sm = compute_symbol_momentum(symbol=sym, points_1h=pts0, ref_midnight_ms=int(cur_midnight_ms))
                        if sm is not None:
                            mm_syms[sym] = sm
                    mom_cache[int(cur_midnight_ms)] = mm_syms
                MomentumManager.get_instance().update(ts=float(ts_ms) / 1000.0, ref_midnight_ms=int(cur_midnight_ms), symbols=mm_syms)
                last_mom_midnight_ms = int(cur_midnight_ms)
        regime_conservative_now = False
        if regime_ctx is not None:
            regime_conservative_now, _ = regime_ctx.eval_at(int(ts_ms))
        if int(ts_ms) >= int(start_ms) and regime_conservative_now:
            regime_conservative_bars_in_window += 1
        for sym in symbols:
            trader = traders.get(sym)
            row = (row_index.get(sym) or {}).get(ts_ms)
            if trader is None or row is None:
                continue
            bar = _bar_from_row(row)
            try:
                last_close_by_symbol[sym] = float(bar.close)
            except Exception:
                pass
            if enable_order_matching:
                po = pending_orders.get(sym)
                if po is not None:
                    price_req = float(po.get("entry_price", 0.0) or 0.0)
                    min_fill_ts = int(po.get("min_fill_ts_ms", 0) or 0)
                    expire_ts = int(po.get("expire_ts_ms", 0) or 0)
                    if int(ts_ms) >= int(min_fill_ts) and float(bar.low) <= price_req <= float(bar.high) and price_req > 0:
                        qty = float(po.get("quantity", 0.0) or 0.0)
                        lev = int(po.get("leverage", 0) or 0)
                        notional = float(po.get("notional", 0.0) or 0.0)
                        side_s = str(po.get("side", "") or "").upper()
                        tier = str(po.get("tier", "") or "").upper()
                        omega = float(po.get("omega", 0.0) or 0.0)
                        ssum = by_symbol.setdefault(sym, _empty_symbol_summary())
                        if enable_portfolio_gates:
                            ok_pg, pg_reason = portfolio_gate.can_open(sym, side_s, tier)
                            if not ok_pg:
                                rejected += 1
                                ssum["rejected_opens"] = int(ssum.get("rejected_opens", 0)) + 1
                                reason_counter[pg_reason] = int(reason_counter.get(pg_reason, 0)) + 1
                                portfolio_gate._bump(pg_reason)
                                pending_orders.pop(sym, None)
                                if emit_events:
                                    events.append(
                                        StrategyChainEvent(
                                            ts_ms=int(ts_ms),
                                            symbol=sym,
                                            event=str(po.get("event", "") or ""),
                                            action="rejected",
                                            side=side_s,
                                            tier=tier,
                                            omega=omega,
                                            entry_price=float(price_req),
                                            entry_price_requested=float(price_req),
                                            signal_ts_ms=int(po.get("signal_ts_ms", 0) or 0),
                                            fill_ts_ms=0,
                                            reason=str(pg_reason),
                                        )
                                    )
                                continue
                        trader.set_actual_leverage(float(lev))
                        trader.confirm_open_filled(entry_time=float(ts_ms / 1000.0), quantity=float(qty))
                        positions[sym] = {
                            "entry_price": float(price_req),
                            "qty": float(qty),
                            "side": str(side_s),
                            "entry_tier": str(tier),
                            "notional": float(notional),
                            "leverage": int(lev),
                            "signal_ts_ms": int(po.get("signal_ts_ms", 0) or 0),
                            "fill_ts_ms": int(ts_ms),
                            "trend_alignment": str(po.get("trend_alignment", "") or ""),
                            "bias_at_open": str(po.get("bias_at_open", "") or ""),
                            "open_factors": dict(po.get("open_factors") or {}),
                        }
                        if enable_portfolio_gates:
                            portfolio_gate.register_open(sym, side_s)
                        executed += 1
                        ssum["executed_opens"] = int(ssum.get("executed_opens", 0)) + 1
                        align = str(po.get("trend_alignment", "") or "")
                        if align == "trend_follow":
                            trend_follow_opens_total += 1
                            ssum["trend_follow_opens"] = int(ssum.get("trend_follow_opens", 0)) + 1
                        elif align == "countertrend":
                            countertrend_opens_total += 1
                            ssum["countertrend_opens"] = int(ssum.get("countertrend_opens", 0)) + 1
                        if emit_events:
                            events.append(
                                StrategyChainEvent(
                                    ts_ms=int(ts_ms),
                                    symbol=sym,
                                    event=str(po.get("event", "") or ""),
                                    action="filled",
                                    side=side_s,
                                    tier=tier,
                                    omega=omega,
                                    entry_price=float(price_req),
                                    entry_price_requested=float(price_req),
                                    signal_ts_ms=int(po.get("signal_ts_ms", 0) or 0),
                                    fill_ts_ms=int(ts_ms),
                                    trend_alignment=str(po.get("trend_alignment", "") or ""),
                                    bias_at_open=str(po.get("bias_at_open", "") or ""),
                                    signal_bias=str((po.get("open_factors") or {}).get("signal_bias", "") or ""),
                                    trend_bias_lab=str((po.get("open_factors") or {}).get("trend_bias_lab", "") or ""),
                                    trend_alignment_lab=str((po.get("open_factors") or {}).get("trend_alignment_lab", "") or ""),
                                    open_v_ratio=coerce_float((po.get("open_factors") or {}).get("open_v_ratio", 0.0), 0.0),
                                    open_k_ratio=coerce_float((po.get("open_factors") or {}).get("open_k_ratio", 0.0), 0.0),
                                    open_e_ratio=coerce_float((po.get("open_factors") or {}).get("open_e_ratio", 0.0), 0.0),
                                    open_vol_ratio=coerce_float((po.get("open_factors") or {}).get("open_vol_ratio", 0.0), 0.0),
                                    open_kappa_mom5=coerce_float((po.get("open_factors") or {}).get("open_kappa_mom5", 0.0), 0.0),
                                    open_atr=coerce_float((po.get("open_factors") or {}).get("open_atr", 0.0), 0.0),
                                    open_adx=coerce_float((po.get("open_factors") or {}).get("open_adx", 0.0), 0.0),
                                    open_pdi=coerce_float((po.get("open_factors") or {}).get("open_pdi", 0.0), 0.0),
                                    open_mdi=coerce_float((po.get("open_factors") or {}).get("open_mdi", 0.0), 0.0),
                                    open_ema50=coerce_float((po.get("open_factors") or {}).get("open_ema50", 0.0), 0.0),
                                    open_ema200=coerce_float((po.get("open_factors") or {}).get("open_ema200", 0.0), 0.0),
                                    open_ema200_slope_pct=coerce_float((po.get("open_factors") or {}).get("open_ema200_slope_pct", 0.0), 0.0),
                                    open_h_max_4h=coerce_float((po.get("open_factors") or {}).get("open_h_max_4h", 0.0), 0.0),
                                    open_l_min_4h=coerce_float((po.get("open_factors") or {}).get("open_l_min_4h", 0.0), 0.0),
                                    open_is_event=bool((po.get("open_factors") or {}).get("open_is_event", False)),
                                    open_vpe_decision=str((po.get("open_factors") or {}).get("open_vpe_decision", "") or ""),
                                    notional=float(notional),
                                    leverage=int(lev),
                                    quantity=float(qty),
                                )
                            )
                        pending_orders.pop(sym, None)
                        order_filled += 1
                    elif expire_ts > 0 and int(ts_ms) >= int(expire_ts):
                        ssum = by_symbol.setdefault(sym, _empty_symbol_summary())
                        rejected += 1
                        ssum["rejected_opens"] = int(ssum.get("rejected_opens", 0)) + 1
                        reason_counter["OrderNotFilled"] = int(reason_counter.get("OrderNotFilled", 0)) + 1
                        if emit_events:
                            events.append(
                                StrategyChainEvent(
                                    ts_ms=int(ts_ms),
                                    symbol=sym,
                                    event=str(po.get("event", "") or ""),
                                    action="canceled",
                                    side=str(po.get("side", "") or ""),
                                    tier=str(po.get("tier", "") or ""),
                                    omega=float(po.get("omega", 0.0) or 0.0),
                                    entry_price=float(po.get("entry_price", 0.0) or 0.0),
                                    entry_price_requested=float(po.get("entry_price", 0.0) or 0.0),
                                    signal_ts_ms=int(po.get("signal_ts_ms", 0) or 0),
                                    fill_ts_ms=0,
                                    trend_alignment=str(po.get("trend_alignment", "") or ""),
                                    bias_at_open=str(po.get("bias_at_open", "") or ""),
                                    trend_bias_lab=str((po.get("open_factors") or {}).get("trend_bias_lab", "") or ""),
                                    trend_alignment_lab=str((po.get("open_factors") or {}).get("trend_alignment_lab", "") or ""),
                                    reason="OrderNotFilled",
                                    notional=float(po.get("notional", 0.0) or 0.0),
                                    leverage=int(po.get("leverage", 0) or 0),
                                    quantity=float(po.get("quantity", 0.0) or 0.0),
                                )
                            )
                        trader.abort_open()
                        pending_orders.pop(sym, None)
                        order_canceled += 1
            try:
                evts = trader.on_bar(bar) or []
            except Exception as exc:
                reason = f"TraderError:{type(exc).__name__}"
                reason_counter[reason] = int(reason_counter.get(reason, 0)) + 1
                continue

            if ts_ms < start_ms:
                for e in evts:
                    ev_name = str(getattr(getattr(e, "event", ""), "value", getattr(e, "event", "")) or "")
                    if ev_name in {EventType.OPEN_LONG.value, EventType.OPEN_SHORT.value}:
                        trader.abort_open()
                continue

            for e in evts:
                ev_name = str(getattr(getattr(e, "event", ""), "value", getattr(e, "event", "")) or "")
                side_obj = getattr(e, "side", None)
                side_s = str(getattr(side_obj, "value", side_obj) or "").upper()
                tier = str(getattr(trader, "signal_tier", "") or "").upper()
                omega = float(getattr(trader, "_cur_omega", 0.0) or 0.0)
                ssum = by_symbol.setdefault(sym, _empty_symbol_summary())

                if ev_name in {EventType.OPEN_LONG.value, EventType.OPEN_SHORT.value}:
                    if sym == "BTCUSDT":
                        rejected += 1
                        ssum["rejected_opens"] = int(ssum.get("rejected_opens", 0)) + 1
                        reason_counter["BTC_MASTER_ONLY"] = int(reason_counter.get("BTC_MASTER_ONLY", 0)) + 1
                        trader.abort_open()
                        continue
                    if regime_ctx is not None and regime_conservative_now:
                        rejected += 1
                        ssum["rejected_opens"] = int(ssum.get("rejected_opens", 0)) + 1
                        reason_counter["RegimeOverlay"] = int(reason_counter.get("RegimeOverlay", 0)) + 1
                        try:
                            trader._last_open_block_reason = "RegimeOverlay:CONSERVATIVE"
                        except Exception:
                            setattr(trader, "_last_open_block_reason", "RegimeOverlay:CONSERVATIVE")
                        trader.abort_open()
                        continue
                    if open_allow_symbols is not None and sym != "BTCUSDT" and sym not in open_allow_symbols:
                        rejected += 1
                        ssum["rejected_opens"] = int(ssum.get("rejected_opens", 0)) + 1
                        reason_counter["OpenAllowlist"] = int(reason_counter.get("OpenAllowlist", 0)) + 1
                        try:
                            trader._last_open_block_reason = f"OpenAllowlist_Block_{sym}"
                        except Exception:
                            setattr(trader, "_last_open_block_reason", f"OpenAllowlist_Block_{sym}")
                        trader.abort_open()
                        continue
                    if enable_portfolio_gates:
                        ok_pg, pg_reason = portfolio_gate.can_open(sym, side_s, tier)
                        if not ok_pg:
                            rejected += 1
                            ssum["rejected_opens"] = int(ssum.get("rejected_opens", 0)) + 1
                            reason_counter[pg_reason] = int(reason_counter.get(pg_reason, 0)) + 1
                            portfolio_gate._bump(pg_reason)
                            try:
                                trader._last_open_block_reason = pg_reason
                            except Exception:
                                setattr(trader, "_last_open_block_reason", pg_reason)
                            trader.abort_open()
                            continue
                    tier_counter[tier if tier in tier_counter else ""] = int(tier_counter.get(tier if tier in tier_counter else "", 0)) + 1
                    entry_px = float(getattr(e, "entry_price", 0.0) or 0.0)
                    stop_loss = float(getattr(e, "stop_loss", 0.0) or 0.0)
                    qty, notional, sizing_mode = _resolve_strategy_sizing(e, entry_px, stop_loss)
                    # Apply gray release scale
                    if gray_release_scale < 1.0:
                        qty *= gray_release_scale
                        notional *= gray_release_scale
                        sizing_mode = f"{sizing_mode}_gray_{gray_release_scale:.0%}"
                    open_factors = collect_open_factors(trader, side_s, tier, omega, entry_px, ts_ms)
                    symbol_bias = str(open_factors.get("signal_bias", "") or "")
                    trend_alignment = str(open_factors.get("trend_alignment", "") or "")
                    _bm = BreadthManager.get_instance()
                    _mm = MomentumManager.get_instance()
                    _bm_snap = _bm.snapshot()
                    _mom_sym = _mm.get_symbol(sym)

                    # Market Direction Guard: BTC + 广度判断大盘方向
                    _btc_data = (series_by_symbol.get("BTCUSDT") or [{}])[-1] if series_by_symbol else {}
                    _btc_e50 = 0.0
                    _btc_e200 = 0.0
                    for _t in (traders or {}).values():
                        if str(getattr(_t, "coin", "")).upper() in ("BTC", "BTCUSDT"):
                            _btc_e50 = float(getattr(_t, "_ema_50", 0.0) or 0.0)
                            _btc_e200 = float(getattr(_t, "_ema_200", 0.0) or 0.0)
                            break
                    _md = classify_market_direction(
                        btc_ema50=_btc_e50,
                        btc_ema200=_btc_e200,
                        breadth_up_ratio=float(getattr(_bm_snap, "up_ratio", 0.0) or 0.0),
                    )
                    _omega_mult = get_omega_mult(_md, side_s)
                    open_factors["market_direction"] = _md.btc_direction
                    open_factors["breadth_mode_calculated"] = _md.breadth_mode
                    open_factors["countertrend_omega_mult"] = _omega_mult
                    open_factors["is_strong_trend"] = _md.is_strong_trend
                    # 强趋势时：逆势门槛提高，顺势门槛降低
                    if _omega_mult != 1.0:
                        omega = omega * _omega_mult
                        open_factors["open_omega"] = omega
                        open_factors["omega_escalated"] = _omega_mult > 1.0
                        open_factors["omega_reduced"] = _omega_mult < 1.0

                    _rg = classify_regime(
                        adx=coerce_float(open_factors.get("open_adx", 0.0), 0.0),
                        k_ratio=coerce_float(open_factors.get("open_k_ratio", 0.0), 0.0),
                        e_ratio=coerce_float(open_factors.get("open_e_ratio", 0.0), 0.0),
                        ema50=coerce_float(open_factors.get("open_ema50", 0.0), 0.0),
                        ema200=coerce_float(open_factors.get("open_ema200", 0.0), 0.0),
                        ema200_slope_pct=coerce_float(open_factors.get("open_ema200_slope_pct", 0.0), 0.0),
                        symbol_bias=symbol_bias,
                        breadth_mode=str(getattr(_bm_snap, "mode", "") or ""),
                        breadth_up_ratio=float(getattr(_bm_snap, "up_ratio", 0.0) or 0.0),
                        momentum_dir=str(getattr(_mom_sym, "dir", "") or ""),
                        momentum_score=float(getattr(_mom_sym, "score", 0.0) or 0.0),
                    )
                    open_factors["regime"] = _rg.regime
                    open_factors["regime_trend_score"] = _rg.trend_score
                    open_factors["regime_chop_score"] = _rg.chop_score
                    open_factors["regime_breadth_mode"] = _rg.breadth_mode
                    open_factors["regime_momentum_dir"] = _rg.momentum_dir
                    if enable_trend_regime_gate:
                        _rg_blocked, _rg_reason = should_block_countertrend(
                            regime=_rg, side=side_s, trend_alignment=trend_alignment,
                        )
                        if _rg_blocked:
                            rejected += 1
                            ssum["rejected_opens"] = int(ssum.get("rejected_opens", 0)) + 1
                            reason_counter["TrendRegimeGate"] = int(reason_counter.get("TrendRegimeGate", 0)) + 1
                            try:
                                trader._last_open_block_reason = _rg_reason
                            except Exception:
                                setattr(trader, "_last_open_block_reason", _rg_reason)
                            trader.abort_open()
                            continue
                    # SPES v3.2 Market Regime Router
                    _mr = classify_market_regime(
                        ema50=coerce_float(open_factors.get("open_ema50", 0.0), 0.0),
                        ema200=coerce_float(open_factors.get("open_ema200", 0.0), 0.0),
                        atr=coerce_float(open_factors.get("open_atr", 0.0), 0.0),
                        adx=coerce_float(open_factors.get("open_adx", 0.0), 0.0),
                        symbol_bias=symbol_bias,
                    )
                    open_factors["market_regime"] = _mr.regime
                    open_factors["market_regime_trend_strength"] = _mr.trend_strength
                    open_factors["market_regime_direction"] = _mr.direction
                    _mr_policy = get_regime_policy(_mr.regime)
                    open_factors["market_regime_policy"] = _mr_policy
                    _mr_blocked, _mr_reason = should_block_entry(
                        regime=_mr, side=side_s, trend_alignment=trend_alignment,
                    )
                    if _mr_blocked:
                        rejected += 1
                        ssum["rejected_opens"] = int(ssum.get("rejected_opens", 0)) + 1
                        reason_counter["MarketRegimeRouter"] = int(reason_counter.get("MarketRegimeRouter", 0)) + 1
                        try:
                            trader._last_open_block_reason = _mr_reason
                        except Exception:
                            setattr(trader, "_last_open_block_reason", _mr_reason)
                        trader.abort_open()
                        continue
                    # SPES v5 Dual Engine: Trend Breakout + Signal Arbiter
                    _breakout_signal = None
                    if _mr.regime in ("STRONG_UPTREND", "STRONG_DOWNTREND"):
                        _breakout_signal = generate_breakout_signal(
                            regime=_mr.regime,
                            price=entry_px,
                            ema50=coerce_float(open_factors.get("open_ema50", 0.0), 0.0),
                            ema200=coerce_float(open_factors.get("open_ema200", 0.0), 0.0),
                            atr=coerce_float(open_factors.get("open_atr", 0.0), 0.0),
                            adx=coerce_float(open_factors.get("open_adx", 0.0), 0.0),
                            momentum_score=float(getattr(_mom_sym, "score", 0.0) or 0.0) if _mom_sym else 0.0,
                            momentum_dir=str(getattr(_mom_sym, "dir", "") or "") if _mom_sym else "",
                            volume_ratio=coerce_float(open_factors.get("open_v_ratio", 0.0), 0.0),
                            h_max_4h=coerce_float(open_factors.get("open_h_max_4h", 0.0), 0.0),
                            l_min_4h=coerce_float(open_factors.get("open_l_min_4h", 0.0), 0.0),
                            trend_strength=_mr.trend_strength,
                            symbol_bias=symbol_bias,
                        )
                    _arbitrated = arbitrate(
                        regime=_mr.regime,
                        reversion_side=side_s,
                        breakout_side=_breakout_signal.side if _breakout_signal else "",
                    )
                    open_factors["signal_type"] = _arbitrated.signal_type
                    open_factors["arbitrated_regime"] = _arbitrated.regime
                    if _arbitrated.signal_type == "NONE" and _mr.regime in ("STRONG_UPTREND", "STRONG_DOWNTREND"):
                        rejected += 1
                        ssum["rejected_opens"] = int(ssum.get("rejected_opens", 0)) + 1
                        reason_counter["DualEngine_NoBreakout"] = int(reason_counter.get("DualEngine_NoBreakout", 0)) + 1
                        try:
                            trader._last_open_block_reason = _arbitrated.reason
                        except Exception:
                            setattr(trader, "_last_open_block_reason", _arbitrated.reason)
                        trader.abort_open()
                        continue
                    # SPES v2 Field Policy
                    if enable_field_policy:
                        _fp = evaluate_field_policy(
                            side=side_s,
                            regime_score=coerce_float(open_factors.get("open_regime_score", 0.0), 0.0),
                            regime_velocity=coerce_float(open_factors.get("open_regime_velocity", 0.0), 0.0),
                            regime_acceleration=coerce_float(open_factors.get("open_regime_acceleration", 0.0), 0.0),
                            omega=omega,
                            omega_low=float(getattr(trader, "omega_low", 0.5) or 0.5),
                            trend_alignment=trend_alignment,
                        )
                        open_factors["field_policy_action"] = _fp.action
                        open_factors["field_policy_state"] = _fp.regime_state
                        open_factors["field_policy_mult"] = _fp.position_mult
                        if _fp.action == "BLOCK":
                            rejected += 1
                            ssum["rejected_opens"] = int(ssum.get("rejected_opens", 0)) + 1
                            reason_counter["FieldPolicy"] = int(reason_counter.get("FieldPolicy", 0)) + 1
                            try:
                                trader._last_open_block_reason = _fp.reason
                            except Exception:
                                setattr(trader, "_last_open_block_reason", _fp.reason)
                            trader.abort_open()
                            continue
                    if str(tier) and str(tier).upper() not in set(str(allow_tiers or "SAB").upper()):
                        rejected += 1
                        ssum["rejected_opens"] = int(ssum.get("rejected_opens", 0)) + 1
                        reason_counter["TierGate"] = int(reason_counter.get("TierGate", 0)) + 1
                        trader.abort_open()
                        continue
                    if qty <= 0.0 or notional <= 0.0:
                        rejected += 1
                        ssum["rejected_opens"] = int(ssum.get("rejected_opens", 0)) + 1
                        reason_counter[sizing_mode] = int(reason_counter.get(sizing_mode, 0)) + 1
                        try:
                            trader._last_open_block_reason = str(sizing_mode)
                        except Exception:
                            setattr(trader, "_last_open_block_reason", str(sizing_mode))
                        trader.abort_open()
                        continue
                    if enable_order_matching:
                        ttl = max(1, int(order_ttl_bars or 0))
                        pending_orders[sym] = {
                            "event": ev_name,
                            "side": side_s,
                            "tier": tier,
                            "omega": float(omega),
                            "entry_price": float(entry_px),
                            "notional": float(notional),
                            "leverage": int(default_leverage),
                            "quantity": float(qty),
                            "signal_ts_ms": int(ts_ms),
                            "trend_alignment": str(trend_alignment),
                            "bias_at_open": str(symbol_bias),
                            "sizing_mode": str(sizing_mode),
                            "open_factors": dict(open_factors),
                            "min_fill_ts_ms": int(ts_ms + 180000),
                            "expire_ts_ms": int(ts_ms + ttl * 180000),
                        }
                        if emit_events:
                            events.append(
                                StrategyChainEvent(
                                    ts_ms=int(ts_ms),
                                    symbol=sym,
                                    event=ev_name,
                                    action="submitted",
                                    side=side_s,
                                    tier=tier,
                                    omega=omega,
                                    entry_price=float(entry_px),
                                    entry_price_requested=float(entry_px),
                                    signal_ts_ms=int(ts_ms),
                                    fill_ts_ms=0,
                                    trend_alignment=str(trend_alignment),
                                    bias_at_open=str(symbol_bias),
                                    signal_bias=str(open_factors.get("signal_bias", "") or ""),
                                    trend_bias_lab=str(open_factors.get("trend_bias_lab", "") or ""),
                                    trend_alignment_lab=str(open_factors.get("trend_alignment_lab", "") or ""),
                                    open_v_ratio=coerce_float(open_factors.get("open_v_ratio", 0.0), 0.0),
                                    open_k_ratio=coerce_float(open_factors.get("open_k_ratio", 0.0), 0.0),
                                    open_e_ratio=coerce_float(open_factors.get("open_e_ratio", 0.0), 0.0),
                                    open_vol_ratio=coerce_float(open_factors.get("open_vol_ratio", 0.0), 0.0),
                                    open_kappa_mom5=coerce_float(open_factors.get("open_kappa_mom5", 0.0), 0.0),
                                    open_atr=coerce_float(open_factors.get("open_atr", 0.0), 0.0),
                                    open_adx=coerce_float(open_factors.get("open_adx", 0.0), 0.0),
                                    open_pdi=coerce_float(open_factors.get("open_pdi", 0.0), 0.0),
                                    open_mdi=coerce_float(open_factors.get("open_mdi", 0.0), 0.0),
                                    open_ema50=coerce_float(open_factors.get("open_ema50", 0.0), 0.0),
                                    open_ema200=coerce_float(open_factors.get("open_ema200", 0.0), 0.0),
                                    open_ema200_slope_pct=coerce_float(open_factors.get("open_ema200_slope_pct", 0.0), 0.0),
                                    open_h_max_4h=coerce_float(open_factors.get("open_h_max_4h", 0.0), 0.0),
                                    open_l_min_4h=coerce_float(open_factors.get("open_l_min_4h", 0.0), 0.0),
                                    open_is_event=bool(open_factors.get("open_is_event", False)),
                                    open_vpe_decision=str(open_factors.get("open_vpe_decision", "") or ""),
                                    open_regime=str(open_factors.get("regime", "") or ""),
                                    open_regime_trend_score=coerce_float(open_factors.get("regime_trend_score", 0.0), 0.0),
                                    open_regime_chop_score=coerce_float(open_factors.get("regime_chop_score", 0.0), 0.0),
                                    open_regime_breadth_mode=str(open_factors.get("regime_breadth_mode", "") or ""),
                                    open_regime_momentum_dir=str(open_factors.get("regime_momentum_dir", "") or ""),
                                    open_regime_score=coerce_float(open_factors.get("open_regime_score", 0.0), 0.0),
                                    open_regime_velocity=coerce_float(open_factors.get("open_regime_velocity", 0.0), 0.0),
                                    open_regime_acceleration=coerce_float(open_factors.get("open_regime_acceleration", 0.0), 0.0),
                                    open_field_policy_action=str(open_factors.get("field_policy_action", "") or ""),
                                    open_field_policy_state=str(open_factors.get("field_policy_state", "") or ""),
                                    open_field_policy_mult=coerce_float(open_factors.get("field_policy_mult", 0.0), 0.0),
                                    notional=float(notional),
                                    leverage=int(default_leverage),
                                    quantity=float(qty),
                                    reason=str(sizing_mode),
                                )
                            )
                        order_submitted += 1
                    else:
                        trader.set_actual_leverage(float(default_leverage))
                        trader.confirm_open_filled(entry_time=float(ts_ms / 1000.0), quantity=float(qty))
                        positions[sym] = {
                            "entry_price": float(entry_px),
                            "qty": float(qty),
                            "side": str(side_s),
                            "entry_tier": str(tier),
                            "notional": float(notional),
                            "leverage": int(default_leverage),
                            "signal_ts_ms": int(ts_ms),
                            "fill_ts_ms": int(ts_ms),
                            "trend_alignment": str(trend_alignment),
                            "bias_at_open": str(symbol_bias),
                            "sizing_mode": str(sizing_mode),
                            "open_factors": dict(open_factors),
                        }
                        if enable_portfolio_gates:
                            portfolio_gate.register_open(sym, side_s)
                        executed += 1
                        ssum["executed_opens"] = int(ssum.get("executed_opens", 0)) + 1
                        if trend_alignment == "trend_follow":
                            trend_follow_opens_total += 1
                            ssum["trend_follow_opens"] = int(ssum.get("trend_follow_opens", 0)) + 1
                        elif trend_alignment == "countertrend":
                            countertrend_opens_total += 1
                            ssum["countertrend_opens"] = int(ssum.get("countertrend_opens", 0)) + 1
                        if emit_events:
                            events.append(
                                StrategyChainEvent(
                                    ts_ms=int(ts_ms),
                                    symbol=sym,
                                    event=ev_name,
                                    action="executed",
                                    side=side_s,
                                    tier=tier,
                                    omega=omega,
                                    entry_price=float(entry_px),
                                    entry_price_requested=float(entry_px),
                                    signal_ts_ms=int(ts_ms),
                                    fill_ts_ms=int(ts_ms),
                                    trend_alignment=str(trend_alignment),
                                    bias_at_open=str(symbol_bias),
                                    signal_bias=str(open_factors.get("signal_bias", "") or ""),
                                    trend_bias_lab=str(open_factors.get("trend_bias_lab", "") or ""),
                                    trend_alignment_lab=str(open_factors.get("trend_alignment_lab", "") or ""),
                                    open_v_ratio=coerce_float(open_factors.get("open_v_ratio", 0.0), 0.0),
                                    open_k_ratio=coerce_float(open_factors.get("open_k_ratio", 0.0), 0.0),
                                    open_e_ratio=coerce_float(open_factors.get("open_e_ratio", 0.0), 0.0),
                                    open_vol_ratio=coerce_float(open_factors.get("open_vol_ratio", 0.0), 0.0),
                                    open_kappa_mom5=coerce_float(open_factors.get("open_kappa_mom5", 0.0), 0.0),
                                    open_atr=coerce_float(open_factors.get("open_atr", 0.0), 0.0),
                                    open_adx=coerce_float(open_factors.get("open_adx", 0.0), 0.0),
                                    open_pdi=coerce_float(open_factors.get("open_pdi", 0.0), 0.0),
                                    open_mdi=coerce_float(open_factors.get("open_mdi", 0.0), 0.0),
                                    open_ema50=coerce_float(open_factors.get("open_ema50", 0.0), 0.0),
                                    open_ema200=coerce_float(open_factors.get("open_ema200", 0.0), 0.0),
                                    open_ema200_slope_pct=coerce_float(open_factors.get("open_ema200_slope_pct", 0.0), 0.0),
                                    open_h_max_4h=coerce_float(open_factors.get("open_h_max_4h", 0.0), 0.0),
                                    open_l_min_4h=coerce_float(open_factors.get("open_l_min_4h", 0.0), 0.0),
                                    open_is_event=bool(open_factors.get("open_is_event", False)),
                                    open_vpe_decision=str(open_factors.get("open_vpe_decision", "") or ""),
                                    open_regime=str(open_factors.get("regime", "") or ""),
                                    open_regime_trend_score=coerce_float(open_factors.get("regime_trend_score", 0.0), 0.0),
                                    open_regime_chop_score=coerce_float(open_factors.get("regime_chop_score", 0.0), 0.0),
                                    open_regime_breadth_mode=str(open_factors.get("regime_breadth_mode", "") or ""),
                                    open_regime_momentum_dir=str(open_factors.get("regime_momentum_dir", "") or ""),
                                    open_regime_score=coerce_float(open_factors.get("open_regime_score", 0.0), 0.0),
                                    open_regime_velocity=coerce_float(open_factors.get("open_regime_velocity", 0.0), 0.0),
                                    open_regime_acceleration=coerce_float(open_factors.get("open_regime_acceleration", 0.0), 0.0),
                                    open_field_policy_action=str(open_factors.get("field_policy_action", "") or ""),
                                    open_field_policy_state=str(open_factors.get("field_policy_state", "") or ""),
                                    open_field_policy_mult=coerce_float(open_factors.get("field_policy_mult", 0.0), 0.0),
                                    notional=float(notional),
                                    leverage=int(default_leverage),
                                    quantity=float(qty),
                                    reason=str(sizing_mode),
                                )
                            )
                    continue

                if ev_name.startswith("CLOSE_") or ev_name.startswith("REDUCE_"):
                    closes += 1
                    close_px = float(getattr(e, "close_price", 0.0) or getattr(e, "exit_price", 0.0) or row.get("close", 0.0) or 0.0)
                    ratio = float(getattr(e, "close_ratio", 1.0) or 1.0)
                    ratio_eff = max(0.0, min(1.0, ratio if ratio > 0 else 1.0))
                    pos = positions.get(sym) or {}
                    ep = float(pos.get("entry_price", 0.0) or 0.0)
                    qty0 = float(pos.get("qty", 0.0) or 0.0)
                    pside = str(pos.get("side", side_s) or "").upper()
                    dpx = (close_px - ep) if pside == "LONG" else (ep - close_px)
                    realized = float(dpx * qty0 * ratio_eff)
                    realized_total += realized
                    ssum["close_events"] = int(ssum.get("close_events", 0)) + 1
                    ssum["realized_pnl_usd"] = float(ssum.get("realized_pnl_usd", 0.0) or 0.0) + float(realized)
                    is_full_metrics_close = bool(ev_name.startswith("CLOSE_") and ratio_eff >= 0.999)
                    if is_full_metrics_close:
                        ssum["full_close_events"] = int(ssum.get("full_close_events", 0)) + 1
                    elif ev_name.startswith("CLOSE_"):
                        ssum["partial_close_events"] = int(ssum.get("partial_close_events", 0)) + 1
                    if is_full_metrics_close:
                        try:
                            pr = float(getattr(e, "pnl_r", 0.0) or 0.0)
                        except Exception:
                            pr = 0.0
                        prs_portfolio.append(pr)
                        prs_by_symbol.setdefault(sym, []).append(pr)
                        emit_pos = dict(pos)
                        positions.pop(sym, None)
                        if enable_portfolio_gates:
                            portfolio_gate.release(sym)
                        try:
                            trader.force_flatten()
                            trader.confirm_flatten_complete()
                        except Exception:
                            pass
                        if emit_events:
                            events.append(
                                StrategyChainEvent(
                                    ts_ms=ts_ms,
                                    symbol=sym,
                                    event=ev_name,
                                    action="executed",
                                    side=pside,
                                    tier=str(emit_pos.get("entry_tier", tier) or tier),
                                    omega=omega,
                                    entry_price=float(ep),
                                    close_price=float(close_px),
                                    realized_pnl_usd=float(realized),
                                    pnl_r=float(pr),
                                    signal_ts_ms=int(emit_pos.get("signal_ts_ms", 0) or 0),
                                    fill_ts_ms=int(emit_pos.get("fill_ts_ms", 0) or 0),
                                    reason=str(getattr(e, "reason", "") or ""),
                                    trend_alignment=str(emit_pos.get("trend_alignment", "") or ""),
                                    bias_at_open=str(emit_pos.get("bias_at_open", "") or ""),
                                    signal_bias=str((emit_pos.get("open_factors") or {}).get("signal_bias", "") or ""),
                                    trend_bias_lab=str((emit_pos.get("open_factors") or {}).get("trend_bias_lab", "") or ""),
                                    trend_alignment_lab=str((emit_pos.get("open_factors") or {}).get("trend_alignment_lab", "") or ""),
                                    open_v_ratio=coerce_float((emit_pos.get("open_factors") or {}).get("open_v_ratio", 0.0), 0.0),
                                    open_k_ratio=coerce_float((emit_pos.get("open_factors") or {}).get("open_k_ratio", 0.0), 0.0),
                                    open_e_ratio=coerce_float((emit_pos.get("open_factors") or {}).get("open_e_ratio", 0.0), 0.0),
                                    open_vol_ratio=coerce_float((emit_pos.get("open_factors") or {}).get("open_vol_ratio", 0.0), 0.0),
                                    open_kappa_mom5=coerce_float((emit_pos.get("open_factors") or {}).get("open_kappa_mom5", 0.0), 0.0),
                                    open_atr=coerce_float((emit_pos.get("open_factors") or {}).get("open_atr", 0.0), 0.0),
                                    open_adx=coerce_float((emit_pos.get("open_factors") or {}).get("open_adx", 0.0), 0.0),
                                    open_pdi=coerce_float((emit_pos.get("open_factors") or {}).get("open_pdi", 0.0), 0.0),
                                    open_mdi=coerce_float((emit_pos.get("open_factors") or {}).get("open_mdi", 0.0), 0.0),
                                    open_ema50=coerce_float((emit_pos.get("open_factors") or {}).get("open_ema50", 0.0), 0.0),
                                    open_ema200=coerce_float((emit_pos.get("open_factors") or {}).get("open_ema200", 0.0), 0.0),
                                    open_ema200_slope_pct=coerce_float((emit_pos.get("open_factors") or {}).get("open_ema200_slope_pct", 0.0), 0.0),
                                    open_h_max_4h=coerce_float((emit_pos.get("open_factors") or {}).get("open_h_max_4h", 0.0), 0.0),
                                    open_l_min_4h=coerce_float((emit_pos.get("open_factors") or {}).get("open_l_min_4h", 0.0), 0.0),
                                    open_is_event=bool((emit_pos.get("open_factors") or {}).get("open_is_event", False)),
                                    open_vpe_decision=str((emit_pos.get("open_factors") or {}).get("open_vpe_decision", "") or ""),
                                    notional=float(emit_pos.get("notional", 0.0) or 0.0),
                                    leverage=int(emit_pos.get("leverage", 0) or 0),
                                    quantity=float(qty0),
                                    close_ratio=float(ratio_eff),
                                )
                            )
                    else:
                        pos["qty"] = float(qty0) * (1.0 - ratio_eff)
                        n0 = float(pos.get("notional", 0.0) or 0.0)
                        pos["notional"] = float(n0) * (1.0 - ratio_eff)
                        positions[sym] = pos
                        if emit_events:
                            events.append(
                                StrategyChainEvent(
                                    ts_ms=ts_ms,
                                    symbol=sym,
                                    event=ev_name,
                                    action="executed",
                                    side=pside,
                                    tier=str(pos.get("entry_tier", tier) or tier),
                                    omega=omega,
                                    entry_price=float(ep),
                                    close_price=float(close_px),
                                    realized_pnl_usd=float(realized),
                                    signal_ts_ms=int(pos.get("signal_ts_ms", 0) or 0),
                                    fill_ts_ms=int(pos.get("fill_ts_ms", 0) or 0),
                                    reason=str(getattr(e, "reason", "") or ""),
                                    trend_alignment=str(pos.get("trend_alignment", "") or ""),
                                    bias_at_open=str(pos.get("bias_at_open", "") or ""),
                                    signal_bias=str((pos.get("open_factors") or {}).get("signal_bias", "") or ""),
                                    trend_bias_lab=str((pos.get("open_factors") or {}).get("trend_bias_lab", "") or ""),
                                    trend_alignment_lab=str((pos.get("open_factors") or {}).get("trend_alignment_lab", "") or ""),
                                    open_v_ratio=coerce_float((pos.get("open_factors") or {}).get("open_v_ratio", 0.0), 0.0),
                                    open_k_ratio=coerce_float((pos.get("open_factors") or {}).get("open_k_ratio", 0.0), 0.0),
                                    open_e_ratio=coerce_float((pos.get("open_factors") or {}).get("open_e_ratio", 0.0), 0.0),
                                    open_vol_ratio=coerce_float((pos.get("open_factors") or {}).get("open_vol_ratio", 0.0), 0.0),
                                    open_kappa_mom5=coerce_float((pos.get("open_factors") or {}).get("open_kappa_mom5", 0.0), 0.0),
                                    open_atr=coerce_float((pos.get("open_factors") or {}).get("open_atr", 0.0), 0.0),
                                    open_adx=coerce_float((pos.get("open_factors") or {}).get("open_adx", 0.0), 0.0),
                                    open_pdi=coerce_float((pos.get("open_factors") or {}).get("open_pdi", 0.0), 0.0),
                                    open_mdi=coerce_float((pos.get("open_factors") or {}).get("open_mdi", 0.0), 0.0),
                                    open_ema50=coerce_float((pos.get("open_factors") or {}).get("open_ema50", 0.0), 0.0),
                                    open_ema200=coerce_float((pos.get("open_factors") or {}).get("open_ema200", 0.0), 0.0),
                                    open_ema200_slope_pct=coerce_float((pos.get("open_factors") or {}).get("open_ema200_slope_pct", 0.0), 0.0),
                                    open_h_max_4h=coerce_float((pos.get("open_factors") or {}).get("open_h_max_4h", 0.0), 0.0),
                                    open_l_min_4h=coerce_float((pos.get("open_factors") or {}).get("open_l_min_4h", 0.0), 0.0),
                                    open_is_event=bool((pos.get("open_factors") or {}).get("open_is_event", False)),
                                    open_vpe_decision=str((pos.get("open_factors") or {}).get("open_vpe_decision", "") or ""),
                                    notional=float(pos.get("notional", 0.0) or 0.0),
                                    leverage=int(pos.get("leverage", 0) or 0),
                                    quantity=float(qty0),
                                    close_ratio=float(ratio_eff),
                                )
                            )

            if ts_ms >= start_ms and trader is not None:
                rr = str(getattr(trader, "_last_open_block_reason", "") or "").strip()
                b = _normalize_open_block_bucket(rr)
                if b:
                    reject_bucket_by_symbol[sym][b] += 1
                    reject_raw_by_symbol[sym][rr] += 1
                    reason_counter[b] = int(reason_counter.get(b, 0)) + 1

        if int(ts_ms) >= int(start_ms):
            if breadth_midnight_changed:
                breadth_midnight_px = {}
                for sym in symbols:
                    if sym == "BTCUSDT":
                        continue
                    px0 = last_close_by_symbol.get(sym)
                    if px0 is None:
                        continue
                    try:
                        px0f = float(px0)
                    except Exception:
                        continue
                    if px0f > 0:
                        breadth_midnight_px[sym] = px0f
            ch: dict[str, float] = {}
            for sym, px0f in breadth_midnight_px.items():
                px = last_close_by_symbol.get(sym)
                if px is None:
                    continue
                try:
                    pxf = float(px)
                except Exception:
                    continue
                if pxf <= 0 or px0f <= 0:
                    continue
                ch[sym] = (pxf / px0f - 1.0) * 100.0
            BreadthManager.get_instance().update(
                ts=float(ts_ms) / 1000.0,
                ref_midnight_ms=int(last_breadth_midnight_ms or 0),
                change_pct=ch,
            )

        if int(ts_ms) >= int(start_ms):
            unrealized = 0.0
            gross_exposure = 0.0
            net_exposure = 0.0
            n_open = int(len(positions))
            if n_open > max_positions_open:
                max_positions_open = n_open
            for sym, pos in (positions or {}).items():
                try:
                    px = float(last_close_by_symbol.get(sym, 0.0) or 0.0)
                    if px <= 0.0:
                        continue
                    ep = float(pos.get("entry_price", 0.0) or 0.0)
                    qty = float(pos.get("qty", 0.0) or 0.0)
                    side = str(pos.get("side", "") or "").upper()
                    notional = abs(px * qty)
                    gross_exposure += notional
                    if side == "LONG":
                        unrealized += (px - ep) * qty
                        net_exposure += notional
                    elif side == "SHORT":
                        unrealized += (ep - px) * qty
                        net_exposure -= notional
                except Exception:
                    continue
            if gross_exposure > max_gross_exposure_usd:
                max_gross_exposure_usd = gross_exposure
            if abs(net_exposure) > abs(max_net_exposure_usd):
                max_net_exposure_usd = net_exposure
            equity = float(wallet_balance_usd or 0.0) + float(realized_total or 0.0) + float(unrealized or 0.0)
            ending_equity_usd = equity
            ending_unrealized_usd = unrealized
            if equity > peak_equity_usd:
                peak_equity_usd = equity
            dd = float(peak_equity_usd - equity)
            if dd > max_dd_usd:
                max_dd_usd = dd
                max_dd_pct = (dd / peak_equity_usd * 100.0) if peak_equity_usd > 0 else 0.0
            if sample_interval_ms > 0 and (not portfolio_curve or int(ts_ms) - int(last_sample_ms) >= int(sample_interval_ms)):
                portfolio_curve.append(
                    {
                        "ts_ms": int(ts_ms),
                        "equity_usd": round(float(equity), 6),
                        "realized_usd": round(float(realized_total), 6),
                        "unrealized_usd": round(float(unrealized), 6),
                        "positions_open": int(n_open),
                        "gross_exposure_usd": round(float(gross_exposure), 6),
                        "net_exposure_usd": round(float(net_exposure), 6),
                    }
                )
                last_sample_ms = int(ts_ms)

    years_total = float(end_ms - start_ms) / 1000.0 / 86400.0 / 365.25 if end_ms > start_ms else 0.0
    try:
        starting_equity_usd = float(wallet_balance_usd or 0.0)
        total_return_pct = (ending_equity_usd / starting_equity_usd - 1.0) * 100.0 if starting_equity_usd > 0 else 0.0
        ann_return_pct = ((ending_equity_usd / starting_equity_usd) ** (1.0 / years_total) - 1.0) * 100.0 if years_total > 0 and starting_equity_usd > 0 and ending_equity_usd > 0 else 0.0
        r_over_dd = (total_return_pct / max_dd_pct) if max_dd_pct > 0 else 0.0
        portfolio_mtm = {
            "starting_equity_usd": float(starting_equity_usd),
            "ending_equity_usd": float(ending_equity_usd),
            "realized_pnl_usd_total": float(realized_total),
            "unrealized_pnl_usd_end": float(ending_unrealized_usd),
            "total_pnl_usd": float(ending_equity_usd - starting_equity_usd),
            "total_return_pct": float(total_return_pct),
            "ann_return_pct": float(ann_return_pct),
            "max_dd_usd": float(max_dd_usd),
            "max_dd_pct": float(max_dd_pct),
            "r_over_dd": float(r_over_dd),
            "max_gross_exposure_usd": float(max_gross_exposure_usd),
            "max_net_exposure_usd": float(max_net_exposure_usd),
            "max_positions_open": int(max_positions_open),
            "sample_minutes": float(sample_minutes),
            "samples": int(len(portfolio_curve)),
        }
    except Exception:
        portfolio_mtm = {"error": "portfolio_mtm_failed"}

    portfolio_open_blocks = Counter()
    for _sym, ctr in reject_bucket_by_symbol.items():
        portfolio_open_blocks.update(ctr)

    gate_penetration: dict[str, Any] = {
        "method": "post_on_bar_last_open_block_reason",
        "window": "live_only_ts_ms>=window_start",
        "excluded_noise": ["No_Edge_Trigger", ""],
        "interpretation": (
            "每根 K 线在 V4LiveTrader.on_bar 之后采样 _last_open_block_reason；"
            "表示「本 bar 末信号层给出的未开仓原因桶」，非成交 counterfactual。"
        ),
        "counterfactual_usd": {
            "saved_loss_usd": None,
            "missed_profit_usd": None,
            "net_effect_usd": None,
            "status": "requires_shadow_replay_per_gate",
        },
        "portfolio_open_block_by_bucket": dict(portfolio_open_blocks.most_common(50)),
        "by_symbol": {
            sym: {
                "open_block_bar_hits_by_bucket": dict(reject_bucket_by_symbol.get(sym, Counter()).most_common(40)),
                "open_block_bar_hits_total": int(sum(reject_bucket_by_symbol.get(sym, Counter()).values())),
                "top_raw_block_reasons": [
                    {"reason": k, "count": int(v)} for k, v in reject_raw_by_symbol.get(sym, Counter()).most_common(12)
                ],
                "close_breakdown": {
                    "close_events": int((by_symbol.get(sym) or {}).get("close_events", 0) or 0),
                    "full_closes": int((by_symbol.get(sym) or {}).get("full_close_events", 0) or 0),
                    "partial_closes": int((by_symbol.get(sym) or {}).get("partial_close_events", 0) or 0),
                    "roundtrips_in_metrics": int(len(prs_by_symbol.get(sym, []))),
                },
            }
            for sym in sorted(symbols)
        },
    }
    report = {
        "meta": {
            "replay_feed_dir": str(replay_feed_dir or ""),
            "window_start_utc": _fmt_utc_ms(start_ms),
            "window_end_utc": _fmt_utc_ms(end_ms),
            "warmup_bars": int(warmup_bars),
            "allow_tiers": str(allow_tiers),
            "enable_portfolio_gates": bool(enable_portfolio_gates),
            "portfolio_gate_rejects": dict(portfolio_gate.reject_counts),
            "max_concurrent_positions": int(portfolio_gate.max_total),
            "max_same_direction": int(portfolio_gate.max_same_direction),
            "daily_top_n": int(daily_top_n or 0),
            "enable_btc_master_gate": bool(enable_btc_master_gate),
            "enable_grm": bool(enable_grm),
            "wallet_balance_usd": float(wallet_balance_usd or 0.0),
            "default_leverage": int(default_leverage or 0),
            "max_notional_usd_per_trade": float(max_notional_usd_per_trade or 0.0),
            "signal_tier_s_omega": float(signal_tier_s_omega or 0.0),
            "signal_tier_a_omega": float(signal_tier_a_omega or 0.0),
            "strict_live_parity": bool(strict_live_parity),
            "enable_regime_overlay_enforce": bool(enable_regime_overlay_enforce),
            "regime_overlay_ready": bool(regime_ctx is not None),
            "regime_ref_symbol": str(regime_ref) if regime_overlay_requested else "",
            "state_dir": str(state_dir_path),
            "enforce_open_allowlist": bool(enforce_open_allowlist),
            "open_allowlist_count": int(len(open_allow_symbols or set())),
            "symbols_in_feed": sorted([s for s in symbols if s in series_by_symbol]),
            "symbols_configured": sorted(list(traders.keys())),
            "symbols_missing_config": sorted([s for s in symbols if s not in traders]),
            "data_load_skips": data_load_skips[:200],
            "data_select_skips": [],
            "config_load_errors": config_load_errors[:200],
        },
        "summary": {
            "executed_opens": int(executed),
            "trend_follow_opens": int(trend_follow_opens_total),
            "countertrend_opens": int(countertrend_opens_total),
            "rejected_opens": int(rejected),
            "close_events": int(closes),
            "realized_pnl_usd_total": float(realized_total),
            "tier_counts": dict(tier_counter),
            "top_reject_reasons": sorted(reason_counter.items(), key=lambda kv: kv[1], reverse=True)[:30],
            "open_block_bar_hits_portfolio_total": int(sum(portfolio_open_blocks.values())),
            "order_matching": {
                "enabled": bool(enable_order_matching),
                "order_submitted": int(order_submitted),
                "order_filled": int(order_filled),
                "order_canceled": int(order_canceled),
                "pending_left": int(len(pending_orders)),
                "ttl_bars": int(order_ttl_bars or 0),
            },
            "grm": {},
            "regime_overlay": {
                "requested": bool(regime_overlay_requested),
                "active": bool(regime_ctx is not None),
                "ref_symbol": str(regime_ref) if regime_overlay_requested else "",
                "bars_conservative_in_window": int(regime_conservative_bars_in_window),
            },
        },
        "gate_penetration": gate_penetration,
        "by_symbol": [
            {
                "symbol": sym,
                "executed_opens": int(v.get("executed_opens", 0) or 0),
                "trend_follow_opens": int(v.get("trend_follow_opens", 0) or 0),
                "countertrend_opens": int(v.get("countertrend_opens", 0) or 0),
                "rejected_opens": int(v.get("rejected_opens", 0) or 0),
                "close_events": int(v.get("close_events", 0) or 0),
                "full_close_events": int(v.get("full_close_events", 0) or 0),
                "partial_close_events": int(v.get("partial_close_events", 0) or 0),
                "realized_pnl_usd": float(v.get("realized_pnl_usd", 0.0) or 0.0),
                "open_block_bar_hits_total": int(
                    sum((reject_bucket_by_symbol.get(sym) or Counter()).values())
                ),
            }
            for sym, v in sorted(by_symbol.items(), key=lambda kv: kv[0])
        ],
        "metrics": {
            "portfolio": _to_gate_metrics(prs_portfolio, years_total, risk_pct=0.05),
            "portfolio_mtm": portfolio_mtm,
            "by_symbol": {
                sym: _to_gate_metrics(
                    prs,
                    years_total,
                    risk_pct=float(getattr(traders.get(sym), "risk_pct", 0.05) or 0.05) if traders.get(sym) is not None else 0.05,
                )
                for sym, prs in sorted(prs_by_symbol.items(), key=lambda kv: kv[0])
            },
            "n_close_events": int(len(prs_portfolio)),
            "span_days": round((end_ms - start_ms) / 1000.0 / 86400.0, 1) if end_ms > start_ms else 0.0,
        },
        "portfolio_curve": portfolio_curve,
        "events": [asdict(x) for x in events] if emit_events else [],
    }
    return report


def write_strategy_chain_report(report: dict[str, Any], out_path: str) -> str:
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(p.resolve())


__all__ = [
    "run_strategy_chain",
    "write_strategy_chain_report",
]
