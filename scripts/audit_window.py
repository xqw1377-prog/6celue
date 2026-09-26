"""每小时/定时交易审计：对比本地记录 vs 交易所真实成交（Demo ground truth）。

用法:
    python scripts/audit_window.py            # 默认审计最近 1 小时
    python scripts/audit_window.py --hours 24 # 审计最近 24 小时
    python scripts/audit_window.py --no-exchange  # 只看本地记录，不连交易所

输出:
    - state_live/audit_<window>.json  (机器可读，供 dashboard / 告警)
    - stdout 人类可读摘要 + 告警

告警阈值 (可通过环境变量覆盖):
    V5_AUDIT_LOSS_WARN_USD   单币净亏告警阈值, 默认 -30
    V5_AUDIT_LOSS_WARN_NET   窗口净亏告警阈值, 默认 -100
    V5_AUDIT_MISMATCH_WARN   记录vs真实 笔数差告警阈值, 默认 5
    V5_AUDIT_WHIPSAW_WARN    单币真实平仓笔数告警阈值(震荡), 默认 15
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

CST = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "state_live"


def _load_env() -> None:
    env_path = ROOT / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k and k not in os.environ:
            os.environ[k] = v.strip()


def load_jsonl(p: Path) -> list[dict]:
    rows: list[dict] = []
    if not p.exists():
        return rows
    with p.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except Exception:
                pass
    return rows


def fmt(ts: float) -> str:
    if ts <= 0:
        return "?"
    return datetime.fromtimestamp(ts, CST).strftime("%m-%d %H:%M:%S")


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)) or default)
    except Exception:
        return float(default)


async def fetch_exchange_truth(symbols: list[str], ts_start_ms: int, ts_end_ms: int) -> dict:
    """从交易所拉取真实成交, 按 orderId 聚合 (修碎片化). 返回 by_sym 统计."""
    result: dict[str, dict] = {}
    try:
        sys.path.insert(0, str(ROOT))
        from exchange.binance_client import BinanceClient

        api_key = os.environ.get("BINANCE_API_KEY", "")
        api_secret = os.environ.get("BINANCE_API_SECRET", "")
        demo = str(os.environ.get("V5_DEMO", "") or "").strip().lower() in {"1", "true", "yes", "y", "on"}
        if not api_key or not api_secret:
            return {"error": "missing api key/secret"}
        async with BinanceClient(api_key=api_key, api_secret=api_secret, demo=demo) as client:
            for sym in symbols:
                try:
                    trades = await client.get_user_trades(sym, limit=500)
                except Exception as e:
                    continue
                # 按 orderId 聚合 (一个平仓单可能被 Demo 拆成几十笔)
                order_fills: dict[int, list[dict]] = defaultdict(list)
                open_count = 0
                for t in trades:
                    ttime = int(t.get("time") or 0)
                    if ttime < ts_start_ms or ttime > ts_end_ms:
                        continue
                    rpnl = float(t.get("realizedPnl", 0) or 0)
                    comm = float(t.get("commission", 0) or 0)
                    if abs(rpnl) > 1e-9:
                        oid = int(t.get("orderId", 0) or 0)
                        order_fills[oid].append(t)
                    else:
                        open_count += 1
                realized = 0.0
                fee = 0.0
                n_close_orders = 0
                n_close_fills = 0
                # 重新算 fee: 取每笔成交 commission
                all_fills = [t for t in trades if ts_start_ms <= int(t.get("time") or 0) <= ts_end_ms]
                fee = sum(float(t.get("commission", 0) or 0) for t in all_fills)
                for oid, fills in order_fills.items():
                    realized += sum(float(f.get("realizedPnl", 0) or 0) for f in fills)
                    n_close_orders += 1
                    n_close_fills += len(fills)
                if order_fills or open_count:
                    result[sym] = {
                        "realized": round(realized, 2),
                        "fee": round(fee, 2),
                        "net": round(realized - fee, 2),
                        "close_orders": n_close_orders,
                        "close_fills": n_close_fills,
                        "opens": open_count,
                    }
    except Exception as e:
        return {"error": str(e)}
    return {"by_sym": result}


def audit_local(ts0: float, now: float) -> dict:
    """从本地 trades.jsonl + execution_events 统计 (策略口径, 排除 HIST/SYNC)."""
    trades = load_jsonl(STATE_DIR / "trades.jsonl")
    evs = load_jsonl(STATE_DIR / "execution_events.jsonl")
    snaps = load_jsonl(STATE_DIR / "equity_snapshots.jsonl")

    def _skip_book(t: dict) -> bool:
        st = str(t.get("signal_type") or "").upper()
        if "HIST" in st or "SYNC" in st:
            return True
        if bool(t.get("invalid_for_parity")):
            return True
        reason = str(t.get("exit_reason_cn") or "")
        if reason in {"断线同步", "交易所侧平仓同步", "历史补账"}:
            return True
        return False

    closed_all = [t for t in trades if ts0 <= float(t.get("closed_at") or 0) <= now]
    closed = [t for t in closed_all if not _skip_book(t)]
    closed.sort(key=lambda t: float(t.get("closed_at") or 0))
    opens = [
        e for e in evs
        if ts0 <= float(e.get("ts") or 0) <= now
        and str(e.get("event") or "") == "ORDER_FILLED"
        and "market_open" in str(e.get("reason") or "")
    ]

    pnl_sum = sum(float(t.get("pnl_usd") or 0) for t in closed)
    fee_sum = sum(float(t.get("fee_usd") or 0) for t in closed)
    win = sum(1 for t in closed if (float(t.get("pnl_usd") or 0) - float(t.get("fee_usd") or 0)) >= 0)
    lose = len(closed) - win
    by_sym: dict[str, dict] = defaultdict(lambda: {"n": 0, "pnl": 0.0, "fee": 0.0, "win": 0})
    for t in closed:
        s = str(t.get("symbol") or "")
        p = float(t.get("pnl_usd") or 0)
        f = float(t.get("fee_usd") or 0)
        by_sym[s]["n"] += 1
        by_sym[s]["pnl"] += p
        by_sym[s]["fee"] += f
        if p - f >= 0:
            by_sym[s]["win"] += 1

    # equity delta
    snaps_w = [s for s in snaps if ts0 <= float(s.get("ts") or 0) <= now]
    snaps_w.sort(key=lambda s: float(s.get("ts") or 0))
    eq_delta = None
    wallet_delta = None
    if snaps_w:
        f0 = snaps_w[0]
        f1 = snaps_w[-1]
        e0 = float(f0.get("equity") or (float(f0.get("wallet") or 0) + float(f0.get("upnl") or 0)))
        e1 = float(f1.get("equity") or (float(f1.get("wallet") or 0) + float(f1.get("upnl") or 0)))
        eq_delta = round(e1 - e0, 2)
        wallet_delta = round(float(f1.get("wallet") or 0) - float(f0.get("wallet") or 0), 2)

    return {
        "closed_n": len(closed),
        "closed_n_all": len(closed_all),
        "bookkeeping_n": len(closed_all) - len(closed),
        "opens_n": len(opens),
        "win": win,
        "lose": lose,
        "pnl_sum": round(pnl_sum, 2),
        "fee_sum": round(fee_sum, 2),
        "net": round(pnl_sum - fee_sum, 2),
        "by_sym": {k: dict(v) for k, v in by_sym.items()},
        "equity_delta": eq_delta,
        "wallet_delta": wallet_delta,
    }


def build_alerts(local: dict, exchange: dict, hours: float) -> list[dict]:
    alerts: list[dict] = []
    th_loss_sym = _env_float("V5_AUDIT_LOSS_WARN_USD", -30.0)
    th_loss_net = _env_float("V5_AUDIT_LOSS_WARN_NET", -100.0)
    th_mismatch = float(os.environ.get("V5_AUDIT_MISMATCH_WARN", "5") or 5)
    th_whipsaw = float(os.environ.get("V5_AUDIT_WHIPSAW_WARN", "15") or 15)

    # 1. 窗口净亏
    truth_net = sum(v.get("net", 0) for v in exchange.get("by_sym", {}).values()) if "by_sym" in exchange else local.get("net", 0)
    if truth_net <= th_loss_net:
        alerts.append({"level": "ERROR", "code": "WINDOW_NET_LOSS", "msg": f"窗口{hours}h真实净亏 {truth_net:+.2f}U <= {th_loss_net}"})

    # 2. 单币亏损 / 震荡 (基于交易所真实)
    for sym, v in exchange.get("by_sym", {}).items():
        net = v.get("net", 0)
        if net <= th_loss_sym:
            alerts.append({"level": "WARN", "code": "SYM_NET_LOSS", "msg": f"{sym} 真实净亏 {net:+.2f}U (close_orders={v.get('close_orders')})"})
        if v.get("close_fills", 0) >= th_whipsaw:
            alerts.append({"level": "WARN", "code": "WHIPSAW", "msg": f"{sym} 真实平仓碎片 {v.get('close_fills')}笔 (orders={v.get('close_orders')}) 疑似震荡循环"})

    # 3. 记录 vs 真实 笔数差
    if "by_sym" in exchange:
        truth_close = sum(v.get("close_orders", 0) for v in exchange["by_sym"].values())
        rec_close = local.get("closed_n", 0)
        mismatch = truth_close - rec_close
        if abs(mismatch) >= th_mismatch:
            alerts.append({"level": "WARN", "code": "RECORD_MISMATCH", "msg": f"真实平仓单 {truth_close} vs 记录 {rec_close}, 差 {mismatch:+d} (记账可能漏记)"})

    # 4. 本地记录与真实盈亏符号相反
    if "by_sym" in exchange:
        truth_pnl = sum(v.get("realized", 0) for v in exchange["by_sym"].values())
        rec_pnl = local.get("pnl_sum", 0)
        if (truth_pnl < 0 < rec_pnl) or (truth_pnl > 0 > rec_pnl):
            alerts.append({"level": "ERROR", "code": "PNL_SIGN_FLIP", "msg": f"记录pnl={rec_pnl:+.2f} 与 真实realized={truth_pnl:+.2f} 符号相反"})

    # 5. equity 暴跌
    if local.get("equity_delta") is not None and local["equity_delta"] <= th_loss_net:
        alerts.append({"level": "ERROR", "code": "EQUITY_DROP", "msg": f"窗口权益变化 {local['equity_delta']:+.2f}U"})
    return alerts


async def main() -> int:
    parser = argparse.ArgumentParser(description="交易窗口审计")
    parser.add_argument("--hours", type=float, default=1.0, help="审计窗口小时数, 默认1")
    parser.add_argument("--no-exchange", action="store_true", help="不连交易所, 只看本地")
    parser.add_argument("--quiet", action="store_true", help="只输出告警")
    args = parser.parse_args()

    _load_env()
    now = time.time()
    ts0 = now - args.hours * 3600.0
    ts_start_ms = int(ts0 * 1000)
    ts_end_ms = int(now * 1000)

    local = audit_local(ts0, now)

    exchange: dict = {}
    if not args.no_exchange:
        # 从 open_allow_symbols + 当前持仓 取候选币
        allow_path = STATE_DIR / "open_allow_symbols.json"
        syms: list[str] = []
        if allow_path.exists():
            try:
                obj = json.loads(allow_path.read_text(encoding="utf-8"))
                syms = [str(s).upper() for s in (obj.get("symbols") or [])]
            except Exception:
                pass
        # 也加入最近交易过的币 (可能刚被下架)
        recent_syms = set()
        for t in load_jsonl(STATE_DIR / "trades.jsonl"):
            if ts0 <= float(t.get("closed_at") or 0) <= now:
                recent_syms.add(str(t.get("symbol") or "").upper())
        syms = sorted(set(syms) | recent_syms)
        if syms:
            exchange = await fetch_exchange_truth(syms, ts_start_ms, ts_end_ms)

    alerts = build_alerts(local, exchange, args.hours)

    truth_by_sym = exchange.get("by_sym", {})
    truth_realized = sum(v.get("realized", 0) for v in truth_by_sym.values())
    truth_fee = sum(v.get("fee", 0) for v in truth_by_sym.values())
    truth_net = sum(v.get("net", 0) for v in truth_by_sym.values())
    truth_close_orders = sum(v.get("close_orders", 0) for v in truth_by_sym.values())
    truth_close_fills = sum(v.get("close_fills", 0) for v in truth_by_sym.values())

    summary = {
        "window_start": ts0,
        "window_end": now,
        "hours": args.hours,
        "local": local,
        "exchange": {
            "available": "by_sym" in exchange,
            "error": exchange.get("error", ""),
            "realized": round(truth_realized, 2),
            "fee": round(truth_fee, 2),
            "net": round(truth_net, 2),
            "close_orders": truth_close_orders,
            "close_fills": truth_close_fills,
            "by_sym": truth_by_sym,
        },
        "alerts": alerts,
        "alert_count": len(alerts),
    }

    out_name = f"audit_{int(args.hours)}h.json" if args.hours == int(args.hours) else f"audit_{args.hours}h.json"
    out = STATE_DIR / out_name
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    if not args.quiet or alerts:
        print(f"\n{'=' * 60}")
        print(f"交易审计窗口: {fmt(ts0)} -> {fmt(now)} ({args.hours}h)")
        print(f"{'=' * 60}")
        print(f"[本地策略] 平仓={local['closed_n']} 补账={local.get('bookkeeping_n', 0)} 开仓={local['opens_n']} 胜/负={local['win']}/{local['lose']} pnl={local['pnl_sum']:+.2f} fee={local['fee_sum']:+.2f} net={local['net']:+.2f}")
        if local.get("wallet_delta") is not None:
            print(f"[钱包变化] {local['wallet_delta']:+.2f}U")
        if local.get("equity_delta") is not None:
            print(f"[权益变化] {local['equity_delta']:+.2f}U")
        if "by_sym" in exchange:
            print(f"[交易所真实] realized={truth_realized:+.2f} fee={truth_fee:+.2f} net={truth_net:+.2f} (平仓单={truth_close_orders} 碎片={truth_close_fills})")
            print(f"[对账差额] 记录pnl={local['pnl_sum']:+.2f} vs 真实realized={truth_realized:+.2f}  差={local['pnl_sum']-truth_realized:+.2f}")
            print(f"[对账差额] 记录笔数={local['closed_n']} vs 真实单数={truth_close_orders}  差={local['closed_n']-truth_close_orders:+d}")
        else:
            print(f"[交易所真实] 未获取 ({exchange.get('error','--no-exchange')})")
        # 单币明细 (按真实net排序, 没有则按本地)
        src = truth_by_sym if truth_by_sym else {k: {"net": v["pnl"]-v["fee"], "close_orders": v["n"], "close_fills": v["n"]} for k,v in local["by_sym"].items()}
        if src:
            print(f"\n{'币':12} {'真实net':>10} {'真实单/碎片':>12} {'记录net':>10} {'记录笔':>6}")
            for sym, v in sorted(src.items(), key=lambda x: x[1].get("net", 0)):
                rec = local["by_sym"].get(sym, {})
                rec_net = rec.get("pnl", 0) - rec.get("fee", 0)
                print(f"  {sym:12} {v.get('net',0):+10.2f} {v.get('close_orders',0):>4}/{v.get('close_fills',0):<6} {rec_net:+10.2f} {rec.get('n',0):>6}")
        if alerts:
            print(f"\n[ALERT] ({len(alerts)}):")
            for a in alerts:
                print(f"  [{a['level']}] {a['code']}: {a['msg']}")
        else:
            print("\n[OK] no alerts")
        print(f"\n输出: {out}")

    # 退出码: 有 ERROR 告警返回 1, WARN 返回 0
    return 1 if any(a["level"] == "ERROR" for a in alerts) else 0


if __name__ == "__main__":
    rc = asyncio.run(main())
    sys.exit(rc)
