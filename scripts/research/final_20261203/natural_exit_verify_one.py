# -*- coding: utf-8 -*-
"""验一笔自然完整退出（只读）。

选定 RENDER SHORT：候选+生命周期齐全，STOP_PLACED 已确认，
POSITION_CLOSED 以同 life / close order_id 硬绑定 CLOSE_TRAIL。
无本地主动平仓请求 → 按保护/追踪路径归因（不要求本地平仓单）。

验收通过仅签：该笔退出可追溯、净额可复算。
不签策略盈利；不开验收单；不恢复 trail×2；不改生产闸门/趋势/资金。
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
UNK = "UNKNOWN_GAP"

LIFE = "V5Oc641cfd6e798ebf704a514b2474e82b"
CAND = "RENDERUSDT|MR|1796241600000|SHORT|mr-4h-edge-v5"
SYM = "RENDERUSDT"


def dt(ts):
    if ts is None or ts is UNK:
        return None
    try:
        return datetime.fromtimestamp(float(ts), TZ).strftime("%Y-%m-%d %H:%M:%S%z")
    except Exception:
        return str(ts)


def parse_stop(reason):
    try:
        return float(str(reason).split("stop=")[1].split()[0].split(",")[0])
    except Exception:
        return None


def main():
    gaps = []

    trade = None
    with (STATE / "trades.jsonl").open(encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if r.get("position_lifecycle_id") == LIFE:
                trade = r
                break
    assert trade
    opened = float(trade["opened_at"])
    closed = float(trade["closed_at"])
    close_oid = str(trade.get("order_id") or "")

    intent = None
    raw_int = json.loads((STATE / "order_intents.json").read_text(encoding="utf-8"))
    for it in raw_int.get("intents", []):
        if it.get("client_order_id") == LIFE or it.get("signal_id") == CAND:
            intent = it
            if it.get("client_order_id") == LIFE:
                break
    ev = (intent or {}).get("evt_snapshot") or {}
    cand_from_intent = (intent or {}).get("signal_id") or (intent and None)
    if (intent or {}).get("signal_id") == CAND:
        cand_ok = True
    else:
        # INTENT_CREATED reason carries candidate
        cand_ok = False

    events = []
    open_fill = stop_placed = pos_closed = None
    protect_attempt = protect_fail = unprotected = None
    local_close = []
    with (STATE / "execution_events.jsonl").open(encoding="utf-8") as f:
        for line in f:
            if LIFE not in line and close_oid not in line and CAND not in line:
                continue
            r = json.loads(line)
            ts = float(r.get("ts") or 0)
            evn = r.get("event")
            if r.get("position_lifecycle_id") not in (None, "", LIFE) and str(r.get("order_id") or "") != close_oid:
                if r.get("client_order_id") != LIFE:
                    continue
            row = {
                "ts": ts,
                "ts_fmt": dt(ts),
                "event": evn,
                "order_id": r.get("order_id"),
                "client_order_id": r.get("client_order_id"),
                "reason": r.get("reason"),
                "fill_price": r.get("fill_price"),
                "fill_qty": r.get("fill_qty"),
                "position_lifecycle_id": r.get("position_lifecycle_id"),
            }
            if r.get("position_lifecycle_id") == LIFE or r.get("client_order_id") == LIFE or str(r.get("order_id") or "") == close_oid:
                events.append(row)
            if evn == "INTENT_CREATED" and r.get("client_order_id") == LIFE:
                if str(r.get("reason") or "") == CAND:
                    cand_ok = True
            if evn == "ORDER_FILLED" and r.get("client_order_id") == LIFE:
                open_fill = r
            if evn == "STOP_PLACED" and r.get("position_lifecycle_id") == LIFE:
                stop_placed = r
            if evn == "PROTECTION_SUBMIT_ATTEMPT" and r.get("position_lifecycle_id") == LIFE:
                protect_attempt = r
            if evn == "PROTECTION_VERIFY_UNKNOWN" and r.get("position_lifecycle_id") == LIFE:
                protect_fail = r
            if evn == "UNPROTECTED" and r.get("position_lifecycle_id") == LIFE:
                unprotected = r
            if evn == "POSITION_CLOSED" and (
                r.get("position_lifecycle_id") == LIFE or str(r.get("order_id") or "") == close_oid
            ):
                pos_closed = r
            if evn in ("CLOSE_REQUESTED", "FLAT_REQUESTED", "REDUCE_REQUESTED", "MANUAL_CLOSE"):
                if r.get("position_lifecycle_id") == LIFE:
                    local_close.append(row)

    # close ORDER_FILLED? (may be absent)
    close_fill = None
    with (STATE / "execution_events.jsonl").open(encoding="utf-8") as f:
        for line in f:
            if close_oid not in line or "ORDER_FILLED" not in line:
                continue
            r = json.loads(line)
            if r.get("event") == "ORDER_FILLED" and str(r.get("order_id") or "") == close_oid:
                close_fill = r
                break
    if close_fill is None:
        gaps.append("no_close_ORDER_FILLED_event_with_avg_price")

    open_px = float(open_fill["fill_price"]) if open_fill and open_fill.get("fill_price") is not None else UNK
    open_qty = float(open_fill["fill_qty"]) if open_fill and open_fill.get("fill_qty") is not None else UNK
    if close_fill and close_fill.get("fill_price") is not None:
        close_px = float(close_fill["fill_price"])
        close_qty = float(close_fill["fill_qty"]) if close_fill.get("fill_qty") is not None else UNK
        close_px_source = "ORDER_FILLED.fill_price"
    else:
        close_px = float(trade["exit_price"]) if trade.get("exit_price") is not None else UNK
        close_qty = open_qty  # 全平假设；POSITION_CLOSED 未带 qty
        close_px_source = "trades.exit_price (no close ORDER_FILLED); qty from open fill"
        gaps.append("close_avg_price_from_trades_not_fill_event")

    # trigger attribution
    protect_first = False
    trigger = {
        "book_label": trade.get("exit_reason_cn") or trade.get("exit_reason") or UNK,
        "position_closed_reason": (pos_closed or {}).get("reason") or UNK,
        "actual_trigger_party": UNK,
        "binding": UNK,
    }
    if (
        pos_closed
        and str(pos_closed.get("order_id") or "") == close_oid
        and pos_closed.get("position_lifecycle_id") == LIFE
        and not local_close
    ):
        protect_first = True
        trigger["actual_trigger_party"] = "protect_or_trail_path"
        trigger["binding"] = "hard: POSITION_CLOSED.life + order_id == trades.order_id; no local CLOSE_REQUEST"
        trigger["module_language"] = (
            "同类退出标签 CLOSE_TRAIL（按保护/追踪成交归因；不坐实为某一内部同模块）"
            if (pos_closed or {}).get("reason") == "CLOSE_TRAIL"
            else "同类退出标签、机制未知"
        )
    elif close_fill and not local_close:
        trigger["actual_trigger_party"] = "exchange_fill"
        trigger["binding"] = "hard: close ORDER_FILLED.order_id"
    else:
        near = [e for e in events if abs(e["ts"] - closed) <= 120]
        trigger["actual_trigger_party"] = "time_proximity_candidate_only"
        trigger["near_events"] = near
        gaps.append("trigger_only_time_proximity")

    # stop / trail state
    stop_state = {
        "intent_stop_loss": ev.get("stop_loss") if ev.get("stop_loss") is not None else UNK,
        "intent_exit_rules_snapshot": ev.get("exit_rules") if ev.get("exit_rules") is not None else UNK,
        "protection_submit": bool(protect_attempt) or bool(stop_placed),
        "STOP_PLACED": {
            "ts_fmt": dt((stop_placed or {}).get("ts")),
            "order_id": (stop_placed or {}).get("order_id"),
            "client_order_id": (stop_placed or {}).get("client_order_id"),
            "stop_px": parse_stop((stop_placed or {}).get("reason")),
            "reason": (stop_placed or {}).get("reason"),
        }
        if stop_placed
        else UNK,
        "PROTECTION_VERIFY_UNKNOWN": bool(protect_fail),
        "UNPROTECTED": bool(unprotected),
        "config_trailing_step": UNK,
    }
    for fp in (ROOT / "config" / "strategies").glob("render*02_golden.json"):
        er = (json.loads(fp.read_text(encoding="utf-8")).get("exit_rules") or {})
        stop_state["config_trailing_step"] = er.get("trailing_step")
        stop_state["config_atr_sl_multiplier"] = er.get("atr_sl_multiplier")
        stop_state["config_note"] = "config 默认；非成交瞬间内存态证明"
        break
    if stop_state["intent_exit_rules_snapshot"] is UNK:
        gaps.append("trailing_step_not_in_intent_snapshot")
    if stop_placed is None:
        gaps.append("no_STOP_PLACED")
        if unprotected:
            gaps.append("protection_ended_UNPROTECTED")

    # funding
    funding_ticks = []
    step = 8 * 3600
    t = math.ceil(opened / step) * step
    while t <= closed:
        funding_ticks.append(t)
        t += step

    day = datetime.fromtimestamp(closed, TZ).strftime("%Y-%m-%d")
    day0 = datetime.fromtimestamp(closed, TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    day1 = day0 + 86400
    n_sym_closed = 0
    with (STATE / "trades.jsonl").open(encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if r.get("symbol") != SYM or not r.get("closed_at") or not r.get("pnl_known"):
                continue
            c = float(r["closed_at"])
            if day0 <= c < day1:
                n_sym_closed += 1

    # last ledger row after close
    last = None
    with (STATE / "wallet_day_ledger.jsonl").open(encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if r.get("day") == day and float(r.get("ts") or 0) >= closed:
                last = r
    day_fee = day_funding = exch_realized = UNK
    realized_tran = UNK
    if last:
        ei = last.get("exchange_income") or {}
        if SYM in (ei.get("by_symbol_fee") or {}):
            day_fee = float(ei["by_symbol_fee"][SYM])
        if SYM in (ei.get("by_symbol_funding") or {}):
            day_funding = float(ei["by_symbol_funding"][SYM])
        for row in ei.get("realized_rows") or []:
            if row.get("symbol") == SYM and abs(float(row.get("ts") or 0) - closed) < 2.0:
                exch_realized = float(row["amount"])
                realized_tran = {
                    "tran_id": row.get("tran_id"),
                    "trade_id": row.get("trade_id"),
                    "ts_fmt": dt(row.get("ts")),
                    "amount": row.get("amount"),
                }
                break

    trade_fee_field = float(trade["fee_usd"]) if trade.get("fee_usd") is not None else UNK
    if day_fee is not UNK and n_sym_closed == 1:
        bilateral_fee = float(day_fee)
        fee_source = f"wallet_day_ledger.by_symbol_fee[{SYM}] (sole closed that day)"
    elif trade_fee_field is not UNK:
        bilateral_fee = -abs(float(trade_fee_field))
        fee_source = "trades.fee_usd sign-normalized"
        if n_sym_closed != 1:
            gaps.append(f"fee_day_map_not_sole n_sym_closed={n_sym_closed}; using trades.fee_usd")
    else:
        bilateral_fee = UNK
        fee_source = UNK
        gaps.append("bilateral_fee_unknown")

    if funding_ticks:
        if day_funding is not UNK and n_sym_closed == 1:
            attr_funding = float(day_funding)
            funding_note = "hold crossed funding tick(s); sole-symbol day map"
        else:
            attr_funding = UNK
            funding_note = (
                f"hold crossed funding tick(s); not sole-attributable "
                f"(n_sym_closed={n_sym_closed}, day_funding={day_funding})"
            )
            gaps.append("attributable_funding_unproven")
    else:
        attr_funding = 0.0
        funding_note = "no 8h funding settlement crossed during hold"

    side = "SHORT"
    fill_gross = UNK
    if open_px is not UNK and close_px is not UNK and close_qty is not UNK:
        fill_gross = (open_px - close_px) * float(close_qty)

    # net: prefer exchange realized + costs; also fill path
    # If funding UNK, still allow net without funding only if we explicitly leave funding gap
    net_exch = UNK
    net_fill = UNK
    if exch_realized is not UNK and bilateral_fee is not UNK:
        if attr_funding is not UNK:
            net_exch = float(exch_realized) + float(bilateral_fee) + float(attr_funding)
        else:
            net_exch = float(exch_realized) + float(bilateral_fee)
            gaps.append("net_exch_excludes_unproven_funding")
    if fill_gross is not UNK and bilateral_fee is not UNK:
        if attr_funding is not UNK:
            net_fill = float(fill_gross) + float(bilateral_fee) + float(attr_funding)
        else:
            net_fill = float(fill_gross) + float(bilateral_fee)

    book_net = float(trade.get("pnl_usd") or 0) - abs(float(trade.get("fee_usd") or 0))

    exit_first = None
    if close_fill:
        exit_first = {
            "ts_fmt": dt(close_fill.get("ts")),
            "event": "ORDER_FILLED",
            "order_id": close_fill.get("order_id"),
            "fill_price": close_fill.get("fill_price"),
            "fill_qty": close_fill.get("fill_qty"),
            "reason": close_fill.get("reason"),
        }
    elif pos_closed:
        exit_first = {
            "ts_fmt": dt(pos_closed.get("ts")),
            "event": "POSITION_CLOSED",
            "order_id": pos_closed.get("order_id"),
            "client_order_id": pos_closed.get("client_order_id"),
            "reason": pos_closed.get("reason"),
        }

    hard_chain = bool(
        cand_ok
        and LIFE
        and open_fill
        and close_oid
        and pos_closed
        and str(pos_closed.get("order_id") or "") == close_oid
        and pos_closed.get("position_lifecycle_id") == LIFE
        and stop_placed
    )
    recompute_ok = net_exch is not UNK or net_fill is not UNK
    # 可追溯：硬链 + 触发绑定非纯时间邻近 + 止损状态可陈述（STOP_PLACED 或明确 UNPROTECTED）
    stop_state_stated = stop_placed is not None or unprotected is not None
    trigger_ok = trigger["actual_trigger_party"] not in (UNK, "time_proximity_candidate_only")
    pass_exit = bool(hard_chain and trigger_ok and stop_state_stated and recompute_ok and open_px is not UNK and close_px is not UNK)

    report = {
        "doc_status": "natural_exit_verify_one",
        "note": "文档口径已结案；策略盈利未验收。本文件只验一笔退出。",
        "candidate_id": CAND,
        "candidate_bound": cand_ok,
        "position_lifecycle_id": LIFE,
        "symbol": SYM,
        "side": side,
        "timeline": {
            "opened_at": dt(opened),
            "closed_at": dt(closed),
            "hold_hours": round((closed - opened) / 3600, 4),
            "exec_first_visible_open": {
                "ts_fmt": dt((open_fill or {}).get("ts")),
                "event": "ORDER_FILLED",
                "order_id": (open_fill or {}).get("order_id"),
                "reason": (open_fill or {}).get("reason"),
                "fill_price": open_px,
                "fill_qty": open_qty,
            }
            if open_fill
            else UNK,
            "exec_first_visible_exit": exit_first,
        },
        "trigger": trigger,
        "protect_order_path": protect_first,
        "effective_stop_and_trail": stop_state,
        "exchange_ids": {
            "open_order_id": (open_fill or {}).get("order_id"),
            "open_client_order_id": LIFE,
            "protect_stop_order_id": (stop_placed or {}).get("order_id"),
            "protect_client_order_id": (stop_placed or {}).get("client_order_id"),
            "close_order_id": close_oid,
            "close_client_order_id": (pos_closed or {}).get("client_order_id"),
            "income_tran": realized_tran,
        },
        "fills": {
            "open_avg_price": open_px,
            "open_qty": open_qty,
            "close_avg_price": close_px,
            "close_qty": close_qty,
            "close_price_source": close_px_source,
        },
        "costs": {
            "bilateral_commission_usd": bilateral_fee,
            "commission_source": fee_source,
            "trades_fee_usd_field": trade_fee_field,
            "n_symbol_closes_that_day": n_sym_closed,
            "day_fee_map": day_fee,
            "day_funding_map": day_funding,
            "attributable_funding_usd": attr_funding,
            "funding_note": funding_note,
            "funding_ticks_crossed": [dt(x) for x in funding_ticks],
        },
        "independent_net": {
            "fill_price_gross_usd": fill_gross,
            "exchange_realized_pnl_usd": exch_realized,
            "gross_fill_minus_exchange": (
                round(float(fill_gross) - float(exch_realized), 8)
                if fill_gross is not UNK and exch_realized is not UNK
                else UNK
            ),
            "net_from_fill_prices_plus_costs": net_fill,
            "net_from_exchange_realized_plus_costs": net_exch,
            "book_pnl_minus_fee_field": book_net,
        },
        "gaps_left_explicit": gaps,
        "local_close_requests": local_close,
        "acceptance": {
            "exit_traceable": bool(hard_chain and trigger_ok and stop_state_stated),
            "net_recomputable": bool(recompute_ok),
            "pass": pass_exit,
            "signed_if_pass": "该笔退出可追溯、净额可复算",
            "not_signed": [
                "策略盈利能力已验收",
                "为验收开单",
                "恢复 trail×2 实验",
                "改变生产闸门",
                "恢复趋势新开",
                "因本验证加资或重启",
                "CLOSE_TRAIL 等于已证明同模块",
            ],
        },
        "production_unchanged": True,
    }

    out_path = OUT / "natural_exit_verify_RENDER_V5Oc641cfd6.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    seal_path = OUT / "SEAL_20261203.json"
    if seal_path.exists():
        seal = json.loads(seal_path.read_text(encoding="utf-8"))
        seal["natural_exit_verify_one"] = {
            "file": str(out_path.relative_to(ROOT)).replace("\\", "/"),
            "life": LIFE,
            "candidate_id": CAND,
            "pass": pass_exit,
            "signed": "该笔退出可追溯、净额可复算" if pass_exit else None,
            "gaps": gaps,
            "not_signed": report["acceptance"]["not_signed"],
            "production_unchanged": True,
            "trail_x2": "not_restarted",
            "acceptance_ticket": "not_opened",
        }
        seal_path.write_text(json.dumps(seal, ensure_ascii=False, indent=2), encoding="utf-8")

    # update rootcause pointer
    print(
        json.dumps(
            {
                "pass": pass_exit,
                "signed": report["acceptance"]["signed_if_pass"] if pass_exit else None,
                "candidate_id": CAND,
                "life": LIFE,
                "trigger": trigger,
                "stop": stop_state.get("STOP_PLACED"),
                "fills": report["fills"],
                "costs": {
                    "fee": bilateral_fee,
                    "fee_source": fee_source,
                    "funding": attr_funding,
                    "n_sym_closed": n_sym_closed,
                },
                "independent_net": report["independent_net"],
                "gaps": gaps,
                "out": str(out_path),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
