# -*- coding: utf-8 -*-
"""先验一笔自然退出记录链（独立对账，不回写封存账）。

验收：同一生命周期能否串起
  触发证据 → 执行端首次可见 → 当时有效止损/阶梯 → 交易所订单ID → 成交与费用。
保护单先成交：按保护单与成交 ID 归因，不要求本地主动平仓请求。
只找到时间邻近或仅有 STOP_PLACED 无成交证据：明确留缺口。
不新增 exit_trace 字段。
"""
from __future__ import annotations

import json
import datetime as dt
from pathlib import Path

ROOT = Path(r"C:\Users\xqw13\6celue_v5")
STATE = ROOT / "state_live"
OUT = ROOT / "analysis" / "trail_replay_20261203"
TZ = dt.timezone(dt.timedelta(hours=8))
UNK = "UNKNOWN_GAP"


def fmt(ts):
    if ts is None:
        return None
    try:
        return dt.datetime.fromtimestamp(float(ts), TZ).strftime("%Y-%m-%d %H:%M:%S%z")
    except Exception:
        return str(ts)


def pick_life() -> str:
    """优先：有 STOP_PLACED + 平仓 order_id 能在 POSITION_CLOSED/ORDER_FILLED 对上。
    账面「交易所止损」8 笔当前均无同生命周期 STOP_PLACED，不能硬选。
    """
    trades = {}
    with open(STATE / "trades.jsonl", encoding="utf-8") as f:
        for ln in f:
            r = json.loads(ln)
            life = r.get("position_lifecycle_id")
            if life:
                trades[life] = r
    stops = set()
    close_ev_oids = set()
    with open(STATE / "execution_events.jsonl", encoding="utf-8") as f:
        for ln in f:
            if "STOP_PLACED" not in ln and "ORDER_FILLED" not in ln and "POSITION_CLOSED" not in ln:
                continue
            r = json.loads(ln)
            if r.get("event") == "STOP_PLACED" and r.get("position_lifecycle_id"):
                stops.add(r["position_lifecycle_id"])
            if r.get("event") in ("ORDER_FILLED", "POSITION_CLOSED") and r.get("order_id") is not None:
                close_ev_oids.add(str(r["order_id"]))
    closed = sorted(
        (t for t in trades.values() if t.get("closed_at") and t.get("pnl_known")),
        key=lambda x: float(x["closed_at"]),
        reverse=True,
    )
    for t in closed:
        life = t.get("position_lifecycle_id")
        oid = str(t.get("order_id") or "")
        if life in stops and oid and oid in close_ev_oids:
            return life
    for t in closed[:50]:
        life = t.get("position_lifecycle_id")
        if life and life in stops and t.get("order_id"):
            return life
    return closed[0]["position_lifecycle_id"] if closed else ""


def main():
    life = pick_life()
    assert life, "no candidate"

    trade = None
    with open(STATE / "trades.jsonl", encoding="utf-8") as f:
        for ln in f:
            r = json.loads(ln)
            if r.get("position_lifecycle_id") == life:
                trade = r
                break
    assert trade
    sym = trade.get("symbol")
    opened = float(trade.get("opened_at") or 0)
    closed = float(trade.get("closed_at") or 0)
    close_oid = str(trade.get("order_id") or "")
    open_coid = str(trade.get("open_client_order_id") or life)

    # intent / stop ladder
    intent = None
    raw_int = json.loads((STATE / "order_intents.json").read_text(encoding="utf-8"))
    for it in raw_int.get("intents", []):
        if it.get("client_order_id") == life or it.get("client_order_id") == open_coid:
            intent = it
            break
        if it.get("position_lifecycle_id") == life:
            intent = it
            break

    init_stop = None
    trail = None
    atr_sl = None
    if intent:
        init_stop = intent.get("stop_loss") or (intent.get("evt_snapshot") or {}).get("stop_loss")
        er = (intent.get("evt_snapshot") or {}).get("exit_rules") or {}
        trail = er.get("trailing_step")
        atr_sl = er.get("atr_sl_multiplier")

    # execution events for this life / symbol window
    events = []
    stop_placed = []
    fills = []
    pos_closed = []
    local_close_req = []
    with open(STATE / "execution_events.jsonl", encoding="utf-8") as f:
        for ln in f:
            if life not in ln and (sym is None or sym not in ln):
                continue
            try:
                r = json.loads(ln)
            except Exception:
                continue
            ts = float(r.get("ts") or 0)
            if opened and ts < opened - 60:
                continue
            if closed and ts > closed + 3600:
                continue
            if r.get("position_lifecycle_id") not in (None, life) and r.get("client_order_id") not in (
                None,
                life,
                open_coid,
            ):
                if str(r.get("order_id") or "") != close_oid:
                    continue
            evn = r.get("event")
            row = {
                "ts": ts,
                "ts_fmt": fmt(ts),
                "event": evn,
                "order_id": r.get("order_id"),
                "client_order_id": r.get("client_order_id"),
                "reason": r.get("reason"),
                "position_lifecycle_id": r.get("position_lifecycle_id"),
            }
            events.append(row)
            if evn == "STOP_PLACED" and r.get("position_lifecycle_id") == life:
                stop_placed.append(row)
            if evn == "ORDER_FILLED":
                fills.append(row)
            if evn == "POSITION_CLOSED" and (
                r.get("position_lifecycle_id") == life or str(r.get("order_id") or "") == close_oid
            ):
                pos_closed.append(row)
            if evn in ("CLOSE_REQUESTED", "FLAT_REQUESTED", "REDUCE_REQUESTED", "MANUAL_CLOSE"):
                local_close_req.append(row)

    # 平仓证据：ORDER_FILLED 或 POSITION_CLOSED，order_id 对齐 trades.order_id
    close_ev = None
    for fl in fills + pos_closed:
        if close_oid and str(fl.get("order_id") or "") == close_oid:
            close_ev = fl
            break
    protect_first = False
    gaps = []

    first_stop = stop_placed[0] if stop_placed else None
    first_exec_visible = None
    for e in sorted(events, key=lambda x: x["ts"]):
        if e["event"] in ("STOP_PLACED", "ORDER_FILLED", "ORDER_ACCEPTED", "ORDER_SUBMITTED"):
            first_exec_visible = e
            break

    if first_stop and close_ev:
        protect_first = True
        if local_close_req:
            earliest_req = min(local_close_req, key=lambda x: x["ts"])
            if earliest_req["ts"] < float(close_ev["ts"]):
                protect_first = False
    elif first_stop and not close_ev:
        gaps.append("STOP_PLACED_present_but_no_close_order_id_evidence")
    elif not first_stop and close_ev:
        gaps.append("close_evidence_present_but_no_STOP_PLACED_on_lifecycle")
    else:
        gaps.append("no_STOP_PLACED_and_no_matched_close_evidence")

    near = []
    if closed:
        for e in events:
            if abs(e["ts"] - closed) <= 120 and e["event"] in ("ORDER_FILLED", "STOP_PLACED", "POSITION_CLOSED"):
                near.append(e)

    close_reason = (close_ev or {}).get("reason") if close_ev else None
    attribution = {"mode": None, "basis": None}
    if protect_first and close_ev:
        attribution = {
            "mode": "protect_or_trail_fill",
            "basis": (
                "STOP_PLACED + close order_id on POSITION_CLOSED/ORDER_FILLED; "
                "local active close not required. "
                "Label as 同类退出标签; module=same only if reason maps to known protect path."
            ),
            "stop_placed_ts": first_stop["ts_fmt"] if first_stop else None,
            "close_event": close_ev.get("event"),
            "close_reason": close_reason,
            "fill_order_id": close_ev.get("order_id"),
            "fill_ts": close_ev.get("ts_fmt"),
            "module_language": (
                "同类退出标签 CLOSE_TRAIL（追踪/保护路径候选，机制未坐实为同模块）"
                if close_reason == "CLOSE_TRAIL"
                else "同类退出标签、机制未知"
            ),
        }
        if close_reason == "CLOSE_TRAIL":
            gaps.append("CLOSE_TRAIL_seen_but_trigger_module_not_proven_same")
    elif close_ev and local_close_req:
        attribution = {
            "mode": "local_close_then_fill",
            "basis": "local close request precedes fill",
            "fill_order_id": close_ev.get("order_id"),
            "close_reason": close_reason,
        }
    elif near and not close_ev:
        attribution = {
            "mode": "time_proximity_candidate_only",
            "basis": "events within ±120s of closed_at; NOT hard-bound",
            "near_events": near,
        }
        gaps.append("only_time_proximity_no_hard_order_id_bind")
    else:
        attribution = {"mode": "unattributed", "basis": UNK}
        gaps.append("exit_module_unproven")

    chain = {
        "acceptance": "record_chain_only",
        "not_claimed": [
            "strategy_edge",
            "exit_gap_fully_attributed",
            "need_exit_trace_field",
            "restart_trail_x2",
        ],
        "lifecycle_id": life,
        "symbol": sym,
        "side": trade.get("side"),
        "opened_at": fmt(opened),
        "closed_at": fmt(closed),
        "book_exit_reason": trade.get("exit_reason_cn") or trade.get("exit_reason"),
        "outcome": trade.get("outcome"),
        "pnl_usd": trade.get("pnl_usd"),
        "fee_usd": trade.get("fee_usd"),
        "net_usd": (float(trade.get("pnl_usd") or 0) - float(trade.get("fee_usd") or 0)),
        "trigger_evidence": {
            "book_label": trade.get("exit_reason_cn") or trade.get("exit_reason") or UNK,
            "trade_order_id": close_oid or UNK,
            "protect_first": protect_first,
        },
        "exec_first_visible": first_exec_visible,
        "effective_stop_ladder": {
            "intent_stop_loss": init_stop if init_stop is not None else UNK,
            "trailing_step": trail if trail is not None else UNK,
            "atr_sl_multiplier": atr_sl if atr_sl is not None else UNK,
            "first_STOP_PLACED": first_stop,
            "note": "计划止损来自 intent；交易所确认价来自 STOP_PLACED reason=stop=…",
        },
        "exchange_order_ids": {
            "open_client_order_id": open_coid,
            "close_order_id": close_oid or UNK,
            "fill_order_ids": sorted({str(x.get("order_id")) for x in fills if x.get("order_id")}),
        },
        "fills_and_fees": {
            "n_ORDER_FILLED_in_window": len(fills),
            "n_POSITION_CLOSED_in_window": len(pos_closed),
            "close_evidence": close_ev,
            "trade_fee_usd": trade.get("fee_usd"),
            "trade_pnl_usd": trade.get("pnl_usd"),
            "note": "若无独立 ORDER_FILLED 对齐平仓单，保留 POSITION_CLOSED 作成交可见证据，缺口另列",
        },
        "local_close_requests": local_close_req,
        "attribution": attribution,
        "gaps_left_explicit": gaps,
        "event_timeline": sorted(events, key=lambda x: x["ts"])[:80],
        "sealed_ledger_touched": False,
        "exit_trace_field_added": False,
    }

    out_path = OUT / f"natural_exit_chain_{life[:16]}.json"
    out_path.write_text(json.dumps(chain, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: chain[k] for k in (
        "lifecycle_id", "symbol", "opened_at", "closed_at", "book_exit_reason",
        "trigger_evidence", "exec_first_visible", "effective_stop_ladder",
        "exchange_order_ids", "attribution", "gaps_left_explicit",
        "acceptance", "not_claimed", "sealed_ledger_touched",
    )}, ensure_ascii=False, indent=2))
    print("saved", out_path)


if __name__ == "__main__":
    main()
