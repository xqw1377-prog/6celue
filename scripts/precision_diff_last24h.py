import argparse
import json
import os
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_v5
from engine.backtest import bt_v4_entrybars_trace, filter_signals_post_vpe, gen_edge_touch_signals, precompute, vpe_filter_signals
from engine.trader import Bar as LiveBar, EventType, V4LiveTrader
from engine.dynamic_universe import build_daily_top_n_universe
from engine.strategy_chain import run_strategy_chain


_state_dir_env = str(os.environ.get("V5_STATE_DIR", "") or "").strip()
STATE_DIR = Path(_state_dir_env) if _state_dir_env else (ROOT / "state_live")
STATE_PATH = STATE_DIR / "state.json"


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


def _coin_to_symbol(coin: str) -> str:
    c = str(coin or "").upper().strip()
    if c.endswith("USDT"):
        return c
    return f"{c}USDT"


def _symbol_to_coin(sym: str) -> str:
    s = str(sym or "").upper().strip()
    if s.endswith("USDT"):
        return s[: -len("USDT")]
    return s


def _ts_to_iso(ts_s: float) -> str:
    if ts_s <= 0:
        return ""
    return datetime.fromtimestamp(float(ts_s), tz=timezone.utc).isoformat()


def _ms_to_iso(ts_ms: int) -> str:
    if ts_ms <= 0:
        return ""
    return datetime.fromtimestamp(int(ts_ms) / 1000.0, tz=timezone.utc).isoformat()


def _make_client_order_id(kind: str, *, symbol: str, bar_ts_ms: int) -> str:
    sym = str(symbol or "").upper().strip()
    coin = sym[:-4] if sym.endswith("USDT") else sym
    coin = coin[:6]
    ms = int(bar_ts_ms or 0)
    base = f"V5{str(kind or 'X').upper()[:1]}_{coin}_{ms}"
    return base[:36]


def _load_state() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return {}
    raw = STATE_PATH.read_text(encoding="utf-8")
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
        try:
            obj2, _ = json.JSONDecoder().raw_decode(raw.lstrip())
            return obj2 if isinstance(obj2, dict) else {}
        except Exception:
            return {}


def _build_bar_ts_to_open_lifecycle(state: dict[str, Any]) -> dict[tuple[str, int], str]:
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
    for tr in (state.get("trades") or []):
        st = str(tr.get("signal_type") or "").upper().strip()
        if st not in EXCHANGE_TRUTH_TYPES:
            continue
        sym = str(tr.get("symbol") or "").upper().strip()
        if not sym:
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
        out.setdefault((sym, open_ms), lid)
        bar_floor_ms = (open_ms // 180000) * 180000
        if bar_floor_ms > 0:
            out.setdefault((sym, bar_floor_ms), lid)
    return out


def _build_symbol_side_lifecycle_index(state: dict[str, Any]) -> dict[tuple[str, str], list[tuple[int, str]]]:
    out: dict[tuple[str, str], list[tuple[int, str]]] = {}
    for tr in (state.get("trades") or []):
        st = str(tr.get("signal_type") or "").upper().strip()
        if st not in EXCHANGE_TRUTH_TYPES:
            continue
        sym = str(tr.get("symbol") or "").upper().strip()
        if not sym:
            continue
        side = str(tr.get("position_side") or tr.get("side") or "").upper().strip()
        if side in {"BUY"}:
            side = "LONG"
        elif side in {"SELL"}:
            side = "SHORT"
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
    for delta in (180000, -180000, 360000, -360000):
        v = str(m.get((sym, bt + delta), "") or "").strip()
        if v:
            return v
    sside = str(side or "").upper().strip()
    if sside in {"BUY"}:
        sside = "LONG"
    elif sside in {"SELL"}:
        sside = "SHORT"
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


def _parse_local_dt(s: str) -> float:
    raw = str(s or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
        try:
            dt = datetime.strptime(raw, fmt)
            return float(time.mktime(dt.timetuple()))
        except Exception:
            pass
    try:
        return float(raw)
    except Exception:
        return 0.0


def _parse_iso_utc(s: str) -> float:
    t = str(s).strip()
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    return datetime.fromisoformat(t).timestamp()


EXCHANGE_TRUTH_TYPES = frozenset({"V5_HIST_SYNC", "V5_SYNC_TRADE_MATCH", "V5_SYNC_ORDER_MATCH"})


@dataclass
class OfflineTrade:
    entry_ts_ms: int
    exit_ts_ms: int
    side: str
    pnl_r: float
    lifecycle_id: str = ""
    open_client_order_id: str = ""
    close_client_order_id: str = ""


@dataclass
class LiveCluster:
    key: str
    symbol: str
    opened_at: float
    closed_at: float
    pnl_usd: float
    outcome: str
    side: str
    n_trades: int
    order_ids: list[int]
    client_order_ids: list[str]
    open_client_order_ids: list[str]
    signal_types: list[str]


def _offline_trades_last24h(coin: str, *, start_ms: int, end_ms: int, warmup_days: int) -> list[OfflineTrade]:
    c = str(coin).upper().strip()
    if c not in run_v5.COIN_MAP:
        return []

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

    warmup_ms = int(max(1, warmup_days) * 86400 * 1000)
    warmup_start_ms = int(start_ms) - warmup_ms

    df_all = run_v5.load_data(c).sort("timestamp")
    df = df_all.filter((pl.col("timestamp") >= int(warmup_start_ms)) & (pl.col("timestamp") < int(end_ms)))
    if len(df) < 500:
        return []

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

        ind = precompute(df)
        sig_r, sig_s = gen_edge_touch_signals(ind["h_max_4h"], ind["l_min_4h"], ind["c"], edge_thr)
        sig_r, sig_s, _ = vpe_filter_signals(ind["o"], ind["h"], ind["lo"], ind["c"], ind["v"], ind["regime_state"], sig_r, sig_s)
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
    top_n = int(os.environ.get("OFFLINE_DAILY_UNIVERSE_TOP_N", os.environ.get("V5_DAILY_UNIVERSE_TOP_N", "0")) or 0)
    selected_raw = os.environ.get("OFFLINE_UNIVERSE_SELECTED_BY_DATE_JSON", "").strip()
    if top_n > 0 and selected_raw:
        try:
            selected_by_date = json.loads(selected_raw)
        except Exception:
            selected_by_date = None
        if isinstance(selected_by_date, dict):
            ts_ms = df["timestamp"].to_numpy().astype("int64")
            sig_r, sig_s, _ = filter_signals_by_daily_universe(sig_r, sig_s, ts_ms, c, selected_by_date)

    entry_r = (sig_r + confirm).astype("int64")
    prs, _sig_bars, entry_bars, exit_bars, exec_sides = bt_v4_entrybars_trace(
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
        return []

    ts = df["timestamp"].to_numpy().astype("int64")
    out: list[OfflineTrade] = []
    for pr, eb, xb, side_i in zip(prs, entry_bars, exit_bars, exec_sides, strict=False):
        ex_ts = int(ts[int(xb)])
        if not (int(start_ms) <= ex_ts < int(end_ms)):
            continue
        en_ts = int(ts[int(eb)])
        side = "LONG" if int(side_i) == 0 else "SHORT"
        out.append(OfflineTrade(entry_ts_ms=en_ts, exit_ts_ms=ex_ts, side=side, pnl_r=float(pr)))
    out.sort(key=lambda t: t.exit_ts_ms)
    return out


def _offline_trades_v4(coin: str, *, start_ms: int, end_ms: int, warmup_days: int) -> list[OfflineTrade]:
    c = str(coin).upper().strip()
    if c not in run_v5.COIN_MAP:
        return []
    warmup_ms = int(max(1, warmup_days) * 86400 * 1000)
    warmup_start_ms = int(start_ms) - warmup_ms

    cfg_file = ROOT / "config" / "strategies" / run_v5.COIN_MAP[c][0]
    trader = V4LiveTrader.from_config(str(cfg_file), coin=c)

    df_all = run_v5.load_data(c).sort("timestamp")
    df = df_all.filter((pl.col("timestamp") >= int(warmup_start_ms)) & (pl.col("timestamp") < int(end_ms)))
    if len(df) < 500:
        return []

    rows = df.select(["timestamp", "open", "high", "low", "close", "volume"]).to_dicts()
    open_side: str | None = None
    open_ts: int = 0
    out: list[OfflineTrade] = []

    for r in rows:
        ts_ms = int(r["timestamp"])
        bar = LiveBar(
            timestamp=str(ts_ms),
            open=float(r["open"]),
            high=float(r["high"]),
            low=float(r["low"]),
            close=float(r["close"]),
            volume=float(r["volume"]),
        )
        evts = trader.on_bar(bar)
        for evt in evts:
            if evt.event in (EventType.OPEN_LONG, EventType.OPEN_SHORT):
                open_side = "LONG" if evt.event == EventType.OPEN_LONG else "SHORT"
                open_ts = ts_ms
                try:
                    trader.confirm_open_filled(entry_time=float(ts_ms) / 1000.0, quantity=1.0)
                except Exception:
                    pass
                continue
            if not evt.event.value.startswith("CLOSE"):
                continue
            if not open_side:
                continue
            if int(start_ms) <= ts_ms < int(end_ms):
                sym = _coin_to_symbol(c)
                open_coid = _make_client_order_id("O", symbol=sym, bar_ts_ms=int(open_ts))
                close_coid = _make_client_order_id("C", symbol=sym, bar_ts_ms=int(ts_ms))
                out.append(
                    OfflineTrade(
                        entry_ts_ms=int(open_ts),
                        exit_ts_ms=int(ts_ms),
                        side=str(open_side),
                        pnl_r=float(evt.pnl_r),
                        open_client_order_id=str(open_coid),
                        close_client_order_id=str(close_coid),
                    )
                )
            if float(getattr(evt, "close_ratio", 1.0) or 1.0) >= 0.999:
                open_side = None
                open_ts = 0

    out.sort(key=lambda t: t.exit_ts_ms)
    return out


def _offline_trades_strategy_chain_all(
    coins: list[str],
    *,
    start_ms: int,
    end_ms: int,
    replay_feed_dir: str,
    bar_open_lifecycle: dict[tuple[str, int], str] | None = None,
    symbol_side_lifecycle_index: dict[tuple[str, str], list[tuple[int, str]]] | None = None,
    warmup_bars: int,
    allow_tiers: str,
    daily_top_n: int,
    enable_btc_master_gate: bool,
    enable_grm: bool,
    wallet_balance_usd: float,
    default_leverage: int,
    max_notional_usd_per_trade: float,
    signal_tier_s_omega: float,
    signal_tier_a_omega: float,
) -> dict[str, list[OfflineTrade]]:
    symbols = sorted({_coin_to_symbol(c) for c in (coins or []) if str(c or "").strip()})
    if not symbols:
        return {}
    report = run_strategy_chain(
        replay_feed_dir=str(replay_feed_dir or "").strip(),
        window_start_utc=datetime.fromtimestamp(float(start_ms) / 1000.0, tz=timezone.utc).isoformat(),
        window_end_utc=datetime.fromtimestamp(float(end_ms) / 1000.0, tz=timezone.utc).isoformat(),
        warmup_bars=int(warmup_bars),
        allow_tiers=str(allow_tiers),
        daily_top_n=int(daily_top_n),
        enable_btc_master_gate=bool(enable_btc_master_gate),
        enable_grm=bool(enable_grm),
        wallet_balance_usd=float(wallet_balance_usd),
        default_leverage=int(default_leverage),
        max_notional_usd_per_trade=float(max_notional_usd_per_trade),
        signal_tier_s_omega=float(signal_tier_s_omega),
        signal_tier_a_omega=float(signal_tier_a_omega),
        emit_events=True,
        strict_live_parity=True,
        symbols=symbols,
    )
    events = list(report.get("events") or [])
    try:
        events.sort(key=lambda e: int(e.get("ts_ms") or 0))
    except Exception:
        pass
    out: dict[str, list[OfflineTrade]] = {}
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
        if not (int(start_ms) <= ts_ms < int(end_ms)):
            if float(e.get("close_ratio") or 1.0) >= 0.999:
                open_state.pop(sym, None)
            continue
        realized = float(e.get("realized_pnl_usd") or 0.0)
        notional = float(st.get("notional") or 0.0)
        lev = int(st.get("leverage") or 0)
        pnl_r = 0.0
        if notional > 0 and lev > 0:
            pnl_r = float(realized) * float(lev) / float(notional)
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
        out.setdefault(_symbol_to_coin(sym), []).append(
            OfflineTrade(
                entry_ts_ms=int(ot),
                exit_ts_ms=int(ts_ms),
                side=side,
                pnl_r=float(pnl_r),
                lifecycle_id=str(lid or ""),
                open_client_order_id=str(open_coid),
                close_client_order_id=str(close_coid),
            )
        )
        if float(e.get("close_ratio") or 1.0) >= 0.999:
            open_state.pop(sym, None)
    for k in list(out.keys()):
        out[k].sort(key=lambda t: int(t.exit_ts_ms))
    return out


def _load_live_hist(
    symbol: str, *, window_start_s: float, window_end_s: float, exchange_truth_only: bool = True
) -> list[dict[str, Any]]:
    if not STATE_PATH.exists():
        return []
    state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    out = []
    for t in (state.get("trades") or []):
        if str(t.get("symbol") or "").upper() != symbol:
            continue
        st = str(t.get("signal_type") or "").upper().strip()
        if exchange_truth_only and st not in EXCHANGE_TRUTH_TYPES:
            continue
        closed_at = float(t.get("closed_at") or 0.0)
        if window_start_s <= closed_at < window_end_s:
            out.append(t)
    out.sort(key=lambda x: float(x.get("closed_at") or 0.0))
    return out


def _load_live_window_other(symbol: str, *, window_start_s: float, window_end_s: float) -> list[dict[str, Any]]:
    """窗口内、非交易所对齐类型的平仓（多为 V5 归因），用于坐实 state 分层口径。"""
    if not STATE_PATH.exists():
        return []
    state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    out = []
    for t in (state.get("trades") or []):
        if str(t.get("symbol") or "").upper() != symbol:
            continue
        st = str(t.get("signal_type") or "").upper().strip()
        if st in EXCHANGE_TRUTH_TYPES:
            continue
        closed_at = float(t.get("closed_at") or 0.0)
        if window_start_s <= closed_at < window_end_s:
            out.append(t)
    out.sort(key=lambda x: float(x.get("closed_at") or 0.0))
    return out


def _cluster_key(t: dict[str, Any]) -> str:
    open_ref = str(t.get("open_client_order_id") or "").strip()
    if open_ref:
        return f"OPEN:{open_ref}"
    opened_at = float(t.get("opened_at") or 0.0)
    if opened_at > 0:
        return f"OT:{int(round(opened_at))}"
    oid = int(t.get("order_id") or 0)
    if oid > 0:
        return f"OID:{oid}"
    closed_at = float(t.get("closed_at") or 0.0)
    return f"CT:{int(round(closed_at))}"


def _cluster_live_trades(live: list[dict[str, Any]]) -> list[LiveCluster]:
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in live:
        buckets[_cluster_key(t)].append(t)

    clusters: list[LiveCluster] = []
    for k, items in buckets.items():
        sym = str(items[0].get("symbol") or "").upper()
        opened_vals = [float(x.get("opened_at") or 0.0) for x in items if float(x.get("opened_at") or 0.0) > 0]
        opened_at = min(opened_vals) if opened_vals else 0.0
        closed_at = float(max(float(x.get("closed_at") or 0.0) for x in items))
        pnl_sum = float(sum(float(x.get("pnl_usd") or 0.0) for x in items))
        if pnl_sum > 1e-12:
            outc = "tp"
        elif pnl_sum < -1e-12:
            outc = "sl"
        else:
            outc = "flat"
        sides = {str(x.get("side") or "").upper().strip() for x in items if str(x.get("side") or "").strip()}
        side = "MIX" if len(sides) > 1 else (next(iter(sides)) if sides else "")
        clusters.append(
            LiveCluster(
                key=k,
                symbol=sym,
                opened_at=float(opened_at),
                closed_at=float(closed_at),
                pnl_usd=pnl_sum,
                outcome=outc,
                side=side,
                n_trades=len(items),
                order_ids=[int(x.get("order_id") or 0) for x in items if int(x.get("order_id") or 0) > 0],
                client_order_ids=[str(x.get("client_order_id") or "").strip() for x in items if str(x.get("client_order_id") or "").strip()],
                open_client_order_ids=[str(x.get("open_client_order_id") or "").strip() for x in items if str(x.get("open_client_order_id") or "").strip()],
                signal_types=[str(x.get("signal_type") or "").strip() for x in items if str(x.get("signal_type") or "").strip()],
            )
        )
    clusters.sort(key=lambda c: (c.closed_at, c.key))
    return clusters


def _match_by_cluster_opened_at(
    offline: list[OfflineTrade],
    clusters: list[LiveCluster],
    *,
    max_delta_sec: float,
) -> tuple[list[dict[str, Any]], list[OfflineTrade], list[LiveCluster]]:
    used: set[int] = set()
    pairs: list[dict[str, Any]] = []
    for ot in offline:
        best_i = -1
        best_score = 1e18
        ot_entry_s = ot.entry_ts_ms / 1000.0
        ot_exit_s = ot.exit_ts_ms / 1000.0
        for i, c in enumerate(clusters):
            if i in used:
                continue
            dt_open = abs(float(c.opened_at) - ot_entry_s) if c.opened_at > 0 else None
            dt_close = abs(float(c.closed_at) - ot_exit_s)
            side_pen = 0.0
            if ot.side and c.side:
                if str(ot.side).upper().strip() in {"LONG", "SHORT"} and str(c.side).upper().strip() in {"BUY", "SELL"}:
                    pass
                elif str(ot.side).upper().strip() != str(c.side).upper().strip():
                    side_pen = 300.0
            if dt_open is None:
                score = dt_close + side_pen
            else:
                score = (dt_open + 0.2 * dt_close + side_pen) if dt_open <= float(max_delta_sec) else (dt_close + side_pen)
            if score < best_score:
                best_score = score
                best_i = i
        if best_i >= 0:
            c = clusters[best_i]
            dt_open = abs(float(c.opened_at) - ot_entry_s) if c.opened_at > 0 else None
            dt_close = abs(float(c.closed_at) - ot_exit_s)
            ok = (dt_open is not None and dt_open <= float(max_delta_sec)) or (dt_close <= float(max_delta_sec))
            if ok:
                used.add(best_i)
                pairs.append(
                    {
                        "dt_open_sec": None if dt_open is None else round(dt_open, 1),
                        "dt_close_sec": round(dt_close, 1),
                        "offline": {
                            "entry_utc": _ms_to_iso(ot.entry_ts_ms),
                            "exit_utc": _ms_to_iso(ot.exit_ts_ms),
                            "side": ot.side,
                            "pnl_r": round(ot.pnl_r, 4),
                            "outcome": "tp" if ot.pnl_r > 0 else "sl",
                        },
                        "live_cluster": {
                            "key": c.key,
                            "opened_utc": _ts_to_iso(float(c.opened_at)),
                            "closed_utc": _ts_to_iso(float(c.closed_at)),
                            "side": c.side,
                            "pnl_usd": round(float(c.pnl_usd), 6),
                            "outcome": c.outcome,
                            "n_trades": int(c.n_trades),
                            "order_ids": c.order_ids[:6],
                            "client_order_ids": c.client_order_ids[:6],
                            "open_client_order_ids": c.open_client_order_ids[:3],
                            "signal_types": c.signal_types[:3],
                        },
                    }
                )

    matched_entry_iso = {p["offline"]["entry_utc"] for p in pairs}
    unmatched_offline = [ot for ot in offline if _ms_to_iso(ot.entry_ts_ms) not in matched_entry_iso]
    unmatched_clusters = [c for i, c in enumerate(clusters) if i not in used]
    return pairs, unmatched_offline, unmatched_clusters


def main() -> None:
    ap = argparse.ArgumentParser(description="Precision diff: live(exchange) vs offline for last 24h")
    ap.add_argument("--coins", type=str, default="AAVE,SUI,ENA,DOGE,ADA,XRP", help="Comma-separated coins")
    ap.add_argument("--hours", type=float, default=24.0)
    ap.add_argument("--start", type=str, default="", help="Local start time, e.g. 2026-04-24 22:00:00 (overrides --hours)")
    ap.add_argument("--end", type=str, default="", help="Local end time, e.g. 2026-04-25 10:00:00 (optional)")
    ap.add_argument(
        "--window-start-utc",
        type=str,
        default="",
        help="与 --window-end-utc 成对使用，ISO8601 UTC，例如 2026-04-24T14:00:00+00:00（覆盖 --hours/--start）",
    )
    ap.add_argument("--window-end-utc", type=str, default="", help="窗口终点 ISO8601 UTC，区间 [start,end)")
    ap.add_argument("--warmup-days", type=int, default=14)
    ap.add_argument("--offline-mode", type=str, default="v4", choices=["v4", "bt", "strategy_chain", "chain"])
    ap.add_argument("--replay-feed", type=str, default="", help="Replay feed snapshot dir (required for strategy_chain mode)")
    ap.add_argument("--max-delta-sec", type=float, default=900.0, help="Match tolerance (seconds)")
    ap.add_argument("--out", type=str, default="", help="Write json path (default: docs/baselines/precision_diff_24h_*.json)")
    args = ap.parse_args()

    ws_utc = str(args.window_start_utc).strip()
    we_utc = str(args.window_end_utc).strip()
    if bool(ws_utc) ^ bool(we_utc):
        raise SystemExit("请同时提供 --window-start-utc 与 --window-end-utc，或留空改用 --hours / --start")

    now = time.time()
    window_end = now
    window_start = now - float(args.hours) * 3600.0
    if ws_utc and we_utc:
        window_start = _parse_iso_utc(ws_utc)
        window_end = _parse_iso_utc(we_utc)
        if window_end <= window_start:
            raise SystemExit("window-end 必须晚于 window-start")
    elif str(args.start).strip():
        ts0 = _parse_local_dt(args.start)
        if ts0 > 0:
            window_start = ts0
            if str(args.end).strip():
                ts1 = _parse_local_dt(args.end)
                if ts1 > ts0:
                    window_end = ts1
            else:
                window_end = now
    start_ms = int(window_start * 1000)
    end_ms = int(window_end * 1000)

    coins = [c.strip().upper() for c in str(args.coins).split(",") if c.strip()]
    stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_path = Path(str(args.out).strip() or f"docs/baselines/precision_diff_24h_{stamp}.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    prev_env = _with_run_env()
    try:
        report: dict[str, Any] = {
            "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
            "window_mode": "fixed_iso_utc" if ws_utc and we_utc else "local_or_rolling",
            "window_start_utc": datetime.fromtimestamp(window_start, tz=timezone.utc).isoformat(),
            "window_end_utc": datetime.fromtimestamp(window_end, tz=timezone.utc).isoformat(),
            "max_delta_sec": float(args.max_delta_sec),
            "warmup_days": int(args.warmup_days),
            "offline_mode": str(args.offline_mode),
            "live_match_signal_types": sorted(EXCHANGE_TRUTH_TYPES),
            "coins": coins,
            "per_coin": [],
        }

        replay_feed = str(getattr(args, "replay_feed", "") or "").strip()
        if replay_feed:
            os.environ["REPLAY_FEED_PATH"] = replay_feed

        state_obj = _load_state()
        bar_open_lifecycle = _build_bar_ts_to_open_lifecycle(state_obj)
        symbol_side_lifecycle_index = _build_symbol_side_lifecycle_index(state_obj)

        top_n = int(os.environ.get("OFFLINE_DAILY_UNIVERSE_TOP_N", os.environ.get("V5_DAILY_UNIVERSE_TOP_N", "0")) or 0)
        if top_n > 0:
            agents = state_obj.get("agents") or {}
            universe_coins = sorted({_symbol_to_coin(s) for s in agents.keys() if str(s).upper().endswith("USDT")})
            if not universe_coins:
                universe_coins = sorted(set(coins))
            warmup_start_ms = int(start_ms) - int(max(1, int(args.warmup_days)) * 86400 * 1000)
            coin_inputs: dict[str, dict] = {}
            for c in universe_coins:
                if c not in run_v5.COIN_MAP:
                    continue
                df_all = run_v5.load_data(c).sort("timestamp")
                df_u = df_all.filter((pl.col("timestamp") >= int(warmup_start_ms)) & (pl.col("timestamp") < int(end_ms)))
                if len(df_u) < 500:
                    continue
                ind_u = precompute(df_u)
                coin_inputs[c] = {
                    "timestamps_ms": df_u["timestamp"].to_numpy().astype("int64"),
                    "close": ind_u["c"],
                    "h_max_4h": ind_u["h_max_4h"],
                    "l_min_4h": ind_u["l_min_4h"],
                    "vol_ratio": ind_u["vol_ratio"],
                    "omega": ind_u["omega"],
                    "atr": ind_u["atr"],
                }
            if coin_inputs:
                selected_by_date, _ = build_daily_top_n_universe(coin_inputs, int(top_n))
                os.environ["OFFLINE_UNIVERSE_SELECTED_BY_DATE_JSON"] = json.dumps(
                    {k: sorted(list(v)) for k, v in selected_by_date.items()},
                    ensure_ascii=False,
                )

        mode = str(args.offline_mode or "v4").strip().lower()
        offline_chain_by_coin: dict[str, list[OfflineTrade]] = {}
        if mode in {"strategy_chain", "chain"}:
            replay_feed_dir = str(os.environ.get("REPLAY_FEED_PATH", "") or "").strip()
            if not replay_feed_dir:
                raise SystemExit("strategy_chain 模式必须提供 --replay-feed 或设置 REPLAY_FEED_PATH")
            allow_tiers = str(os.environ.get("OPEN_ALLOW_TIERS", "SAB") or "SAB").strip()
            daily_top_n = int(os.environ.get("V5_DAILY_UNIVERSE_TOP_N", "0") or 0)
            enable_btc = str(os.environ.get("V5_DISABLE_BTC_GATES", "0") or "0").strip().lower() not in {"1", "true", "yes", "y", "on"}
            enable_grm = str(os.environ.get("V5_DISABLE_GRM", "0") or "0").strip().lower() not in {"1", "true", "yes", "y", "on"}
            wallet_balance_usd = float(os.environ.get("WALLET_BALANCE_USD", "1000") or 1000.0)
            default_leverage = int(os.environ.get("LEVERAGE", os.environ.get("DEFAULT_LEVERAGE", "60")) or 60)
            max_notional = float(os.environ.get("MAX_NOTIONAL_USD_PER_TRADE", os.environ.get("MAX_NOTIONAL_USD", "0")) or 0.0)
            warmup_bars = int(os.environ.get("STRATEGY_CHAIN_WARMUP_BARS", "240") or 240)
            s_thr = float(os.environ.get("SIGNAL_TIER_S_OMEGA", "2.0") or 2.0)
            a_thr = float(os.environ.get("SIGNAL_TIER_A_OMEGA", "1.0") or 1.0)
            offline_chain_by_coin = _offline_trades_strategy_chain_all(
                coins,
                start_ms=start_ms,
                end_ms=end_ms,
                replay_feed_dir=replay_feed_dir,
                bar_open_lifecycle=bar_open_lifecycle,
                symbol_side_lifecycle_index=symbol_side_lifecycle_index,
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
            )

        for coin in coins:
            sym = _coin_to_symbol(coin)
            if mode in {"strategy_chain", "chain"}:
                off = list(offline_chain_by_coin.get(coin) or [])
            elif mode == "bt":
                off = _offline_trades_last24h(coin, start_ms=start_ms, end_ms=end_ms, warmup_days=int(args.warmup_days))
            else:
                off = _offline_trades_v4(coin, start_ms=start_ms, end_ms=end_ms, warmup_days=int(args.warmup_days))
            live = _load_live_hist(sym, window_start_s=window_start, window_end_s=window_end, exchange_truth_only=True)
            live_other = _load_live_window_other(sym, window_start_s=window_start, window_end_s=window_end)
            live_by_key: dict[str, dict[str, Any]] = {}
            if mode in {"strategy_chain", "chain"}:
                for t in live:
                    k = (
                        str(t.get("open_client_order_id") or "").strip()
                        or str(t.get("position_lifecycle_id") or "").strip()
                        or str(t.get("client_order_id") or "").strip()
                        or str(t.get("close_client_order_id") or "").strip()
                    )
                    if not k:
                        continue
                    live_by_key[k] = t
            else:
                for t in live:
                    k = str(t.get("close_client_order_id") or t.get("client_order_id") or "").strip()
                    if not k:
                        continue
                    live_by_key[k] = t
            offline_by_key: dict[str, OfflineTrade] = {}
            for t in off:
                if mode in {"strategy_chain", "chain"}:
                    k = str(getattr(t, "lifecycle_id", "") or "").strip() or str(getattr(t, "open_client_order_id", "") or "").strip()
                else:
                    k = str(getattr(t, "close_client_order_id", "") or "").strip()
                if not k:
                    continue
                offline_by_key[k] = t
            matched_keys = sorted(set(live_by_key.keys()).intersection(set(offline_by_key.keys())))
            mismatch = 0
            pairs: list[dict[str, Any]] = []
            for k in matched_keys[:30]:
                ot = offline_by_key[k]
                lt = live_by_key[k]
                off_outcome = "tp" if float(getattr(ot, "pnl_r", 0.0) or 0.0) > 0 else "sl"
                live_outcome = str(lt.get("outcome") or "").lower().strip()
                if off_outcome != live_outcome:
                    mismatch += 1
                pairs.append(
                    {
                        "key": k,
                        "offline": {
                            "entry_utc": _ms_to_iso(int(ot.entry_ts_ms)),
                            "exit_utc": _ms_to_iso(int(ot.exit_ts_ms)),
                            "side": str(ot.side),
                            "pnl_r": round(float(ot.pnl_r), 6),
                            "open_client_order_id": str(getattr(ot, "open_client_order_id", "") or ""),
                            "close_client_order_id": str(getattr(ot, "close_client_order_id", "") or ""),
                            "outcome": off_outcome,
                        },
                        "live": {
                            "opened_utc": _ts_to_iso(float(lt.get("opened_at") or 0.0)),
                            "closed_utc": _ts_to_iso(float(lt.get("closed_at") or 0.0)),
                            "side": str(lt.get("side") or ""),
                            "outcome": live_outcome,
                            "pnl_usd": float(lt.get("pnl_usd") or 0.0),
                            "open_client_order_id": str(lt.get("open_client_order_id") or ""),
                            "close_client_order_id": str(lt.get("close_client_order_id") or ""),
                            "position_lifecycle_id": str(lt.get("position_lifecycle_id") or ""),
                            "signal_type": str(lt.get("signal_type") or ""),
                        },
                    }
                )
            uo = [t for k, t in offline_by_key.items() if k not in set(matched_keys)]
            uc_keys = [k for k in live_by_key.keys() if k not in set(matched_keys)]

            report["per_coin"].append(
                {
                    "coin": coin,
                    "symbol": sym,
                    "offline_trades": len(off),
                    "live_exchange_truth_trades": len(live),
                    "live_non_exchange_trades_in_window": len(live_other),
                    "live_clusters": int(len(live_by_key)),
                    "matched": int(len(matched_keys)),
                    "mismatch_outcome": mismatch,
                    "live_other_trades_sample": [
                        {
                            "closed_utc": _ts_to_iso(float(t.get("closed_at") or 0.0)),
                            "opened_utc": _ts_to_iso(float(t.get("opened_at") or 0.0)),
                            "signal_type": str(t.get("signal_type") or ""),
                            "side": str(t.get("side") or ""),
                            "outcome": str(t.get("outcome") or ""),
                            "pnl_usd": float(t.get("pnl_usd") or 0.0),
                        }
                        for t in live_other[:8]
                    ],
                    "pairs": pairs[:30],
                    "unmatched_offline_sample": [
                        {
                            "entry_utc": _ms_to_iso(t.entry_ts_ms),
                            "exit_utc": _ms_to_iso(t.exit_ts_ms),
                            "side": t.side,
                            "pnl_r": round(t.pnl_r, 4),
                            "close_client_order_id": str(getattr(t, "close_client_order_id", "") or ""),
                        }
                        for t in uo[:12]
                    ],
                    "unmatched_live_clusters_sample": [
                        {
                            "key": k,
                            "opened_utc": _ts_to_iso(float(live_by_key[k].get("opened_at") or 0.0)),
                            "closed_utc": _ts_to_iso(float(live_by_key[k].get("closed_at") or 0.0)),
                            "side": str(live_by_key[k].get("side") or ""),
                            "pnl_usd": round(float(live_by_key[k].get("pnl_usd") or 0.0), 6),
                            "outcome": str(live_by_key[k].get("outcome") or ""),
                            "client_order_id": str(live_by_key[k].get("client_order_id") or ""),
                            "open_client_order_id": str(live_by_key[k].get("open_client_order_id") or ""),
                            "close_client_order_id": str(live_by_key[k].get("close_client_order_id") or ""),
                            "position_lifecycle_id": str(live_by_key[k].get("position_lifecycle_id") or ""),
                            "signal_type": str(live_by_key[k].get("signal_type") or ""),
                        }
                        for k in uc_keys[:12]
                    ],
                }
            )

        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote {out_path}", flush=True)
    finally:
        _restore_env(prev_env)


if __name__ == "__main__":
    main()
