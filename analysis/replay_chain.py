"""Full-chain replay: real klines x real portfolio-regime timeline -> live trader SM.

Quantifies WHERE candidates die across the exact live pipeline:
arm(RANGE/MR) -> confirm(+SUSPENDED) -> due -> permitted -> try_open.

Scenario A: portfolio enforce ON  (production)
Scenario B: portfolio enforce OFF (counterfactual)
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(r"C:\Users\xqw13\6celue_v5")
sys.path.insert(0, str(ROOT))

for line in (ROOT / ".env").read_text(encoding="utf-8", errors="replace").splitlines():
    s = line.strip()
    if "=" in s and not s.startswith("#"):
        k, v = s.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())
os.environ["V5_STRATEGY_PARITY_MODE"] = "1"

import urllib.request

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def fetch_klines(symbol: str, limit: int = 1500) -> list[dict]:
    url = f"https://demo-fapi.binance.com/fapi/v1/klines?symbol={symbol}&interval=3m&limit={limit}"
    last = None
    for attempt in range(4):
        try:
            with _OPENER.open(url, timeout=30) as r:
                raw = json.loads(r.read())
            break
        except Exception as e:
            last = e
            time.sleep(0.8 * (attempt + 1))
    else:
        raise last  # type: ignore[misc]
    out = []
    for k in raw:
        out.append({
            "timestamp": int(k[0]),
            "open": float(k[1]), "high": float(k[2]), "low": float(k[3]),
            "close": float(k[4]), "volume": float(k[5]),
        })
    return out


def load_shadow() -> list[tuple[int, object]]:
    """(ts_ms, PortfolioDecision-like) sorted."""
    from engine.orthogonal.portfolio_regime import PortfolioDecision
    rows = []
    p = ROOT / "state_live" / "portfolio_regime_shadow.jsonl"
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            r = json.loads(line)
        except Exception:
            continue
        ts_s = float(r.get("ts", 0) or 0)
        if ts_s <= 0:
            continue
        d = PortfolioDecision(
            portfolio_regime=str(r.get("portfolio_regime", "") or ""),
            portfolio_engine=str(r.get("portfolio_engine", "") or ""),
            portfolio_direction="NONE",
            confirmation_source=str(r.get("confirmation_source", "") or ""),
            confirmation_phase=str(r.get("confirmation_phase", "") or ""),
            raw_regime=str(r.get("raw_regime", "") or ""),
            effective_at=float(r.get("effective_at", 0) or 0),
            reason_codes=tuple(r.get("reason_codes", ()) or ()),
            state_version=str(r.get("state_version", "") or ""),
            bridge_remaining=int(float(r.get("bridge_remaining", 0) or 0)),
        )
        rows.append((int(ts_s * 1000), d))
    rows.sort(key=lambda x: x[0])
    return rows


def make_dec_lookup(shadow):
    import bisect
    ts_list = [t for t, _ in shadow]

    def lookup(bar_ts_ms: int):
        i = bisect.bisect_right(ts_list, bar_ts_ms) - 1
        if i < 0:
            i = 0
        return shadow[i][1] if shadow else None
    return lookup


def ready_btc():
    import engine.orthogonal.btc_quality as bq
    bq.get_btc_quality = lambda: SimpleNamespace(state=SimpleNamespace(quality="READY"))


def run_coin(sym: str, coin: str, bars: list[dict], dec_lookup, enforce: bool, t_from_ms: int, stats: dict):
    from engine.trader import Bar, Side, V4LiveTrader

    cfg = ROOT / "config" / "strategies" / f"{coin.lower()}02_golden.json"
    if not cfg.exists():
        stats["no_cfg"] += 1
        return
    t = V4LiveTrader.from_config(str(cfg), coin=coin)

    # instrumentation
    rec = {"armed": 0, "suspended": 0, "resumed": 0, "due": 0, "perm_ok": 0,
           "try_open": 0, "expired": {}, "blocked": {}}
    orig_arm = t._arm_pending
    def arm(sig):
        rec["armed"] += 1
        return orig_arm(sig)
    t._arm_pending = arm  # type: ignore

    orig_clear = t._clear_pending
    def clear(*, stage=""):
        if str(stage).upper() == "EXPIRED":
            rsn = str(getattr(t, "_last_open_block_reason", "") or "?")
            rec["expired"][rsn] = rec["expired"].get(rsn, 0) + 1
        return orig_clear(stage=stage)
    t._clear_pending = clear  # type: ignore

    orig_try = t._try_open
    def try_open(bar, side=None):
        rec["try_open"] += 1
        before = getattr(t, "_position", None)
        r = orig_try(bar, side)
        after = getattr(t, "_position", None)
        if after is not None and before is None:
            rec["opened"] = rec.get("opened", 0) + 1
            rec.setdefault("open_log", []).append(
                f"{coin} {time.strftime('%m-%d %H:%M', time.localtime(int(b['timestamp'])/1000))} "
                f"side={getattr(getattr(after,'side',None),'value',getattr(after,'side',''))} "
                f"entry={float(getattr(after,'entry_price',0) or 0):.6g}"
            )
        if r is None and after is None:
            rsn = str(getattr(t, "_last_open_block_reason", "") or "?")[:60]
            rec["blocked"][rsn] = rec["blocked"].get(rsn, 0) + 1
        return r
    t._try_open = try_open  # type: ignore

    orig_sup = t._confirm_supervise
    def sup():
        s, tag = orig_sup()
        if s == "SUSPEND":
            rec["suspended"] += 1
        return s, tag
    t._confirm_supervise = sup  # type: ignore

    # resume counter via stage transition
    last_stage = {"v": ""}
    orig_sm = t._confirm_state_machine
    def sm(bar):
        ev, resolved = orig_sm(bar)
        cur = str(getattr(t, "_pending_stage", "") or "")
        if last_stage["v"] == "SUSPENDED" and cur == "WAITING":
            rec["resumed"] += 1
        last_stage["v"] = cur
        return ev, resolved
    t._confirm_state_machine = sm  # type: ignore

    # portfolio decision injection by bar time
    from engine.orthogonal import runtime as ort
    orig_lpd = ort.last_portfolio_decision
    ort.last_portfolio_decision = lambda: dec_lookup(int(float(getattr(t, "_cur_ts_ms", 0) or 0)))

    for b in bars:
        t.on_bar(Bar(
            timestamp=str(b["timestamp"]),
            open=b["open"], high=b["high"], low=b["low"],
            close=b["close"], volume=b["volume"],
        ))
        if int(b["timestamp"]) >= t_from_ms:
            st = str(getattr(t, "_pending_stage", "") or "")
            if st == "CONFIRMED":
                rec["due"] += 0  # due counted via try_open/expired below
    ort.last_portfolio_decision = orig_lpd

    for k in ("armed", "suspended", "resumed", "try_open"):
        stats[k] = stats.get(k, 0) + rec[k]
    if rec.get("opened") or rec.get("try_open"):
        top_blk = sorted(rec.get("blocked", {}).items(), key=lambda kv: -kv[1])[:2]
        print(f"  {sym}: armed={rec['armed']} susp={rec['suspended']} try={rec['try_open']} "
              f"OPENED={rec.get('opened',0)} exp={sum(rec.get('expired',{}).values())} "
              f"blk={top_blk}")
        for ol in rec.get("open_log", [])[:5]:
            print(f"      OPEN {ol}")
    for rsn, n in rec["expired"].items():
        key = f"expired:{rsn[:52]}"
        stats[key] = stats.get(key, 0) + n
    for rsn, n in rec["blocked"].items():
        key = f"blocked:{rsn}"
        stats[key] = stats.get(key, 0) + n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=int, default=48)
    ap.add_argument("--coins", type=str, default="")
    args = ap.parse_args()

    syms = [s.strip().upper() for s in args.coins.split(",") if s.strip()] or [
        "AAVEUSDT","ADAUSDT","AVAXUSDT","BCHUSDT","BNBUSDT","DOGEUSDT","ENAUSDT",
        "ETHUSDT","FETUSDT","HYPEUSDT","LINKUSDT","LTCUSDT","NEARUSDT","OPUSDT",
        "ORDIUSDT","RENDERUSDT","SOLUSDT","SUIUSDT","TAOUSDT","TIAUSDT","WLDUSDT",
        "XMRUSDT","XRPUSDT",
    ]
    shadow = load_shadow()
    print(f"shadow decisions loaded: {len(shadow)} span "
          f"{time.strftime('%m-%d %H:%M', time.localtime(shadow[0][0]/1000))} .. "
          f"{time.strftime('%m-%d %H:%M', time.localtime(shadow[-1][0]/1000))}")
    dec_lookup = make_dec_lookup(shadow)

    t_from_ms = int((time.time() - args.hours * 3600) * 1000)
    print(f"counting window: last {args.hours}h; bars: 1600x3m per coin")

    ready_btc()

    for enforce in (True, False):
        os.environ["V5_PORTFOLIO_REGIME_ENFORCE"] = "1" if enforce else "0"
        stats: dict = {}
        t0 = time.time()
        for sym in syms:
            coin = sym[:-4]
            try:
                bars = fetch_klines(sym)
            except Exception as e:
                print(f"{sym}: fetch FAIL {type(e).__name__}")
                continue
            run_coin(sym, coin, bars, dec_lookup, enforce, t_from_ms, stats)
        print(f"\n===== SCENARIO {'ENFORCE=ON (production)' if enforce else 'ENFORCE=OFF (counterfactual)'} =====")
        print(f"elapsed {time.time()-t0:.0f}s")
        arms = stats.get("armed", 0)
        print(f"armed={arms} suspended={stats.get('suspended',0)} resumed={stats.get('resumed',0)} try_open={stats.get('try_open',0)} OPENED={stats.get('opened',0)}")
        exp = {k: v for k, v in stats.items() if k.startswith("expired:")}
        for k, v in sorted(exp.items(), key=lambda kv: -kv[1]):
            print(f"  {v:4d} {k}")
        blk = {k: v for k, v in stats.items() if k.startswith("blocked:")}
        for k, v in sorted(blk.items(), key=lambda kv: -kv[1])[:10]:
            print(f"  {v:4d} {k}")


if __name__ == "__main__":
    main()
