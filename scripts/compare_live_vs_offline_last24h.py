import argparse
import json
import os
import sys
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import polars as pl


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_v5
from engine.backtest import bt_v4_entrybars_trace, bt_v4_trader_parity_trace, filter_signals_post_vpe, gen_edge_touch_signals, precompute, vpe_filter_signals
from engine.dynamic_universe import build_daily_top_n_universe, filter_signals_by_daily_universe
from engine.strategy_pack import read_strategy_pack
from engine.strategy_chain import run_strategy_chain


_state_dir_env = str(os.environ.get("V5_STATE_DIR", "") or "").strip()
STATE_DIR = Path(_state_dir_env) if _state_dir_env else (ROOT / "state_live")
STATE_PATH = STATE_DIR / "state.json"
STRATEGY_PACK_PATH = STATE_DIR / "strategy_pack.json"


def _with_run_env() -> dict[str, str | None]:
    prev: dict[str, str | None] = {}
    p = STATE_DIR / "run_env.json"
    if not p.exists():
        return prev
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return prev
    if not isinstance(raw, dict):
        return prev
    for k, v in raw.items():
        if not isinstance(k, str):
            continue
        if not (k.startswith("VPE_") or k.startswith("V5_") or k in {"BTC_MASTER_ONLY", "MAX_NOTIONAL_USD_PER_TRADE", "OPEN_ALLOW_TIERS"}):
            continue
        prev[k] = os.environ.get(k)
        os.environ[k] = str(v)
    return prev


def _restore_env(prev: dict[str, str | None]) -> None:
    for k, old in (prev or {}).items():
        if old is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = old


def _load_strategy_pack_from_state() -> Any | None:
    if not STRATEGY_PACK_PATH.exists():
        return None
    try:
        return read_strategy_pack(str(STRATEGY_PACK_PATH))
    except Exception:
        return None


@dataclass
class LiveAgg:
    symbol: str
    trades: int = 0
    wins: int = 0
    losses: int = 0
    pnl_usd: float = 0.0
    v5_trades: int = 0
    v5_wins: int = 0
    v5_losses: int = 0
    ex_trades: int = 0
    ex_wins: int = 0
    ex_losses: int = 0
    ex_pnl_usd: float = 0.0
    executed_signals: int = 0
    rejected_signals: int = 0
    filtered_signals: int = 0
    pending_signals: int = 0
    top_reject_reasons: list[tuple[str, int]] | None = None
    top_filter_reasons: list[tuple[str, int]] | None = None

    def win_rate(self) -> float:
        return (self.wins / self.trades) if self.trades > 0 else 0.0

    def v5_win_rate(self) -> float:
        return (self.v5_wins / self.v5_trades) if self.v5_trades > 0 else 0.0

    def ex_win_rate(self) -> float:
        return (self.ex_wins / self.ex_trades) if self.ex_trades > 0 else 0.0


@dataclass
class OfflineAgg:
    coin: str
    symbol: str
    trades: int = 0
    win_rate: float = 0.0
    pf: float = 0.0
    dd_pct: float = 0.0
    ann_pct: float = 0.0
    max_cl: int = 0


@dataclass
class OfflineTrade:
    coin: str
    symbol: str
    side: str
    signal_ts: int
    entry_ts: int
    exit_ts: int
    prs: float
    entry_price: float = 0.0
    exit_price: float = 0.0
    stop_loss: float = 0.0
    event: str = ""
    close_ratio: float = 1.0
    lifecycle_id: str = ""
    open_client_order_id: str = ""
    close_client_order_id: str = ""


def _load_state() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return {}
    raw = STATE_PATH.read_text(encoding="utf-8")
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # Live writer may append concurrently; keep first valid JSON object.
        try:
            obj, _ = json.JSONDecoder().raw_decode(raw.lstrip())
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
        raise


def _load_historical_compare_baseline(window_start_utc: str, window_end_utc: str) -> dict[str, Any] | None:
    base_dir = ROOT / "docs" / "baselines"
    if not base_dir.exists():
        return None
    best: dict[str, Any] | None = None
    best_score = -1
    for p in sorted(base_dir.glob("*_compare.json")):
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        if str(obj.get("window_start_utc") or "").strip() != str(window_start_utc or "").strip():
            continue
        if str(obj.get("window_end_utc") or "").strip() != str(window_end_utc or "").strip():
            continue
        summary = obj.get("summary") or {}
        score = 0
        try:
            score += int(summary.get("live_exchange_trades") or 0) * 1000
            score += int(summary.get("live_v5_trades") or 0) * 100
            score += int(summary.get("symbols") or 0)
        except Exception:
            pass
        if score > best_score:
            best = obj
            best_score = score
    return best


def _merge_live_from_baseline(current: dict[str, LiveAgg], baseline: dict[str, Any], symbols: list[str]) -> dict[str, LiveAgg]:
    out = dict(current or {})
    rows = list((baseline or {}).get("rows") or [])
    by_symbol: dict[str, dict[str, Any]] = {}
    for row in rows:
        sym = str((row or {}).get("symbol") or "").upper().strip()
        if sym:
            by_symbol[sym] = row or {}

    for sym in symbols:
        agg = out.get(sym) or LiveAgg(symbol=sym)
        row = by_symbol.get(str(sym).upper()) or {}
        live = row.get("live") or {}
        if not isinstance(live, dict):
            out[sym] = agg
            continue
        if int(getattr(agg, "ex_trades", 0) or 0) > 0 or int(getattr(agg, "v5_trades", 0) or 0) > 0:
            out[sym] = agg
            continue
        agg.trades = int(live.get("trades") or agg.trades or 0)
        agg.wins = int(live.get("wins") or agg.wins or 0)
        agg.losses = int(live.get("losses") or agg.losses or 0)
        agg.pnl_usd = float(live.get("pnl_usd") or agg.pnl_usd or 0.0)
        agg.v5_trades = int(live.get("v5_trades") or agg.v5_trades or 0)
        agg.v5_wins = int(round(float(agg.v5_trades) * (float(live.get("v5_wr") or 0.0) / 100.0))) if agg.v5_trades > 0 else agg.v5_wins
        agg.v5_losses = max(0, int(agg.v5_trades) - int(agg.v5_wins)) if agg.v5_trades > 0 else agg.v5_losses
        agg.ex_trades = int(live.get("exchange_trades") or agg.ex_trades or 0)
        agg.ex_wins = int(round(float(agg.ex_trades) * (float(live.get("exchange_wr") or 0.0) / 100.0))) if agg.ex_trades > 0 else agg.ex_wins
        agg.ex_losses = max(0, int(agg.ex_trades) - int(agg.ex_wins)) if agg.ex_trades > 0 else agg.ex_losses
        agg.ex_pnl_usd = float(live.get("exchange_pnl_usd") or agg.ex_pnl_usd or 0.0)
        agg.executed_signals = int(live.get("executed_signals") or agg.executed_signals or 0)
        agg.rejected_signals = int(live.get("rejected_signals") or agg.rejected_signals or 0)
        agg.filtered_signals = int(live.get("filtered_signals") or agg.filtered_signals or 0)
        agg.pending_signals = int(live.get("pending_signals") or agg.pending_signals or 0)
        agg.top_reject_reasons = list(live.get("top_reject_reasons") or agg.top_reject_reasons or [])
        agg.top_filter_reasons = list(live.get("top_filter_reasons") or agg.top_filter_reasons or [])
        out[sym] = agg
    return out


def _symbol_to_coin(sym: str) -> str:
    s = str(sym or "").upper().strip()
    if s.endswith("USDT"):
        s = s[: -len("USDT")]
    return s


def _coin_to_symbol(coin: str) -> str:
    c = str(coin or "").upper().strip()
    if c.endswith("USDT"):
        return c
    return f"{c}USDT"


def _norm_side(s: str) -> str:
    x = str(s or "").upper().strip()
    if x in {"BUY", "LONG"}:
        return "LONG"
    if x in {"SELL", "SHORT"}:
        return "SHORT"
    return x


def _make_client_order_id(kind: str, *, symbol: str, bar_ts_ms: int) -> str:
    """Build deterministic synthetic clientOrderId compatible with live prefix style."""
    k = str(kind or "").upper().strip()
    if k not in {"O", "C"}:
        k = "O"
    sym = str(symbol or "").upper().strip()
    ms = int(bar_ts_ms or 0)
    if sym.endswith("USDT"):
        sym = sym[: -len("USDT")]
    return f"V5{k}_{sym}_{ms}"


def _build_bar_ts_to_open_lifecycle(state: dict[str, Any]) -> dict[tuple[str, int], str]:
    """
    (SYMBOL, bar_ts_ms) -> open lifecycle id (same as live open_client_order_id / position_lifecycle_id),
    built from state.execution_events so offline replay on the same bar timestamps can strict-link.
    """
    out: dict[tuple[str, int], str] = {}
    events = list(state.get("execution_events") or [])
    try:
        events.sort(key=lambda e: float(e.get("ts") or 0.0))
    except Exception:
        pass
    for ev in events:
        sym = str(ev.get("symbol") or "").upper().strip()
        if not sym:
            continue
        try:
            bt = int(ev.get("bar_ts_ms") or 0)
        except (TypeError, ValueError):
            continue
        if bt <= 0:
            continue
        plc = str(ev.get("position_lifecycle_id") or "").strip() or str(ev.get("client_order_id") or "").strip()
        if not plc:
            continue
        evn = str(ev.get("event") or "")
        key = (sym, bt)
        if evn == "ORDER_FILLED":
            out[key] = plc
        elif evn == "INTENT_CREATED" and key not in out:
            out[key] = plc
        elif evn == "ORDER_SUBMITTED" and key not in out:
            out[key] = plc
    # Fallback source: completed exchange truth trades in state.trades.
    # This helps when execution_events is missing/trimmed.
    for tr in (state.get("trades") or []):
        sym = str(tr.get("symbol") or "").upper().strip()
        if not sym:
            continue
        st = str(tr.get("signal_type") or "").upper().strip()
        if st not in {"V5_HIST_SYNC", "V5_SYNC_TRADE_MATCH", "V5_SYNC_ORDER_MATCH"}:
            continue
        lid = (
            str(tr.get("open_client_order_id") or "").strip()
            or str(tr.get("position_lifecycle_id") or "").strip()
            or str(tr.get("client_order_id") or "").strip()
        )
        if not lid:
            continue
        try:
            opened_at = float(tr.get("opened_at") or 0.0)
        except (TypeError, ValueError):
            opened_at = 0.0
        if opened_at <= 0:
            continue
        open_ms = int(opened_at * 1000.0)
        if open_ms <= 0:
            continue
        # Keep earliest source by default; do not override event-derived key.
        out.setdefault((sym, open_ms), lid)
        # Also add bar-floor key to increase hit-rate against replay bar timestamps.
        bar_floor_ms = (open_ms // 180000) * 180000
        if bar_floor_ms > 0:
            out.setdefault((sym, bar_floor_ms), lid)
    return out


def _build_symbol_side_lifecycle_index(state: dict[str, Any]) -> dict[tuple[str, str], list[tuple[int, str]]]:
    """
    (SYMBOL, SIDE) -> sorted [(opened_at_ms, lifecycle_id)] from exchange truth trades.
    Used as a coarse fallback when replay entry timestamp drifts far from live.
    """
    out: dict[tuple[str, str], list[tuple[int, str]]] = {}
    for tr in (state.get("trades") or []):
        st = str(tr.get("signal_type") or "").upper().strip()
        if st not in {"V5_HIST_SYNC", "V5_SYNC_TRADE_MATCH", "V5_SYNC_ORDER_MATCH"}:
            continue
        sym = str(tr.get("symbol") or "").upper().strip()
        if not sym:
            continue
        side = _infer_exchange_trade_side(tr)
        lid = (
            str(tr.get("open_client_order_id") or "").strip()
            or str(tr.get("position_lifecycle_id") or "").strip()
            or str(tr.get("client_order_id") or "").strip()
        )
        if not lid:
            continue
        try:
            opened_ms = int(float(tr.get("opened_at") or 0.0) * 1000.0)
        except (TypeError, ValueError):
            opened_ms = 0
        if opened_ms <= 0:
            continue
        out.setdefault((sym, side), []).append((opened_ms, lid))
    for k in list(out.keys()):
        out[k].sort(key=lambda x: int(x[0]))
    return out


def _resolve_open_lifecycle(
    mapping: dict[tuple[str, int], str] | None,
    symbol: str,
    bar_ts_ms: int,
    fallback: str,
    *,
    side: str = "",
    symbol_side_index: dict[tuple[str, str], list[tuple[int, str]]] | None = None,
) -> str:
    m = mapping or {}
    sym = str(symbol or "").upper().strip()
    bt = int(bar_ts_ms or 0)
    if not sym or bt <= 0:
        return str(fallback or "")
    exact = str(m.get((sym, bt), "") or "").strip()
    if exact:
        return exact
    # Nearby fallback within +/- 1 bar to absorb tiny timestamp skew.
    for delta in (180000, -180000, 360000, -360000):
        v = str(m.get((sym, bt + delta), "") or "").strip()
        if v:
            return v
    # Coarse fallback by symbol+side nearest opened_at (tolerate up to 24h drift).
    sside = _norm_side(side)
    candidates = list((symbol_side_index or {}).get((sym, sside), []) or [])
    if candidates:
        best_lid = ""
        best_dt = None
        for ots, lid in candidates:
            dt = abs(int(ots) - bt)
            if best_dt is None or dt < best_dt:
                best_dt = dt
                best_lid = str(lid or "")
        if best_lid and best_dt is not None and best_dt <= 24 * 3600 * 1000:
            return best_lid
    return str(fallback or "")


def _exchange_strict_link_keys(t: dict[str, Any]) -> set[str]:
    """Strict parity keys: lifecycle + open/close client order ids + signal id."""
    out: set[str] = set()
    for raw in (
        t.get("signal_id"),
        t.get("signalId"),
        t.get("position_lifecycle_id"),
        t.get("positionLifecycleId"),
        t.get("open_client_order_id"),
        t.get("openClientOrderId"),
        t.get("close_client_order_id"),
        t.get("closeClientOrderId"),
        t.get("client_order_id"),
        t.get("clientOrderId"),
    ):
        v = str(raw or "").strip()
        if v:
            out.add(v)
    return out


def _infer_exchange_trade_side(t: dict[str, Any]) -> str:
    ps = str(t.get("position_side") or t.get("positionSide") or "").strip()
    if ps:
        return _norm_side(ps)

    st = str(t.get("signal_type") or t.get("signalType") or "").upper().strip()
    side_raw = str(t.get("side") or "").strip()
    if st in {"V5_HIST_SYNC", "V5_SYNC_TRADE_MATCH", "V5_SYNC_ORDER_MATCH"}:
        try:
            ep = float(t.get("entry_price") or t.get("open_fill_price") or 0.0)
            xp = float(t.get("exit_price") or t.get("close_fill_price") or 0.0)
            pr = float(t.get("pnl_r") or 0.0)
        except (TypeError, ValueError):
            return _norm_side(side_raw)
        if ep > 0 and xp > 0 and abs(xp - ep) > 1e-12 and abs(pr) > 1e-9:
            delta = xp - ep
            if (delta >= 0 and pr >= 0) or (delta <= 0 and pr <= 0):
                return "LONG"
            return "SHORT"

    return _norm_side(side_raw)


def _exchange_parity_bucket(signal_type: str) -> tuple[bool, str]:
    st = str(signal_type or "").upper().strip()
    if st == "V5_HIST_SYNC":
        return True, "exchange_truth:hist_sync"
    if st == "V5_SYNC_TRADE_MATCH":
        return False, "exchange_truth:sync_trade_match"
    if st == "V5_SYNC_ORDER_MATCH":
        return False, "exchange_truth:sync_order_match"
    if st == "V5_SYNC_PRICE_FALLBACK":
        return False, "exchange_truth:sync_price_fallback"
    if st:
        return False, f"exchange_truth:{st.lower()}"
    return False, "exchange_truth:(empty)"


def _is_strategy_comparable_trade(t: dict[str, Any]) -> bool:
    if bool(t.get("invalid_for_parity", False)):
        return False
    st = str(t.get("signal_type") or "").upper().strip()
    if st in {
        "V5_HIST_SYNC",
        "V5_SYNC_TRADE_MATCH",
        "V5_SYNC_ORDER_MATCH",
        "V5_SYNC_PRICE_FALLBACK",
        "V5_REVERSE",
        "V5_SYNC_ADOPT",
    }:
        return False
    return True


def _collect_live(state: dict[str, Any], *, window_start: float, window_end: float) -> dict[str, LiveAgg]:
    out: dict[str, LiveAgg] = {}

    def _get(sym: str) -> LiveAgg:
        s = str(sym).upper()
        if s not in out:
            out[s] = LiveAgg(symbol=s)
        return out[s]

    def _is_exchange_truth(signal_type: str) -> bool:
        st = str(signal_type or "").upper().strip()
        return st in {
            "V5_HIST_SYNC",
            "V5_SYNC_TRADE_MATCH",
            "V5_SYNC_ORDER_MATCH",
        }

    for t in (state.get("trades") or []):
        try:
            closed_at = float(t.get("closed_at") or 0.0)
        except (TypeError, ValueError):
            continue
        if not (window_start <= closed_at < window_end):
            continue
        sym = str(t.get("symbol") or "").upper()
        if not sym:
            continue
        a = _get(sym)
        a.trades += 1
        a.pnl_usd += float(t.get("pnl_usd") or 0.0)
        outcome = str(t.get("outcome") or "").lower()
        if outcome == "tp":
            a.wins += 1
        elif outcome == "sl":
            a.losses += 1
        if _is_strategy_comparable_trade(t):
            a.v5_trades += 1
            if outcome == "tp":
                a.v5_wins += 1
            elif outcome == "sl":
                a.v5_losses += 1
        if _is_exchange_truth(str(t.get("signal_type") or "")):
            a.ex_trades += 1
            a.ex_pnl_usd += float(t.get("pnl_usd") or 0.0)
            if outcome == "tp":
                a.ex_wins += 1
            elif outcome == "sl":
                a.ex_losses += 1

    rej_counter: dict[str, Counter] = {}
    filt_counter: dict[str, Counter] = {}

    for s in (state.get("signals") or []):
        try:
            ts = float(s.get("timestamp") or 0.0)
        except (TypeError, ValueError):
            continue
        if not (window_start <= ts < window_end):
            continue
        sym = str(s.get("symbol") or "").upper()
        if not sym:
            continue
        a = _get(sym)
        action = str(s.get("action") or "").lower()
        reason = str(s.get("reject_reason") or s.get("reason") or "").strip()
        if action == "executed":
            a.executed_signals += 1
        elif action == "rejected":
            a.rejected_signals += 1
            rej_counter.setdefault(sym, Counter())[(reason.split("|")[0].strip()[:80] or "(empty)")] += 1
        elif action == "filtered":
            a.filtered_signals += 1
            filt_counter.setdefault(sym, Counter())[(reason.split("|")[0].strip()[:80] or "(empty)")] += 1
        elif action == "pending":
            a.pending_signals += 1

    for sym, a in out.items():
        a.top_reject_reasons = (rej_counter.get(sym) or Counter()).most_common(8)
        a.top_filter_reasons = (filt_counter.get(sym) or Counter()).most_common(8)

    return out


def _collect_offline_bt(
    coins: list[str],
    *,
    start_ms: int,
    end_ms: int,
    emit_trades: bool,
    bar_open_lifecycle: dict[tuple[str, int], str] | None = None,
    symbol_side_lifecycle_index: dict[tuple[str, str], list[tuple[int, str]]] | None = None,
) -> tuple[dict[str, OfflineAgg], dict[str, list[OfflineTrade]]]:
    out: dict[str, OfflineAgg] = {}
    trades_by_coin: dict[str, list[OfflineTrade]] = {}
    top_n = int(os.environ.get("OFFLINE_DAILY_UNIVERSE_TOP_N", os.environ.get("V5_DAILY_UNIVERSE_TOP_N", "0")) or 0)
    selected_by_date: dict[str, set[str]] | None = None
    cache: dict[str, tuple[pl.DataFrame, dict]] = {}
    if top_n > 0 and len(coins) >= 2:
        warmup_days = int(float(os.environ.get("OFFLINE_WARMUP_DAYS", "14") or 14))
        warmup_ms = int(max(1, warmup_days) * 86400 * 1000)
        warmup_start_ms = int(start_ms) - warmup_ms
        coin_inputs: dict[str, dict] = {}
        for coin in coins:
            c = str(coin).upper().strip()
            if not c or c not in run_v5.COIN_MAP:
                continue
            df_all = run_v5.load_data(c).sort("timestamp")
            df = df_all.filter((pl.col("timestamp") >= int(warmup_start_ms)) & (pl.col("timestamp") < int(end_ms)))
            if len(df) < 500:
                continue
            ind = precompute(df)
            cache[c] = (df, ind)
            coin_inputs[c] = {
                "timestamps_ms": df["timestamp"].to_numpy().astype("int64"),
                "close": ind["c"],
                "h_max_4h": ind["h_max_4h"],
                "l_min_4h": ind["l_min_4h"],
                "vol_ratio": ind["vol_ratio"],
                "omega": ind["omega"],
                "atr": ind["atr"],
            }
        if coin_inputs:
            selected_by_date, _ = build_daily_top_n_universe(coin_inputs, int(top_n))

    for coin in coins:
        c = str(coin).upper().strip()
        if not c or c not in run_v5.COIN_MAP:
            continue

        cfg = run_v5.load_config(c)
        sig = cfg["signal"]
        ex = cfg.get("exit_rules") or cfg.get("exit") or {}
        cost_per_side = float(cfg["cost_model"]["total_per_side"])

        omega_low = float(sig["omega_range"][0])
        omega_high = float(sig["omega_range"][1])
        edge_thr = float(sig["edge_threshold"])
        use_kf = bool(sig["kappa_direction_filter"])
        use_af = bool(sig.get("adx_filter", False))
        adx_threshold = float(sig.get("adx_threshold", 25.0))
        vol_max = float(sig["volume_ratio_max"])

        atr_sl = float(ex.get("atr_sl_multiplier", ex.get("atr_sl")))
        atr_period = int(ex.get("atr_period", 60) or 60)
        trail = float(ex.get("trailing_step"))
        max_rr = float(ex.get("max_rr"))
        cooldown = int(ex.get("cooldown_bars"))
        confirm = int(ex.get("confirm_bars", 1) or 1)
        max_hold = int(ex.get("max_hold_bars"))

        warmup_days = int(float(os.environ.get("OFFLINE_WARMUP_DAYS", "14") or 14))
        warmup_ms = int(max(1, warmup_days) * 86400 * 1000)
        warmup_start_ms = int(start_ms) - warmup_ms

        df: pl.DataFrame
        ind: dict
        cached = cache.get(c)
        if cached is not None:
            df, ind = cached
        else:
            df_all = run_v5.load_data(c).sort("timestamp")
            df = df_all.filter((pl.col("timestamp") >= int(warmup_start_ms)) & (pl.col("timestamp") < int(end_ms)))
            if len(df) < 500:
                out[c] = OfflineAgg(coin=c, symbol=_coin_to_symbol(c))
                continue
            ind = precompute(df)
        if len(df) < 500:
            out[c] = OfflineAgg(coin=c, symbol=_coin_to_symbol(c))
            continue
        vpe_profile = cfg.get("vpe_profile") or {}
        offline_env = cfg.get("offline_env") or {}
        prev_env: dict[str, str | None] = {}
        for key, value in vpe_profile.items():
            prev_env[key] = os.environ.get(key)
            os.environ[key] = str(value)
        for key, value in offline_env.items():
            if key not in prev_env:
                prev_env[key] = os.environ.get(key)
            os.environ[key] = str(value)

        try:
            post_omega_mode = str(os.environ.get("VPE_POST_OMEGA_MODE", "range") or "range").strip().lower()
            post_omega_low_mult = float(os.environ.get("VPE_POST_OMEGA_LOW_MULT", "1.0") or 1.0)
            post_omega_high_mult = float(os.environ.get("VPE_POST_OMEGA_HIGH_MULT", "1.0") or 1.0)
            if post_omega_mode in {"range", "on", "full"}:
                post_omega_low = float(omega_low) * post_omega_low_mult
                post_omega_high = float(omega_high) * post_omega_high_mult
            elif post_omega_mode in {"low", "low_only", "lowonly"}:
                post_omega_low = float(omega_low) * post_omega_low_mult
                post_omega_high = 900.0
            else:
                post_omega_low = -1.0
                post_omega_high = 900.0

            post_vol_disable = str(os.environ.get("VPE_POST_VOL_DISABLE", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}
            post_vol_mult = float(os.environ.get("VPE_POST_VOL_MULT", "1.0") or 1.0)
            post_vol_override = os.environ.get("VPE_POST_VOL_MAX")
            if post_vol_disable:
                post_vol_max = 1e9
            elif post_vol_override is not None and str(post_vol_override).strip() != "":
                post_vol_max = float(post_vol_override)
            else:
                post_vol_max = float(vol_max) * float(post_vol_mult)

            sig_r, sig_s = gen_edge_touch_signals(ind["h_max_4h"], ind["l_min_4h"], ind["c"], edge_thr)
            sig_r, sig_s, _vpe_diag = vpe_filter_signals(
                ind["o"], ind["h"], ind["lo"], ind["c"], ind["v"], ind["regime_state"], sig_r, sig_s
            )
            sig_r, sig_s = filter_signals_post_vpe(
                sig_r,
                sig_s,
                ind["omega"],
                ind["is_event"],
                ind["vol_ratio"],
                ind["kappa_mom5"],
                ind["adx"],
                ind["pdi"],
                ind["mdi"],
                post_omega_low,
                post_omega_high,
                post_vol_max,
                use_kf,
                use_af,
                adx_threshold,
            )
        finally:
            for key, old_value in prev_env.items():
                if old_value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = old_value
        if selected_by_date is not None and int(top_n) > 0:
            ts_ms = df["timestamp"].to_numpy().astype("int64")
            sig_r, sig_s, _ = filter_signals_by_daily_universe(sig_r, sig_s, ts_ms, c, selected_by_date)

        entry_r = (sig_r + confirm).astype("int64")

        prs, sig_bars, entry_bars, exit_bars, sides = bt_v4_entrybars_trace(
            ind["h"],
            ind["lo"],
            ind["c"],
            ind["o"],
            sig_r.astype("int64"),
            entry_r,
            sig_s.astype("int64"),
            atr_sl,
            atr_period,
            trail,
            max_rr,
            cooldown,
            max_hold,
            cost_per_side,
        )

        if len(prs) == 0:
            out[c] = OfflineAgg(coin=c, symbol=_coin_to_symbol(c))
            continue

        ts = df["timestamp"].to_numpy().astype("int64")
        exit_ts = ts[exit_bars]
        mask = (exit_ts >= int(start_ms)) & (exit_ts < int(end_ms))
        prs_24h = prs[mask]

        if len(prs_24h) == 0:
            out[c] = OfflineAgg(coin=c, symbol=_coin_to_symbol(c))
            continue

        wins = int((prs_24h > 0).sum())
        losses = int((prs_24h < 0).sum())
        trades = int(len(prs_24h))
        wr = (wins / trades) if trades > 0 else 0.0
        pos_sum = float(prs_24h[prs_24h > 0].sum()) if wins > 0 else 0.0
        neg_sum = float(prs_24h[prs_24h < 0].sum()) if losses > 0 else 0.0
        pf = (pos_sum / abs(neg_sum)) if losses > 0 and abs(neg_sum) > 1e-12 else 0.0

        out[c] = OfflineAgg(
            coin=c,
            symbol=_coin_to_symbol(c),
            trades=trades,
            win_rate=wr,
            pf=pf,
            dd_pct=0.0,
            ann_pct=0.0,
            max_cl=0,
        )

        if emit_trades:
            sig_ts = ts[sig_bars]
            ent_ts = ts[entry_bars]
            ex_ts = exit_ts
            coin_trades: list[OfflineTrade] = []
            for i in range(len(prs)):
                if not (int(start_ms) <= int(ex_ts[i]) < int(end_ms)):
                    continue
                side = "SHORT" if int(sides[i]) > 0 else "LONG"
                _sym = _coin_to_symbol(c)
                _ent = int(ent_ts[i])
                _fallback = f"{_sym}:{side}:{_ent}"
                _lid = _resolve_open_lifecycle(
                    bar_open_lifecycle,
                    _sym,
                    _ent,
                    _fallback,
                    side=side,
                    symbol_side_index=symbol_side_lifecycle_index,
                )
                coin_trades.append(
                    OfflineTrade(
                        coin=c,
                        symbol=_sym,
                        side=side,
                        signal_ts=int(sig_ts[i]),
                        entry_ts=_ent,
                        exit_ts=int(ex_ts[i]),
                        prs=float(prs[i]),
                        lifecycle_id=_lid,
                    )
                )
            trades_by_coin[c] = coin_trades

    return out, trades_by_coin


def _collect_offline_v4(
    coins: list[str],
    *,
    start_ms: int,
    end_ms: int,
    emit_trades: bool,
    bar_open_lifecycle: dict[tuple[str, int], str] | None = None,
    symbol_side_lifecycle_index: dict[tuple[str, str], list[tuple[int, str]]] | None = None,
) -> tuple[dict[str, OfflineAgg], dict[str, list[OfflineTrade]]]:
    out: dict[str, OfflineAgg] = {}
    trades_by_coin: dict[str, list[OfflineTrade]] = {}

    warmup_days = int(float(os.environ.get("OFFLINE_WARMUP_DAYS", "14") or 14))
    warmup_ms = int(max(1, warmup_days) * 86400 * 1000)
    warmup_start_ms = int(start_ms) - warmup_ms

    prev_env = _with_run_env()
    try:
        for coin in coins:
            c = str(coin).upper().strip()
            if not c or c not in run_v5.COIN_MAP:
                continue

            cfg_file = ROOT / "config" / "strategies" / run_v5.COIN_MAP[c][0]
            df_all = run_v5.load_data(c).sort("timestamp")
            df = df_all.filter((pl.col("timestamp") >= int(warmup_start_ms)) & (pl.col("timestamp") < int(end_ms)))
            if len(df) < 500:
                out[c] = OfflineAgg(coin=c, symbol=_coin_to_symbol(c))
                continue

            ind = precompute(df)
            sig = run_v5.load_config(c)["signal"]
            edge_thr = float(sig["edge_threshold"])
            sig_r, sig_s = gen_edge_touch_signals(ind["h_max_4h"], ind["l_min_4h"], ind["c"], edge_thr)
            sig_r, sig_s, _vpe_diag = vpe_filter_signals(
                ind["o"], ind["h"], ind["lo"], ind["c"], ind["v"], ind["regime_state"], sig_r, sig_s
            )
            sig_r, sig_s = filter_signals_post_vpe(
                sig_r,
                sig_s,
                ind["omega"],
                ind["is_event"],
                ind["vol_ratio"],
                ind["kappa_mom5"],
                ind["adx"],
                ind["pdi"],
                ind["mdi"],
                -1.0,
                900.0,
                1e9,
                bool(sig["kappa_direction_filter"]),
                bool(sig.get("adx_filter", False)),
                float(sig.get("adx_threshold", 25.0)),
            )
            prs_np, trace_rows = bt_v4_trader_parity_trace(df, str(cfg_file), sig_r, sig_s, coin=c)
            trades: list[OfflineTrade] = []
            for tr in trace_rows:
                exit_ts = int(tr.get("exit_ts") or 0)
                if not (int(start_ms) <= exit_ts < int(end_ms)):
                    continue
                side = str(tr.get("side") or "").upper().strip()
                _sym = _coin_to_symbol(c)
                _ot = int(tr.get("entry_ts") or 0)
                open_coid = _make_client_order_id("O", symbol=_sym, bar_ts_ms=_ot)
                close_coid = _make_client_order_id("C", symbol=_sym, bar_ts_ms=exit_ts)
                _fallback = str(open_coid or "").strip() or f"{_sym}:{side}:{_ot}"
                _lid = _resolve_open_lifecycle(
                    bar_open_lifecycle,
                    _sym,
                    _ot,
                    _fallback,
                    side=side,
                    symbol_side_index=symbol_side_lifecycle_index,
                )
                trades.append(
                    OfflineTrade(
                        coin=c,
                        symbol=_sym,
                        side=side,
                        signal_ts=int(tr.get("signal_ts") or _ot),
                        entry_ts=_ot,
                        exit_ts=exit_ts,
                        prs=float(tr.get("pnl_r") or 0.0),
                        entry_price=float(tr.get("entry_price") or 0.0),
                        exit_price=float(tr.get("exit_price") or 0.0),
                        stop_loss=float(tr.get("stop_loss") or 0.0),
                        event=str(tr.get("event") or ""),
                        close_ratio=float(tr.get("close_ratio") or 1.0),
                        lifecycle_id=_lid,
                        open_client_order_id=str(open_coid),
                        close_client_order_id=str(close_coid),
                    )
                )

            if (not emit_trades) and len(trades) == 0 and len(prs_np) > 0:
                for pr in prs_np:
                    trades.append(
                        OfflineTrade(
                            coin=c,
                            symbol=_coin_to_symbol(c),
                            side="",
                            signal_ts=0,
                            entry_ts=0,
                            exit_ts=0,
                            prs=float(pr),
                        )
                    )

            if not trades:
                out[c] = OfflineAgg(coin=c, symbol=_coin_to_symbol(c))
                continue

            prs_24h = [float(t.prs) for t in trades]
            wins = int(sum(1 for pr in prs_24h if pr > 0))
            losses = int(sum(1 for pr in prs_24h if pr < 0))
            ntr = int(len(prs_24h))
            wr = (wins / ntr) if ntr > 0 else 0.0
            pos_sum = float(sum(pr for pr in prs_24h if pr > 0)) if wins > 0 else 0.0
            neg_sum = float(sum(pr for pr in prs_24h if pr < 0)) if losses > 0 else 0.0
            pf = (pos_sum / abs(neg_sum)) if losses > 0 and abs(neg_sum) > 1e-12 else 0.0

            out[c] = OfflineAgg(
                coin=c,
                symbol=_coin_to_symbol(c),
                trades=ntr,
                win_rate=wr,
                pf=pf,
                dd_pct=0.0,
                ann_pct=0.0,
                max_cl=0,
            )
            if emit_trades:
                trades_by_coin[c] = trades

        return out, trades_by_coin
    finally:
        _restore_env(prev_env)


def _collect_offline_exec(
    state: dict[str, Any],
    coins: list[str],
    *,
    start_ms: int,
    end_ms: int,
    emit_trades: bool,
) -> tuple[dict[str, OfflineAgg], dict[str, list[OfflineTrade]]]:
    """
    Rebuild offline trades from live execution truth records in state.trades.
    This is the strict baseline to validate parity linkage before strategy replay convergence.
    """
    out: dict[str, OfflineAgg] = {}
    trades_by_coin: dict[str, list[OfflineTrade]] = {}
    allowed = {str(c or "").upper().strip() for c in (coins or []) if str(c or "").strip()}
    ex_stypes = {"V5_HIST_SYNC", "V5_SYNC_TRADE_MATCH", "V5_SYNC_ORDER_MATCH"}

    for tr in (state.get("trades") or []):
        st = str(tr.get("signal_type") or "").upper().strip()
        if st not in ex_stypes:
            continue
        sym = str(tr.get("symbol") or "").upper().strip()
        coin = _symbol_to_coin(sym)
        if allowed and coin not in allowed:
            continue
        try:
            closed_ms = int(float(tr.get("closed_at") or 0.0) * 1000.0)
            opened_ms = int(float(tr.get("opened_at") or 0.0) * 1000.0)
        except (TypeError, ValueError):
            continue
        if not (int(start_ms) <= closed_ms < int(end_ms)):
            continue
        side = _infer_exchange_trade_side(tr)
        lid = (
            str(tr.get("open_client_order_id") or tr.get("openClientOrderId") or "").strip()
            or str(tr.get("position_lifecycle_id") or tr.get("positionLifecycleId") or "").strip()
            or str(tr.get("client_order_id") or tr.get("clientOrderId") or "").strip()
            or f"{sym}:{side}:{opened_ms}"
        )
        ot = OfflineTrade(
            coin=coin,
            symbol=sym,
            side=side,
            signal_ts=opened_ms,
            entry_ts=opened_ms,
            exit_ts=closed_ms,
            prs=float(tr.get("pnl_r") or 0.0),
            lifecycle_id=lid,
            open_client_order_id=str(tr.get("open_client_order_id") or tr.get("openClientOrderId") or "").strip(),
            close_client_order_id=str(tr.get("close_client_order_id") or tr.get("closeClientOrderId") or "").strip(),
        )
        trades_by_coin.setdefault(coin, []).append(ot)

    for coin in sorted(allowed):
        tlist = sorted(trades_by_coin.get(coin) or [], key=lambda x: int(x.exit_ts))
        if not tlist:
            out[coin] = OfflineAgg(coin=coin, symbol=_coin_to_symbol(coin))
            if emit_trades:
                trades_by_coin[coin] = []
            continue
        prs = [float(t.prs) for t in tlist]
        wins = int(sum(1 for p in prs if p > 0))
        losses = int(sum(1 for p in prs if p < 0))
        ntr = int(len(prs))
        wr = (wins / ntr) if ntr > 0 else 0.0
        pos_sum = float(sum(p for p in prs if p > 0)) if wins > 0 else 0.0
        neg_sum = float(sum(p for p in prs if p < 0)) if losses > 0 else 0.0
        pf = (pos_sum / abs(neg_sum)) if losses > 0 and abs(neg_sum) > 1e-12 else 0.0
        out[coin] = OfflineAgg(
            coin=coin,
            symbol=_coin_to_symbol(coin),
            trades=ntr,
            win_rate=wr,
            pf=pf,
            dd_pct=0.0,
            ann_pct=0.0,
            max_cl=0,
        )
        if emit_trades:
            trades_by_coin[coin] = tlist
    return out, trades_by_coin


def _collect_offline_strategy_chain(
    coins: list[str],
    *,
    start_ms: int,
    end_ms: int,
    emit_trades: bool,
    bar_open_lifecycle: dict[tuple[str, int], str] | None = None,
    symbol_side_lifecycle_index: dict[tuple[str, str], list[tuple[int, str]]] | None = None,
) -> tuple[dict[str, OfflineAgg], dict[str, list[OfflineTrade]]]:
    replay_feed = str(os.environ.get("REPLAY_FEED_PATH", "") or "").strip()
    if not replay_feed:
        return {}, {}

    strategy_pack = _load_strategy_pack_from_state()
    allow_tiers = str(
        getattr(strategy_pack, "allow_tiers", "")
        or os.environ.get("OPEN_ALLOW_TIERS", "SAB")
        or "SAB"
    ).strip()
    daily_top_n = int(os.environ.get("V5_DAILY_UNIVERSE_TOP_N", "0") or 0)
    enable_btc = bool(getattr(strategy_pack, "enable_btc_master_gate", None)) if strategy_pack is not None else (str(os.environ.get("V5_DISABLE_BTC_GATES", "0") or "0").strip().lower() not in {"1", "true", "yes", "y", "on"})
    enable_grm = bool(getattr(strategy_pack, "enable_grm", None)) if strategy_pack is not None else (str(os.environ.get("V5_DISABLE_GRM", "0") or "0").strip().lower() not in {"1", "true", "yes", "y", "on"})
    wallet_balance_usd = float(getattr(strategy_pack, "wallet_balance_usd", 0.0) or 0.0) if strategy_pack is not None else float(os.environ.get("WALLET_BALANCE_USD", "1000") or 1000.0)
    if wallet_balance_usd <= 0:
        wallet_balance_usd = float(os.environ.get("WALLET_BALANCE_USD", "1000") or 1000.0)
    default_leverage = int(getattr(strategy_pack, "default_leverage", 0) or 0) if strategy_pack is not None else int(os.environ.get("LEVERAGE", os.environ.get("DEFAULT_LEVERAGE", "60")) or 60)
    if default_leverage <= 0:
        default_leverage = int(os.environ.get("LEVERAGE", os.environ.get("DEFAULT_LEVERAGE", "60")) or 60)
    max_notional = float(getattr(strategy_pack, "max_notional_usd_per_trade", 0.0) or 0.0) if strategy_pack is not None else float(os.environ.get("MAX_NOTIONAL_USD_PER_TRADE", os.environ.get("MAX_NOTIONAL_USD", "0")) or 0.0)
    if max_notional <= 0:
        max_notional = float(os.environ.get("MAX_NOTIONAL_USD_PER_TRADE", os.environ.get("MAX_NOTIONAL_USD", "0")) or 0.0)
    s_thr = float(getattr(strategy_pack, "signal_tier_s_omega", 0.0) or 0.0) if strategy_pack is not None else float(os.environ.get("SIGNAL_TIER_S_OMEGA", "2.0") or 2.0)
    if s_thr <= 0:
        s_thr = float(os.environ.get("SIGNAL_TIER_S_OMEGA", "2.0") or 2.0)
    a_thr = float(getattr(strategy_pack, "signal_tier_a_omega", 0.0) or 0.0) if strategy_pack is not None else float(os.environ.get("SIGNAL_TIER_A_OMEGA", "1.0") or 1.0)
    if a_thr <= 0:
        a_thr = float(os.environ.get("SIGNAL_TIER_A_OMEGA", "1.0") or 1.0)
    warmup_bars = int(os.environ.get("STRATEGY_CHAIN_WARMUP_BARS", "240") or 240)

    symbols = sorted({_coin_to_symbol(c) for c in (coins or []) if str(c or "").strip()})
    report = run_strategy_chain(
        replay_feed_dir=replay_feed,
        window_start_utc=datetime.fromtimestamp(float(start_ms) / 1000.0, tz=timezone.utc).isoformat(),
        window_end_utc=datetime.fromtimestamp(float(end_ms) / 1000.0, tz=timezone.utc).isoformat(),
        warmup_bars=warmup_bars,
        allow_tiers=allow_tiers,
        daily_top_n=int(daily_top_n),
        enable_btc_master_gate=bool(enable_btc),
        enable_grm=bool(enable_grm),
        wallet_balance_usd=float(wallet_balance_usd),
        default_leverage=int(default_leverage),
        max_notional_usd_per_trade=float(max_notional),
        signal_tier_s_omega=float(s_thr),
        signal_tier_a_omega=float(a_thr),
        emit_events=True,
        strict_live_parity=True,
        symbols=symbols,
    )

    events = list(report.get("events") or [])
    try:
        events.sort(key=lambda e: int(e.get("ts_ms") or 0))
    except Exception:
        pass

    trades_by_coin: dict[str, list[OfflineTrade]] = {}
    open_state: dict[str, dict[str, Any]] = {}
    for e in events:
        if str(e.get("action") or "").lower().strip() != "executed":
            continue
        sym = str(e.get("symbol") or "").upper().strip()
        if not sym:
            continue
        evn = str(e.get("event") or "").strip()
        ts_ms = int(e.get("ts_ms") or 0)
        if ts_ms <= 0:
            continue
        if evn in {"OPEN_LONG", "OPEN_SHORT"}:
            open_state[sym] = {
                "open_ts_ms": int(ts_ms),
                "side": "LONG" if evn == "OPEN_LONG" else "SHORT",
                "notional": float(e.get("notional") or 0.0),
                "leverage": int(e.get("leverage") or 0),
            }
            continue
        if not (evn.startswith("CLOSE_") or evn.startswith("REDUCE_")):
            continue
        st = open_state.get(sym) or {}
        ot = int(st.get("open_ts_ms") or 0)
        side = str(st.get("side") or "").upper().strip()
        if ot <= 0 or not side:
            continue
        if not (int(start_ms) <= int(ts_ms) < int(end_ms)):
            if float(e.get("close_ratio") or 1.0) >= 0.999:
                open_state.pop(sym, None)
            continue
        realized = float(e.get("realized_pnl_usd") or 0.0)
        notional = float(st.get("notional") or 0.0)
        lev = int(st.get("leverage") or 0)
        pnl_r = 0.0
        if notional > 0 and lev > 0:
            pnl_r = float(realized) * float(lev) / float(notional)
        coin = _symbol_to_coin(sym)
        open_coid = _make_client_order_id("O", symbol=sym, bar_ts_ms=int(ot))
        close_coid = _make_client_order_id("C", symbol=sym, bar_ts_ms=int(ts_ms))
        lid = _resolve_open_lifecycle(
            bar_open_lifecycle,
            sym,
            int(ot),
            str(open_coid),
            side=side,
            symbol_side_index=symbol_side_lifecycle_index,
        )
        trades_by_coin.setdefault(coin, []).append(
            OfflineTrade(
                coin=coin,
                symbol=sym,
                side=side,
                signal_ts=int(ot),
                entry_ts=int(ot),
                exit_ts=int(ts_ms),
                prs=float(pnl_r),
                lifecycle_id=str(lid or ""),
                open_client_order_id=str(open_coid),
                close_client_order_id=str(close_coid),
            )
        )
        if float(e.get("close_ratio") or 1.0) >= 0.999:
            open_state.pop(sym, None)

    out: dict[str, OfflineAgg] = {}
    for coin in sorted({str(c or "").upper().strip() for c in (coins or []) if str(c or "").strip()}):
        tlist = list(trades_by_coin.get(coin) or [])
        prs = [float(t.prs) for t in tlist]
        wins = int(sum(1 for p in prs if p > 0))
        losses = int(sum(1 for p in prs if p < 0))
        ntr = int(len(prs))
        wr = (wins / ntr) if ntr > 0 else 0.0
        pos_sum = float(sum(p for p in prs if p > 0)) if wins > 0 else 0.0
        neg_sum = float(sum(p for p in prs if p < 0)) if losses > 0 else 0.0
        pf = (pos_sum / abs(neg_sum)) if losses > 0 and abs(neg_sum) > 1e-12 else 0.0
        out[coin] = OfflineAgg(
            coin=coin,
            symbol=_coin_to_symbol(coin),
            trades=ntr,
            win_rate=wr,
            pf=pf,
            dd_pct=0.0,
            ann_pct=0.0,
            max_cl=0,
        )

    if not emit_trades:
        return out, {}
    for k in list(trades_by_coin.keys()):
        trades_by_coin[k].sort(key=lambda x: int(x.exit_ts))
    return out, trades_by_coin


def _collect_offline(
    coins: list[str],
    *,
    state: dict[str, Any],
    start_ms: int,
    end_ms: int,
    emit_trades: bool,
    mode: str,
    bar_open_lifecycle: dict[tuple[str, int], str] | None = None,
    symbol_side_lifecycle_index: dict[tuple[str, str], list[tuple[int, str]]] | None = None,
) -> tuple[dict[str, OfflineAgg], dict[str, list[OfflineTrade]]]:
    m = str(mode or "").strip().lower()
    if m in {"strategy_chain", "chain"}:
        return _collect_offline_strategy_chain(
            coins,
            start_ms=start_ms,
            end_ms=end_ms,
            emit_trades=emit_trades,
            bar_open_lifecycle=bar_open_lifecycle,
            symbol_side_lifecycle_index=symbol_side_lifecycle_index,
        )
    if m == "exec":
        return _collect_offline_exec(
            state,
            coins,
            start_ms=start_ms,
            end_ms=end_ms,
            emit_trades=emit_trades,
        )
    if m == "v4":
        return _collect_offline_v4(
            coins,
            start_ms=start_ms,
            end_ms=end_ms,
            emit_trades=emit_trades,
            bar_open_lifecycle=bar_open_lifecycle,
            symbol_side_lifecycle_index=symbol_side_lifecycle_index,
        )
    return _collect_offline_bt(
        coins,
        start_ms=start_ms,
        end_ms=end_ms,
        emit_trades=emit_trades,
        bar_open_lifecycle=bar_open_lifecycle,
        symbol_side_lifecycle_index=symbol_side_lifecycle_index,
    )


def _auto_detect_latest_replay_feed() -> str:
    base = ROOT / "outputs" / "live_feed_snapshots"
    if not base.exists():
        return ""
    candidates = [p for p in base.iterdir() if p.is_dir() and (p / "bars").exists()]
    if not candidates:
        return ""
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return str(candidates[0])


def _available_symbols_from_replay_feed(replay_feed: str) -> set[str]:
    p = Path(str(replay_feed or "").strip())
    if not p:
        return set()
    if p.is_dir():
        bars = p / "bars"
        if not bars.exists():
            return set()
        out: set[str] = set()
        for f in bars.glob("*.jsonl"):
            stem = str(f.stem or "").upper().strip()
            if stem:
                out.add(stem)
        return out
    return set()


def _parse_iso_utc(s: str) -> float:
    t = str(s).strip()
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    return datetime.fromisoformat(t).timestamp()


def main() -> None:
    p = argparse.ArgumentParser(description="Compare live vs offline performance over last 24 hours")
    p.add_argument("--hours", type=float, default=24.0)
    p.add_argument(
        "--window-start-utc",
        type=str,
        default="",
        help="固定窗口起点 ISO8601（与 --window-end-utc 同用），例 2026-04-24T14:00:00+00:00；用于「昨晚某点到今早某点」复盘",
    )
    p.add_argument(
        "--window-end-utc",
        type=str,
        default="",
        help="固定窗口终点 ISO8601（不含终点时刻，与实盘 closed_at / 信号 ts 区间一致: [start, end)）",
    )
    p.add_argument("--symbols", type=str, default="", help="Comma-separated symbols (default: from state agents)")
    p.add_argument("--skip-offline", action="store_true", help="Only compute live stats")
    p.add_argument(
        "--offline-mode",
        type=str,
        default="v4",
        choices=["v4", "bt", "exec", "strategy_chain", "chain"],
        help="offline mode (v4=V4LiveTrader, bt=bt_v4_entrybars_trace, exec=from state execution truth, strategy_chain=engine.strategy_chain strict_live_parity)",
    )
    p.add_argument("--replay-feed", type=str, default="", help="Replay feed path (jsonl file or directory)")
    p.add_argument(
        "--parquet-only",
        action="store_true",
        help="不使用 REPLAY_FEED：离线回放一律读 data/*.parquet（避免自动选到短快照导致口径漂移）",
    )
    p.add_argument("--emit-trades", action="store_true", help="Include per-trade lists for exchange truth and offline replay")
    p.add_argument("--match-threshold-seconds", type=float, default=120.0, help="Exit-time matching threshold for per-trade pairing")
    p.add_argument("--match-entry-threshold-seconds", type=float, default=1800.0, help="Entry-time matching threshold for per-trade pairing")
    p.add_argument("--match-exit-threshold-seconds", type=float, default=1800.0, help="Exit-time matching threshold for per-trade pairing")
    p.add_argument(
        "--strict-comparable-only",
        action="store_true",
        help="Only compare exchange trades opened within [window_start, window_end) to avoid carried-in positions",
    )
    p.add_argument("--out", type=str, default="", help="Write report json path (default: docs/baselines/live_vs_offline_24h_*.json)")
    args = p.parse_args()

    ws = str(args.window_start_utc).strip()
    we = str(args.window_end_utc).strip()
    if bool(ws) ^ bool(we):
        raise SystemExit("请同时提供 --window-start-utc 与 --window-end-utc，或两者都不提供改用 --hours")
    if ws and we:
        window_start = _parse_iso_utc(ws)
        window_end = _parse_iso_utc(we)
        if window_end <= window_start:
            raise SystemExit("window-end 必须晚于 window-start")
    else:
        now = time.time()
        window_end = now
        window_start = now - float(args.hours) * 3600.0
    start_ms = int(window_start * 1000)
    end_ms = int(window_end * 1000)
    window_hours = (window_end - window_start) / 3600.0
    offline_mode = str(args.offline_mode or "v4").strip().lower()
    if bool(getattr(args, "parquet_only", False)) and offline_mode not in {"strategy_chain", "chain"}:
        os.environ.pop("REPLAY_FEED_PATH", None)
        replay_feed = ""
    else:
        replay_feed = str(args.replay_feed or "").strip()
        if not replay_feed:
            replay_feed = _auto_detect_latest_replay_feed()
        if replay_feed:
            os.environ["REPLAY_FEED_PATH"] = replay_feed
        else:
            os.environ.pop("REPLAY_FEED_PATH", None)
    if offline_mode in {"strategy_chain", "chain"} and not str(replay_feed or "").strip():
        raise SystemExit("strategy_chain 模式需要 replay feed；请提供 --replay-feed 或保留可自动检测的 live_feed_snapshots")

    state = _load_state()
    agents = state.get("agents") or {}
    bar_open_lifecycle = _build_bar_ts_to_open_lifecycle(state)
    symbol_side_lifecycle_index = _build_symbol_side_lifecycle_index(state)

    if str(args.symbols).strip():
        symbols = [s.strip().upper() for s in str(args.symbols).split(",") if s.strip()]
    else:
        symbols = sorted({str(s).upper() for s in agents.keys() if str(s).upper().endswith("USDT")})

    available_symbols = _available_symbols_from_replay_feed(replay_feed)
    if available_symbols:
        symbols = [s for s in symbols if s in available_symbols]
        if not symbols:
            raise SystemExit(f"Replay feed bars 为空或与 symbols 不匹配: {replay_feed}")

    live = _collect_live(state, window_start=window_start, window_end=window_end)
    live = {s: live.get(s, LiveAgg(symbol=s)) for s in symbols}
    baseline_live_report = _load_historical_compare_baseline(
        datetime.fromtimestamp(window_start, tz=timezone.utc).isoformat(),
        datetime.fromtimestamp(window_end, tz=timezone.utc).isoformat(),
    )
    if baseline_live_report is not None:
        live = _merge_live_from_baseline(live, baseline_live_report, symbols)

    coins = sorted({_symbol_to_coin(s) for s in symbols if _symbol_to_coin(s)})
    offline: dict[str, OfflineAgg] = {}
    offline_trades: dict[str, list[OfflineTrade]] = {}
    if not bool(args.skip_offline):
        offline, offline_trades = _collect_offline(
            coins,
            state=state,
            start_ms=start_ms,
            end_ms=end_ms,
            emit_trades=bool(args.emit_trades),
            mode=str(args.offline_mode or "v4"),
            bar_open_lifecycle=bar_open_lifecycle or None,
            symbol_side_lifecycle_index=symbol_side_lifecycle_index or None,
        )

    rows: list[dict[str, Any]] = []
    ex_truth_by_symbol: dict[str, list[dict[str, Any]]] = {}
    ex_total = 0
    ex_opened_before_window = 0
    ex_filtered_non_comparable = 0
    duplicate_open_rejects = 0
    ex_excluded_reason_counter: Counter[str] = Counter()
    if bool(args.emit_trades):
        ex_stypes = {"V5_HIST_SYNC", "V5_SYNC_TRADE_MATCH", "V5_SYNC_ORDER_MATCH"}
        for t in (state.get("trades") or []):
            try:
                closed_at = float(t.get("closed_at") or 0.0)
            except (TypeError, ValueError):
                continue
            if not (window_start <= closed_at < window_end):
                continue
            st = str(t.get("signal_type") or "").upper().strip()
            if st not in ex_stypes:
                continue
            if bool(t.get("invalid_for_parity", False)):
                invalid_reason = str(t.get("invalid_reason") or "").strip()
                ex_excluded_reason_counter[f"exchange_invalid:{invalid_reason.split('|', 1)[0].strip() or '(empty)'}"] += 1
                continue
            comparable, ex_reason = _exchange_parity_bucket(st)
            if not comparable:
                ex_excluded_reason_counter[ex_reason] += 1
                continue
            sym = str(t.get("symbol") or "").upper().strip()
            if not sym:
                continue
            ex_total += 1
            opened_at = float(t.get("opened_at") or 0.0)
            if opened_at > 0 and opened_at < window_start:
                ex_opened_before_window += 1
            if bool(args.strict_comparable_only):
                if not (window_start <= opened_at < window_end):
                    ex_filtered_non_comparable += 1
                    continue
            ex_truth_by_symbol.setdefault(sym, []).append(
                {
                    "opened_at": opened_at,
                    "closed_at": float(t.get("closed_at") or 0.0),
                    "side": _infer_exchange_trade_side(t),
                    "quantity": float(t.get("quantity") or 0.0),
                    "pnl_usd": float(t.get("pnl_usd") or 0.0),
                    "outcome": str(t.get("outcome") or "").lower().strip(),
                    "signal_type": st,
                    "order_id": int(t.get("order_id") or t.get("orderId") or 0),
                    "client_order_id": str(t.get("client_order_id") or t.get("clientOrderId") or "").strip(),
                    "open_client_order_id": str(t.get("open_client_order_id") or t.get("openClientOrderId") or "").strip(),
                    "close_client_order_id": str(t.get("close_client_order_id") or t.get("closeClientOrderId") or "").strip(),
                    "position_lifecycle_id": str(t.get("position_lifecycle_id") or t.get("positionLifecycleId") or "").strip(),
                    "invalid_for_parity": bool(t.get("invalid_for_parity", False)),
                }
            )
        for sym in ex_truth_by_symbol.keys():
            ex_truth_by_symbol[sym].sort(key=lambda x: float(x.get("closed_at") or 0.0))

    entry_threshold = float(args.match_entry_threshold_seconds or 0.0)
    exit_threshold = float(args.match_exit_threshold_seconds or 0.0)
    legacy_threshold = float(args.match_threshold_seconds or 0.0)
    if legacy_threshold > 0:
        entry_threshold = max(entry_threshold, legacy_threshold)
        exit_threshold = max(exit_threshold, legacy_threshold)
    for sym in symbols:
        coin = _symbol_to_coin(sym)
        l = live.get(sym) or LiveAgg(symbol=sym)
        o = offline.get(coin) if offline else None
        ex_trades = ex_truth_by_symbol.get(sym) or []
        off_trades = list(offline_trades.get(coin) or [])
        if bool(args.strict_comparable_only):
            off_trades = [t for t in off_trades if int(start_ms) <= int(getattr(t, "entry_ts", 0) or 0) < int(end_ms)]
        match_stats: dict[str, int] | None = None
        matches: list[dict[str, Any]] | None = None
        strict_matches: list[dict[str, Any]] | None = None
        if bool(args.emit_trades):
            strict_used_off: set[int] = set()
            strict_matched_ex: set[int] = set()
            strict_matches = []
            exchange_missing_strict_link = 0
            for ex_i, ex_t in enumerate(ex_trades):
                link_keys = _exchange_strict_link_keys(ex_t)
                if not link_keys:
                    exchange_missing_strict_link += 1
                    continue
                ex_side = _norm_side(ex_t.get("side") or "")
                best_j: int | None = None
                for j, ot in enumerate(off_trades):
                    if j in strict_used_off:
                        continue
                    if _norm_side(ot.side) != ex_side:
                        continue
                    candidates = [
                        str(getattr(ot, "lifecycle_id", "") or "").strip(),
                        str(getattr(ot, "open_client_order_id", "") or "").strip(),
                        str(getattr(ot, "close_client_order_id", "") or "").strip(),
                    ]
                    if any((c and c in link_keys) for c in candidates):
                        best_j = j
                        break
                if best_j is None:
                    continue
                strict_used_off.add(best_j)
                strict_matched_ex.add(ex_i)
                ot = off_trades[best_j]
                ex_entry_ts = int(float(ex_t.get("opened_at") or 0.0) * 1000)
                ex_exit_ts = int(float(ex_t.get("closed_at") or 0.0) * 1000)
                ex_entry_price = float(ex_t.get("entry_price") or ex_t.get("open_fill_price") or 0.0)
                ex_exit_price = float(ex_t.get("exit_price") or ex_t.get("close_fill_price") or 0.0)
                ex_stop_loss = float(ex_t.get("stop_loss") or 0.0)
                ex_close_ratio = float(ex_t.get("close_ratio") or 1.0)
                ex_event = str(ex_t.get("event") or ex_t.get("signal_type") or "").strip()
                strict_matches.append(
                    {
                        "symbol": sym,
                        "pairing": "strict_linked",
                        "exchange": {"i": ex_i, **ex_t},
                        "offline": {
                            "i": int(best_j),
                            "side": ot.side,
                            "signal_ts": ot.signal_ts,
                            "entry_ts": ot.entry_ts,
                            "exit_ts": ot.exit_ts,
                            "prs": round(float(ot.prs), 6),
                            "entry_price": round(float(getattr(ot, "entry_price", 0.0) or 0.0), 8),
                            "exit_price": round(float(getattr(ot, "exit_price", 0.0) or 0.0), 8),
                            "stop_loss": round(float(getattr(ot, "stop_loss", 0.0) or 0.0), 8),
                            "event": str(getattr(ot, "event", "") or ""),
                            "close_ratio": round(float(getattr(ot, "close_ratio", 1.0) or 1.0), 6),
                            "lifecycle_id": ot.lifecycle_id,
                            "open_client_order_id": str(getattr(ot, "open_client_order_id", "") or "").strip(),
                            "close_client_order_id": str(getattr(ot, "close_client_order_id", "") or "").strip(),
                        },
                        "diff": {
                            "entry_dt_seconds": round(abs(int(ot.entry_ts) - ex_entry_ts) / 1000.0, 3) if ex_entry_ts > 0 else None,
                            "exit_dt_seconds": round(abs(int(ot.exit_ts) - ex_exit_ts) / 1000.0, 3) if ex_exit_ts > 0 else None,
                            "entry_price_delta": round(float(getattr(ot, "entry_price", 0.0) or 0.0) - ex_entry_price, 8) if ex_entry_price > 0 else None,
                            "exit_price_delta": round(float(getattr(ot, "exit_price", 0.0) or 0.0) - ex_exit_price, 8) if ex_exit_price > 0 else None,
                            "stop_loss_delta": round(float(getattr(ot, "stop_loss", 0.0) or 0.0) - ex_stop_loss, 8) if ex_stop_loss > 0 else None,
                            "prs_delta": round(float(ot.prs) - float(ex_t.get("pnl_r") or 0.0), 8),
                            "close_ratio_delta": round(float(getattr(ot, "close_ratio", 1.0) or 1.0) - ex_close_ratio, 8),
                            "event_match": str(getattr(ot, "event", "") or "").strip() == ex_event,
                        },
                    }
                )
            ex_with_link = sum(1 for x in ex_trades if bool(_exchange_strict_link_keys(x)))
            strict_unmatched_exchange = int(ex_with_link - len(strict_matched_ex))
            strict_unmatched_offline = int(len(off_trades) - len(strict_used_off))
            strict_base: dict[str, int] = {
                "exchange": int(len(ex_trades)),
                "offline": int(len(off_trades)),
                "strict_linked_matched": int(len(strict_matches)),
                "strict_unmatched_exchange": strict_unmatched_exchange,
                "strict_unmatched_offline": strict_unmatched_offline,
                "exchange_trades_missing_strict_link": int(exchange_missing_strict_link),
            }
        if bool(args.emit_trades) and (entry_threshold > 0 or exit_threshold > 0):
            used_off: set[int] = set()
            matches = []
            unmatched_ex = 0
            for ex_i, ex_t in enumerate(ex_trades):
                best_j = None
                best_dt = None
                best_open_dt = None
                ex_closed_ms = int(float(ex_t.get("closed_at") or 0.0) * 1000)
                ex_open_ms = int(float(ex_t.get("opened_at") or 0.0) * 1000)
                ex_side = _norm_side(ex_t.get("side") or "")
                for j, ot in enumerate(off_trades):
                    if j in used_off:
                        continue
                    if _norm_side(ot.side) != ex_side:
                        continue
                    dt_close = abs(int(ot.exit_ts) - ex_closed_ms) / 1000.0
                    dt_open = abs(int(ot.entry_ts) - ex_open_ms) / 1000.0 if ex_open_ms > 0 else 1e18
                    open_ok = (entry_threshold <= 0) or (dt_open <= entry_threshold)
                    close_ok = (exit_threshold <= 0) or (dt_close <= exit_threshold)
                    if not (open_ok and close_ok):
                        continue
                    score = (dt_open * 0.7) + (dt_close * 0.3)
                    if best_dt is None or score < best_dt:
                        best_dt = score
                        best_open_dt = dt_open
                        best_j = j
                if best_j is None:
                    unmatched_ex += 1
                    continue
                used_off.add(best_j)
                ot = off_trades[best_j]
                matches.append(
                    {
                        "symbol": sym,
                        "pairing": "time_window_diagnostic",
                        "exchange": {"i": ex_i, **ex_t},
                        "offline": {
                            "i": int(best_j),
                            "side": ot.side,
                            "signal_ts": ot.signal_ts,
                            "entry_ts": ot.entry_ts,
                            "exit_ts": ot.exit_ts,
                            "prs": round(float(ot.prs), 6),
                            "lifecycle_id": ot.lifecycle_id,
                        },
                        "entry_dt_seconds": round(float(best_open_dt or 0.0), 3),
                        "score_seconds": round(float(best_dt or 0.0), 3),
                    }
                )
            match_stats = {
                "exchange": int(len(ex_trades)),
                "offline": int(len(off_trades)),
                "matched": int(len(matches)),
                "unmatched_exchange": int(unmatched_ex),
                "unmatched_offline": int(len(off_trades) - len(used_off)),
            }
            if strict_matches is not None:
                match_stats.update(strict_base)
        elif bool(args.emit_trades) and strict_matches is not None:
            match_stats = dict(strict_base)
            match_stats["matched"] = 0
            match_stats["unmatched_exchange"] = int(len(ex_trades))
            match_stats["unmatched_offline"] = int(len(off_trades))
        rows.append(
            {
                "symbol": sym,
                "coin": coin,
                "live": {
                    "trades": l.trades,
                    "wins": l.wins,
                    "losses": l.losses,
                    "wr": round(l.win_rate() * 100.0, 2),
                    "pnl_usd": round(l.pnl_usd, 2),
                    "v5_trades": l.v5_trades,
                    "v5_wr": round(l.v5_win_rate() * 100.0, 2),
                    "exchange_trades": l.ex_trades,
                    "exchange_wr": round(l.ex_win_rate() * 100.0, 2),
                    "exchange_pnl_usd": round(l.ex_pnl_usd, 2),
                    "executed_signals": l.executed_signals,
                    "rejected_signals": l.rejected_signals,
                    "filtered_signals": l.filtered_signals,
                    "pending_signals": l.pending_signals,
                    "top_reject_reasons": l.top_reject_reasons or [],
                    "top_filter_reasons": l.top_filter_reasons or [],
                },
                "offline": None
                if o is None
                else {
                    "trades": o.trades,
                    "wr": round(o.win_rate * 100.0, 2),
                    "pf": round(o.pf, 2),
                    "dd_pct": round(o.dd_pct, 2),
                    "ann_pct": round(o.ann_pct, 1),
                    "max_cl": o.max_cl,
                },
                "exchange_trades": ex_trades if bool(args.emit_trades) else None,
                "offline_trades": None
                if not bool(args.emit_trades)
                else [
                    {
                        "side": t.side,
                        "signal_ts": t.signal_ts,
                        "entry_ts": t.entry_ts,
                        "exit_ts": t.exit_ts,
                        "prs": round(float(t.prs), 6),
                        "entry_price": round(float(getattr(t, "entry_price", 0.0) or 0.0), 8),
                        "exit_price": round(float(getattr(t, "exit_price", 0.0) or 0.0), 8),
                        "stop_loss": round(float(getattr(t, "stop_loss", 0.0) or 0.0), 8),
                        "event": str(getattr(t, "event", "") or ""),
                        "close_ratio": round(float(getattr(t, "close_ratio", 1.0) or 1.0), 6),
                        "lifecycle_id": str(getattr(t, "lifecycle_id", "") or ""),
                    }
                    for t in off_trades
                ],
                "match_stats": match_stats,
                "matches": matches,
                "strict_matches": strict_matches if bool(args.emit_trades) else None,
                "diff": None
                if o is None
                else {
                    "wr_pp_offline_minus_exchange": round(o.win_rate * 100.0 - l.ex_win_rate() * 100.0, 2),
                    "trades_offline_minus_exchange": int(o.trades - l.ex_trades),
                },
            }
        )

    total_live_v5_trades = sum(int(r["live"]["v5_trades"]) for r in rows)
    total_live_v5_wins = sum(int((live.get(r["symbol"]) or LiveAgg(symbol=r["symbol"])).v5_wins) for r in rows)
    live_v5_wr = (total_live_v5_wins / total_live_v5_trades * 100.0) if total_live_v5_trades > 0 else 0.0

    total_ex_trades = sum(int(r["live"]["exchange_trades"]) for r in rows)
    total_ex_wins = sum(int((live.get(r["symbol"]) or LiveAgg(symbol=r["symbol"])).ex_wins) for r in rows)
    live_ex_wr = (total_ex_wins / total_ex_trades * 100.0) if total_ex_trades > 0 else 0.0

    total_off_trades = sum(int(r["offline"]["trades"]) for r in rows if r.get("offline"))
    total_off_wins_est = sum(float(r["offline"]["trades"]) * (float(r["offline"]["wr"]) / 100.0) for r in rows if r.get("offline"))
    off_wr = (total_off_wins_est / total_off_trades * 100.0) if total_off_trades > 0 else 0.0
    total_matched = sum(int((r.get("match_stats") or {}).get("matched") or 0) for r in rows if r.get("match_stats"))
    total_unmatched_ex = sum(int((r.get("match_stats") or {}).get("unmatched_exchange") or 0) for r in rows if r.get("match_stats"))
    total_unmatched_off = sum(int((r.get("match_stats") or {}).get("unmatched_offline") or 0) for r in rows if r.get("match_stats"))
    total_strict_linked = sum(int((r.get("match_stats") or {}).get("strict_linked_matched") or 0) for r in rows if r.get("match_stats"))
    total_ex_missing_link = sum(
        int((r.get("match_stats") or {}).get("exchange_trades_missing_strict_link") or 0) for r in rows if r.get("match_stats")
    )
    total_strict_unmatched_ex = sum(
        int((r.get("match_stats") or {}).get("strict_unmatched_exchange") or 0) for r in rows if r.get("match_stats")
    )
    strict_match_samples: list[dict[str, Any]] = []
    for r in rows:
        for item in list(r.get("strict_matches") or []):
            if isinstance(item, dict):
                strict_match_samples.append(item)

    def _top_by_abs(diff_key: str, limit: int = 10) -> list[dict[str, Any]]:
        ranked: list[tuple[float, dict[str, Any]]] = []
        for item in strict_match_samples:
            diff = item.get("diff") or {}
            raw = diff.get(diff_key)
            if raw is None:
                continue
            try:
                val = float(raw)
            except Exception:
                continue
            ranked.append((abs(val), item))
        ranked.sort(key=lambda x: x[0], reverse=True)
        out: list[dict[str, Any]] = []
        for _, item in ranked[:limit]:
            diff = item.get("diff") or {}
            ex = item.get("exchange") or {}
            off = item.get("offline") or {}
            out.append(
                {
                    "symbol": str(item.get("symbol") or ""),
                    "lifecycle_id": str((off.get("lifecycle_id") or ex.get("position_lifecycle_id") or "")).strip(),
                    "diff_key": diff_key,
                    "diff_value": diff.get(diff_key),
                    "exchange": {
                        "entry_ts": ex.get("opened_at"),
                        "exit_ts": ex.get("closed_at"),
                        "entry_price": ex.get("entry_price") or ex.get("open_fill_price"),
                        "exit_price": ex.get("exit_price") or ex.get("close_fill_price"),
                        "pnl_r": ex.get("pnl_r"),
                        "event": ex.get("event") or ex.get("signal_type"),
                        "close_ratio": ex.get("close_ratio"),
                    },
                    "offline": {
                        "entry_ts": off.get("entry_ts"),
                        "exit_ts": off.get("exit_ts"),
                        "entry_price": off.get("entry_price"),
                        "exit_price": off.get("exit_price"),
                        "pnl_r": off.get("prs"),
                        "event": off.get("event"),
                        "close_ratio": off.get("close_ratio"),
                    },
                }
            )
        return out

    event_mismatch_samples: list[dict[str, Any]] = []
    close_ratio_mismatch_samples: list[dict[str, Any]] = []
    for item in strict_match_samples:
        diff = item.get("diff") or {}
        ex = item.get("exchange") or {}
        off = item.get("offline") or {}
        if diff.get("event_match") is False:
            event_mismatch_samples.append(
                {
                    "symbol": str(item.get("symbol") or ""),
                    "lifecycle_id": str((off.get("lifecycle_id") or ex.get("position_lifecycle_id") or "")).strip(),
                    "exchange_event": ex.get("event") or ex.get("signal_type"),
                    "offline_event": off.get("event"),
                }
            )
        try:
            close_ratio_delta = float(diff.get("close_ratio_delta") or 0.0)
        except Exception:
            close_ratio_delta = 0.0
        if abs(close_ratio_delta) > 1e-9:
            close_ratio_mismatch_samples.append(
                {
                    "symbol": str(item.get("symbol") or ""),
                    "lifecycle_id": str((off.get("lifecycle_id") or ex.get("position_lifecycle_id") or "")).strip(),
                    "exchange_close_ratio": ex.get("close_ratio"),
                    "offline_close_ratio": off.get("close_ratio"),
                    "close_ratio_delta": close_ratio_delta,
                }
            )
    event_mismatch_samples = event_mismatch_samples[:10]
    close_ratio_mismatch_samples = sorted(
        close_ratio_mismatch_samples,
        key=lambda x: abs(float(x.get("close_ratio_delta") or 0.0)),
        reverse=True,
    )[:10]

    for r in rows:
        for rr in (r.get("live", {}) or {}).get("top_reject_reasons", []) or []:
            if not isinstance(rr, (list, tuple)) or len(rr) < 2:
                continue
            reason = str(rr[0] or "")
            cnt = int(rr[1] or 0)
            if "DuplicateOpen" in reason:
                duplicate_open_rejects += cnt

    stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_path = Path(str(args.out).strip() or f"docs/baselines/live_vs_offline_24h_{stamp}.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "window_hours": round(float(window_hours), 6),
        "window_mode": "fixed_iso" if ws and we else "rolling_now_minus_hours",
        "window_start_utc": datetime.fromtimestamp(window_start, tz=timezone.utc).isoformat(),
        "window_end_utc": datetime.fromtimestamp(window_end, tz=timezone.utc).isoformat(),
        "summary": {
            "symbols": len(symbols),
            "offline_data_source": ("execution_truth" if str(args.offline_mode or "").strip().lower() == "exec" else ("replay_feed" if replay_feed else "parquet")),
            "replay_feed_path": replay_feed,
            "live_v5_trades": total_live_v5_trades,
            "live_v5_wr_pct": round(live_v5_wr, 2),
            "live_exchange_trades": total_ex_trades,
            "live_exchange_wr_pct": round(live_ex_wr, 2),
            "offline_trades": total_off_trades,
            "offline_wr_pct": round(off_wr, 2),
            "wr_gap_pp_offline_minus_exchange": round(off_wr - live_ex_wr, 2),
            "strict_linked_matched": int(total_strict_linked) if bool(args.emit_trades) else 0,
            "exchange_trades_missing_strict_link": int(total_ex_missing_link) if bool(args.emit_trades) else 0,
            "strict_unmatched_exchange_trades": int(total_strict_unmatched_ex) if bool(args.emit_trades) else 0,
            "time_window_paired_trades_diagnostic": int(total_matched) if bool(args.emit_trades) else 0,
            "matched_trades": int(total_matched) if bool(args.emit_trades) else 0,
            "unmatched_exchange_trades": int(total_unmatched_ex) if bool(args.emit_trades) else 0,
            "unmatched_offline_trades": int(total_unmatched_off) if bool(args.emit_trades) else 0,
            "strict_comparable_only": bool(args.strict_comparable_only),
            "exchange_truth_total_in_window": int(ex_total) if bool(args.emit_trades) else 0,
            "exchange_truth_excluded_from_strict": int(sum(ex_excluded_reason_counter.values())) if bool(args.emit_trades) else 0,
            "exchange_trades_opened_before_window": int(ex_opened_before_window) if bool(args.emit_trades) else 0,
            "exchange_trades_filtered_non_comparable": int(ex_filtered_non_comparable) if bool(args.emit_trades) else 0,
            "duplicate_open_rejects": int(duplicate_open_rejects),
            "execution_event_bar_link_entries": int(len(bar_open_lifecycle)),
            "strict_event_mismatches": int(len(event_mismatch_samples)) if bool(args.emit_trades) else 0,
            "strict_close_ratio_mismatches": int(len(close_ratio_mismatch_samples)) if bool(args.emit_trades) else 0,
            "exchange_excluded_reason_buckets": ex_excluded_reason_counter.most_common(20) if bool(args.emit_trades) else [],
        },
        "top_offenders": {
            "entry_price_delta": _top_by_abs("entry_price_delta") if bool(args.emit_trades) else [],
            "exit_price_delta": _top_by_abs("exit_price_delta") if bool(args.emit_trades) else [],
            "prs_delta": _top_by_abs("prs_delta") if bool(args.emit_trades) else [],
            "stop_loss_delta": _top_by_abs("stop_loss_delta") if bool(args.emit_trades) else [],
            "event_mismatches": event_mismatch_samples if bool(args.emit_trades) else [],
            "close_ratio_mismatches": close_ratio_mismatch_samples if bool(args.emit_trades) else [],
        },
        "rows": rows,
    }
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path}", flush=True)
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
