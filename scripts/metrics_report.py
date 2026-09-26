from __future__ import annotations

import argparse
import json
import math
import os
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path


@dataclass(frozen=True)
class Metrics:
    trades: int
    pnl_usd: float
    wr_pct: float
    pf: float
    cl: int
    win_sum: float
    loss_sum: float


def _f(x, default: float = 0.0) -> float:
    try:
        return float(x)
    except Exception:
        return default


def _s(x) -> str:
    return "" if x is None else str(x)


def _norm_sym(x) -> str:
    return _s(x).upper().strip()


def _iter_closed_trades(trades: list[dict]) -> list[dict]:
    out: list[dict] = []
    for t in trades:
        if not isinstance(t, dict):
            continue
        closed_at = _f(t.get("closed_at") or 0.0)
        if closed_at <= 0:
            continue
        if _s(t.get("outcome") or "").lower() == "open":
            continue
        out.append(t)
    return out


def calc_metrics(trs: list[dict]) -> Metrics:
    trs = sorted(trs, key=lambda t: _f(t.get("closed_at") or 0.0))
    n = int(len(trs))
    pnl = float(sum(_f(t.get("pnl_usd") or 0.0) for t in trs))
    wins = [t for t in trs if _f(t.get("pnl_usd") or 0.0) > 0]
    losses = [t for t in trs if _f(t.get("pnl_usd") or 0.0) < 0]
    win_sum = float(sum(_f(t.get("pnl_usd") or 0.0) for t in wins))
    loss_sum = float(sum(_f(t.get("pnl_usd") or 0.0) for t in losses))
    wr = float(len(wins) / n * 100.0) if n else 0.0
    pf = float(win_sum / abs(loss_sum)) if loss_sum < 0 else (math.inf if win_sum > 0 else 0.0)
    cl = 0
    cur = 0
    for t in trs:
        if _f(t.get("pnl_usd") or 0.0) < 0:
            cur += 1
            cl = max(cl, cur)
        else:
            cur = 0
    return Metrics(
        trades=n,
        pnl_usd=pnl,
        wr_pct=wr,
        pf=pf,
        cl=cl,
        win_sum=win_sum,
        loss_sum=loss_sum,
    )


def _fmt_pf(x: float) -> str:
    return "inf" if x == math.inf else f"{x:.2f}"


def _print_line(tag: str, m: Metrics) -> None:
    print(f"[{tag}] trades={m.trades} pnl=${m.pnl_usd:.2f} WR={m.wr_pct:.1f}% PF={_fmt_pf(m.pf)} CL={m.cl}")


def _dashboard_tz() -> timezone:
    v = str(os.environ.get("V5_DASHBOARD_TZ_OFFSET_HOURS") or "8").strip()
    try:
        return timezone(timedelta(hours=float(v)))
    except Exception:
        return timezone(timedelta(hours=8))


LOCAL_TZ = _dashboard_tz()


def _local_dt(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, tz=LOCAL_TZ)


def _is_real_trade_dict(t: dict) -> bool:
    try:
        st = str(t.get("signal_type") or "").upper()
    except Exception:
        st = ""
    if "SYNC" in st or "HIST" in st:
        return False

    closed_at = _f(t.get("closed_at") or 0.0)
    if closed_at <= 0:
        return False
    if _s(t.get("outcome") or "").lower() == "open":
        return False

    oid = 0
    try:
        oid = int(t.get("order_id") or 0)
    except Exception:
        oid = 0
    client_oid = _s(t.get("client_order_id") or "").strip()
    qty = _f(t.get("quantity") or 0.0)
    if qty <= 0:
        qty = _f(t.get("open_fill_qty") or 0.0)
    if qty <= 0:
        qty = _f(t.get("close_fill_qty") or 0.0)

    if oid <= 0 and not client_oid:
        return False
    if qty <= 0:
        return False
    return True


def _count_open_positions(obj: dict) -> int:
    agents = obj.get("agents") or {}
    n = 0
    if isinstance(agents, dict):
        for snap in agents.values():
            if isinstance(snap, dict) and bool(snap.get("position_open", False)):
                n += 1
    return n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="state_live/state.json")
    ap.add_argument("--event", default="state_live/event_state.json")
    ap.add_argument("--top", type=int, default=30)
    args = ap.parse_args()

    state_path = Path(args.state)
    obj = json.loads(state_path.read_text(encoding="utf-8"))
    trades = obj.get("trades") or []
    closed = _iter_closed_trades(trades)

    now = time.time()
    win_24h = now - 24 * 3600
    win_30d = now - 30 * 24 * 3600
    cst_today_start = datetime.now(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

    # ---------------------------------------------------------------------
    # Dashboard summary banner alignment
    # ---------------------------------------------------------------------
    bal = obj.get("balance") or {}
    initial_balance = _f(bal.get("initial_balance") or 0.0)
    current_balance = _f(bal.get("total_balance") or 0.0)
    unrealized_pnl = _f(bal.get("unrealized_pnl") or 0.0)
    current_equity = current_balance + unrealized_pnl
    equity_pnl = (current_equity - initial_balance) if initial_balance > 0 else sum(_f(t.get("pnl_usd") or 0.0) for t in closed)
    total_return_rate = ((current_equity - initial_balance) / initial_balance * 100.0) if initial_balance > 0 else 0.0

    real_trades = [t for t in closed if isinstance(t, dict) and _is_real_trade_dict(t)]
    total_trades = len(real_trades)
    wins = sum(1 for t in real_trades if _s(t.get("outcome") or "").lower() == "tp")
    win_rate = (wins / total_trades * 100.0) if total_trades > 0 else 0.0

    today_local = datetime.now(LOCAL_TZ).strftime("%Y-%m-%d")
    today_trades = [t for t in real_trades if _local_dt(_f(t.get("closed_at") or 0.0)).strftime("%Y-%m-%d") == today_local]
    today_pnl = sum(_f(t.get("pnl_usd") or 0.0) for t in today_trades)
    today_wins = sum(1 for t in today_trades if _s(t.get("outcome") or "").lower() == "tp")
    today_win_rate = (today_wins / len(today_trades) * 100.0) if today_trades else 0.0
    today_return_rate = (today_pnl / initial_balance * 100.0) if initial_balance > 0 else 0.0
    open_count = _count_open_positions(obj)

    print("[DASHBOARD_SUMMARY]")
    print(f"local_tz={LOCAL_TZ}")
    print(f"累计收益率={total_return_rate:+.2f}%  今日收益率={today_return_rate:+.2f}%")
    print(f"累计盈亏={equity_pnl:+.2f}U  今日盈亏={today_pnl:+.2f}U")
    print(f"当前持仓={open_count}  累计胜率/交易={win_rate:.1f}%/{total_trades}  今日胜率/交易={today_win_rate:.1f}%/{len(today_trades)}")

    if total_trades == 0 and len(closed) > 0:
        miss_oid = 0
        miss_qty = 0
        sync_hist = 0
        for t in closed:
            st = str(t.get("signal_type") or "").upper()
            if "SYNC" in st or "HIST" in st:
                sync_hist += 1
                continue
            oid = 0
            try:
                oid = int(t.get("order_id") or 0)
            except Exception:
                oid = 0
            client_oid = _s(t.get("client_order_id") or "").strip()
            qty = _f(t.get("quantity") or 0.0)
            if qty <= 0:
                qty = _f(t.get("open_fill_qty") or 0.0)
            if qty <= 0:
                qty = _f(t.get("close_fill_qty") or 0.0)
            if oid <= 0 and not client_oid:
                miss_oid += 1
            if qty <= 0:
                miss_qty += 1
        print("[DASHBOARD_SUMMARY_DIAG]")
        print(f"closed_trades={len(closed)}  sync_or_hist={sync_hist}  missing_order_id_and_client_oid={miss_oid}  missing_qty={miss_qty}")

    print("")

    _print_line("ALL", calc_metrics(closed))
    _print_line("30D", calc_metrics([t for t in closed if _f(t.get("closed_at")) >= win_30d]))
    _print_line("24H", calc_metrics([t for t in closed if _f(t.get("closed_at")) >= win_24h]))
    _print_line("CST_TODAY", calc_metrics([t for t in closed if _f(t.get("closed_at")) >= cst_today_start]))

    by_sym: dict[str, list[dict]] = defaultdict(list)
    for t in closed:
        by_sym[_norm_sym(t.get("symbol"))].append(t)

    rows: list[tuple[float, str, Metrics]] = []
    for sym, trs in by_sym.items():
        trs30 = [t for t in trs if _f(t.get("closed_at")) >= win_30d]
        if not trs30:
            continue
        m = calc_metrics(trs30)
        rows.append((m.pnl_usd, sym, m))

    rows.sort(reverse=True)
    print("")
    print("[30D by symbol]")
    for pnl, sym, m in rows[: max(1, int(args.top))]:
        print(f"{sym:8s} trades={m.trades:3d} pnl=${m.pnl_usd:8.2f} WR={m.wr_pct:5.1f}% PF={_fmt_pf(m.pf):>5s} CL={m.cl}")

    event_path = Path(args.event)
    if event_path.exists():
        es = json.loads(event_path.read_text(encoding="utf-8"))
        print("")
        print(f"[event_state] mode={es.get('mode')} requested_by={es.get('requested_by')} reason={es.get('reason')}")

    try:
        age = now - float(obj.get("last_update") or 0.0)
        print(f"[state] last_update_age_s={int(age)}")
    except Exception:
        pass

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
