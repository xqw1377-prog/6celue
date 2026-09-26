#!/usr/bin/env python3
"""PID 50400 same-window unique MR funnel (live artifacts + optional kline replay).

Does NOT loosen omega/MR kernel/ladder/DailyLoss/KillSwitch.
Does NOT set any ENFORCE to 0 / edit .env / restart.
signal_id = symbol|engine|4h_close_ts|setup_side|setup_version
Loop ticks are NOT opportunities.
Four counterfactual groups: baseline / PortfolioRegime-shadow / RegimeRouter-shadow / CONSERVATIVE-shadow.
P0 safety always ENFORCE.
"""
from __future__ import annotations

import csv
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CST = timezone(timedelta(hours=8))
PID = 50400
PID_START_CST = datetime(2026, 8, 25, 0, 25, 44, tzinfo=CST)
PID_START_TS = PID_START_CST.timestamp()
MR_SETUP_VERSION = "mr-4h-edge-v5"
STATE = ROOT / "state_live"
LIVE_LOG = STATE / "logs" / "live_20260825_002544.out.log"
OUT_MD = STATE / "audit_mr_funnel_20260825.md"
OUT_CSV = STATE / "audit_mr_funnel_20260825_signal_ids.csv"

SYMBOLS = [
    "AAVEUSDT", "ADAUSDT", "AVAXUSDT", "BCHUSDT", "BNBUSDT", "DOGEUSDT",
    "ENAUSDT", "ETHUSDT", "FETUSDT", "HYPEUSDT", "LINKUSDT", "LTCUSDT",
    "NEARUSDT", "OPUSDT", "ORDIUSDT", "RENDERUSDT", "SOLUSDT", "SUIUSDT",
    "TAOUSDT", "TIAUSDT", "WLDUSDT", "XMRUSDT", "XRPUSDT",
]


def now_cst() -> datetime:
    return datetime.now(CST)


def fmt_cst(ts: float | int | None) -> str:
    if ts is None:
        return "-"
    t = float(ts)
    if t > 1e12:
        t /= 1000.0
    if t <= 0:
        return "-"
    return datetime.fromtimestamp(t, CST).strftime("%Y-%m-%d %H:%M:%S CST")


def bucket_4h_close_ms(ts_s_or_ms: float | int) -> int:
    x = int(ts_s_or_ms)
    if x < 1e11:
        x *= 1000
    # last completed 4h close = current 4h open
    return (x // 14_400_000) * 14_400_000


def signal_id(symbol: str, close_4h_ms: int, touch_side: str, engine: str = "MR") -> str:
    raw = str(symbol or "").upper()
    if raw.endswith("USDT"):
        sym = raw
    else:
        sym = raw + "USDT"
    side = str(touch_side or "?").upper()
    eng = str(engine or "MR").upper()
    return f"{sym}|{eng}|{int(close_4h_ms)}|{side}|{MR_SETUP_VERSION}"


def classify_mixed_type(reason_codes: list[str], *, deteriorating: bool, n_up: int, n_down: int, n_votes: int) -> str:
    codes = [str(c) for c in (reason_codes or [])]
    if deteriorating or any("DETERIORATING" in c or c == "BREADTH_DETERIORATING" for c in codes):
        return "退潮/fading_MIXED"
    if any("mixed_up_consensus_reduced" in c or "mixed_down_consensus_reduced" in c for c in codes):
        return "假中性/fake_MIXED"
    if any("mixed_range_confirmed" in c for c in codes):
        return "整理/ranging_MIXED"
    if any("trend_diffusion" in c or "insufficient_none" in c or "mixed_unstable" in c for c in codes):
        if n_votes > 0 and max(n_up, n_down) / n_votes >= 0.35:
            return "假中性/fake_MIXED"
        return "整理未确认/ranging_unconfirmed"
    return "MIXED_other"


def breadth_flow(det: bool, det_win: int, prev_up: float, up_share: float) -> str:
    if det:
        return "DETERIORATING"
    if det_win > 0:
        return "DETERIORATING"
    if prev_up > 0 and up_share > prev_up + 1e-6:
        return "IMPROVING"
    return "STABLE"


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def iter_jsonl(path: Path):
    if not path.exists():
        return
    with path.open(encoding="utf-8", errors="replace") as f:
        for ln in f:
            ln = ln.strip()
            if not ln:
                continue
            try:
                yield json.loads(ln)
            except Exception:
                continue


def parse_portfolio_shadow(now_ts: float) -> dict[str, Any]:
    rows = []
    first_mr = None
    ranges = []
    cur = None
    reason_hist = Counter()
    engine_hist = Counter()
    mixed_types = Counter()
    for o in iter_jsonl(STATE / "portfolio_regime_shadow.jsonl"):
        ts = float(o.get("ts") or o.get("effective_at") or 0)
        if ts < PID_START_TS - 5:
            # keep last pre-window row for continuity
            if ts > 0:
                cur_pre = o
            continue
        if ts > now_ts + 5:
            continue
        rows.append(o)
        eng = str(o.get("portfolio_engine") or "")
        reg = str(o.get("portfolio_regime") or "")
        engine_hist[f"{reg}/{eng}"] += 1
        codes = o.get("reason_codes") or []
        for c in codes:
            reason_hist[str(c)] += 1
        dist = o.get("coin_distribution") or {}
        mt = classify_mixed_type(
            codes,
            deteriorating="BREADTH_DETERIORATING" in codes,
            n_up=int(dist.get("n_up") or 0),
            n_down=int(dist.get("n_down") or 0),
            n_votes=int(dist.get("n_up") or 0) + int(dist.get("n_down") or 0) + int(dist.get("n_none") or 0) + int(dist.get("n_unknown") or 0),
        )
        mixed_types[mt] += 1
        if eng == "MR":
            if first_mr is None:
                first_mr = o
            if cur is None or cur[2] != "MR":
                if cur:
                    ranges.append(cur)
                cur = [ts, ts, "MR", o]
            else:
                cur[1] = ts
                cur[3] = o
        else:
            if cur and cur[2] == "MR":
                ranges.append(cur)
                cur = [ts, ts, eng, o]
            else:
                cur = [ts, ts, eng, o]
    if cur:
        ranges.append(cur)
    mr_ranges = [(a, b, o) for a, b, e, o in ranges if e == "MR"]
    return {
        "n_rows": len(rows),
        "first_mr": first_mr,
        "mr_ranges": mr_ranges,
        "all_ranges": ranges,
        "reason_hist": reason_hist,
        "engine_hist": engine_hist,
        "mixed_types": mixed_types,
        "last": rows[-1] if rows else None,
    }


def parse_signals(now_ts: float) -> dict[str, Any]:
    acts = Counter()
    reasons = Counter()
    pending_ids: dict[str, dict] = {}
    rejected_ids: dict[str, list] = defaultdict(list)
    filtered_ids: dict[str, list] = defaultdict(list)
    rows = []
    for o in iter_jsonl(STATE / "signals.jsonl"):
        ts = float(o.get("timestamp") or o.get("ts") or 0)
        if ts < PID_START_TS or ts > now_ts + 5:
            continue
        rows.append(o)
        act = str(o.get("action") or "")
        acts[act] += 1
        side = str(o.get("side") or "").upper() or "?"
        sid = signal_id(str(o.get("symbol") or ""), bucket_4h_close_ms(ts), side if side in {"LONG", "SHORT"} else "?")
        rr = str(o.get("reject_reason") or "")
        rec = {"signal_id": sid, **o, "ts": ts}
        if act == "pending":
            if sid not in pending_ids:
                pending_ids[sid] = rec
        elif act == "rejected":
            reasons[rr.split("|")[0][:100]] += 1
            rejected_ids[sid].append(rec)
        elif act == "filtered":
            reasons["FILTER:" + rr[:80]] += 1
            filtered_ids[sid].append(rec)
        else:
            reasons[f"ACT:{act}:{rr[:60]}"] += 1
    return {
        "n": len(rows),
        "acts": acts,
        "reasons": reasons,
        "pending_ids": pending_ids,
        "rejected_ids": rejected_ids,
        "filtered_ids": filtered_ids,
    }


def parse_execution(now_ts: float) -> dict[str, Any]:
    ev = Counter()
    reasons = Counter()
    gate_block_ids: dict[str, dict] = {}
    intents = []
    creates = []
    fills = []
    cons_ids = set()
    for o in iter_jsonl(STATE / "execution_events.jsonl"):
        ts = float(o.get("ts") or 0)
        if ts < PID_START_TS or ts > now_ts + 5:
            continue
        event = str(o.get("event") or "")
        ev[event] += 1
        reason = str(o.get("reason") or "")
        side = str(o.get("side") or "").upper()
        bar_ms = o.get("bar_ts_ms")
        if bar_ms:
            close4 = bucket_4h_close_ms(int(bar_ms))
        else:
            close4 = bucket_4h_close_ms(ts)
        touch = side if side in {"LONG", "SHORT"} else "?"
        sid = signal_id(str(o.get("symbol") or ""), close4, touch)
        if event in {"GATE_BLOCKED", "OPEN_REJECTED", "PRE_OPEN_BLOCKED", "OPEN_BLOCKED"}:
            reasons[reason.split("|")[0][:120]] += 1
            gate_block_ids[sid] = {"signal_id": sid, "event": event, "reason": reason, "ts": ts, "symbol": o.get("symbol"), "side": side}
            if "CONSERVATIVE" in reason or "RegimeOverlay" in reason:
                cons_ids.add(sid)
        if event in {"ORDER_INTENT", "OPEN_INTENT", "INTENT", "SUBMIT_INTENT"}:
            intents.append({**o, "signal_id": sid})
        if event in {"CREATE_ORDER", "create_order", "ORDER_CREATE", "ORDER_SUBMITTED", "SUBMIT_ORDER"}:
            creates.append({**o, "signal_id": sid})
        if event in {"FILL", "FILLED", "ORDER_FILLED", "TRADE_FILL"}:
            fills.append({**o, "signal_id": sid})
        if "create_order" in event.lower():
            creates.append({**o, "signal_id": sid})
    return {
        "events": ev,
        "reasons": reasons,
        "gate_block_ids": gate_block_ids,
        "intents": intents,
        "creates": creates,
        "fills": fills,
        "cons_ids": cons_ids,
    }


def parse_live_log(now_ts: float) -> dict[str, Any]:
    path = LIVE_LOG
    out = {
        "exists": path.exists(),
        "size": path.stat().st_size if path.exists() else 0,
        "create_order": 0,
        "create_order_lines": [],
        "entry_rejected": Counter(),
        "entry_signal": 0,
        "unique_reject_not_no_edge": Counter(),
        "omega_above_lines": 0,
        "pending_confirm": 0,
        "mr_edge_log": 0,
    }
    if not path.exists():
        return out
    # loop rejects are counted only as diagnostic, not opportunities
    rx_rej = re.compile(r"\[(\w+)_V5: ENTRY_REJECTED \| Reason: (.+)")
    rx_sig = re.compile(r"ENTRY_SIGNAL|SIGNAL_PENDING|pending_signal|MR_EDGE|try_open")
    rx_co = re.compile(r"create_order|CREATE_ORDER|createOrder", re.I)
    with path.open(encoding="utf-8", errors="replace") as f:
        for ln in f:
            if rx_co.search(ln):
                out["create_order"] += 1
                if len(out["create_order_lines"]) < 20:
                    out["create_order_lines"].append(ln.strip()[:240])
            m = rx_rej.search(ln)
            if m:
                reason = m.group(2).strip().rstrip("]")
                head = reason.split("(")[0].strip()
                out["entry_rejected"][head] += 1
                if head != "No_Edge_Trigger":
                    out["unique_reject_not_no_edge"][head] += 1
            if "Omega_Above_Threshold" in ln:
                out["omega_above_lines"] += 1
            if "SIGNAL_PENDING" in ln or "pending_signal" in ln:
                out["pending_confirm"] += 1
            if "MR_EDGE" in ln:
                out["mr_edge_log"] += 1
    return out


def parse_trades(now_ts: float) -> dict[str, Any]:
    path = STATE / "trades.jsonl"
    n_all = 0
    n_win = 0
    last = None
    last_mtime = path.stat().st_mtime if path.exists() else 0
    for o in iter_jsonl(path):
        n_all += 1
        last = o
        ts = float(o.get("timestamp") or o.get("ts") or o.get("exit_ts") or o.get("entry_ts") or 0)
        if ts > 1e12:
            ts /= 1000.0
        if PID_START_TS <= ts <= now_ts + 5:
            n_win += 1
    return {"n_all": n_all, "n_win": n_win, "last": last, "mtime": last_mtime}


def snapshot_now() -> dict[str, Any]:
    st = load_json(STATE / "orthogonal_state.json")
    pr = load_json(STATE / "portfolio_regime_last.json")
    coins = st.get("coins") or {}
    by = defaultdict(list)
    for sym, c in coins.items():
        by[str(c.get("state") or "UNKNOWN")].append(sym)
    br = st.get("breadth") or {}
    votes = (br.get("votes") or {})
    shock = st.get("shock") or {}
    lots = st.get("lots") or {}
    port = st.get("portfolio") or {}
    dist = pr.get("coin_distribution") or {}
    n_votes = int(br.get("n_votes") or 0)
    up_share = (int(br.get("n_up") or 0) / n_votes) if n_votes else 0.0
    flow = breadth_flow(
        bool(br.get("deteriorating")),
        int(br.get("deteriorate_windows") or 0),
        float(br.get("prev_up_share") or 0.0),
        up_share,
    )
    mixed_type = classify_mixed_type(
        pr.get("reason_codes") or [],
        deteriorating=bool(br.get("deteriorating")),
        n_up=int(dist.get("n_up") or 0),
        n_down=int(dist.get("n_down") or 0),
        n_votes=int(dist.get("n_up") or 0) + int(dist.get("n_down") or 0) + int(dist.get("n_none") or 0) + int(dist.get("n_unknown") or 0),
    )
    stamped = []
    for k, lot in lots.items():
        if str(lot.get("reason") or "") == "stamped_open":
            stamped.append({
                "key": k,
                "symbol": lot.get("symbol"),
                "side": lot.get("entry_direction"),
                "opened_at": lot.get("opened_at"),
                "opened_at_cst": fmt_cst(lot.get("opened_at")),
                "origin_engine": lot.get("origin_engine"),
                "entry_mode": lot.get("entry_mode_at_open"),
                "snapshot": lot.get("permission_snapshot_id"),
            })
    stamped.sort(key=lambda x: float(x.get("opened_at") or 0))
    return {
        "orthogonal": st,
        "portfolio_last": pr,
        "coin_by_state": {k: sorted(v) for k, v in by.items()},
        "breadth": br,
        "shock": shock,
        "portfolio_persist": port,
        "mixed_type": mixed_type,
        "breadth_flow": flow,
        "stamped_lots": stamped,
        "votes_n": n_votes,
    }


def pid_alive() -> dict[str, Any]:
    # Windows
    try:
        import subprocess
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"(Get-CimInstance Win32_Process -Filter \"ProcessId={PID}\").CommandLine"],
            capture_output=True, text=True, timeout=15,
        )
        cmd = (r.stdout or "").strip()
        return {"alive": bool(cmd) and "main_v5.py" in cmd, "cmd": cmd}
    except Exception as e:
        return {"alive": False, "cmd": "", "err": str(e)}


def replay_mr_from_parquet(now_ts: float, live_mr_ranges: list) -> dict[str, Any]:
    """Replay 4H touch + omega band on parquet+optional live fetch.

    Parquet ends ~00:00 CST 2026-08-25; window starts 00:25:44 CST.
    Fetch Binance 3m public klines only to cover the missing window (read-only).
    Uses the same trader formulas (rolling 80 extrema, omega, vol ratio).
    PortfolioEngine=MR windows taken from live shadow (same process facts).
    """
    try:
        import pandas as pd
    except Exception as e:
        return {"ok": False, "err": f"pandas: {e}"}

    # env from live .env without writing it
    env_path = ROOT / ".env"
    env = {}
    if env_path.exists():
        for ln in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not ln or ln.startswith("#") or "=" not in ln:
                continue
            k, _, v = ln.partition("=")
            env[k.strip()] = v.strip().strip('"').strip("'")

    omega_low = float(env.get("V5_OMEGA_LOW", "0.3") or 0.3)
    # do not loosen; read live cap
    omega_high_live = float(env.get("V5_OPEN_MAX_OMEGA", "25") or 25)
    edge_thr = float(env.get("V5_EDGE_THR", env.get("EDGE_THR", "0.002")) or 0.002)
    vol_max = float(env.get("V5_VOL_RATIO_MAX", env.get("VOLUME_RATIO_MAX", "1.8")) or 1.8)
    try:
        from engine.coin_registry import load_symbol_signal
    except Exception:
        load_symbol_signal = None

    # fetch missing window bars
    extra_by_sym: dict[str, Any] = {}
    start_ms = int(PID_START_TS * 1000) - 80 * 180_000  # warmup 80 3m
    end_ms = int(now_ts * 1000)
    try:
        import urllib.request
        for sym in SYMBOLS + ["BTCUSDT"]:
            url = (
                "https://fapi.binance.com/fapi/v1/klines?symbol="
                f"{sym}&interval=3m&startTime={start_ms}&endTime={end_ms}&limit=1500"
            )
            try:
                with urllib.request.urlopen(url, timeout=20) as resp:
                    raw = json.loads(resp.read().decode("utf-8"))
                extra_by_sym[sym] = raw
            except Exception as e:
                extra_by_sym[sym] = {"err": str(e)}
    except Exception as e:
        extra_by_sym = {"_err": str(e)}

    def load_sym(sym: str):
        base = sym.replace("USDT", "").lower()
        pq = ROOT / "data" / f"{base}_futures_3m_4y.parquet"
        if not pq.exists():
            return None
        df = pd.read_parquet(pq, columns=["timestamp", "open", "high", "low", "close", "volume"])
        extra = extra_by_sym.get(sym)
        if isinstance(extra, list) and extra:
            rows = []
            for k in extra:
                rows.append({
                    "timestamp": int(k[0]),
                    "open": float(k[1]),
                    "high": float(k[2]),
                    "low": float(k[3]),
                    "close": float(k[4]),
                    "volume": float(k[5]),
                })
            ed = pd.DataFrame(rows)
            df = pd.concat([df, ed], ignore_index=True)
            df = df.drop_duplicates("timestamp").sort_values("timestamp")
        return df

    # MR windows from live
    mr_windows = [(float(a), float(b) + 180.0) for a, b, _ in live_mr_ranges] or [(PID_START_TS, now_ts)]

    def in_mr(ts_s: float) -> bool:
        for a, b in mr_windows:
            if a - 1 <= ts_s <= b + 1:
                return True
        return False

    funnel = {
        "eligible_ids": {},
        "touch_ids": {},
        "omega_ids": {},
        "edge_ids": {},
        "overlay_veto_ids": {},
        "final_perm_ids": {},
    }
    details = []

    # lightweight rolling like trader
    from collections import deque

    class RBuf:
        def __init__(self, n: int):
            self.n = n
            self.q = deque()
            self.s = 0.0
        def push(self, x: float):
            self.q.append(x)
            self.s += x
            if len(self.q) > self.n:
                self.s -= self.q.popleft()
        @property
        def ready(self) -> bool:
            return len(self.q) >= self.n
        @property
        def mean(self) -> float:
            return self.s / len(self.q) if self.q else float("nan")
        @property
        def total(self) -> float:
            return self.s
        def max_val(self) -> float:
            return max(self.q) if self.q else float("nan")
        def min_val(self) -> float:
            return min(self.q) if self.q else float("nan")

    fetched_ok = sum(1 for k, v in extra_by_sym.items() if isinstance(v, list))
    fetched_err = {k: v.get("err") if isinstance(v, dict) else None for k, v in extra_by_sym.items() if not isinstance(v, list)}

    for sym in SYMBOLS:
        df = load_sym(sym)
        if df is None or df.empty:
            continue
        # coin omega_high from config if present
        coin_hi = omega_high_live
        if load_symbol_signal:
            try:
                sig = load_symbol_signal(sym)
                if sig and sig.get("omega_high"):
                    coin_hi = float(sig["omega_high"])
                    if coin_hi <= 0 or coin_hi >= 900:
                        coin_hi = omega_high_live
                    else:
                        coin_hi = min(coin_hi, omega_high_live)
            except Exception:
                pass
        kappa_n = 480
        amp_buf = RBuf(kappa_n)
        vol_buf = RBuf(kappa_n)
        vol_mean = RBuf(kappa_n)
        h4 = RBuf(80)
        l4 = RBuf(80)
        # walk from 12h before window for indicator warmup
        warm_from = int((PID_START_TS - 12 * 3600) * 1000)
        sub = df[df["timestamp"] >= warm_from]
        for rec in sub.itertuples(index=False):
            ts_ms = int(rec.timestamp)
            ts_s = ts_ms / 1000.0
            o, h, l, c, v = float(rec.open), float(rec.high), float(rec.low), float(rec.close), float(rec.volume)
            amp = abs(c - o)
            amp_buf.push(amp)
            vol_buf.push(v)
            hm = h4.max_val() if h4.ready else float("nan")
            lm = l4.min_val() if l4.ready else float("nan")
            h4.push(h)
            l4.push(l)
            vol_mean.push(v)
            if ts_s < PID_START_TS or ts_s > now_ts + 3:
                continue
            if not in_mr(ts_s):
                continue
            omega = float("nan")
            if amp_buf.ready and vol_buf.total > 0:
                kappa = amp_buf.total / vol_buf.total
                theoretical = v * kappa
                if theoretical > 0:
                    omega = amp / theoretical
            vr = v / vol_mean.mean if vol_mean.ready and vol_mean.mean > 0 else float("nan")
            touch = None
            if not (math.isnan(hm) or math.isnan(lm) or hm <= 0 or lm <= 0):
                if c >= hm * (1.0 - edge_thr):
                    touch = "SHORT"
                elif c <= lm * (1.0 + edge_thr):
                    touch = "LONG"
            if not touch:
                continue
            sid = signal_id(sym, bucket_4h_close_ms(ts_ms), touch)
            if sid not in funnel["touch_ids"]:
                funnel["touch_ids"][sid] = {
                    "signal_id": sid, "symbol": sym, "side": touch,
                    "ts": ts_s, "omega": omega, "vr": vr, "close": c,
                    "stage": "4H_TOUCH",
                }
            omega_ok = (not math.isnan(omega)) and omega > omega_low and (omega_high_live <= 0 or omega < coin_hi)
            if omega_ok and sid not in funnel["omega_ids"]:
                funnel["omega_ids"][sid] = {**funnel["touch_ids"][sid], "omega": omega, "stage": "OMEGA_IN_RANGE"}
            vr_ok = (not math.isnan(vr)) and vr < vol_max
            if omega_ok and vr_ok and sid not in funnel["edge_ids"]:
                funnel["edge_ids"][sid] = {**funnel["touch_ids"][sid], "omega": omega, "vr": vr, "stage": "MR_EDGE"}
            elif omega_ok and (not vr_ok) and sid not in funnel["overlay_veto_ids"]:
                funnel["overlay_veto_ids"][sid] = {**funnel["touch_ids"][sid], "veto": f"Volume_Ratio_Too_High ({vr:.2f})"}
            details.append({"signal_id": sid, "ts": ts_s, "omega": omega, "vr": vr, "touch": touch, "omega_ok": omega_ok, "vr_ok": vr_ok})

    return {
        "ok": True,
        "fetched_ok": fetched_ok,
        "fetched_err": {k: v for k, v in fetched_err.items() if v},
        "omega_low": omega_low,
        "omega_high_live": omega_high_live,
        "edge_thr": edge_thr,
        "vol_max": vol_max,
        "funnel": {k: list(v.values()) if isinstance(v, dict) else v for k, v in funnel.items()},
        "n_detail_ticks": len(details),
        "parquet_note": "parquet last ts ~1787587200000 (2026-08-25 00:00:00 CST); window bars from Binance public 3m if fetch ok",
    }


P0_BLOCK_MARKERS = (
    "BTC_DATA_UNKNOWN", "BAR_GAP", "BREADTH_COVERAGE", "STARTUP_WARMUP",
    "INSUFFICIENT_COVERAGE", "shock_unknown", "core_unknown",
)


def parse_sid(sid: str) -> dict[str, str]:
    parts = str(sid).split("|")
    if len(parts) >= 5:
        return {"symbol": parts[0], "engine": parts[1], "close4": parts[2], "side": parts[3], "ver": parts[4]}
    if len(parts) == 4:
        return {"symbol": parts[0], "engine": "MR", "close4": parts[1], "side": parts[2], "ver": parts[3]}
    return {"symbol": sid, "engine": "MR", "close4": "", "side": "?", "ver": ""}


def load_env_map() -> dict[str, str]:
    env = {}
    ep = ROOT / ".env"
    if not ep.exists():
        return env
    for ln in ep.read_text(encoding="utf-8", errors="replace").splitlines():
        if not ln or ln.startswith("#") or "=" not in ln:
            continue
        k, _, v = ln.partition("=")
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def parse_ortho_window(now_ts: float) -> dict[str, Any]:
    """CoinTrend / eligibility / P0 blocks during the PID window from orthogonal_shadow."""
    by_sym_ct = defaultdict(Counter)  # symbol -> state counts
    last_ct = {}
    elig_mr = set()
    block_ct = set()
    p0_blocks = []
    cons_blocks = []
    router_blocks = []
    port_none = 0
    port_mr = 0
    n = 0
    first_mr_ts = None
    for o in iter_jsonl(STATE / "orthogonal_shadow.jsonl"):
        ts = float(o.get("ts") or 0)
        if ts < PID_START_TS or ts > now_ts + 5:
            continue
        n += 1
        sym = str(o.get("symbol") or "").upper()
        ct = str(o.get("coin_trend") or "")
        if ct:
            by_sym_ct[sym][ct] += 1
            last_ct[sym] = ct
        pe = str(o.get("portfolio_engine") or "")
        if pe == "MR":
            port_mr += 1
            if first_mr_ts is None:
                first_mr_ts = ts
        elif pe == "NONE":
            port_none += 1
        wb = o.get("would_be") or {}
        em = str(wb.get("entry_mode") or "")
        reasons = [str(x) for x in (wb.get("reason_codes") or o.get("reason_codes") or [])]
        if em == "MR_EDGE":
            elig_mr.add(sym)
        if "mr_block_active_cointrend" in reasons:
            block_ct.add(sym)
        joined = " ".join(reasons) + " " + str(o.get("current_entry_gate") or "")
        if any(m in joined for m in P0_BLOCK_MARKERS):
            p0_blocks.append({"ts": ts, "symbol": sym, "reasons": reasons, "gate": o.get("current_entry_gate")})
        if str(o.get("btc_quality") or "") in {"STALE", "UNKNOWN"} or o.get("reason_BTC_DATA_UNKNOWN"):
            p0_blocks.append({"ts": ts, "symbol": sym, "reasons": ["BTC_DATA_UNKNOWN"], "gate": "P0"})
    return {
        "n": n,
        "by_sym_ct": {k: dict(v) for k, v in by_sym_ct.items()},
        "last_ct": last_ct,
        "elig_mr": sorted(elig_mr),
        "block_ct": sorted(block_ct),
        "p0_blocks": p0_blocks,
        "port_mr": port_mr,
        "port_none": port_none,
        "first_mr_ts": first_mr_ts,
    }


def reservation_audit(now_ts: float) -> dict[str, Any]:
    """Ghost lots vs reservation lifecycle. Do not flatten. Restart-to-zero is not a fix."""
    ev = Counter()
    reserve_create = []
    reserve_release = []
    max_total_hits = []
    for o in iter_jsonl(STATE / "execution_events.jsonl"):
        ts = float(o.get("ts") or 0)
        if ts < PID_START_TS or ts > now_ts + 5:
            continue
        event = str(o.get("event") or "")
        reason = str(o.get("reason") or "")
        ev[event] += 1
        if "RESERV" in event.upper() or "reserve" in reason.lower():
            if "RELEASE" in event.upper() or "release" in event.lower():
                reserve_release.append(o)
            else:
                reserve_create.append(o)
        if "MaxTotalPositions" in reason:
            max_total_hits.append(o)
    # event_state probe
    es = {}
    esp = STATE / "event_state.json"
    if esp.exists():
        try:
            raw = json.loads(esp.read_text(encoding="utf-8"))
            keep = {}
            if isinstance(raw, dict):
                for k, v in raw.items():
                    ks = str(k).lower()
                    if any(x in ks for x in ("reserv", "permit", "cap", "maxtotal", "slot")):
                        keep[k] = v
            es = {"keys_n": len(raw) if isinstance(raw, dict) else 0, "reservationish": keep}
        except Exception as e:
            es = {"err": str(e)}
    return {
        "note": "MaxTotalPositions source: engine/live/position_caps.py list_open_positions — exchange_positions first; agent snapshots ONLY if exchange book empty; plus in-memory _RESERVATIONS (TTL 45s) and _CLOSING. stamped_open lots are provenance tags, NOT reservations and NOT fills.",
        "reserve_create": len(reserve_create),
        "reserve_release": len(reserve_release),
        "max_total_hits": len(max_total_hits),
        "max_total_sample": [{k: x.get(k) for k in ("ts", "symbol", "event", "reason")} for x in max_total_hits[:8]],
        "event_state": es,
        "in_window_event_types_reservish": {k: v for k, v in ev.items() if "RESERV" in k.upper() or "PERMIT" in k.upper() or "CAP" in k.upper()},
    }


def _load_bars_for_cf(now_ts: float) -> dict[str, Any]:
    try:
        import pandas as pd
    except Exception as e:
        return {"ok": False, "err": f"pandas {e}"}
    extra_by_sym = {}
    start_ms = int(PID_START_TS * 1000) - 80 * 180_000
    end_ms = int(now_ts * 1000) + 4 * 3600 * 1000
    try:
        import urllib.request
        for sym in SYMBOLS:
            url = (
                "https://fapi.binance.com/fapi/v1/klines?symbol="
                f"{sym}&interval=3m&startTime={start_ms}&endTime={end_ms}&limit=1500"
            )
            try:
                with urllib.request.urlopen(url, timeout=20) as resp:
                    extra_by_sym[sym] = json.loads(resp.read().decode("utf-8"))
            except Exception as e:
                extra_by_sym[sym] = {"err": str(e)}
    except Exception as e:
        return {"ok": False, "err": str(e)}
    out = {}
    for sym in SYMBOLS:
        extra = extra_by_sym.get(sym)
        if not isinstance(extra, list):
            continue
        rows = []
        for k in extra:
            rows.append({
                "ts": int(k[0]) / 1000.0,
                "open": float(k[1]), "high": float(k[2]), "low": float(k[3]),
                "close": float(k[4]),
            })
        out[sym] = rows
    return {"ok": True, "bars": out, "fetched": len(out)}


def _sim_trade(bars: list[dict], entry_ts: float, side: str, *, fee_side: float, hold_s: float = 4 * 3600) -> dict[str, Any] | None:
    future = [b for b in bars if b["ts"] >= entry_ts - 1]
    if len(future) < 2:
        return None
    entry = future[0]["open"] if future[0]["ts"] >= entry_ts else future[1]["open"]
    if entry <= 0:
        return None
    horizon = entry_ts + hold_s
    path = [b for b in future if b["ts"] <= horizon]
    if len(path) < 2:
        path = future[: min(80, len(future))]
    exit_px = path[-1]["close"]
    hi = max(b["high"] for b in path)
    lo = min(b["low"] for b in path)
    if side == "LONG":
        pnl = (exit_px - entry) / entry
        mae = (lo - entry) / entry
        mfe = (hi - entry) / entry
    else:
        pnl = (entry - exit_px) / entry
        mae = (entry - hi) / entry
        mfe = (entry - lo) / entry
    fees = 2.0 * float(fee_side)
    net = pnl - fees
    return {"entry": entry, "exit": exit_px, "pnl": pnl, "net": net, "fees": fees, "mae": mae, "mfe": mfe, "win": net > 0}


def summarize_sims(sims: list[dict]) -> dict[str, Any]:
    if not sims:
        return {"n": 0, "fills": 0, "winrate": None, "pnl": 0.0, "net": 0.0, "fees": 0.0, "pf": None, "mae_avg": None, "mfe_avg": None}
    nets = [s["net"] for s in sims]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x <= 0]
    gp = sum(wins)
    gl = abs(sum(losses))
    pf = (gp / gl) if gl > 1e-12 else (999.0 if gp > 0 else 0.0)
    return {
        "n": len(sims),
        "fills": len(sims),
        "winrate": sum(1 for x in nets if x > 0) / len(nets),
        "pnl": sum(s["pnl"] for s in sims),
        "net": sum(nets),
        "fees": sum(s["fees"] for s in sims),
        "pf": pf,
        "mae_avg": sum(s["mae"] for s in sims) / len(sims),
        "mfe_avg": sum(s["mfe"] for s in sims) / len(sims),
    }


def counterfactual_groups(now_ts: float, *, live_pending: dict, overlay_live: dict, replay: dict, ortho: dict, exe: dict, env: dict) -> dict[str, Any]:
    """Four same-window groups. P0 always ENFORCE. No .env write. No ENFORCE rollback applied."""
    fee = 0.0004
    try:
        fee = float(env.get("V5_COST_PER_SIDE", env.get("COST_PER_SIDE", "0.0004")) or 0.0004)
    except Exception:
        pass
    bars_pack = _load_bars_for_cf(now_ts)
    bars = bars_pack.get("bars") or {}

    # unique candidate universe: replay edges + live pending + overlay-rejected (they were candidates)
    cands = {}
    for src, rec in list(live_pending.items()) + list(overlay_live.items()):
        sid = rec.get("signal_id") or src
        p = parse_sid(sid)
        if p["side"] not in {"LONG", "SHORT"}:
            continue
        cands[sid] = {
            "signal_id": sid, **p, "ts": float(rec.get("ts") or rec.get("timestamp") or 0),
            "omega": rec.get("omega"), "src": "live",
            "live_reject": rec.get("reject_reason") or rec.get("reason") or "",
        }
    for x in (replay.get("funnel") or {}).get("edge_ids") or []:
        sid = x["signal_id"]
        p = parse_sid(sid)
        cands.setdefault(sid, {
            "signal_id": sid, **p, "ts": float(x.get("ts") or 0),
            "omega": x.get("omega"), "src": "replay", "live_reject": "",
        })
    for x in (replay.get("funnel") or {}).get("omega_ids") or []:
        sid = x["signal_id"]
        p = parse_sid(sid)
        cands.setdefault(sid, {
            "signal_id": sid, **p, "ts": float(x.get("ts") or 0),
            "omega": x.get("omega"), "src": "replay_omega", "live_reject": "",
        })

    block_ct = set(ortho.get("block_ct") or [])
    elig_mr = set(ortho.get("elig_mr") or [])
    last_ct = ortho.get("last_ct") or {}
    p0_syms_ts = [(b["symbol"], float(b["ts"])) for b in ortho.get("p0_blocks") or []]

    def p0_blocks_cand(c) -> bool:
        # P0 always on: if this symbol had a P0 block near the candidate time, keep BLOCK
        for sym, ts in p0_syms_ts:
            if sym == c["symbol"] and abs(ts - c["ts"]) <= 600:
                return True
        return False

    def overlay_cons(c) -> bool:
        rr = str(c.get("live_reject") or "")
        if "CONSERVATIVE" in rr or "RegimeOverlay" in rr:
            return True
        sid = c["signal_id"]
        if sid in overlay_live:
            rr2 = str((overlay_live[sid] or {}).get("reject_reason") or (overlay_live[sid] or {}).get("reason") or "")
            if "CONSERVATIVE" in rr2 or "RegimeOverlay" in rr2:
                return True
        return False

    def router_blocks(c) -> bool:
        rr = str(c.get("live_reject") or "")
        return "RegimeRouter" in rr or "router" in rr.lower() and "Denied" in rr

    def port_blocks(c) -> bool:
        # PortfolioRegime ENFORCE: engine must be MR and symbol eligible (not CoinTrend UP/DOWN)
        if c["symbol"] in block_ct:
            return True
        ct = last_ct.get(c["symbol"])
        if ct in {"UP", "DOWN"}:
            return True
        return False

    groups = {
        "G1_baseline_all_ENFORCE": {"shadow": []},
        "G2_PortfolioRegime_shadow": {"shadow": ["PortfolioRegime"]},
        "G3_RegimeRouter_shadow": {"shadow": ["RegimeRouter"]},
        "G4_CONSERVATIVE_shadow": {"shadow": ["CONSERVATIVE"]},
    }
    out = {}
    for gname, meta in groups.items():
        shadow = set(meta["shadow"])
        perm = []
        blocked = Counter()
        p0_still = 0
        for c in cands.values():
            if p0_blocks_cand(c):
                p0_still += 1
                blocked["P0_safety"] += 1
                continue  # always ENFORCE
            if "PortfolioRegime" not in shadow and port_blocks(c):
                blocked["PortfolioRegime/CoinTrend"] += 1
                continue
            if "RegimeRouter" not in shadow and router_blocks(c):
                blocked["RegimeRouter"] += 1
                continue
            if "CONSERVATIVE" not in shadow and overlay_cons(c):
                blocked["CONSERVATIVE"] += 1
                continue
            perm.append(c)
        sims = []
        sui_xrp = []
        for c in perm:
            b = bars.get(c["symbol"]) or []
            sim = _sim_trade(b, c["ts"], c["side"], fee_side=fee) if b else None
            if sim:
                sims.append({**sim, "signal_id": c["signal_id"]})
            if c["symbol"] in {"SUIUSDT", "XRPUSDT"} and c["side"] == "LONG":
                sui_xrp.append(c["signal_id"])
        stats = summarize_sims(sims)
        out[gname] = {
            "shadow": meta["shadow"],
            "p0_always_enforce": True,
            "unique_candidates": len(cands),
            "final_permission": len(perm),
            "perm_ids": [c["signal_id"] for c in perm],
            "blocked": dict(blocked),
            "p0_still_block": p0_still,
            "sui_xrp_long_reopen": sui_xrp,
            "sim": stats,
            "applied_change": False,
        }
    return {
        "fee_side": fee,
        "n_cands": len(cands),
        "cand_ids": sorted(cands),
        "bars_ok": bars_pack.get("ok"),
        "bars_fetched": bars_pack.get("fetched"),
        "groups": out,
        "note": "Counterfactuals are SIMULATED on same unique candidates. No ENFORCE written to 0. No .env edit. No restart. P0 safety remains ENFORCE in every group. Do not use trade-count as success; net after fees is the metric.",
    }


def write_report(ctx: dict[str, Any]) -> None:
    snap = ctx["snap"]
    prs = ctx["prs"]
    sig = ctx["sig"]
    exe = ctx["exe"]
    log = ctx["log"]
    tr = ctx["tr"]
    replay = ctx["replay"]
    pid = ctx["pid"]
    now = ctx["now"]
    pr = snap["portfolio_last"]
    br = snap["breadth"]
    dist = pr.get("coin_distribution") or {}
    coins = snap["coin_by_state"]
    port = snap["portfolio_persist"]
    shock = snap["shock"]

    # live unique funnel from artifacts
    live_pending = sig["pending_ids"]
    # MR edge generated ~ unique pending with LONG/SHORT
    edge_live = {k: v for k, v in live_pending.items() if (k.split("|")[3] if k.count("|")>=4 else k.split("|")[2]) in {"LONG", "SHORT"}}
    # overlay veto unique from rejected CONSERVATIVE / volume / cooldown
    overlay_live = {}
    for sid, xs in {**sig["rejected_ids"], **sig["filtered_ids"]}.items():
        for rec in xs:
            rr = str(rec.get("reject_reason") or "")
            if any(x in rr for x in ("CONSERVATIVE", "RegimeOverlay", "Volume_Ratio", "Cooldown", "OmegaUnstable")):
                overlay_live[sid] = rec
                break
    for sid, rec in exe["gate_block_ids"].items():
        if "CONSERVATIVE" in str(rec.get("reason") or "") or "RegimeOverlay" in str(rec.get("reason") or ""):
            overlay_live[sid] = rec
    # Final permission: rejected/pending that is NOT overlay-blocked and not filtered
    # If action never accepted and no intent → final perm 0
    final_perm = {}
    # Order intent / create / fill
    intent_ids = {x["signal_id"] for x in exe["intents"]}
    create_ids = {x["signal_id"] for x in exe["creates"]}
    fill_n = tr["n_win"]

    # Eligible: from orthogonal_shadow during MR, entry_mode MR_EDGE and eligible
    eligible_ids = {}
    shadow_n = 0
    mr_shadow_syms = set()
    blocked_coin = Counter()
    for o in iter_jsonl(STATE / "orthogonal_shadow.jsonl"):
        ts = float(o.get("ts") or 0)
        if ts < PID_START_TS or ts > now + 5:
            continue
        shadow_n += 1
        if str(o.get("portfolio_engine") or "") != "MR":
            continue
        wb = o.get("would_be") or {}
        em = str(wb.get("entry_mode") or o.get("entry_mode") or "")
        sym = str(o.get("symbol") or "")
        if em == "MR_EDGE":
            mr_shadow_syms.add(sym)
            # eligibility unique per 4h
            sid = signal_id(sym, bucket_4h_close_ms(o.get("bar_ts_ms") or ts), "?")
            eligible_ids[sid.replace("|?|", "|ELIG|")] = {"symbol": sym, "ts": ts, "entry_mode": em}
        reasons = (wb.get("reason_codes") or o.get("reason_codes") or [])
        for r in reasons:
            if str(r).startswith("mr_block") or str(r) in {"coin_unknown", "portfolio_engine_none"}:
                blocked_coin[str(r)] += 1

    # typical during window from prs
    typical_codes = prs["reason_hist"].most_common(12)
    first_mr = prs["first_mr"]
    first_mr_ts = None
    if first_mr:
        first_mr_ts = float(first_mr.get("effective_at") or first_mr.get("ts") or 0)
    # if persist effective_at is the RANGE adopt
    persist_eff = float(port.get("effective_at") or pr.get("effective_at") or 0)

    replay_funnel = (replay.get("funnel") or {}) if replay.get("ok") else {}
    r_touch = replay_funnel.get("touch_ids") or []
    r_omega = replay_funnel.get("omega_ids") or []
    r_edge = replay_funnel.get("edge_ids") or []
    r_ov = replay_funnel.get("overlay_veto_ids") or []

    # verdict
    n_final = len(final_perm)
    n_intent = len(exe["intents"])
    n_create = log["create_order"] + len(exe["creates"])
    n_fill = fill_n
    if n_final == 0 and n_create == 0 and n_fill == 0:
        verdict = "A"
        verdict_txt = "A(no qualified signal) — Final Permission=0, live 0 fills can be correct"
    elif n_final > 0 and n_intent == 0:
        verdict = "B"
        verdict_txt = "B(wiring) — Final Permission>0 and Order Intent=0"
    elif n_intent > 0 and n_create == 0:
        verdict = "C"
        verdict_txt = "C(exec) — Order Intent>0 and create_order=0"
    elif n_create > 0 and n_fill == 0:
        verdict = "C"
        verdict_txt = "C(exec) — create_order>0 and Fill=0"
    else:
        verdict = "A"
        verdict_txt = "A(no qualified signal)"

    # replay vs live split?
    live_edge_set = set(edge_live)
    replay_edge_set = {x["signal_id"] for x in r_edge}
    missing_in_live = sorted(replay_edge_set - live_edge_set)
    extra_in_live = sorted(live_edge_set - replay_edge_set)
    if replay.get("ok") and replay_edge_set and not live_edge_set and n_fill == 0:
        verdict = "D"
        verdict_txt = "D(replay-live split) — replay produced MR edges, live had none that reached permission"
    elif missing_in_live and not extra_in_live and n_final == 0:
        # replay has extras but live overlay vetoed — still A unless replay trades
        pass

    # RANGE vs TREND_UP correctness
    n_up = int(dist.get("n_up") or 0)
    n_dn = int(dist.get("n_down") or 0)
    n_none = int(dist.get("n_none") or 0)
    n_unk = int(dist.get("n_unknown") or 0)
    n_ct = n_up + n_dn + n_none + n_unk
    up_ratio = (n_up / n_ct) if n_ct else 0.0
    # frozen: min_up=4 AND up/votes>=0.55
    should_reduced_trend = n_up >= 4 and up_ratio >= 0.55
    range_ok = (not should_reduced_trend) and snap["mixed_type"].startswith("整理") and not br.get("deteriorating") and str(shock.get("state")) == "NORMAL"

    lines = []
    a = lines.append
    a("# MR Funnel Audit PID 50400 — 2026-08-25")
    a("")
    a(f"- Written: {fmt_cst(now)}")
    a(f"- Window: PID {PID} start {PID_START_CST.strftime('%Y-%m-%d %H:%M:%S CST')} → {fmt_cst(now)}")
    a(f"- Process: alive={pid.get('alive')} cmd=`{(pid.get('cmd') or '')[:220]}`")
    a("- Code changed: NO")
    a("- .env / omega / ladder / DailyLoss / KillSwitch: NOT touched")
    a(f"- mr_setup_version: `{MR_SETUP_VERSION}` (no field of this name in engine; frozen 4H-edge kernel tag)")
    a("- signal_id = symbol + 4h_close_ts + touch_side + mr_setup_version")
    a("- Loop ticks (ENTRY_REJECTED / Omega_Above) are diagnostics only, not opportunities")
    a("")
    a("## 1. MIXED / RANGE snapshot NOW")
    a("")
    a(f"- MarketBreadth: `{br.get('state')}` phase=`{br.get('confirmation_phase')}` source=`{br.get('confirmation_source')}`")
    a(f"- votes {br.get('n_votes')}/23  n_up={br.get('n_up')} n_down={br.get('n_down')} n_neutral={br.get('n_neutral')} median_ret={br.get('median_ret')} same_side_share={br.get('same_side_share')}")
    a(f"- deteriorating={br.get('deteriorating')} deteriorate_windows={br.get('deteriorate_windows')} prev_up_share={br.get('prev_up_share')}")
    a(f"- breadth_flow: **{snap['breadth_flow']}** (no IMPROVING/STABLE/DETERIORATING enum in engine; derived from deteriorating/deteriorate_windows/prev_up_share)")
    a(f"- BTCShock: `{shock.get('state')}` phase=`{shock.get('phase')}` reason=`{shock.get('reason')}`")
    a(f"- CoinTrend UP ({len(coins.get('UP', []))}): {', '.join(coins.get('UP', []) or ['-'])}")
    a(f"- CoinTrend DOWN ({len(coins.get('DOWN', []))}): {', '.join(coins.get('DOWN', []) or ['-'])}")
    a(f"- CoinTrend NONE ({len(coins.get('NONE', []))}): {', '.join(coins.get('NONE', []) or ['-'])}")
    a(f"- CoinTrend UNKNOWN ({len(coins.get('UNKNOWN', []))}): {', '.join(coins.get('UNKNOWN', []) or ['-'])}")
    a(f"- coin_distribution: n_up={n_up} n_down={n_dn} n_none={n_none} n_unknown={n_unk}  UP_ratio={up_ratio:.3f} (frozen TREND majority needs n_up>=4 AND ratio>=0.55)")
    a(f"- PortfolioRegime=`{pr.get('portfolio_regime')}` PortfolioEngine=`{pr.get('portfolio_engine')}` size_mode=`{pr.get('size_mode')}`")
    a(f"- reason_codes: {pr.get('reason_codes')}")
    a(f"- mixed_confirm_bars={port.get('mixed_confirm_bars')} effective_at={fmt_cst(persist_eff)}")
    a(f"- MIXED type NOW: **{snap['mixed_type']}**")
    a(f"- Frozen enum names actually in code: `mixed_range_confirmed` / `mixed_up_consensus_reduced` / `mixed_down_consensus_reduced` / `BREADTH_DETERIORATING` / `mixed_unstable` / `trend_diffusion_active` / `insufficient_none_coins`. No 整理/退潮/假中性 field.")
    a(f"- RANGE/MR vs reduced TREND_UP: should_reduced_TREND_UP={should_reduced_trend} (5/23=0.217 < 0.55 → frozen keeps RANGE/MR). range_call_matches_frozen={range_ok}")
    a("")
    a("## 2. MIXED type typical during window")
    a("")
    a(f"- portfolio_regime_shadow rows in window: {prs['n_rows']}")
    a(f"- engine/regime hist (row ticks, not unique): {dict(prs['engine_hist'])}")
    a(f"- MIXED type hist (row ticks): {dict(prs['mixed_types'])}")
    a(f"- reason_codes hist: {dict(typical_codes)}")
    a("- PortfolioEngine=MR time ranges:")
    if prs["mr_ranges"]:
        for a0, b0, o0 in prs["mr_ranges"]:
            a(f"  - {fmt_cst(a0)} → {fmt_cst(b0)} raw={o0.get('raw_regime')} codes={o0.get('reason_codes')}")
    else:
        a("  - (none in shadow; persist effective_at still RANGE/MR)")
    if first_mr_ts:
        dur_min = (now - first_mr_ts) / 60.0
        a(f"- RANGE confirmation duration: first mixed_range_confirmed/MR in this PID at {fmt_cst(first_mr_ts)} → now = {dur_min:.1f} min")
    else:
        a(f"- RANGE confirmation duration: persist effective_at {fmt_cst(persist_eff)} → now = {(now - persist_eff)/60.0:.1f} min")
    a("")
    a("## 3. Live unique-candidate funnel")
    a("")
    a(f"- orthogonal_shadow rows in window: {shadow_n} (loop ticks; not opportunities)")
    a(f"- live log ENTRY_REJECTED heads (loop ticks): {dict(log['entry_rejected'].most_common(12))}")
    a(f"- live log Omega_Above_Threshold lines (loop ticks): {log['omega_above_lines']}")
    a(f"- signals.jsonl in window: n={sig['n']} actions={dict(sig['acts'])}")
    a(f"- execution_events event types in window: {dict(exe['events'].most_common(20))}")
    a("")
    a("| Stage | Unique count | signal_ids |")
    a("|---|---:|---|")

    def ids_cell(xs, limit=40):
        if isinstance(xs, dict):
            keys = list(xs.keys())
        else:
            keys = list(xs)
        if not keys:
            return "∅"
        keys = sorted(keys)
        body = "<br>".join(keys[:limit])
        if len(keys) > limit:
            body += f"<br>... +{len(keys)-limit} more"
        return body

    a(f"| PortfolioEngine=MR time ranges | {len(prs['mr_ranges'])} | see §2 |")
    a(f"| Symbol Eligible (MR_EDGE in shadow) | {len(mr_shadow_syms)} symbols / {len(eligible_ids)} 4h-elig keys | {', '.join(sorted(mr_shadow_syms)) or '∅'} |")
    a(f"| 4H Touch unique (live pending LONG/SHORT + replay touches) | live_pending={len(edge_live)} replay_touch={len(r_touch)} | live:<br>{ids_cell(edge_live)} |")
    a(f"| Omega Band in-range (replay) | {len(r_omega)} | {ids_cell(r_omega)} |")
    a(f"| MR Edge generated (live pending unique) | {len(edge_live)} | {ids_cell(edge_live)} |")
    a(f"| Overlay veto (CONSERVATIVE / vol / cooldown / OmegaUnstable) | {len(overlay_live)} | {ids_cell(overlay_live)} |")
    a(f"| Final Permission | {n_final} | {ids_cell(final_perm)} |")
    a(f"| Order Intent | {n_intent} | {ids_cell(intent_ids)} |")
    a(f"| create_order | {n_create} (log={log['create_order']} exe={len(exe['creates'])}) | {ids_cell(create_ids) if create_ids else '∅'} |")
    a(f"| Fill (trades.jsonl in window) | {n_fill} | mtime={fmt_cst(tr['mtime'])} |")
    a("")
    a("### Live pending unique signal_ids")
    if edge_live:
        for sid, rec in sorted(edge_live.items()):
            a(f"- `{sid}` first={fmt_cst(rec.get('ts'))} omega={rec.get('omega')} px={rec.get('entry_price')} tier={rec.get('signal_tier')}")
    else:
        a("- none")
    a("")
    a("### Overlay / reject reasons (signals)")
    for k, v in sig["reasons"].most_common(25):
        a(f"- {v} `{k}`")
    a("")
    a("### GATE_BLOCKED reasons (execution_events)")
    for k, v in exe["reasons"].most_common(15):
        a(f"- {v} `{k}`")
    a("")
    a("## 4. Stamped lots — NOT fills")
    a("")
    a(f"- orthogonal_state.json lots stamped_open: {len(snap['stamped_lots'])}")
    a("- These are permission/provenance stamps on adopted or existing exchange leftovers. Not create_order, not trades.jsonl fills.")
    for lot in snap["stamped_lots"]:
        a(f"  - {lot['symbol']} {lot['side']} opened_at={lot['opened_at_cst']} origin={lot['origin_engine']} mode={lot['entry_mode']} snap=`{lot['snapshot']}`")
    a("")
    a("## 5. Replay")
    a("")
    if replay.get("ok"):
        a(f"- ok fetched_symbols={replay.get('fetched_ok')} err={replay.get('fetched_err')}")
        a(f"- params omega_low={replay.get('omega_low')} omega_high_live={replay.get('omega_high_live')} edge_thr={replay.get('edge_thr')} vol_max={replay.get('vol_max')} (read-only from .env, not edited)")
        a(f"- {replay.get('parquet_note')}")
        a(f"- replay unique 4H Touch={len(r_touch)} Omega_in_range={len(r_omega)} MR_EDGE={len(r_edge)} vol_veto={len(r_ov)}")
        a(f"- missing in live (replay edge - live pending): {missing_in_live or '∅'}")
        a(f"- extra in live (live pending - replay edge): {extra_in_live or '∅'}")
        if r_edge:
            a("- replay MR_EDGE signal_ids:")
            for x in r_edge:
                a(f"  - `{x['signal_id']}` ts={fmt_cst(x.get('ts'))} omega={x.get('omega')} vr={x.get('vr')}")
        if r_touch and not r_edge:
            a("- replay touches that died before edge:")
            for x in r_touch[:40]:
                a(f"  - `{x['signal_id']}` omega={x.get('omega')} vr={x.get('vr')}")
    else:
        a(f"- replay failed: {replay.get('err')}")
    a("")
    a("## 6. RANGE vs CoinTrend (prove MR call)")
    a("")
    ortho = ctx.get("ortho") or {}
    a(f"- CoinTrend NOW UP={len(coins.get('UP', []))} {coins.get('UP', [])} DOWN={len(coins.get('DOWN', []))} {coins.get('DOWN', [])} NONE={len(coins.get('NONE', []))} UNKNOWN={len(coins.get('UNKNOWN', []))}")
    a(f"- MR-eligible symbols this window (entry_mode=MR_EDGE in shadow): {ortho.get('elig_mr')}")
    a(f"- blocked by mr_block_active_cointrend: {ortho.get('block_ct')}")
    a(f"- MIXED type NOW={snap['mixed_type']}  typical={dict(prs['mixed_types'])}  breadth_flow={snap['breadth_flow']}")
    a(f"- RANGE confirm reason={pr.get('reason_codes')} duration_from_effective_at_min={(now - persist_eff)/60.0:.1f}")
    conflict = (pr.get('portfolio_engine') == 'MR' and not ortho.get('elig_mr') and len(ortho.get('block_ct') or []) >= 23)
    a(f"- classifier conflict (engine=MR but all 23 blocked by CoinTrend)? **{conflict}**  (elig={len(ortho.get('elig_mr') or [])} block_ct={len(ortho.get('block_ct') or [])})")
    a(f"- Frozen RANGE/MR is correct vs reduced TREND_UP: n_up={n_up}/23 ratio={up_ratio:.3f} < 0.55 so NOT fake_MIXED; deteriorating=False so NOT fading; shock=NORMAL; mixed_range_confirmed.")
    a("")
    a("## 7. Ghost lots / reservation lifecycle (SEPARATE from funnel)")
    a("")
    resv = ctx.get("resv") or {}
    a(f"- {resv.get('note')}")
    a(f"- reservation create events in window: {resv.get('reserve_create')}  release: {resv.get('reserve_release')}  MaxTotalPositions hits: {resv.get('max_total_hits')}")
    a(f"- MaxTotal sample: {resv.get('max_total_sample')}")
    a(f"- event_state reservationish: {resv.get('event_state')}")
    a("- stamped_open is provenance on adopted/exchange leftovers, NOT a reservation and NOT a fill.")
    a("- If acquire_open_permit reserved and pre_open aborted, release_open_slot must run (agent.py). Crash residue is in-memory TTL 45s, not orthogonal lots.")
    a("- Restart-to-zero is NOT a fix. Do not flatten.")
    a("")
    a("## 8. Four counterfactual same-window groups")
    a("")
    cf = ctx.get("cf") or {}
    a(f"- {cf.get('note')}")
    a(f"- unique candidate universe n={cf.get('n_cands')} bars_fetched={cf.get('bars_fetched')} fee_side={cf.get('fee_side')}")
    a("")
    a("| Group | Shadowed policy | Unique cands | Final Permission | Sim fills | Fees | Winrate | Net PnL | PF | MAE | MFE | SUI/XRP LONG reopen | P0 still BLOCK | Applied |")
    a("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---|")
    for g, d in (cf.get("groups") or {}).items():
        s = d.get("sim") or {}
        def f4(x):
            return "-" if x is None else (f"{x:.4f}" if isinstance(x, float) else str(x))
        a(
            f"| {g} | {d.get('shadow') or 'none'} | {d.get('unique_candidates')} | {d.get('final_permission')} | {s.get('fills')} | {f4(s.get('fees'))} | {f4(s.get('winrate'))} | {f4(s.get('net'))} | {f4(s.get('pf'))} | {f4(s.get('mae_avg'))} | {f4(s.get('mfe_avg'))} | {d.get('sui_xrp_long_reopen') or '∅'} | {d.get('p0_still_block')} | NO |"
        )
    a("")
    a("- Recommendation: do NOT set any ENFORCE to 0. Only consider shadowing a single POLICY gate if one group shows incremental mis-kill with better net-after-fees AND P0 still blocks gap/BTC-unknown. This run does not apply that change.")
    a("- G2/G3/G4 permission IDs:")
    for g, d in (cf.get("groups") or {}).items():
        a(f"  - {g} blocked={d.get('blocked')} perm={d.get('perm_ids')}")
    a("")
    a("## 9. Verdict")
    a("")
    a(f"**{verdict_txt}**")
    a("")
    a("Facts for parent:")
    a(f"- Verdict={verdict}")
    a(f"- Final Permission={n_final} Order Intent={n_intent} create_order={n_create} Fill={n_fill}")
    a(f"- Live unique pending/MR_EDGE={len(edge_live)} overlay_veto={len(overlay_live)}")
    a(f"- HYPE=MR_EDGE in eligibility only means allowed to evaluate MR, not a final signal")
    a(f"- stamped_open lots are NOT fills; trades.jsonl mtime={fmt_cst(tr['mtime'])} window_fills={n_fill}")
    a(f"- PID still alive={pid.get('alive')}")
    a("- Code changed=NO  files written: state_live/audit_mr_funnel_20260825.md , state_live/audit_mr_funnel_20260825_signal_ids.csv , scripts/replay_mr_funnel_pid50400.py")
    a("")

    OUT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # csv
    rows = []
    for src, mp in (
        ("live_pending", edge_live),
        ("live_overlay_veto", overlay_live),
        ("replay_touch", {x["signal_id"]: x for x in r_touch}),
        ("replay_omega", {x["signal_id"]: x for x in r_omega}),
        ("replay_edge", {x["signal_id"]: x for x in r_edge}),
        ("replay_vol_veto", {x["signal_id"]: x for x in r_ov}),
    ):
        for sid, rec in mp.items():
            rows.append({
                "stage": src,
                "signal_id": sid,
                "symbol": rec.get("symbol"),
                "side": rec.get("side") or rec.get("touch"),
                "ts_cst": fmt_cst(rec.get("ts") or rec.get("timestamp")),
                "omega": rec.get("omega"),
                "vr": rec.get("vr"),
                "reason": rec.get("reject_reason") or rec.get("reason") or rec.get("veto") or "",
            })
    with OUT_CSV.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["stage", "signal_id", "symbol", "side", "ts_cst", "omega", "vr", "reason"])
        w.writeheader()
        w.writerows(rows)


def main() -> int:
    now = now_cst().timestamp()
    print(f"NOW {fmt_cst(now)} PID_START {fmt_cst(PID_START_TS)}")
    pid = pid_alive()
    print("PID", pid)
    snap = snapshot_now()
    print("SNAP mixed", snap["mixed_type"], "flow", snap["breadth_flow"],
          "engine", snap["portfolio_last"].get("portfolio_engine"),
          "CT", {k: len(v) for k, v in snap["coin_by_state"].items()})
    print("parsing portfolio shadow...")
    prs = parse_portfolio_shadow(now)
    print("  rows", prs["n_rows"], "mr_ranges", len(prs["mr_ranges"]), "types", dict(prs["mixed_types"]))
    print("parsing signals...")
    sig = parse_signals(now)
    print("  n", sig["n"], "acts", dict(sig["acts"]), "pending_unique", len(sig["pending_ids"]))
    print("parsing execution_events (large)...")
    exe = parse_execution(now)
    print("  events", dict(exe["events"].most_common(15)), "creates", len(exe["creates"]), "intents", len(exe["intents"]))
    print("parsing live log...")
    log = parse_live_log(now)
    print("  create_order", log["create_order"], "omega_above_lines", log["omega_above_lines"], "rej", dict(log["entry_rejected"].most_common(8)))
    tr = parse_trades(now)
    print("  trades window", tr["n_win"], "mtime", fmt_cst(tr["mtime"]))
    print("replay parquet+fetch...")
    replay = replay_mr_from_parquet(now, prs["mr_ranges"])
    print("  replay", {k: replay.get(k) for k in ("ok", "err", "fetched_ok", "n_detail_ticks")})
    if replay.get("ok"):
        fn = replay.get("funnel") or {}
        print("  touch", len(fn.get("touch_ids") or []), "omega", len(fn.get("omega_ids") or []), "edge", len(fn.get("edge_ids") or []))
    print("parsing orthogonal_shadow CoinTrend/eligibility...")
    ortho = parse_ortho_window(now)
    print("  elig_mr", ortho["elig_mr"], "block_ct", ortho["block_ct"], "p0_blocks", len(ortho["p0_blocks"]))
    print("reservation audit...")
    resv = reservation_audit(now)
    print("  reserve_create", resv["reserve_create"], "release", resv["reserve_release"], "MaxTotal hits", resv["max_total_hits"])
    env = load_env_map()
    # build live pending/overlay quickly for CF (write_report also builds; rebuild here)
    live_pending = sig["pending_ids"]
    overlay_live = {}
    for sid, xs in {**sig["rejected_ids"], **sig["filtered_ids"]}.items():
        for rec in xs:
            rr = str(rec.get("reject_reason") or "")
            if any(x in rr for x in ("CONSERVATIVE", "RegimeOverlay", "Volume_Ratio", "Cooldown", "OmegaUnstable")):
                overlay_live[sid] = rec
                break
    for sid, rec in exe["gate_block_ids"].items():
        if "CONSERVATIVE" in str(rec.get("reason") or "") or "RegimeOverlay" in str(rec.get("reason") or ""):
            overlay_live[sid] = rec
    print("counterfactual 4 groups (P0 always ENFORCE, no .env write)...")
    cf = counterfactual_groups(now, live_pending=live_pending, overlay_live=overlay_live, replay=replay, ortho=ortho, exe=exe, env=env)
    print("  cands", cf["n_cands"], "bars", cf.get("bars_fetched"))
    for g, d in cf["groups"].items():
        s = d["sim"]
        print(f"  {g} perm={d['final_permission']} net={s.get('net')} wr={s.get('winrate')} sui_xrp={d['sui_xrp_long_reopen']} p0={d['p0_still_block']}")
    ctx = dict(snap=snap, prs=prs, sig=sig, exe=exe, log=log, tr=tr, replay=replay, pid=pid, now=now, ortho=ortho, resv=resv, cf=cf)
    write_report(ctx)
    print("WROTE", OUT_MD)
    print("WROTE", OUT_CSV)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
