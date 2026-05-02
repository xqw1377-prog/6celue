from __future__ import annotations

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
import logging as _logging


STATE_PATH = ROOT / "state_live" / "state.json"


class RejectCapture(_logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=_logging.DEBUG)
        self.counter: Counter = Counter()

    def emit(self, record: _logging.LogRecord) -> None:
        msg = record.getMessage()
        if "ENTRY_REJECTED" not in msg and "VPE_REJECTED" not in msg:
            return
        idx = msg.find("Reason:")
        if idx >= 0:
            reason = msg[idx + len("Reason:") :].strip().rstrip("]").strip()
            reason = reason.split("|")[0].strip()[:120]
            self.counter[reason] += 1
        else:
            self.counter["(no-reason)"] += 1

    def reset(self) -> None:
        self.counter = Counter()


@dataclass
class DivergenceRow:
    coin: str
    symbol: str
    live_v5_trades: int
    live_v5_wr_pct: float
    offline_trades: int
    offline_wr_pct: float
    replay_open_count: int
    only_offline_entries: int
    only_replay_entries: int
    first_offline_only_utc: str
    first_replay_only_utc: str
    live_first_action: str
    live_first_reason: str
    top_live_reject_reasons: list[tuple[str, int]]
    top_live_filter_reasons: list[tuple[str, int]]
    top_replay_reject_reasons: list[tuple[str, int]]


def _symbol_to_coin(sym: str) -> str:
    s = str(sym or "").upper().strip()
    return s[:-4] if s.endswith("USDT") else s


def _fmt_utc(ts: int | float | None) -> str:
    if not ts:
        return ""
    val = float(ts)
    if val > 1e12:
        val /= 1000.0
    return datetime.fromtimestamp(val, tz=timezone.utc).isoformat()


def _load_state() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return {}
    return json.loads(STATE_PATH.read_text(encoding="utf-8"))


def _collect_live_symbol(state: dict[str, Any], symbol: str, start_s: float, end_s: float) -> dict[str, Any]:
    sym = symbol.upper()
    trades = []
    v5_trades = []
    for t in state.get("trades", []) or []:
        if str(t.get("symbol") or "").upper() != sym:
            continue
        closed_at = float(t.get("closed_at") or 0.0)
        if not (start_s <= closed_at < end_s):
            continue
        trades.append(t)
        if str(t.get("signal_type") or "").upper() == "V5":
            v5_trades.append(t)

    wins = sum(1 for t in v5_trades if str(t.get("outcome") or "").lower() == "tp")
    v5_wr = (wins / len(v5_trades) * 100.0) if v5_trades else 0.0

    sigs = []
    rej = Counter()
    filt = Counter()
    for s in state.get("signals", []) or []:
        if str(s.get("symbol") or "").upper() != sym:
            continue
        ts = float(s.get("timestamp") or 0.0)
        if not (start_s <= ts < end_s):
            continue
        sigs.append(s)
        action = str(s.get("action") or "").lower()
        reason = str(s.get("reason") or "").split("|")[0].strip()[:120] or "(empty)"
        if action == "rejected":
            rej[reason] += 1
        elif action == "filtered":
            filt[reason] += 1

    sigs.sort(key=lambda x: float(x.get("timestamp") or 0.0))
    first_action = str(sigs[0].get("action") or "") if sigs else ""
    first_reason = str(sigs[0].get("reason") or "") if sigs else ""

    return {
        "trades": trades,
        "v5_trades": v5_trades,
        "v5_wr_pct": round(v5_wr, 2),
        "top_rej": rej.most_common(8),
        "top_filt": filt.most_common(8),
        "first_action": first_action,
        "first_reason": first_reason,
    }


def _collect_offline_symbol(coin: str, start_ms: int, end_ms: int) -> dict[str, Any]:
    prev_start = os.environ.get("BACKTEST_START_TS_MS")
    prev_end = os.environ.get("BACKTEST_END_TS_MS")
    os.environ["BACKTEST_START_TS_MS"] = str(int(start_ms))
    os.environ["BACKTEST_END_TS_MS"] = str(int(end_ms))

    try:
        cfg = run_v5.load_config(coin)
        sig = cfg["signal"]
        ex = cfg.get("exit_rules") or cfg.get("exit") or {}
        df = run_v5.load_data(coin)
        if len(df) < 200:
            return {"entries_ms": [], "trades": 0, "wr_pct": 0.0}

        ind = precompute(df)
        sig_r, sig_s = gen_edge_touch_signals(ind["h_max_4h"], ind["l_min_4h"], ind["c"], sig["edge_threshold"])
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

        prs, _sig_i, entry_i, exit_i, _sides = bt_v4_entrybars_trace(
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

        ts = df["timestamp"].to_numpy()
        entry_ts = ts[entry_i] if len(entry_i) else []
        exit_ts = ts[exit_i] if len(exit_i) else []
        prs_arr = prs if len(prs) else []
        mask = (exit_ts >= int(start_ms)) & (exit_ts < int(end_ms)) if len(exit_ts) else []
        prs_w = prs_arr[mask] if len(exit_ts) else []
        entries_w = entry_ts[mask] if len(exit_ts) else []

        trades = int(len(prs_w))
        wins = int((prs_w > 0).sum()) if trades else 0
        wr = (wins / trades * 100.0) if trades else 0.0
        return {
            "entries_ms": [int(x) for x in list(entries_w)],
            "trades": trades,
            "wr_pct": round(wr, 2),
        }
    finally:
        if prev_start is None:
            os.environ.pop("BACKTEST_START_TS_MS", None)
        else:
            os.environ["BACKTEST_START_TS_MS"] = prev_start
        if prev_end is None:
            os.environ.pop("BACKTEST_END_TS_MS", None)
        else:
            os.environ["BACKTEST_END_TS_MS"] = prev_end


def _replay_symbol(coin: str, start_ms: int, warmup_bars: int = 2000) -> dict[str, Any]:
    cfg_name, _pq_name = run_v5.COIN_MAP[coin]
    cfg_path = ROOT / "config" / "strategies" / cfg_name
    warm_cutoff = int(start_ms) - int(warmup_bars) * 3 * 60 * 1000
    prev_start = os.environ.get("BACKTEST_START_TS_MS")
    try:
        os.environ["BACKTEST_START_TS_MS"] = str(int(warm_cutoff))
        # NOTE: run_v5.load_data honors REPLAY_FEED_PATH, so replay source is shared with parity snapshot mode.
        df_all = run_v5.load_data(coin).sort("timestamp")
    finally:
        if prev_start is None:
            os.environ.pop("BACKTEST_START_TS_MS", None)
        else:
            os.environ["BACKTEST_START_TS_MS"] = prev_start
    feed = df_all
    if len(feed) == 0:
        return {"open_ms": [], "top_rej": [], "gate_probe": {"checked": 0, "blocked": 0, "top_reasons": []}}

    trader = V4LiveTrader.from_config(str(cfg_path), coin=coin)
    logger = _logging.getLogger("diagnostics")
    cap = RejectCapture()
    logger.addHandler(cap)
    logger.setLevel(_logging.DEBUG)
    cap.reset()

    opens: list[int] = []
    gate_reasons: Counter = Counter()
    gate_checked = 0
    gate_blocked = 0
    try:
        for r in feed.to_dicts():
            ts = int(r["timestamp"])
            if ts == int(start_ms):
                cap.reset()
            bar = Bar(
                timestamp=str(ts),
                open=float(r["open"]),
                high=float(r["high"]),
                low=float(r["low"]),
                close=float(r["close"]),
                volume=float(r["volume"]),
            )
            evts = trader.on_bar(bar)
            if ts < int(start_ms):
                continue
            # Reuse shared gate checker for replay diagnostics (parity with live gate logic).
            gate_checked += 1
            pending_side = str(getattr(trader, "_pending_signal_side", "") or "").upper().strip()
            pending_side = "LONG" if pending_side in {"LONG", "BUY"} else ("SHORT" if pending_side in {"SHORT", "SELL"} else "")
            gate_pass, gate_reason = check_all_gates(
                coin=coin,
                new_side=pending_side or "LONG",
                existing_side="",
                existing_amt=0.0,
                btc_ready=True,
                qty=1.0,
                price=float(r["close"]),
                min_notional=0.0,
            )
            if not gate_pass:
                gate_blocked += 1
                gate_reasons[gate_reason] += 1
            for e in evts:
                if e.event in (EventType.OPEN_LONG, EventType.OPEN_SHORT):
                    opens.append(ts)
        return {
            "open_ms": opens,
            "top_rej": cap.counter.most_common(12),
            "gate_probe": {
                "checked": int(gate_checked),
                "blocked": int(gate_blocked),
                "top_reasons": gate_reasons.most_common(8),
            },
        }
    finally:
        logger.removeHandler(cap)


def _first_only(a: list[int], b: list[int]) -> int | None:
    sb = set(int(x) for x in b)
    for x in sorted(int(v) for v in a):
        if x not in sb:
            return x
    return None


def run_diag(coins: list[str], hours: float) -> dict[str, Any]:
    now_s = time.time()
    start_s = now_s - float(hours) * 3600.0
    start_ms = int(start_s * 1000)
    end_ms = int(now_s * 1000)

    state = _load_state()
    rows: list[dict[str, Any]] = []
    for coin in coins:
        coin_u = coin.upper()
        if coin_u not in run_v5.COIN_MAP:
            continue
        symbol = f"{coin_u}USDT"
        live = _collect_live_symbol(state, symbol, start_s, now_s)
        off = _collect_offline_symbol(coin_u, start_ms, end_ms)
        rep = _replay_symbol(coin_u, start_ms=start_ms, warmup_bars=2000)

        off_entries = [int(x) for x in off["entries_ms"]]
        rep_entries = [int(x) for x in rep["open_ms"]]
        first_off_only = _first_only(off_entries, rep_entries)
        first_rep_only = _first_only(rep_entries, off_entries)

        row = DivergenceRow(
            coin=coin_u,
            symbol=symbol,
            live_v5_trades=len(live["v5_trades"]),
            live_v5_wr_pct=float(live["v5_wr_pct"]),
            offline_trades=int(off["trades"]),
            offline_wr_pct=float(off["wr_pct"]),
            replay_open_count=len(rep_entries),
            only_offline_entries=len(set(off_entries) - set(rep_entries)),
            only_replay_entries=len(set(rep_entries) - set(off_entries)),
            first_offline_only_utc=_fmt_utc(first_off_only),
            first_replay_only_utc=_fmt_utc(first_rep_only),
            live_first_action=live["first_action"],
            live_first_reason=live["first_reason"][:180],
            top_live_reject_reasons=live["top_rej"],
            top_live_filter_reasons=live["top_filt"],
            top_replay_reject_reasons=rep["top_rej"],
        )
        rows.append(row.__dict__)

    return {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "window_hours": float(hours),
        "window_start_utc": _fmt_utc(start_s),
        "window_end_utc": _fmt_utc(now_s),
        "rows": rows,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Find first divergence between run_v5 offline and replay/live")
    ap.add_argument("--coin", nargs="+", default=["ENA", "DOGE", "AAVE"])
    ap.add_argument("--hours", type=float, default=48.0)
    ap.add_argument("--out", type=str, default="")
    args = ap.parse_args()

    report = run_diag([c.upper() for c in args.coin], float(args.hours))
    out = Path(str(args.out).strip() or f"outputs/diag_first_divergence_{int(time.time())}.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"Wrote {out}")
    for r in report["rows"]:
        print(
            f"{r['coin']}: live_v5={r['live_v5_trades']}@{r['live_v5_wr_pct']:.1f}% "
            f"offline={r['offline_trades']}@{r['offline_wr_pct']:.1f}% replay_open={r['replay_open_count']} "
            f"off_only={r['only_offline_entries']} rep_only={r['only_replay_entries']}"
        )
        if r["first_offline_only_utc"]:
            print(f"  first_offline_only={r['first_offline_only_utc']}")
        if r["first_replay_only_utc"]:
            print(f"  first_replay_only={r['first_replay_only_utc']}")


if __name__ == "__main__":
    main()
