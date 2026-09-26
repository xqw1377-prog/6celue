"""R1 仓位与保护单认领审计（只读）。

六项门禁：
1. 账户模式查询成功（非 UNKNOWN）
2. 交易所持仓逐笔列出
3. 每笔映射本地责任；失败 => RECONCILIATION_REQUIRED
4. 每笔有效保护单（positionSide / reduceOnly / qty / stop）
5. 本地有仓但交易所无仓 — 仅权威查询成功后才可关闭责任
6. 意图/预留/risk_usd/未决单/持仓风险守恒（摘要）

用法:
  python scripts/r1_position_claim_audit.py [--wait 12] [--double]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import find_dotenv, load_dotenv

env_found = find_dotenv(str(ROOT / ".env"))
if env_found:
    load_dotenv(env_found, override=True)

os.environ.setdefault("V5_ALLOW_PROXY", "0")
os.environ.setdefault("BINANCE_TRUST_ENV", "0")

from exchange.binance_client import BinanceClient  # noqa: E402

STATE_DIR = Path(os.environ.get("V5_STATE_DIR", str(ROOT / "state_live")))


def _side_from_amt(amt: float) -> str:
    if amt > 0:
        return "LONG"
    if amt < 0:
        return "SHORT"
    return "FLAT"


def _load_local() -> dict[str, Any]:
    path = STATE_DIR / "state.json"
    if not path.is_file():
        return {"error": "state.json_missing"}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        return {"error": f"parse:{e!r}"}


def _local_agent_row(st: dict[str, Any], sym: str) -> dict[str, Any]:
    ag = (st.get("agents") or {}).get(sym) or {}
    ep = (st.get("exchange_positions") or {}).get(sym) or {}
    pos = None
    v5 = ag.get("v5_state") or {}
    if isinstance(v5, dict):
        pos = v5.get("position")
    return {
        "agent_open": bool(ag.get("position_open")),
        "agent_side": str(ag.get("position_side") or ""),
        "agent_qty": float(ag.get("position_qty") or 0.0),
        "agent_sl": float(ag.get("position_sl") or 0.0),
        "agent_entry": float(ag.get("position_entry") or 0.0),
        "cached_ep_qty": float(ep.get("quantity", ep.get("positionAmt", 0)) or 0.0) if isinstance(ep, dict) else 0.0,
        "trader_confirmed": bool((pos or {}).get("confirmed")) if isinstance(pos, dict) else False,
    }


def _intent_risk_summary() -> dict[str, Any]:
    path = STATE_DIR / "order_intents.json"
    if not path.is_file():
        return {"state": "NO_FILE"}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        return {"state": f"PARSE_ERROR:{e!r}"}
    rows = raw.get("intents") or []
    inflight = []
    reserved_risk = 0.0
    for it in rows:
        if not isinstance(it, dict):
            continue
        st = str(it.get("status") or "").upper()
        if st not in {"PENDING", "CLAIMED", "SUBMITTING", "UNKNOWN"}:
            continue
        sym = str(it.get("symbol") or "")
        risk = float(it.get("risk_usd") or 0.0)
        snap = it.get("evt_snapshot") if isinstance(it.get("evt_snapshot"), dict) else {}
        if risk <= 0 and isinstance(snap, dict):
            e = float(snap.get("entry_price") or 0.0)
            s = float(snap.get("stop_loss") or 0.0)
            q = abs(float(it.get("quantity") or snap.get("quantity") or 0.0))
            if e > 0 and s > 0 and q > 0:
                risk = abs(e - s) * q
        if risk > 0:
            reserved_risk += risk
        inflight.append({"symbol": sym, "status": st, "risk_usd": round(risk, 4), "coid": it.get("client_order_id")})
    return {"inflight_n": len(inflight), "reserved_risk_usd": round(reserved_risk, 4), "rows": inflight[:20]}


async def _snapshot(client: BinanceClient, timeout_s: float) -> dict[str, Any]:
    err: list[str] = []
    snap: dict[str, Any] = {"ts": datetime.now().isoformat(timespec="seconds")}

    async def _call(label: str, coro):
        try:
            return await asyncio.wait_for(coro, timeout=timeout_s)
        except Exception as e:
            err.append(f"{label}:{type(e).__name__}:{str(e)[:120]}")
            return None

    mode_resp = await _call("position_mode", client.get_position_mode())
    if isinstance(mode_resp, dict):
        dual = mode_resp.get("dualSidePosition")
        snap["position_mode"] = "HEDGE" if dual else "ONE_WAY" if dual is False else str(dual)
    elif client._hedge_mode is True:
        snap["position_mode"] = "HEDGE"
    elif client._hedge_mode is False:
        snap["position_mode"] = "ONE_WAY"
    else:
        snap["position_mode"] = "UNKNOWN"

    positions = await _call("positionRisk", client.get_positions())
    open_rows: list[dict[str, Any]] = []
    positions_ok = isinstance(positions, list)
    if positions_ok:
        for p in positions:
            if not isinstance(p, dict):
                continue
            try:
                amt = float(p.get("positionAmt", 0) or 0.0)
            except (TypeError, ValueError):
                amt = 0.0
            if abs(amt) <= 1e-12:
                continue
            sym = str(p.get("symbol") or "").upper()
            side = _side_from_amt(amt)
            open_rows.append(
                {
                    "symbol": sym,
                    "side": side,
                    "positionSide": str(p.get("positionSide") or ""),
                    "qty": abs(amt),
                    "entry_price": float(p.get("entryPrice", 0) or 0.0),
                    "mark_price": float(p.get("markPrice", 0) or 0.0),
                    "leverage": p.get("leverage"),
                }
            )
    else:
        snap["exchange_positions_authoritative"] = "UNKNOWN"
        open_rows = []

    snap["exchange_positions"] = open_rows if positions_ok else "UNKNOWN"
    st = _load_local()
    table: list[dict[str, Any]] = []
    if not positions_ok:
        # 权威查询失败：用本地缓存标注为未认领，禁止当作空仓。
        eps = (st.get("exchange_positions") or {}) if isinstance(st, dict) else {}
        if isinstance(eps, dict):
            for sym, ep in eps.items():
                if not isinstance(ep, dict):
                    continue
                try:
                    qty = abs(float(ep.get("quantity", ep.get("positionAmt", 0)) or 0.0))
                except (TypeError, ValueError):
                    qty = 0.0
                if qty <= 1e-12:
                    continue
                side = str(ep.get("side") or "")
                if side in {"BUY"}:
                    side = "LONG"
                elif side in {"SELL"}:
                    side = "SHORT"
                loc = _local_agent_row(st, str(sym).upper())
                mapped = loc["agent_open"] and loc["agent_qty"] > 1e-12
                claim = "CLAIMED" if mapped and abs(loc["agent_qty"] - qty) <= max(1e-6, qty * 0.001) else "RECONCILIATION_REQUIRED"
                table.append(
                    {
                        "symbol": str(sym).upper(),
                        "side": side,
                        "qty": qty,
                        "entry_price": float(ep.get("entry_price", ep.get("entryPrice", 0)) or 0.0),
                        "local": loc,
                        "claim_status": claim,
                        "protective": {"state": "UNKNOWN_AUTH_QUERY_FAILED"},
                        "source": "local_cache_not_authoritative",
                    }
                )
    for row in open_rows:
        sym = row["symbol"]
        loc = _local_agent_row(st if isinstance(st, dict) else {}, sym)
        mapped = loc["agent_open"] and loc["agent_qty"] > 1e-12
        if not mapped:
            claim = "RECONCILIATION_REQUIRED"
        elif abs(loc["agent_qty"] - row["qty"]) > max(1e-6, row["qty"] * 0.001):
            claim = "QTY_MISMATCH"
        else:
            claim = "CLAIMED"
        prot = await _call(f"protect:{sym}", _protective_for_symbol(client, sym))
        table.append({**row, "local": loc, "claim_status": claim, "protective": prot})

    # Local-only opens (agent) not on exchange book — only valid after authoritative flat
    if isinstance(positions, list):
        ex_syms = {r["symbol"] for r in open_rows}
        for sym, ag in (st.get("agents") or {}).items():
            if not ag.get("position_open"):
                continue
            if str(sym).upper() not in ex_syms:
                table.append(
                    {
                        "symbol": str(sym).upper(),
                        "side": "?",
                        "qty": float(ag.get("position_qty") or 0.0),
                        "entry_price": float(ag.get("position_entry") or 0.0),
                        "claim_status": "LOCAL_ONLY_NEEDS_AUTH_FLAT",
                        "local": _local_agent_row(st, str(sym).upper()),
                        "protective": "N/A",
                    }
                )

    snap["per_position"] = table
    snap["intent_risk"] = _intent_risk_summary()
    snap["errors"] = err
    snap["gate"] = _gate_verdict(snap)
    return snap


async def _protective_for_symbol(client: BinanceClient, symbol: str) -> dict[str, Any]:
    regular = await client.get_open_orders(symbol)
    algo = await client.get_open_algo_orders(symbol)
    stops: list[dict[str, Any]] = []
    for o in (regular if isinstance(regular, list) else []):
        if not isinstance(o, dict):
            continue
        typ = str(o.get("type") or "").upper()
        if "STOP" not in typ and "TAKE_PROFIT" not in typ:
            continue
        stops.append(
            {
                "kind": "regular",
                "type": typ,
                "side": o.get("side"),
                "positionSide": o.get("positionSide"),
                "origQty": o.get("origQty"),
                "stopPrice": o.get("stopPrice"),
                "reduceOnly": o.get("reduceOnly"),
                "closePosition": o.get("closePosition"),
            }
        )
    for o in (algo if isinstance(algo, list) else []):
        if not isinstance(o, dict):
            continue
        typ = str(o.get("orderType") or o.get("type") or "").upper()
        if "STOP" not in typ:
            continue
        stops.append(
            {
                "kind": "algo",
                "type": typ,
                "side": o.get("side"),
                "positionSide": o.get("positionSide"),
                "quantity": o.get("quantity"),
                "triggerPrice": o.get("triggerPrice"),
                "reduceOnly": o.get("reduceOnly"),
                "closePosition": o.get("closePosition"),
            }
        )
    if not stops:
        return {"state": "NONE_OR_UNKNOWN", "stops": []}
    return {"state": "PRESENT", "stops": stops}


def _gate_verdict(snap: dict[str, Any]) -> dict[str, str]:
    g: dict[str, str] = {}
    g["1_position_mode"] = "PASS" if snap.get("position_mode") not in {"UNKNOWN", None, ""} else "FAIL"
    ex = snap.get("exchange_positions")
    if ex == "UNKNOWN":
        g["2_exchange_list"] = "UNKNOWN"
        g["3_local_map"] = "INCOMPLETE"
        g["4_protective"] = "UNKNOWN"
    else:
        g["2_exchange_list"] = f"PASS n={len(ex)}"
        rows = snap.get("per_position") or []
        bad = [r for r in rows if r.get("claim_status") not in {"CLAIMED"}]
        g["3_local_map"] = "PASS" if not bad else f"INCOMPLETE ({len(bad)} rows)"
        prot_unknown = any(
            not _has_valid_protective_stop(r)
            for r in rows
            if r.get("claim_status") in {"CLAIMED", "RECONCILIATION_REQUIRED", "QTY_MISMATCH"}
        )
        g["4_protective"] = "UNKNOWN" if prot_unknown else "PASS"
    rows = snap.get("per_position") or []
    local_only = any(r.get("claim_status") == "LOCAL_ONLY_NEEDS_AUTH_FLAT" for r in rows)
    g["5_local_flat_close"] = (
        "UNKNOWN" if ex == "UNKNOWN" else "INCOMPLETE" if local_only else "PASS"
    )
    risk = snap.get("intent_risk")
    if not isinstance(risk, dict) or risk.get("state"):
        g["6_risk_conservation"] = "UNKNOWN"
    elif int(risk.get("inflight_n") or 0) == 0 and abs(float(risk.get("reserved_risk_usd") or 0.0)) <= 1e-9:
        g["6_risk_conservation"] = "PASS"
    else:
        risk_rows = risk.get("rows") or []
        g["6_risk_conservation"] = (
            "PASS"
            if risk_rows and all(float(r.get("risk_usd") or 0.0) > 0 for r in risk_rows)
            else "INCOMPLETE"
        )
    return g


def _has_valid_protective_stop(row: dict[str, Any]) -> bool:
    prot = row.get("protective")
    if not isinstance(prot, dict) or prot.get("state") != "PRESENT":
        return False
    side = str(row.get("side") or "").upper()
    expected_order_side = "SELL" if side == "LONG" else "BUY" if side == "SHORT" else ""
    expected_position_side = side
    qty = abs(float(row.get("qty") or 0.0))
    for stop in prot.get("stops") or []:
        if not isinstance(stop, dict):
            continue
        stop_side = str(stop.get("side") or "").upper()
        position_side = str(stop.get("positionSide") or "").upper()
        trigger = float(stop.get("triggerPrice") or stop.get("stopPrice") or 0.0)
        stop_qty = abs(float(stop.get("quantity") or stop.get("origQty") or 0.0))
        closes_all = bool(stop.get("closePosition"))
        reduce_only = bool(stop.get("reduceOnly"))
        qty_ok = closes_all or (qty > 0 and stop_qty + max(1e-8, qty * 0.001) >= qty)
        if (
            stop_side == expected_order_side
            and position_side in {expected_position_side, "BOTH"}
            and trigger > 0
            and qty_ok
            and (reduce_only or closes_all)
        ):
            return True
    return False


def _position_identity(rows: Any) -> list[tuple[str, str, float, float, str]]:
    if not isinstance(rows, list):
        return []
    return sorted(
        (
            str(r.get("symbol") or ""),
            str(r.get("side") or ""),
            round(float(r.get("qty") or 0.0), 10),
            round(float(r.get("entry_price") or 0.0), 10),
            str(r.get("positionSide") or ""),
        )
        for r in rows
        if isinstance(r, dict)
    )


def render_table(snap: dict[str, Any]) -> str:
    lines = [
        "# R1 逐仓认领对账表",
        "",
        f"- 快照时间: {snap.get('ts')}",
        f"- 账户模式: `{snap.get('position_mode')}`",
        f"- 查询错误: {snap.get('errors') or 'NONE'}",
        "",
        "## 门禁",
        "",
    ]
    for k, v in (snap.get("gate") or {}).items():
        lines.append(f"- {k}: **{v}**")
    lines += ["", "## 逐仓", "", "| symbol | ex_side | qty | entry | claim | agent_open | agent_qty | protective |", "|---|---|---:|---:|---|---:|---:|---|"]
    for r in snap.get("per_position") or []:
        loc = r.get("local") or {}
        prot = r.get("protective")
        if isinstance(prot, dict):
            ps = prot.get("state")
            if prot.get("stops"):
                ps = f"{ps} n={len(prot['stops'])}"
        else:
            ps = str(prot)
        lines.append(
            f"| {r.get('symbol')} | {r.get('side')} | {r.get('qty')} | {r.get('entry_price')} | "
            f"{r.get('claim_status')} | {loc.get('agent_open')} | {loc.get('agent_qty')} | {ps} |"
        )
    lines += ["", "## 意图/预留风险", "", "```json", json.dumps(snap.get("intent_risk"), ensure_ascii=False, indent=2), "```"]
    return "\n".join(lines)


async def main_async(wait_s: float, double: bool, timeout_s: float) -> None:
    api_key = os.environ.get("BINANCE_API_KEY", "")
    api_secret = os.environ.get("BINANCE_API_SECRET", "")
    demo = str(os.environ.get("V5_DEMO", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}
    async with BinanceClient(api_key=api_key, api_secret=api_secret, demo=demo) as client:
        s1 = await _snapshot(client, timeout_s)
        s2 = None
        if wait_s > 0:
            await asyncio.sleep(wait_s)
        if double:
            s2 = await _snapshot(client, timeout_s)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_md = STATE_DIR / f"r1_claim_{stamp}.md"
    payload = {"snapshot_1": s1, "snapshot_2": s2, "consistent": None}
    if s2 is not None:
        payload["consistent"] = (
            _position_identity(s1.get("exchange_positions"))
            == _position_identity(s2.get("exchange_positions"))
            and s1.get("position_mode") == s2.get("position_mode")
        )
    out_md.write_text(render_table(s1) + ("\n\n---\n\n## 第二次快照一致\n\n" + str(payload["consistent"]) if s2 else ""), encoding="utf-8")
    (STATE_DIR / f"r1_claim_{stamp}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(render_table(s1))
    if s2:
        print(f"\n[double] consistent={payload['consistent']}")
    print(f"\n[saved] {out_md}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wait", type=float, default=12.0, help="seconds between double snapshots")
    ap.add_argument("--double", action="store_true")
    ap.add_argument("--timeout", type=float, default=45.0)
    args = ap.parse_args()
    asyncio.run(main_async(args.wait, args.double, args.timeout))


if __name__ == "__main__":
    main()
