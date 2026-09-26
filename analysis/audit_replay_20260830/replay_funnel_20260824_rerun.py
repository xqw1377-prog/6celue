#!/usr/bin/env python3
"""08-24 全天唯一 signal_id 同窗漏斗回放（P2 准备版）。

用途：在网络与水位稳定后，复核 08-24「零交易」是否为闸门误杀。
原则（与 PID 50400 审计一致）：
- 不放宽任何阈值、不动 ENFORCE、不改 .env、不重启进程；
- signal_id = symbol|engine|4h_close_ts|setup_side|setup_version（循环 tick 不算机会）；
- 只读：execution_events / regime_trace / capital_opportunity_shadow / data/*.parquet。

产出：state_live/audit_funnel_20260824.md（+ .csv 明细）
注意：parquet 为离线数据，若与实盘 3m bar 存在缺口，先补齐再下结论
（结论必须等网络稳定后复核，本脚本只负责把证据链摆出来）。

用法:
    python scripts/replay_funnel_20260824.py
"""

from __future__ import annotations

import csv
import json
import math
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]  # rerun copy lives in analysis/audit_replay_20260830/
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CST = timezone(timedelta(hours=8))
WIN_START = datetime(2026, 8, 24, 0, 0, 0, tzinfo=CST)
WIN_END = datetime(2026, 8, 25, 0, 0, 0, tzinfo=CST)
TS0 = WIN_START.timestamp()
TS1 = WIN_END.timestamp()
STATE = ROOT / "state_live"
OUT_DIR = ROOT / "analysis" / "audit_replay_20260830"
OUT_DIR.mkdir(parents=True, exist_ok=True)
OUT_MD = OUT_DIR / "audit_funnel_20260824_rerun.md"
OUT_CSV = OUT_DIR / "audit_funnel_20260824_signal_ids_rerun.csv"

SYMBOLS = [
    "AAVEUSDT", "ADAUSDT", "AVAXUSDT", "BCHUSDT", "BNBUSDT", "DOGEUSDT",
    "ENAUSDT", "ETHUSDT", "FETUSDT", "HYPEUSDT", "LINKUSDT", "LTCUSDT",
    "NEARUSDT", "OPUSDT", "ORDIUSDT", "RENDERUSDT", "SOLUSDT", "SUIUSDT",
    "TAOUSDT", "TIAUSDT", "WLDUSDT", "XMRUSDT", "XRPUSDT",
]
COIN = {s: s.replace("USDT", "").lower() for s in SYMBOLS}


def fmt(ts: float) -> str:
    return datetime.fromtimestamp(ts, CST).strftime("%H:%M:%S")


def load_jsonl_window(path: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not path.is_file():
        return out
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - 120_000_000))
        for line in f:
            try:
                e = json.loads(line)
            except Exception:
                continue
            t = float(e.get("ts") or 0)
            if TS0 <= t < TS1:
                out.append(e)
    return out


def signal_id_from_reason(reason: str, symbol: str) -> str:
    """execution_events 的 CONFIRMED reason 形如 SYM|MR|<4h_ms>|LONG|ver。"""
    parts = [p for p in str(reason or "").split("|") if p]
    if len(parts) >= 4:
        return f"{symbol}|{parts[1]}|{parts[2]}|{parts[3]}|{parts[4] if len(parts) > 4 else ''}"
    return f"{symbol}|UNKNOWN|{int(TS0*1000)}|?|"


def main() -> int:
    exe = load_jsonl_window(STATE / "execution_events.jsonl")
    reg = load_jsonl_window(STATE / "hermes_audit" / "regime_trace.jsonl")
    cap = load_jsonl_window(STATE / "capital_opportunity_shadow.jsonl")

    # ── 1) Gate 漏斗（唯一 signal_id 去重） ─────────────────────────
    gate_by_sid: dict[str, list[dict[str, Any]]] = defaultdict(list)
    confirmed: dict[str, dict[str, Any]] = {}
    intents: list[dict[str, Any]] = []
    for e in exe:
        ev = e.get("event")
        sym = str(e.get("symbol") or "")
        if ev == "GATE_BLOCKED":
            # gate 拦截事件不带 signal_id，用 (symbol, bar_ts) 近似聚合后再去重
            key = f"{sym}|bar={e.get('bar_ts_ms')}"
            gate_by_sid[key].append(e)
        elif ev == "CONFIRMED":
            sid = signal_id_from_reason(str(e.get("reason") or ""), sym)
            confirmed[sid] = e
        elif ev == "INTENT_CREATED":
            intents.append(e)

    # ── 2) 拦截原因分布 ─────────────────────────────────────────────
    reason_cat: Counter[str] = Counter()
    blocked_events = [e for e in exe if e.get("event") == "GATE_BLOCKED"]
    for e in blocked_events:
        r = str(e.get("reason") or "").split("|")[0]
        reason_cat[r] += 1

    # ── 3) CONSERVATIVE 时间线与边际拦截 ───────────────────────────
    cons_on_s = 0.0
    prev_t = TS0
    cons_windows: list[tuple[str, str, int]] = []
    state = None
    for r in reg:
        t = float(r.get("ts") or 0)
        a = r.get("assessment") or {}
        cur = bool(a.get("conservative_recommended"))
        if state is None:
            state = cur
        if cur != state:
            cons_windows.append((fmt(prev_t), fmt(t), int(state)))
            cons_on_s += (t - prev_t) if state else 0.0
            prev_t, state = t, cur
    if state is not None:
        cons_windows.append((fmt(prev_t), fmt(TS1), int(state)))
        cons_on_s += (TS1 - prev_t) if state else 0.0

    # CONSERVATIVE 拦截的 (symbol,bar) 里有多少在 CONSERVATIVE=OFF 时段也被其它原因拦
    cons_blocks = [e for e in blocked_events if "RegimeOverlay" in str(e.get("reason") or "")]
    other_blocks_by_key: dict[str, list[str]] = defaultdict(list)
    for e in blocked_events:
        r = str(e.get("reason") or "")
        if "RegimeOverlay" not in r:
            other_blocks_by_key[f"{e.get('symbol')}|bar={e.get('bar_ts_ms')}"].append(r.split('|')[0])

    # ── 4) Parquet 动量复核 ExtremeMomentumCT ─────────────────────
    mom_check: dict[str, dict[str, float]] = {}
    try:
        import pandas as pd

        for sym in SYMBOLS:
            coin = COIN[sym]
            p = ROOT / "data" / f"{coin}_futures_3m_2y.parquet"
            if not p.is_file():
                continue
            df = pd.read_parquet(p, columns=None)
            tcol = next((c for c in df.columns if c.lower() in ("timestamp", "ts", "open_time")), None)
            if tcol is None:
                continue
            ts = df[tcol].astype("int64")
            m = (ts >= int(TS0 * 1000)) & (ts < int(TS1 * 1000))
            sub = df.loc[m]
            if len(sub) < 100:
                continue
            close = sub["close"].astype(float)
            mom24 = (close / close.shift(24) - 1.0) * 100.0  # 24×3m ≈ 72min
            mom_check[sym] = {
                "mom_max": round(float(mom24.max()), 2),
                "mom_p95": round(float(mom24.quantile(0.95)), 2),
                "mom_last": round(float(mom24.iloc[-1]), 2),
            }
    except Exception as e:  # noqa: BLE001
        mom_check["_error"] = {"msg": str(e)[:200]}

    # ── 5) PortfolioRegime / 引擎分布（capital shadow 采样） ────────
    engine_dist: Counter[str] = Counter()
    regime_dist: Counter[str] = Counter()
    for c in cap:
        engine_dist[str(c.get("engine_source") or "?")] += 1
        regime_dist[str(c.get("regime") or "?")] += 1

    # ── 6) 输出 ────────────────────────────────────────────────────
    lines: list[str] = []
    lines.append("# 08-24 唯一 signal_id 同窗漏斗回放（P2 准备版，结论待网络稳定后复核）")
    lines.append("")
    lines.append(f"- 窗口: {WIN_START:%Y-%m-%d %H:%M} → {WIN_END:%Y-%m-%d %H:%M} CST")
    lines.append(f"- 事件: execution={len(exe)} regime_trace={len(reg)} cap_shadow={len(cap)}")
    lines.append(f"- 实盘事实: ORDER_SUBMITTED=0, INTENT_CREATED={len(intents)}, CONFIRMED(unique sid)={len(confirmed)}")
    lines.append("")
    lines.append("## 1. Gate 拦截分布（事件级；(symbol,bar) 聚合后按原因）")
    lines.append("")
    for k, v in reason_cat.most_common(25):
        lines.append(f"- {v:5d}  {k}")
    lines.append("")
    lines.append("## 2. CONSERVATIVE(RegimeOverlay) 时间线与占比")
    lines.append("")
    pct = 100.0 * cons_on_s / (TS1 - TS0) if TS1 > TS0 else 0.0
    lines.append(f"- CONSERVATIVE 总时长占比: {pct:.1f}%（注意：当日 ref 仍是 AAVEUSDT，修复前数据）")
    lines.append("- 翻转窗口（起、止、状态）:")
    for a, b, s in cons_windows[:40]:
        lines.append(f"  - {a} → {b}  conservative={s}")
    lines.append("")
    lines.append("## 3. CONSERVATIVE 边际拦截（去掉它还会不会被别的拦）")
    lines.append("")
    only_cons = 0
    for e in cons_blocks:
        key = f"{e.get('symbol')}|bar={e.get('bar_ts_ms')}"
        if not other_blocks_by_key.get(key):
            only_cons += 1
    lines.append(
        f"- RegimeOverlay 拦截事件 {len(cons_blocks)} 次；其中同 (symbol,bar) 无其它拦截原因的 "
        f"**纯边际拦截 = {only_cons}**（这些是「若无 CONSERVATIVE 就会进下一道闸」的候选）"
    )
    lines.append("- 注意：纯边际 ≠ 会成交，还需通过 OpenQuality/仓位上限/下单")
    lines.append("")
    lines.append("## 4. ExtremeMomentumCT 复核（parquet 24-bar 动量，%）")
    lines.append("")
    if "_error" in mom_check:
        lines.append(f"- parquet 读取失败: {mom_check['_error']['msg']}")
    else:
        lines.append("| symbol | mom_max | mom_p95 | mom_last |")
        lines.append("|---|---|---|---|")
        for sym, m in sorted(mom_check.items(), key=lambda kv: -kv[1]["mom_max"])[:12]:
            lines.append(f"| {sym} | {m['mom_max']} | {m['mom_p95']} | {m['mom_last']} |")
        lines.append("")
        lines.append("- 判据：mom>=3.4% 且逆势 SHORT 需 omega>=3.5；上表可核对当日是否有币实际动量不足却被拦/或动量确实高")
    lines.append("")
    lines.append("## 5. PortfolioRegime / engine 分布（capital shadow 采样）")
    lines.append("")
    lines.append(f"- engine_source: {dict(engine_dist.most_common(6))}")
    lines.append(f"- regime: {dict(regime_dist.most_common(6))}")
    lines.append("")
    lines.append("## 6. 结论占位")
    lines.append("")
    lines.append("- [ ] parquet 与实盘 3m bar 无缺口（网络稳定后核对）")
    lines.append("- [ ] PortfolioRegime 判 RANGE 是否正确（重放 breadth/confirm）")
    lines.append("- [ ] MR 触边数 / omega 通过数（重放 MR kernel）")
    lines.append("- [ ] ExtremeMomentumCT 拒绝合理性（对照第 4 节）")
    lines.append("- [ ] CONSERVATIVE 边际拦截（第 3 节）是否改变最终 Intent 数")
    lines.append("- [ ] 最终应产生多少 Intent（全链重放后填写）")
    OUT_MD.write_text("\n".join(lines), encoding="utf-8")

    with open(OUT_CSV, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["symbol", "bar_ts_ms", "side", "reason", "ts"])
        for e in blocked_events:
            w.writerow([
                e.get("symbol"), e.get("bar_ts_ms"), e.get("side"),
                str(e.get("reason") or "")[:120], fmt(float(e.get("ts") or 0)),
            ])

    print(f"WROTE {OUT_MD}")
    print(f"WROTE {OUT_CSV}")
    print(f"pure-marginal CONSERVATIVE blocks: {only_cons}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
