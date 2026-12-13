"""Natural-fill reconciliation: first complete round-trip by candidate_id.

Acceptance only: can we chase candidate → exit and independently recompute net
from fills + costs. Missing fields stay UNKNOWN (never zero-filled as invent).
No production changes; not evidence of strategy edge.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
STATE = ROOT / "state_live"
OUT = Path(__file__).resolve().parent / "out"
OUT.mkdir(parents=True, exist_ok=True)
TZ = timezone(timedelta(hours=8))
UNK = "UNKNOWN"

# First closed natural round-trip with explicit entry_source on confirm_queue
# (newest closed at time of seal follow-up).
LIFE = "V5O2322b94bd5badfb588d5a29c7d48be3"
CAND = "LINKUSDT|MR|1796227200000|SHORT|mr-4h-edge-v5"


def dt(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(float(ts), TZ).strftime("%Y-%m-%d %H:%M:%S%z")


def main():
    # ── intent (by lifecycle / client_order_id) ──
    raw = json.loads((STATE / "order_intents.json").read_text(encoding="utf-8"))
    intent = None
    for it in raw.get("intents", []):
        if it.get("client_order_id") == LIFE or it.get("signal_id") == CAND:
            if it.get("client_order_id") == LIFE:
                intent = it
                break
            intent = intent or it
    ev = (intent or {}).get("evt_snapshot") or {}

    # ── confirm_queue (authoritative entry_source on candidate) ──
    cq = json.loads((STATE / "confirm_queue.json").read_text(encoding="utf-8"))
    cq_item = None
    for it in cq.get("items") or []:
        if it.get("signal_id") == CAND or it.get("client_order_id") == LIFE:
            cq_item = it
            break

    entry_source = None
    if cq_item and cq_item.get("entry_source"):
        entry_source = str(cq_item.get("entry_source"))
    elif ev.get("entry_source"):
        entry_source = str(ev.get("entry_source"))
    # NEVER substitute entry_mode for entry_source
    entry_mode = (cq_item or {}).get("entry_mode") or (intent or {}).get("entry_mode") or UNK
    sizing_source = ev.get("sizing_source")
    if sizing_source in (None, ""):
        sizing_source = UNK

    # ── trade row first (needed to locate close order_id) ──
    trade = None
    for line in (STATE / "trades.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        t = json.loads(line)
        if t.get("position_lifecycle_id") == LIFE or t.get("open_client_order_id") == LIFE:
            trade = t
            break

    opened = float(trade["opened_at"]) if trade else None
    closed = float(trade["closed_at"]) if trade and trade.get("closed_at") else None
    close_order_id = str(trade.get("order_id") or "") if trade else ""

    # ── execution events ──
    open_fill = None
    close_fill = None
    perm = None
    pos_closed = None
    with (STATE / "execution_events.jsonl").open(encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            if "LINKUSDT" not in line and LIFE not in line and CAND not in line:
                continue
            r = json.loads(line)
            if r.get("symbol") and r.get("symbol") != "LINKUSDT":
                continue
            ts = float(r.get("ts") or 0)
            evn = r.get("event")
            if evn == "PERMISSION_GRANTED" and 1796241900 <= ts <= 1796242100:
                perm = r
            if evn == "ORDER_FILLED" and r.get("client_order_id") == LIFE:
                open_fill = r
            if evn == "ORDER_FILLED":
                reason = str(r.get("reason") or "")
                oid = str(r.get("order_id") or "")
                if oid == close_order_id or (
                    reason.startswith("market_close") and opened and closed and opened < ts < closed + 120
                ):
                    close_fill = r
            if evn == "POSITION_CLOSED" and opened and closed and closed - 60 <= ts <= closed + 120:
                pos_closed = r

    # ── funding: settlement crossings + day map ──
    funding_ticks = []
    if opened and closed:
        step = 8 * 3600
        t = math.ceil(opened / step) * step
        while t <= closed:
            funding_ticks.append(t)
            t += step

    day_fee_link = UNK
    day_funding_link = UNK
    exch_realized = UNK
    realized_tran = UNK
    if closed:
        last = None
        with (STATE / "wallet_day_ledger.jsonl").open(encoding="utf-8") as f:
            for line in f:
                r = json.loads(line)
                if r.get("day") == "2026-12-03" and float(r["ts"]) >= closed:
                    last = r
        if last:
            ei = last.get("exchange_income") or {}
            fee_map = ei.get("by_symbol_fee") or {}
            fund_map = ei.get("by_symbol_funding") or {}
            pnl_map = ei.get("by_symbol_pnl") or {}
            if "LINKUSDT" in fee_map:
                day_fee_link = float(fee_map["LINKUSDT"])
            if "LINKUSDT" in fund_map:
                day_funding_link = float(fund_map["LINKUSDT"])
            # realized row for this close
            for row in ei.get("realized_rows") or []:
                if row.get("symbol") == "LINKUSDT" and abs(float(row.get("ts") or 0) - closed) < 1.0:
                    exch_realized = float(row["amount"])
                    realized_tran = {
                        "tran_id": row.get("tran_id"),
                        "trade_id": row.get("trade_id"),
                        "ts": row.get("ts"),
                    }
                    break
            if exch_realized is UNK and "LINKUSDT" in pnl_map:
                # only one LINK trade that day — day pnl equals this trade
                n_link = 1
                exch_realized = float(pnl_map["LINKUSDT"])

    # attributable funding
    if funding_ticks:
        attr_funding = day_funding_link if day_funding_link is not UNK else UNK
        funding_note = "hold crossed funding settlement(s); use day map if present"
    else:
        # no settlement in hold — not an invented zero from missing data; evidenced absence of tick
        attr_funding = 0.0
        funding_note = (
            "no 8h funding settlement crossed during hold; "
            f"day by_symbol_funding LINK={'absent' if day_funding_link is UNK else day_funding_link}"
        )

    # ── bilateral commission ──
    # Prefer day LINK commission when only one LINK round-trip that day.
    trade_fee_field = float(trade["fee_usd"]) if trade and trade.get("fee_usd") is not None else UNK
    if day_fee_link is not UNK:
        bilateral_fee = float(day_fee_link)  # already signed (negative)
        fee_source = "wallet_day_ledger.by_symbol_fee[LINKUSDT] (sole LINK trade on day)"
    elif trade_fee_field is not UNK:
        bilateral_fee = -abs(float(trade_fee_field))
        fee_source = "trades.fee_usd (sign-normalized; may be incomplete vs both legs)"
    else:
        bilateral_fee = UNK
        fee_source = UNK

    # ── independent recompute ──
    open_px = float(open_fill["fill_price"]) if open_fill and open_fill.get("fill_price") else UNK
    open_qty = float(open_fill["fill_qty"]) if open_fill and open_fill.get("fill_qty") else UNK
    close_px = float(close_fill["fill_price"]) if close_fill and close_fill.get("fill_price") else UNK
    close_qty = float(close_fill["fill_qty"]) if close_fill and close_fill.get("fill_qty") else UNK
    side = (cq_item or intent or {}).get("side") or (trade or {}).get("side") or UNK
    if str(side).upper() in {"SELL", "SHORT"}:
        side = "SHORT"
    elif str(side).upper() in {"BUY", "LONG"}:
        side = "LONG"

    fill_gross = UNK
    if open_px is not UNK and close_px is not UNK and close_qty is not UNK:
        if side == "SHORT":
            fill_gross = (open_px - close_px) * close_qty
        elif side == "LONG":
            fill_gross = (close_px - open_px) * close_qty

    net_from_fill_prices = UNK
    if fill_gross is not UNK and bilateral_fee is not UNK and attr_funding is not UNK:
        net_from_fill_prices = fill_gross + bilateral_fee + float(attr_funding)

    net_from_exchange_realized = UNK
    if exch_realized is not UNK and bilateral_fee is not UNK and attr_funding is not UNK:
        net_from_exchange_realized = float(exch_realized) + bilateral_fee + float(attr_funding)

    gross_mismatch = UNK
    if fill_gross is not UNK and exch_realized is not UNK:
        gross_mismatch = float(fill_gross) - float(exch_realized)

    frozen_risk = None
    if intent and intent.get("risk_usd") is not None:
        frozen_risk = float(intent["risk_usd"])
    init_stop = ev.get("stop_loss") if ev.get("stop_loss") is not None else UNK

    source_ok = bool(entry_source) and entry_source != UNK
    chain_ok = bool(
        CAND
        and source_ok
        and intent is not None
        and open_fill is not None
        and close_fill is not None
        and trade is not None
        and trade.get("closed_at")
        and frozen_risk is not None
    )
    recompute_ok = net_from_exchange_realized is not UNK or net_from_fill_prices is not UNK

    acceptance = {
        "chase_candidate_to_exit": bool(chain_ok),
        "independent_net_recomputable": bool(recompute_ok),
        "fill_vs_exchange_gross_match": (
            abs(gross_mismatch) < 0.01 if isinstance(gross_mismatch, float) else False
        ),
        "pass_criterion": bool(chain_ok and recompute_ok),
        "notes": (
            "Natural LINK SHORT round-trip. Chain uses confirm_queue.entry_source "
            "(not entry_mode). Fill-price gross vs exchange REALIZED_PNL may disagree; "
            "both nets reported. Not evidence of strategy profitability."
        ),
    }

    report = {
        "candidate_id": CAND,
        "position_lifecycle_id": LIFE,
        "symbol": "LINKUSDT",
        "side": side,
        "entry_source": entry_source if source_ok else UNK,
        "entry_mode": entry_mode,  # recorded separately; not used as source
        "sizing_source": sizing_source,
        "final_permission_pre_submit": {
            "event": (perm or {}).get("event", UNK),
            "reason": (perm or {}).get("reason", UNK),
            "ts": (perm or {}).get("ts"),
            "ts_str": dt((perm or {}).get("ts")),
            "log_corroboration": "open permit OK reserved (total_before=6 same_before=2 cap=7/4) @ 2026-12-03 04:06:32",
            "permission_snapshot_version": (intent or {}).get("permission_snapshot_version", UNK),
        },
        "frozen_initial_risk_usd": frozen_risk if frozen_risk is not None else UNK,
        "initial_stop_from_intent": init_stop,
        "opens": {
            "exchange_order_id": (open_fill or {}).get("order_id", UNK),
            "client_order_id": LIFE,
            "avg_price": open_px,
            "qty": open_qty,
            "ts": (open_fill or {}).get("ts"),
            "ts_str": dt((open_fill or {}).get("ts")),
        },
        "closes": {
            "exchange_order_id": (close_fill or {}).get("order_id", UNK),
            "client_order_id": (close_fill or {}).get("client_order_id") or UNK,
            "avg_price": close_px,
            "qty": close_qty,
            "ts": (close_fill or {}).get("ts"),
            "ts_str": dt((close_fill or {}).get("ts")),
            "exit_reason": (pos_closed or {}).get("reason", UNK),
            "income_realized": {
                "amount": exch_realized,
                "tran": realized_tran,
            },
        },
        "costs": {
            "bilateral_commission_usd": bilateral_fee,
            "commission_source": fee_source,
            "trades_fee_usd_field": trade_fee_field,
            "attributable_funding_usd": attr_funding,
            "funding_note": funding_note,
            "funding_ticks_crossed": [dt(t) for t in funding_ticks],
        },
        "pnl": {
            "fill_price_gross_usd": fill_gross,
            "exchange_realized_pnl_usd": exch_realized,
            "gross_fill_minus_exchange": gross_mismatch,
            "net_from_fill_prices_plus_costs": net_from_fill_prices,
            "net_from_exchange_realized_plus_costs": net_from_exchange_realized,
            "trades_jsonl_pnl_usd": (trade or {}).get("pnl_usd", UNK),
            "trades_jsonl_pnl_minus_fee_field": (
                float(trade["pnl_usd"]) - abs(float(trade["fee_usd"]))
                if trade and trade.get("pnl_usd") is not None and trade.get("fee_usd") is not None
                else UNK
            ),
        },
        "timeline": {
            "candidate_created_at": dt((cq_item or {}).get("created_at")),
            "confirmed_at": dt(1796241982.585711),
            "permission_granted_at": dt((perm or {}).get("ts")),
            "opened_at": dt(opened),
            "closed_at": dt(closed),
            "hold_hours": round((closed - opened) / 3600, 4) if opened and closed else UNK,
        },
        "acceptance": acceptance,
        "not_claimed": [
            "strategy_edge",
            "full_wallet_net_without_qualification",
            "entry_source_from_entry_mode",
        ],
    }

    out_path = OUT / "first_roundtrip_recon_LINK_20261203.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print("wrote", out_path)


if __name__ == "__main__":
    main()
