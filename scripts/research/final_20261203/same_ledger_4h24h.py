"""Same-ledger 4H vs 24H counter-trend对照 on sealed 290 trades.

Locks A=118 / B=172 from risk_ledger_nov2026.jsonl.
Uses Zcode 24H deadzone ±0.5% and sealed 4H lean thr ±1.0%.
No parameter search. No production changes.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
STATE = ROOT / "state_live"
OUT = Path(__file__).resolve().parent / "out"
TZ = timezone(timedelta(hours=8))

THR_4H = 0.01       # sealed audit
THR_24H = 0.005     # Zcode deadzone ±0.5%
BARS_4H = 80
BARS_24H = 480
GATE_4H_PCT = 0.02  # suggested gate; only for "would block at submit" check


def dt(ts: float) -> str:
    return datetime.fromtimestamp(ts, TZ).strftime("%Y-%m-%d %H:%M:%S")


def lean(r: float | None, thr: float) -> str:
    if r is None:
        return "UNKNOWN"
    if r >= thr:
        return "UP"
    if r <= -thr:
        return "DOWN"
    return "FLAT"


def vs_label(side: str, ln: str) -> str:
    if ln == "UNKNOWN" or side not in {"LONG", "SHORT"}:
        return "UNKNOWN"
    if ln == "FLAT":
        return "FLAT"
    if (ln == "DOWN" and side == "LONG") or (ln == "UP" and side == "SHORT"):
        return "COUNTER"
    return "WITH"


def main():
    sealed = [
        json.loads(l)
        for l in (OUT / "risk_ledger_nov2026.jsonl").read_text(encoding="utf-8").splitlines()
        if l.strip()
    ]
    assert len(sealed) == 290, len(sealed)
    A = [r for r in sealed if r["period"].startswith("A_")]
    B = [r for r in sealed if r["period"].startswith("B_")]
    assert len(A) == 118 and len(B) == 172, (len(A), len(B))

    # enrich closed_at / prices from trades by lifecycle
    trades_by_life = {}
    for line in (STATE / "trades.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        t = json.loads(line)
        life = str(t.get("position_lifecycle_id") or t.get("open_client_order_id") or "")
        if life:
            trades_by_life[life] = t

    # side provenance
    intents = json.loads((STATE / "order_intents.json").read_text(encoding="utf-8"))
    intent_by_coid = {}
    for it in intents.get("intents", []):
        coid = it.get("client_order_id")
        if coid:
            intent_by_coid[coid] = it

    df = pd.read_parquet(ROOT / "data" / "btc_futures_3m_4y.parquet")
    ts = df["timestamp"].astype(np.int64).to_numpy()
    close = df["close"].astype(float).to_numpy()

    def idx_at(t_s: float) -> int:
        return int(np.searchsorted(ts, int(t_s * 1000), side="right") - 1)

    def ret(i: int, n: int) -> float | None:
        if i < n or i < 0:
            return None
        a, b = close[i - n], close[i]
        if a <= 0 or b <= 0:
            return None
        return float(b / a - 1.0)

    rows = []
    side_src_counts = Counter()
    for r in sealed:
        life = str(r.get("position_lifecycle_id") or r.get("open_client_order_id") or "")
        tr = trades_by_life.get(life)
        it = intent_by_coid.get(life)

        # side: prefer intent / sealed (already intent-filled) / trade; else infer
        side = r.get("side") or ""
        side_src = "sealed_ledger"
        if side not in {"LONG", "SHORT"}:
            if it and str(it.get("side") or "").upper() in {"LONG", "SHORT", "BUY", "SELL"}:
                s = str(it.get("side") or "").upper()
                side = "LONG" if s in {"LONG", "BUY"} else "SHORT"
                side_src = "intent"
            elif tr:
                s = str(tr.get("side") or "").upper()
                if s in {"LONG", "BUY"}:
                    side, side_src = "LONG", "trade_side"
                elif s in {"SHORT", "SELL"}:
                    side, side_src = "SHORT", "trade_side"
        if side not in {"LONG", "SHORT"} and tr:
            # infer from pnl × price move — flagged, not mixed as direct proof
            try:
                ep = float(tr.get("open_fill_price") or tr.get("entry_price") or 0)
                xp = float(tr.get("close_fill_price") or tr.get("exit_price") or 0)
                pnl = float(tr.get("pnl_usd") or 0)
                if ep > 0 and xp > 0 and abs(pnl) > 1e-9:
                    # if price up and pnl>0 → long; price up and pnl<0 → short
                    if xp > ep:
                        side = "LONG" if pnl > 0 else "SHORT"
                    elif xp < ep:
                        side = "SHORT" if pnl > 0 else "LONG"
                    side_src = "inferred_pnl_x_price"
            except Exception:
                pass
        if side not in {"LONG", "SHORT"}:
            side, side_src = "UNKNOWN", "unknown"
        side_src_counts[side_src] += 1

        opened = float(r["opened_at"])
        closed = float(tr["closed_at"]) if tr and tr.get("closed_at") else None
        i = idx_at(opened)
        r4 = ret(i, BARS_4H)
        r24 = ret(i, BARS_24H)
        lean4 = lean(r4, THR_4H)
        lean24 = lean(r24, THR_24H)
        vs4 = vs_label(side, lean4)
        vs24 = vs_label(side, lean24)

        # suggested 4h ±2% gate at submit (visibility only)
        gate_4h_would_block = False
        if r4 is not None and side in {"LONG", "SHORT"}:
            if side == "LONG" and r4 <= -GATE_4H_PCT:
                gate_4h_would_block = True
            if side == "SHORT" and r4 >= GATE_4H_PCT:
                gate_4h_would_block = True

        # independent window id: calendar day × lean24 (coarse)
        win_id = f"{r['day']}|24h={lean24}"

        rows.append(
            {
                **r,
                "side_verified": side,
                "side_source": side_src,
                "closed_at": closed,
                "btc_ret_4h": None if r4 is None else round(r4, 6),
                "btc_ret_24h": None if r24 is None else round(r24, 6),
                "lean_4h": lean4,
                "lean_24h": lean24,
                "vs_4h": vs4,
                "vs_24h": vs24,
                "cell_24h_counter_4h_flat": vs24 == "COUNTER" and lean4 == "FLAT",
                "gate_4h_pm2_would_block_at_submit": gate_4h_would_block,
                "hold_24h_flipped": False,
                "flip_first_visible": "UNKNOWN",
                "win_id_24h": win_id,
                "entry_source": r.get("entry_source") or "UNKNOWN",
            }
        )

    def bucket_stats(subset):
        if not subset:
            return {
                "n": 0,
                "n_windows": 0,
                "win_usd": 0.0,
                "loss_usd": 0.0,
                "net_usd": 0.0,
                "n_r_usable": 0,
                "sum_net_r_losses": None,
                "avg_net_r_loss": None,
            }
        wins = [x for x in subset if x["net_usd"] > 0]
        losses = [x for x in subset if x["net_usd"] < 0]
        r_ok = [x for x in subset if x.get("r_usable") and x.get("net_r_rebuilt") is not None]
        r_loss = [x for x in r_ok if x["net_r_rebuilt"] < 0]
        return {
            "n": len(subset),
            "n_windows": len({x["win_id_24h"] for x in subset}),
            "win_usd": round(sum(x["net_usd"] for x in wins), 4),
            "loss_usd": round(sum(x["net_usd"] for x in losses), 4),
            "net_usd": round(sum(x["net_usd"] for x in subset), 4),
            "n_r_usable": len(r_ok),
            "sum_net_r_losses": round(sum(x["net_r_rebuilt"] for x in r_loss), 4) if r_loss else None,
            "avg_net_r_loss": round(sum(x["net_r_rebuilt"] for x in r_loss) / len(r_loss), 4)
            if r_loss
            else None,
        }

    def period_tables(period_rows, label):
        out = {"label": label, "n": len(period_rows), "net": round(sum(x["net_usd"] for x in period_rows), 4)}
        # by 24h
        out["by_24h"] = {k: bucket_stats([x for x in period_rows if x["vs_24h"] == k]) for k in ("WITH", "COUNTER", "FLAT", "UNKNOWN")}
        out["by_4h"] = {k: bucket_stats([x for x in period_rows if x["vs_4h"] == k]) for k in ("WITH", "COUNTER", "FLAT", "UNKNOWN")}
        # long/short × 24h
        cross = {}
        for side in ("LONG", "SHORT"):
            for vs in ("WITH", "COUNTER", "FLAT", "UNKNOWN"):
                cross[f"{side}×24h_{vs}"] = bucket_stats(
                    [x for x in period_rows if x["side_verified"] == side and x["vs_24h"] == vs]
                )
        out["side_x_24h"] = cross
        # long only: 24h counter vs with (key question)
        out["long_only_24h"] = {
            "WITH": bucket_stats([x for x in period_rows if x["side_verified"] == "LONG" and x["vs_24h"] == "WITH"]),
            "COUNTER": bucket_stats([x for x in period_rows if x["side_verified"] == "LONG" and x["vs_24h"] == "COUNTER"]),
            "FLAT": bucket_stats([x for x in period_rows if x["side_verified"] == "LONG" and x["vs_24h"] == "FLAT"]),
        }
        out["short_only_24h"] = {
            "WITH": bucket_stats([x for x in period_rows if x["side_verified"] == "SHORT" and x["vs_24h"] == "WITH"]),
            "COUNTER": bucket_stats([x for x in period_rows if x["side_verified"] == "SHORT" and x["vs_24h"] == "COUNTER"]),
            "FLAT": bucket_stats([x for x in period_rows if x["side_verified"] == "SHORT" and x["vs_24h"] == "FLAT"]),
        }
        # focus cell
        cell = [x for x in period_rows if x["cell_24h_counter_4h_flat"]]
        out["cell_24h_counter_4h_flat"] = {
            **bucket_stats(cell),
            "n_wins": sum(1 for x in cell if x["net_usd"] > 0),
            "winning_examples": [
                {
                    "when": x["opened_at_str"],
                    "symbol": x["symbol"],
                    "side": x["side_verified"],
                    "net": round(x["net_usd"], 4),
                    "r4": x["btc_ret_4h"],
                    "r24": x["btc_ret_24h"],
                    "entry_source": x["entry_source"],
                }
                for x in sorted(cell, key=lambda z: -z["net_usd"])
                if x["net_usd"] > 0
            ][:10],
            "losing_examples": [
                {
                    "when": x["opened_at_str"],
                    "symbol": x["symbol"],
                    "side": x["side_verified"],
                    "net": round(x["net_usd"], 4),
                    "r4": x["btc_ret_4h"],
                    "r24": x["btc_ret_24h"],
                    "entry_source": x["entry_source"],
                    "gate_4h_pm2": x["gate_4h_pm2_would_block_at_submit"],
                }
                for x in sorted(cell, key=lambda z: z["net_usd"])[:12]
            ],
        }
        # long-only 4h split (sealed fact)
        out["long_only_4h"] = {
            k: bucket_stats([x for x in period_rows if x["side_verified"] == "LONG" and x["vs_4h"] == k])
            for k in ("WITH", "COUNTER", "FLAT")
        }
        # loss share for 24h counter (correct 60% test)
        all_loss = sum(x["net_usd"] for x in period_rows if x["net_usd"] < 0)
        c_loss = sum(x["net_usd"] for x in period_rows if x["vs_24h"] == "COUNTER" and x["net_usd"] < 0)
        out["loss_share_24h_counter"] = {
            "all_losses_usd": round(all_loss, 4),
            "counter_losses_usd": round(c_loss, 4),
            "share": round(c_loss / all_loss, 4) if all_loss < 0 else None,
            "note": "counter_loss_sum / all_loss_sum on THIS sealed period sample; not net of counter group",
        }
        # entry_source unknown within counter24
        c24 = [x for x in period_rows if x["vs_24h"] == "COUNTER"]
        out["counter24_entry_source"] = dict(Counter(x["entry_source"] for x in c24))
        # gate 4h±2% on B longs that lost
        out["gate_4h_pm2_on_period"] = {
            "would_block_n": sum(1 for x in period_rows if x["gate_4h_pm2_would_block_at_submit"]),
            "would_block_net": round(
                sum(x["net_usd"] for x in period_rows if x["gate_4h_pm2_would_block_at_submit"]), 4
            ),
        }
        # hold flip
        flips = [x for x in period_rows if x["hold_24h_flipped"]]
        out["hold_24h_flip"] = {
            "n": len(flips),
            "net": round(sum(x["net_usd"] for x in flips), 4),
            "by_first_visible": dict(Counter(x["flip_first_visible"] for x in flips)),
            "with_open_then_flip_sl_ish": bucket_stats(
                [
                    x
                    for x in flips
                    if x["vs_24h"] == "WITH" and x["flip_first_visible"] == "POST_ENTRY_PRE_EXIT"
                ]
            ),
        }
        return out

    # hold flip second pass
    for x in rows:
        opened = float(x["opened_at"])
        closed = x.get("closed_at")
        lean24 = x["lean_24h"]
        hold_flipped = False
        flip_first_visible = "UNKNOWN"
        if closed is not None and lean24 in {"UP", "DOWN"}:
            i = idx_at(opened)
            i_close = idx_at(closed)
            first_flip_i = None
            for j in range(i + 20, i_close + 1, 20):
                if j >= len(close):
                    break
                rj = ret(j, BARS_24H)
                lj = lean(rj, THR_24H)
                if lj in {"UP", "DOWN"} and lj != lean24:
                    first_flip_i = j
                    hold_flipped = True
                    break
            if first_flip_i is None:
                flip_first_visible = "NEVER_DURING_HOLD"
            else:
                t_flip = ts[first_flip_i] / 1000.0
                if t_flip <= opened + 1:
                    flip_first_visible = "PRE_SUBMIT"
                elif t_flip > closed:
                    flip_first_visible = "AFTER_EXIT"
                else:
                    flip_first_visible = "POST_ENTRY_PRE_EXIT"
        x["hold_24h_flipped"] = hold_flipped
        x["flip_first_visible"] = flip_first_visible

    # Zcode count reconciliation (no their ID list — reconstruct their filters on sealed + note extras)
    # Zcode B=179 vs sealed 172 → likely included invalid_for_parity or qty issues or broader window
    invalid_in_window = []
    CUT_A0 = datetime(2026, 11, 1, tzinfo=TZ).timestamp()
    CUT_MID = datetime(2026, 11, 18, tzinfo=TZ).timestamp()
    CUT_B1 = datetime(2026, 12, 4, tzinfo=TZ).timestamp()
    for line in (STATE / "trades.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        t = json.loads(line)
        try:
            o = float(t.get("opened_at") or 0)
            q = float(t.get("quantity") or 0)
        except Exception:
            continue
        if not (CUT_A0 <= o < CUT_B1):
            continue
        life = str(t.get("position_lifecycle_id") or t.get("open_client_order_id") or "")
        in_sealed = any(
            str(r.get("position_lifecycle_id") or r.get("open_client_order_id") or "") == life
            for r in sealed
        )
        if not in_sealed:
            fee = abs(float(t.get("fee_usd") or 0))
            pnl = float(t.get("pnl_usd") or 0)
            invalid_in_window.append(
                {
                    "life": life,
                    "symbol": t.get("symbol"),
                    "opened_at": dt(o),
                    "period": "A" if o < CUT_MID else "B",
                    "invalid_for_parity": bool(t.get("invalid_for_parity")),
                    "qty": q,
                    "net_usd": round(pnl - fee, 4),
                    "reason": t.get("invalid_reason") or ("qty<=0" if q <= 0 else "not_in_sealed_290"),
                }
            )

    zcode_recon = {
        "zcode_reported": {
            "A": {"WITH": 50, "COUNTER": 31, "FLAT": 37, "n": 118, "nets": {"WITH": 28.4, "COUNTER": 23.1, "FLAT": 10.4}},
            "B": {"WITH": 78, "COUNTER": 80, "FLAT": 21, "n": 179, "nets": {"WITH": 25.0, "COUNTER": -62.4, "FLAT": -14.3}},
            "B_long_counter": {"n": 47, "net": -48.6},
        },
        "sealed": {"A_n": 118, "B_n": 172, "A_net": round(sum(x["net_usd"] for x in A), 4), "B_net": round(sum(x["net_usd"] for x in B), 4)},
        "window_trades_not_in_sealed_290": invalid_in_window,
        "not_in_sealed_n": len(invalid_in_window),
        "not_in_sealed_net": round(sum(x["net_usd"] for x in invalid_in_window), 4),
        "B_not_in_sealed": [x for x in invalid_in_window if x["period"] == "B"],
        "note": (
            "Zcode did not publish per-trade IDs. Diff approximated by trades in Nov1–Dec3 "
            "window absent from sealed 290. Zcode B n=179 vs sealed 172 (+7)."
        ),
    }

    tab_A = period_tables([x for x in rows if x["period"].startswith("A_")], "A")
    tab_B = period_tables([x for x in rows if x["period"].startswith("B_")], "B")

    # Nov20 exemplars
    nov20 = [x for x in rows if x["day"] == "2026-11-20" and x["side_verified"] == "LONG"]
    nov20_rows = [
        {
            "when": x["opened_at_str"],
            "symbol": x["symbol"],
            "net": round(x["net_usd"], 4),
            "r4": x["btc_ret_4h"],
            "r24": x["btc_ret_24h"],
            "lean4": x["lean_4h"],
            "lean24": x["lean_24h"],
            "vs4": x["vs_4h"],
            "vs24": x["vs_24h"],
            "gate_4h_pm2": x["gate_4h_pm2_would_block_at_submit"],
            "entry_source": x["entry_source"],
            "side_source": x["side_source"],
        }
        for x in sorted(nov20, key=lambda z: z["net_usd"])
    ]

    # Key question answers
    b_long = tab_B["long_only_24h"]
    s_short = tab_B["short_only_24h"]
    key_q = {
        "B_long_24h_COUNTER_worse_than_WITH": (
            b_long["COUNTER"]["net_usd"] < b_long["WITH"]["net_usd"]
            if b_long["COUNTER"]["n"] and b_long["WITH"]["n"]
            else None
        ),
        "B_long_COUNTER": b_long["COUNTER"],
        "B_long_WITH": b_long["WITH"],
        "B_short_24h_COUNTER_worse_than_WITH": (
            s_short["COUNTER"]["net_usd"] < s_short["WITH"]["net_usd"]
            if s_short["COUNTER"]["n"] and s_short["WITH"]["n"]
            else None
        ),
        "B_short_COUNTER": s_short["COUNTER"],
        "B_short_WITH": s_short["WITH"],
        "B_loss_share_24h_counter": tab_B["loss_share_24h_counter"],
        "can_sign_60pct_gross_loss": bool(
            tab_B["loss_share_24h_counter"]["share"] is not None
            and tab_B["loss_share_24h_counter"]["share"] >= 0.60
        ),
        "can_sign_counter_largest_net_drag_in_B": (
            tab_B["by_24h"]["COUNTER"]["net_usd"]
            == min(tab_B["by_24h"][k]["net_usd"] for k in ("WITH", "COUNTER", "FLAT"))
        ),
    }

    plain = []
    plain.append(
        f"同账 B=172 上，24H 逆向亏损单占全部亏损单金额 "
        f"{tab_B['loss_share_24h_counter']['share']} "
        f"（{tab_B['loss_share_24h_counter']['counter_losses_usd']}/"
        f"{tab_B['loss_share_24h_counter']['all_losses_usd']}）；"
        f"{'达不到' if not key_q['can_sign_60pct_gross_loss'] else '达到'}可签的 60%。"
    )
    plain.append(
        f"B 多单：24H 逆向 n={b_long['COUNTER']['n']} 净 {b_long['COUNTER']['net_usd']}U，"
        f"顺向 n={b_long['WITH']['n']} 净 {b_long['WITH']['net_usd']}U；"
        f"空单镜像：逆向 {s_short['COUNTER']['net_usd']} / 顺向 {s_short['WITH']['net_usd']}。"
    )
    cell = tab_B["cell_24h_counter_4h_flat"]
    plain.append(
        f"关键格「24H逆向×4H偏平」：{cell['n']} 笔，净 {cell['net_usd']}U，"
        f"盈利单合计 {cell['win_usd']}U / 亏损单合计 {cell['loss_usd']}U。"
    )
    plain.append(
        f"Zcode B 笔数 179 vs 封存 172；窗口内未入封存 {len(invalid_in_window)} 笔"
        f"（净 {zcode_recon['not_in_sealed_net']}U）。生产三闸仍不执行。"
    )

    result = {
        "definitions": {
            "thr_4h": THR_4H,
            "thr_24h_deadzone": THR_24H,
            "sealed_n": 290,
            "A": 118,
            "B": 172,
        },
        "side_source_counts": dict(side_src_counts),
        "inferred_side_rows_n": side_src_counts.get("inferred_pnl_x_price", 0),
        "zcode_recon": zcode_recon,
        "period_A": tab_A,
        "period_B": tab_B,
        "nov20_longs": nov20_rows,
        "key_questions": key_q,
        "production_unchanged": [
            "V5_BLOCK_COUNTER_TREND stays 0",
            "no 24H-counter+high-vol gate",
            "no 4H ±2% open gate",
            "no exit-rule change",
        ],
        "plain": " ".join(plain),
    }

    (OUT / "same_ledger_4h24h.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (OUT / "same_ledger_4h24h_rows.jsonl").write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in rows) + "\n",
        encoding="utf-8",
    )
    print(result["plain"])
    print("=== key_questions ===")
    print(json.dumps(key_q, ensure_ascii=False, indent=2))
    print("=== B by_24h ===")
    print(json.dumps(tab_B["by_24h"], ensure_ascii=False, indent=2))
    print("=== cell ===")
    print(json.dumps(tab_B["cell_24h_counter_4h_flat"], ensure_ascii=False, indent=2)[:2500])
    print("=== zcode extras B ===")
    print(json.dumps(zcode_recon["B_not_in_sealed"], ensure_ascii=False, indent=2)[:2000])
    print("=== hold flip B ===")
    print(json.dumps(tab_B["hold_24h_flip"], ensure_ascii=False, indent=2))
    print("=== nov20 ===")
    print(json.dumps(nov20_rows, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
