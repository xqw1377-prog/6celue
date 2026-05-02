from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_v5
from engine.gate_checks import check_all_gates
from engine.backtest import (
    bt_v4_entrybars_trace,
    filter_signals_post_vpe,
    gen_edge_touch_signals,
    precompute,
    vpe_filter_signals,
)
from engine.trader import Bar, EventType, V4LiveTrader


def _fmt_utc_ms(ms: int | None) -> str:
    if ms is None:
        return ""
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).isoformat()


def _collect_offline_entries(coin: str, start_ms: int, end_ms: int) -> tuple[list[dict[str, int]], pl.DataFrame, dict]:
    prev_start = os.environ.get("BACKTEST_START_TS_MS")
    prev_end = os.environ.get("BACKTEST_END_TS_MS")
    os.environ["BACKTEST_START_TS_MS"] = str(int(start_ms))
    os.environ["BACKTEST_END_TS_MS"] = str(int(end_ms))
    try:
        cfg = run_v5.load_config(coin)
        sig = cfg["signal"]
        ex = cfg["exit_rules"]
        df = run_v5.load_data(coin)
        ind = precompute(df)

        sig_r, sig_s = gen_edge_touch_signals(ind["h_max_4h"], ind["l_min_4h"], ind["c"], float(sig["edge_threshold"]))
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
            float(sig["omega_range"][0]),
            float(sig["omega_range"][1]),
            float(sig["volume_ratio_max"]),
            bool(sig.get("kappa_direction_filter", False)),
            bool(sig.get("adx_filter", False)),
            float(sig.get("adx_threshold", 25.0)),
        )

        confirm = int(ex.get("confirm_bars", 1))
        entry_r = (sig_r + confirm).astype("int64")
        prs, _sb, entry_i, exit_i, _side = bt_v4_entrybars_trace(
            ind["h"],
            ind["lo"],
            ind["c"],
            ind["o"],
            sig_r.astype("int64"),
            entry_r,
            sig_s.astype("int64"),
            float(ex["atr_sl_multiplier"]),
            int(ex.get("atr_period", 60)),
            float(ex["trailing_step"]),
            float(ex["max_rr"]),
            int(ex["cooldown_bars"]),
            int(ex["max_hold_bars"]),
            float(cfg["cost_model"]["total_per_side"]),
        )

        if len(prs) == 0:
            return [], df, ind
        ts = df["timestamp"].to_numpy().astype("int64")
        exit_ts = ts[exit_i]
        entry_ts = ts[entry_i]
        sig_ts = ts[_sb]
        mask = (exit_ts >= int(start_ms)) & (exit_ts < int(end_ms))
        rows = []
        for s, e, x in zip(sig_ts[mask], entry_ts[mask], exit_ts[mask]):
            rows.append({"sig_ms": int(s), "entry_ms": int(e), "exit_ms": int(x)})
        return rows, df, ind
    finally:
        if prev_start is None:
            os.environ.pop("BACKTEST_START_TS_MS", None)
        else:
            os.environ["BACKTEST_START_TS_MS"] = prev_start
        if prev_end is None:
            os.environ.pop("BACKTEST_END_TS_MS", None)
        else:
            os.environ["BACKTEST_END_TS_MS"] = prev_end


def _find_first_offline_only(offline_signal_ms: list[int], replay_entries: list[int]) -> int | None:
    replay_set = set(int(x) for x in replay_entries)
    for x in sorted(int(v) for v in offline_signal_ms):
        if x not in replay_set:
            return x
    return None


def _replay_and_capture(coin: str, start_ms: int, target_ms: int, warmup_bars: int = 2000) -> dict[str, Any]:
    cfg_name, _pq_name = run_v5.COIN_MAP[coin]
    cfg_path = ROOT / "config" / "strategies" / cfg_name
    warm_cutoff = int(start_ms) - int(warmup_bars) * 3 * 60 * 1000
    prev_start = os.environ.get("BACKTEST_START_TS_MS")
    try:
        os.environ["BACKTEST_START_TS_MS"] = str(int(warm_cutoff))
        # NOTE: run_v5.load_data honors REPLAY_FEED_PATH, so replay source is shared with parity snapshot mode.
        feed = run_v5.load_data(coin).sort("timestamp")
    finally:
        if prev_start is None:
            os.environ.pop("BACKTEST_START_TS_MS", None)
        else:
            os.environ["BACKTEST_START_TS_MS"] = prev_start

    trader = V4LiveTrader.from_config(str(cfg_path), coin=coin)
    opens: list[int] = []
    capture: dict[str, Any] = {}
    found = False

    for r in feed.to_dicts():
        ts = int(r["timestamp"])
        bar = Bar(
            timestamp=str(ts),
            open=float(r["open"]),
            high=float(r["high"]),
            low=float(r["low"]),
            close=float(r["close"]),
            volume=float(r["volume"]),
        )
        evts = trader.on_bar(bar)
        for e in evts:
            if e.event in (EventType.OPEN_LONG, EventType.OPEN_SHORT):
                opens.append(ts)

        if ts == int(target_ms):
            found = True
            pending_side_raw = str(getattr(trader, "_pending_signal_side", "") or "").upper().strip()
            pending_side = "LONG" if pending_side_raw in {"LONG", "BUY"} else ("SHORT" if pending_side_raw in {"SHORT", "SELL"} else "LONG")
            gate_pass, gate_reason = check_all_gates(
                coin=coin,
                new_side=pending_side,
                existing_side="",
                existing_amt=0.0,
                btc_ready=True,
                qty=1.0,
                price=float(r["close"]),
                min_notional=0.0,
            )
            capture = {
                "omega": float(getattr(trader, "_cur_omega", float("nan"))),
                "vol_ratio": float(getattr(trader, "_cur_vol_ratio", float("nan"))),
                "kappa_mom5": float(getattr(trader, "_cur_kappa_mom5", float("nan"))),
                "h_max_4h": float(getattr(trader, "_cur_h_max_4h", float("nan"))),
                "l_min_4h": float(getattr(trader, "_cur_l_min_4h", float("nan"))),
                "is_event": bool(getattr(trader, "_cur_is_event", False)),
                "last_open_block_reason": str(getattr(trader, "_last_open_block_reason", "")),
                "vpe_decision": str(getattr(trader, "_last_vpe_decision", "")),
                "amp_ready": bool(getattr(trader, "_amp_buf").ready),
                "vol_buf_total": float(getattr(trader, "_vol_buf").total),
                "omega_low_eff": float(getattr(trader, "omega_low") * getattr(trader, "omega_low_mult")),
                "omega_high_eff": float(getattr(trader, "omega_high") * getattr(trader, "omega_high_mult")),
                "events_at_bar": [str(e.event.value) for e in evts],
                "bar_idx": int(getattr(trader, "_bar_idx", -1)),
                "confirm_bars": int(getattr(trader, "confirm_bars", 0)),
                "pending_signal_bar": int(getattr(trader, "_pending_signal_bar", -1)),
                "pending_signal_side": str(getattr(trader, "_pending_signal_side", "")),
                "shared_gate_eval": {
                    "passed": bool(gate_pass),
                    "reason": str(gate_reason),
                },
            }
            break

    return {"replay_entries_ms": opens, "capture_at_target": capture, "target_found": found}


def _offline_feature_at_ts(df: pl.DataFrame, ind: dict, ts_ms: int) -> dict[str, Any]:
    ts = df["timestamp"].to_numpy().astype("int64")
    pos = int((ts == int(ts_ms)).argmax()) if (ts == int(ts_ms)).any() else -1
    if pos < 0:
        return {"found": False}
    return {
        "found": True,
        "index": pos,
        "omega": float(ind["omega"][pos]),
        "vol_ratio": float(ind["vol_ratio"][pos]),
        "kappa_mom5": float(ind["kappa_mom5"][pos]),
        "h_max_4h": float(ind["h_max_4h"][pos]),
        "l_min_4h": float(ind["l_min_4h"][pos]),
        "is_event": bool(ind["is_event"][pos]),
        "close": float(ind["c"][pos]),
        "open": float(ind["o"][pos]),
        "high": float(ind["h"][pos]),
        "low": float(ind["lo"][pos]),
        "volume": float(ind["v"][pos]),
    }


def run_diag(coins: list[str], hours: float) -> dict[str, Any]:
    now_s = time.time()
    start_s = now_s - float(hours) * 3600.0
    start_ms = int(start_s * 1000)
    end_ms = int(now_s * 1000)
    rows: list[dict[str, Any]] = []

    for coin in coins:
        c = coin.upper()
        if c not in run_v5.COIN_MAP:
            continue
        offline_rows, df, ind = _collect_offline_entries(c, start_ms, end_ms)
        offline_sig_ms = [int(x["sig_ms"]) for x in offline_rows]
        replay = _replay_and_capture(c, start_ms=start_ms, target_ms=offline_sig_ms[0] if offline_sig_ms else start_ms)
        first_off_only = _find_first_offline_only(offline_sig_ms, replay["replay_entries_ms"])
        if first_off_only is not None:
            replay = _replay_and_capture(c, start_ms=start_ms, target_ms=first_off_only)
        off_feat = _offline_feature_at_ts(df, ind, first_off_only) if first_off_only is not None else {"found": False}

        rows.append(
            {
                "coin": c,
                "window_start_utc": _fmt_utc_ms(start_ms),
                "window_end_utc": _fmt_utc_ms(end_ms),
                "offline_entries_count": len(offline_rows),
                "replay_entries_count": len(replay["replay_entries_ms"]),
                "offline_rows": offline_rows[:20],
                "first_offline_only_ms": first_off_only,
                "first_offline_only_utc": _fmt_utc_ms(first_off_only),
                "offline_features_at_first_offline_only": off_feat,
                "replay_capture_at_first_offline_only": replay["capture_at_target"],
                "replay_target_found": replay["target_found"],
            }
        )

    return {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "window_hours": float(hours),
        "rows": rows,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Inspect bar-level feature divergence at first offline-only entry")
    ap.add_argument("--coin", nargs="+", default=["ENA", "DOGE", "AAVE"])
    ap.add_argument("--hours", type=float, default=48.0)
    ap.add_argument("--out", type=str, default="")
    args = ap.parse_args()

    report = run_diag([c.upper() for c in args.coin], float(args.hours))
    out = Path(str(args.out).strip() or f"outputs/diag_divergence_bar_values_{int(time.time())}.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out}")
    for r in report["rows"]:
        print(
            f"{r['coin']}: offline_entries={r['offline_entries_count']} replay_entries={r['replay_entries_count']} "
            f"first_offline_only={r['first_offline_only_utc']}"
        )


if __name__ == "__main__":
    main()
