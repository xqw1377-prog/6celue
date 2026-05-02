"""Forensic check for the 'all-short losing streak' incident.

Reads state_live/state.json + event_state.json and prints:
  - event_state snapshot
  - last 24h trades, grouped by side and signal_type
  - last 24h executed signals (reject_reason context incl btc_master, symbol_bias)
  - orphan-vs-managed positions
"""
from __future__ import annotations
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "state_live" / "state.json"
EVT = ROOT / "state_live" / "event_state.json"


def _ts(ts: float) -> str:
    if not ts:
        return "-"
    return time.strftime("%m-%d %H:%M:%S", time.localtime(float(ts)))


def main() -> None:
    if not STATE.exists():
        print(f"[ERR] {STATE} not found")
        sys.exit(1)
    data = json.loads(STATE.read_text(encoding="utf-8"))
    now = time.time()
    lookback = 24 * 3600
    t_from = now - lookback

    print("=" * 70)
    print(f"State file:    {STATE}")
    print(f"last_update:   {_ts(data.get('last_update', 0))}")
    print(f"system_start:  {_ts(data.get('system_start_time', 0))}")
    print(f"dry_run:       {data.get('dry_run')}")
    print()

    # event_state
    evt = data.get("event_state") or {}
    if EVT.exists():
        try:
            evt = {**evt, **json.loads(EVT.read_text(encoding="utf-8"))}
        except Exception:
            pass
    print("-- event_state --")
    for k in ("mode", "execution_mode", "requested_by", "bias", "confidence",
             "ready_to_execute", "reason", "bias_reason", "updated_at",
             "last_applied_at", "status", "message"):
        v = evt.get(k)
        if k in ("updated_at", "last_applied_at"):
            v = _ts(float(v or 0))
        print(f"  {k:<18}= {v}")
    print()

    # trades last 24h
    trades = [t for t in data.get("trades", []) if float(t.get("closed_at") or 0) >= t_from]
    trades.sort(key=lambda t: float(t.get("closed_at") or 0))

    by_type: Counter = Counter()
    by_side: Counter = Counter()
    by_side_type: Counter = Counter()
    per_symbol: dict[str, list[dict]] = defaultdict(list)
    total_pnl = 0.0
    wins = losses = 0
    for t in trades:
        st = str(t.get("signal_type") or "").upper()
        side = str(t.get("side") or "").upper()
        pnl = float(t.get("pnl_usd") or 0.0)
        by_type[st] += 1
        by_side[side] += 1
        by_side_type[(side, st)] += 1
        per_symbol[t.get("symbol", "")].append(t)
        total_pnl += pnl
        if str(t.get("outcome") or "") == "tp":
            wins += 1
        elif str(t.get("outcome") or "") == "sl":
            losses += 1

    print(f"-- trades last 24h --  count={len(trades)}  pnl=${total_pnl:.2f}  wins={wins} losses={losses}")
    print(f"  by signal_type: {dict(by_type)}")
    print(f"  by side:        {dict(by_side)}")
    print(f"  by (side,type): {dict(by_side_type)}")
    print()

    # pure V5 (non-sync) breakdown
    pure = [t for t in trades if str(t.get("signal_type") or "").upper() == "V5"]
    p_wins = sum(1 for t in pure if t.get("outcome") == "tp")
    p_loss = sum(1 for t in pure if t.get("outcome") == "sl")
    p_pnl = sum(float(t.get("pnl_usd") or 0) for t in pure)
    p_sides = Counter(str(t.get("side") or "").upper() for t in pure)
    print(f"-- trades last 24h: pure V5 only --  count={len(pure)}  pnl=${p_pnl:.2f}  wins={p_wins} losses={p_loss}")
    print(f"  sides: {dict(p_sides)}")
    print()

    # signals last 24h
    sigs = [s for s in data.get("signals", []) if float(s.get("timestamp") or 0) >= t_from]
    exec_sigs = [s for s in sigs if str(s.get("action") or "") == "executed"]
    print(f"-- signals last 24h --  total={len(sigs)}  executed={len(exec_sigs)}")
    act_counter = Counter(str(s.get("action") or "") for s in sigs)
    print(f"  action breakdown: {dict(act_counter)}")

    # executed signals with BTC master context
    master_ctx: Counter = Counter()
    for s in exec_sigs:
        rr = str(s.get("reject_reason") or "")
        tag = "?"
        if "btc_master=" in rr:
            tag = rr.split("btc_master=", 1)[1].split()[0]
        master_ctx[tag] += 1
    print(f"  executed signals by btc_master: {dict(master_ctx)}")

    side_counter = Counter(str(s.get("side") or "").upper() for s in exec_sigs)
    print(f"  executed signals by side: {dict(side_counter)}")
    print()

    # print last 30 trades
    print("-- last 30 trades --")
    for t in trades[-30:]:
        print(f"  {_ts(t.get('closed_at', 0))}  {t.get('symbol','?'):<10} "
              f"side={str(t.get('side','')):<5} type={str(t.get('signal_type','')):<25} "
              f"pnl={float(t.get('pnl_usd') or 0):+.3f}  outcome={t.get('outcome','?')} "
              f"reason={str(t.get('exit_reason_cn','') or '-')}")
    print()

    # exchange_positions vs managed
    ex_pos = data.get("exchange_positions") or {}
    agents = data.get("agents") or {}
    managed = {sym for sym, a in agents.items() if a.get("position_open")}
    ex_syms = {sym for sym, p in ex_pos.items() if float(p.get("quantity") or 0) > 0}
    orphans = sorted(ex_syms - managed)
    print(f"-- positions --  exchange={len(ex_syms)}  managed={len(managed)}  orphans={len(orphans)}")
    if orphans:
        print(f"  orphans: {orphans}")
    print()


if __name__ == "__main__":
    main()
