"""Execution-chain acceptance on Binance demo-fapi (virtual funds only).

Keys come from BINANCE_DEMO_API_KEY / BINANCE_DEMO_API_SECRET in the process
environment and are never written anywhere. Refuses to run against any base
URL other than demo-fapi, or with the live key from .env.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
_TMP = Path(tempfile.mkdtemp(prefix="v5_demo_acc_"))
os.environ["V5_STATE_DIR"] = str(_TMP / "state")

from dotenv import dotenv_values  # noqa: E402

from engine.live import protection_sm as psm  # noqa: E402
from engine.live.cli import _flatten_with_claims  # noqa: E402
from exchange.binance_client import DEMO_BASE_URL, BinanceApiError, BinanceClient  # noqa: E402

SYM = os.environ.get("V5_DEMO_ACC_SYMBOL", "DOGEUSDT")
NOTIONAL = float(os.environ.get("V5_DEMO_ACC_NOTIONAL", "25"))
STOP_GAP = float(os.environ.get("V5_DEMO_ACC_STOP_GAP", "0.0006"))
WAIT_S = float(os.environ.get("V5_DEMO_ACC_WAIT_S", "900"))

results: list[dict] = []


def check(name: str, ok: bool, **detail) -> bool:
    results.append({"check": name, "ok": bool(ok), **detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {json.dumps(detail, ensure_ascii=False, default=str)[:300]}", flush=True)
    return ok


async def legs(c) -> dict[str, float]:
    out = {"LONG": 0.0, "SHORT": 0.0}
    for p in await c.get_positions([SYM]):
        if str(p.get("symbol")) != SYM:
            continue
        amt = float(p.get("positionAmt") or 0)
        ps = str(p.get("positionSide") or "BOTH").upper()
        if amt:
            out[ps if ps in out else ("LONG" if amt > 0 else "SHORT")] += abs(amt)
    return out


async def order_count(c) -> int:
    return len(await c.get_all_orders(SYM, limit=200, start_time_ms=int((time.time() - 3600) * 1000)))


def writer_from(positions: list[dict]) -> SimpleNamespace:
    book = {}
    for p in positions:
        amt = float(p.get("positionAmt") or 0)
        if p.get("symbol") != SYM or not amt:
            continue
        ps = str(p.get("positionSide") or "BOTH").upper()
        sd = ps if ps in {"LONG", "SHORT"} else ("LONG" if amt > 0 else "SHORT")
        book[f"{SYM}_{sd}"] = {"symbol": SYM, "side": sd, "quantity": abs(amt), "mark_price": float(p.get("markPrice") or 0)}
    st = SimpleNamespace(positions_book_status="AUTHORITATIVE", positions_book_ts=time.time(), exchange_positions=book, agents={})
    return SimpleNamespace(_state=st, _dir=str(_TMP))


async def main() -> int:
    key = os.environ.get("BINANCE_DEMO_API_KEY", "").strip()
    sec = os.environ.get("BINANCE_DEMO_API_SECRET", "").strip()
    live_key = str(dotenv_values(ROOT / ".env").get("BINANCE_API_KEY") or "").strip()
    if not key or not sec:
        print("missing BINANCE_DEMO_API_KEY / BINANCE_DEMO_API_SECRET")
        return 2
    if live_key and key == live_key:
        print("REFUSED: demo key equals the live key")
        return 2
    sd_dir = _TMP / "sm"
    sd_dir.mkdir(parents=True, exist_ok=True)
    async with BinanceClient(api_key=key, api_secret=sec, demo=True) as c:
        if c._base_url != DEMO_BASE_URL:
            print(f"REFUSED: base url {c._base_url}")
            return 2
        acct = await c.get_account_info()
        print(f"demo equity={acct.get('totalMarginBalance')} base={c._base_url}")
        hedge = await c.ensure_position_mode(prefer_hedge=True)
        if not check("hedge mode on demo", hedge is True, hedge=hedge):
            return 1
        await c.cancel_all_orders(SYM)
        await _flatten_with_claims(c, sd_dir / "pre", symbols=[SYM], poll_s=1)
        await c.set_leverage(SYM, 5)
        px = await c.get_ticker_price(SYM)
        qty = float(max(1, math.ceil(NOTIONAL / px)))

        # --- hedge legs and the exit claim ---------------------------------
        r1 = await c.place_market_order(SYM, "BUY", qty, position_side="LONG", client_order_id=f"V5O_ACC_L_{int(time.time())}")
        r2 = await c.place_market_order(SYM, "SELL", qty, position_side="SHORT", client_order_id=f"V5O_ACC_S_{int(time.time())}")
        await asyncio.sleep(1.5)
        lg = await legs(c)
        check("open both hedge legs", lg["LONG"] == qty and lg["SHORT"] == qty and not r1.error and not r2.error, legs=lg)

        n0 = await order_count(c)
        res = await psm.guarded_close(c, sd_dir, SYM, "", reason="ACC_NO_SIDE", coid="")
        await asyncio.sleep(1.0)
        check("no side with two legs -> REFUSED, nothing sent", res.status == "REFUSED" and await order_count(c) == n0 and await legs(c) == lg, status=res.status, why=res.why)

        res = await psm.guarded_close(c, sd_dir, SYM, "LONG", reason="ACC_CLOSE_LONG", coid=f"V5C_ACC_L_{int(time.time())}")
        await asyncio.sleep(1.5)
        lg2 = await legs(c)
        check("close LONG leg only -> DONE", res.status == "DONE" and lg2["LONG"] == 0 and lg2["SHORT"] == qty, status=res.status, why=res.why, legs=lg2)

        n1 = await order_count(c)
        res = await psm.guarded_close(c, sd_dir, SYM, "LONG", reason="ACC_CLOSE_AGAIN", coid=f"V5C_ACC_L2_{int(time.time())}")
        check("close already-flat leg -> FAILED NO_LEG, nothing sent", res.status == "FAILED" and await order_count(c) == n1, status=res.status, why=res.why)

        half = float(math.floor(qty / 2))
        res = await psm.guarded_close(c, sd_dir, SYM, "SHORT", reason="ACC_PARTIAL", coid=f"V5C_ACC_P_{int(time.time())}", quantity=half)
        await asyncio.sleep(1.5)
        lg3 = await legs(c)
        check("quantity-capped close", res.status == "DONE" and lg3["SHORT"] == qty - half, status=res.status, legs=lg3)

        try:
            await c.query_order(SYM, client_order_id=f"V5X_NEVER_{int(time.time())}")
            check("unknown order -> -2013", False, why="no error")
        except BinanceApiError as e:
            check("unknown order -> -2013", e.code == -2013, code=e.code)

        # --- real stop trigger through the protection state machine --------
        await c.place_market_order(SYM, "BUY", qty, position_side="LONG", client_order_id=f"V5O_ACC_L3_{int(time.time())}")
        await asyncio.sleep(1.5)
        lg4 = await legs(c)
        px = await c.get_ticker_price(SYM)
        sl_l = await c.place_stop_market_order(SYM, "SELL", lg4["LONG"], px * (1 - STOP_GAP), position_side="LONG", client_order_id=f"V5S_ACC_L_{int(time.time())}")
        sl_s = await c.place_stop_market_order(SYM, "BUY", lg4["SHORT"], px * (1 + STOP_GAP), position_side="SHORT", client_order_id=f"V5S_ACC_S_{int(time.time())}")
        check("stops placed", not sl_l.error and not sl_s.error, long=sl_l.error or "ok", short=sl_s.error or "ok")

        async def observe_once():
            pos = await c.get_positions([SYM])
            algos = [a for a in await c.get_open_algo_orders(SYM)]
            opens = await c.get_open_orders(SYM)
            return psm.observe_account(writer_from(pos), sd_dir, open_orders=opens, algo_orders=algos, hedge=True)

        st0 = await observe_once()
        check("both legs PROTECTED", st0.get(f"{SYM}|LONG") == psm.PROTECTED and st0.get(f"{SYM}|SHORT") == psm.PROTECTED, states=st0)

        t0 = time.time()
        trace = []
        flatten_ever = False
        fired = None
        while time.time() - t0 < WAIT_S:
            await asyncio.sleep(4)
            states = await observe_once()
            ver = await psm.verify_pending(c, sd_dir)
            for sd in ("LONG", "SHORT"):
                ok, _ = psm.may_flatten_unprotected(sd_dir, SYM, sd)
                flatten_ever |= ok
            closes = psm._load(sd_dir)["closes"]
            trace.append({"t": round(time.time() - t0), "states": states, "verify": ver})
            hit = [x for x in closes if x["symbol"] == SYM and x["ts"] >= t0]
            if hit:
                fired = hit[-1]
                break
        if fired is None:
            check("real stop trigger observed", False, waited_s=round(time.time() - t0), trace=trace[-3:])
        else:
            check("real stop fill -> FLAT_BY_STOP", fired["reason"] == psm.FLAT_BY_STOP, side=fired["side"], reason=fired["reason"],
                  path=[t["states"] for t in trace if t["states"]][-4:], verify=[t["verify"] for t in trace if t["verify"]])
        check("never judged flattenable while stop owned the exit", not flatten_ever)

        # --- CLI flatten ---------------------------------------------------
        out = await _flatten_with_claims(c, sd_dir, symbols=[SYM], poll_s=1.5)
        left_algos = await c.get_open_algo_orders(SYM)
        check("CLI flatten: flat, then protection cancelled", not out["remaining"] and SYM in out["cancelled"] and not left_algos,
              sent=out["sent"], skipped=out["skipped"], left_algos=len(left_algos))
        lg5 = await legs(c)
        check("demo symbol flat at end", lg5 == {"LONG": 0.0, "SHORT": 0.0}, legs=lg5)

    ok = all(r["ok"] for r in results)
    out_path = ROOT / "analysis" / "exec_replay" / "report_demo_acceptance.json"
    out_path.write_text(json.dumps({"ts": time.time(), "symbol": SYM, "ok": ok, "results": results}, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"DEMO ACCEPTANCE {'PASS' if ok else 'FAIL'}: {sum(r['ok'] for r in results)}/{len(results)} -> {out_path}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
