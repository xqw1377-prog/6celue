"""P0-1 权威对账：交易所账户/订单/成交/持仓 vs 本地状态（只读）。

原则（与 fail-closed 合同一致）：
- 任何查询失败 => 该维度记 UNKNOWN，绝不当作空仓/无挂单；
- 全部使用与实盘相同的 BinanceClient 代码路径（同签名、同超时、同重试）；
- 只调用 GET 端点，不下单、不改配置；
- 输出：state_live/recon_YYYYMMDD_HHMM.md + 控制台摘要。

用法:
    python scripts/recon_exchange_state.py [--hours 72] [--out state_live]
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

from dotenv import find_dotenv, load_dotenv  # noqa: E402

env_found = find_dotenv(str(ROOT / ".env"))
if env_found:
    # override=True：与 engine.live.cli 一致，仓库 .env 覆盖残留进程环境
    load_dotenv(env_found, override=True)

# 与 scripts/start_live14.ps1 保持一致的连接策略（直连，不走代理）
os.environ.setdefault("V5_ALLOW_PROXY", "0")
os.environ.setdefault("BINANCE_TRUST_ENV", "0")

from exchange.binance_client import BinanceClient  # noqa: E402

DEFAULT_SYMBOLS = (
    "AAVEUSDT,ADAUSDT,AVAXUSDT,BCHUSDT,BNBUSDT,DOGEUSDT,ENAUSDT,ETHUSDT,FETUSDT,"
    "HYPEUSDT,LINKUSDT,LTCUSDT,NEARUSDT,OPUSDT,ORDIUSDT,RENDERUSDT,SOLUSDT,SUIUSDT,"
    "TAOUSDT,TIAUSDT,WLDUSDT,XMRUSDT,XRPUSDT"
)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _fmt_ts_ms(ms: int | float | None) -> str:
    try:
        return datetime.fromtimestamp(int(ms) / 1000).strftime("%m-%d %H:%M:%S")
    except Exception:
        return "?"


async def _safe(coro: Any, label: str, errors: list[tuple[str, str]]) -> Any:
    try:
        return await coro
    except Exception as e:  # noqa: BLE001 - 对账必须把失败变成 UNKNOWN 而不是崩溃
        errors.append((label, repr(e)[:300]))
        return None


async def run(hours: int, out_dir: Path, symbols: list[str]) -> dict[str, Any]:
    api_key = os.environ.get("BINANCE_API_KEY", "")
    api_secret = os.environ.get("BINANCE_API_SECRET", "")
    demo = str(os.environ.get("V5_DEMO", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}
    errors: list[tuple[str, str]] = []
    report: dict[str, Any] = {
        "run_ts": datetime.now().isoformat(timespec="seconds"),
        "mode": "demo" if demo else "mainnet",
        "hours": hours,
    }

    since_ms = _now_ms() - hours * 3600 * 1000

    async with BinanceClient(api_key=api_key, api_secret=api_secret, demo=demo) as client:
        # ---- 1) 账户 ----
        account = await _safe(client.get_account_info(), "get_account_info", errors)
        if isinstance(account, dict) and account:
            report["account"] = {
                "totalWalletBalance": account.get("totalWalletBalance"),
                "availableBalance": account.get("availableBalance"),
                "totalMarginBalance": account.get("totalMarginBalance"),
                "totalUnrealizedProfit": account.get("totalUnrealizedProfit"),
                "positions_nonzero": len(
                    [p for p in account.get("positions", []) if abs(float(p.get("positionAmt", 0) or 0)) > 0]
                ),
                "server_time": _fmt_ts_ms(account.get("updateTime")),
            }
        else:
            report["account"] = {"state": "UNKNOWN"}

        # ---- 2) 持仓（positionRisk 权威）----
        positions = await _safe(client.get_positions(), "get_positions(positionRisk)", errors)
        if isinstance(positions, list):
            open_pos = [p for p in positions if abs(float(p.get("positionAmt", 0) or 0)) > 0]
            report["exchange_open_positions"] = [
                {
                    "symbol": p.get("symbol"),
                    "positionAmt": p.get("positionAmt"),
                    "entryPrice": p.get("entryPrice"),
                    "markPrice": p.get("markPrice"),
                    "unRealizedProfit": p.get("unRealizedProfit"),
                    "leverage": p.get("leverage"),
                    "updateTime": _fmt_ts_ms(p.get("updateTime")),
                }
                for p in open_pos
            ]
        else:
            report["exchange_open_positions"] = [{"state": "UNKNOWN"}]

        # ---- 3) 挂单（逐 symbol）----
        open_orders: dict[str, Any] = {}
        for sym in symbols:
            oo = await _safe(client.get_open_orders(sym), f"get_open_orders:{sym}", errors)
            open_orders[sym] = oo if isinstance(oo, list) else "UNKNOWN"
            await asyncio.sleep(0.15)
        known_oo = {k: v for k, v in open_orders.items() if isinstance(v, list)}
        report["exchange_open_orders"] = {
            "total": sum(len(v) for v in known_oo.values()),
            "detail": {
                k: [
                    {
                        "orderId": o.get("orderId"),
                        "clientOrderId": o.get("clientOrderId"),
                        "type": o.get("type"),
                        "side": o.get("side"),
                        "stopPrice": o.get("stopPrice"),
                        "origQty": o.get("origQty"),
                        "status": o.get("status"),
                    }
                    for o in v
                ]
                for k, v in known_oo.items()
                if v
            },
            "unknown_symbols": [k for k, v in open_orders.items() if v == "UNKNOWN"],
        }

        # ---- 4) 成交与资金流（近 N 小时）----
        income = await _safe(
            client.get_income(start_time_ms=since_ms, limit=1000, page_limit=10),
            "get_income",
            errors,
        )
        if isinstance(income, list):
            by_type: dict[str, float] = {}
            for it in income:
                try:
                    by_type[it.get("incomeType", "?")] = (
                        by_type.get(it.get("incomeType", "?"), 0.0) + float(it.get("income", 0) or 0.0)
                    )
                except Exception:
                    pass
            report["income_since"] = {
                "since": _fmt_ts_ms(since_ms),
                "n_records": len(income),
                "sum_by_type": {k: round(v, 4) for k, v in by_type.items()},
                "last_5": [
                    {
                        "time": _fmt_ts_ms(it.get("time")),
                        "symbol": it.get("symbol"),
                        "type": it.get("incomeType"),
                        "income": it.get("income"),
                    }
                    for it in income[-5:]
                ],
            }
        else:
            report["income_since"] = {"state": "UNKNOWN"}

    # ---- 5) 本地状态 ----
    state_path = out_dir / "state.json"
    local_positions: Any = "UNKNOWN"
    local_balance: Any = "UNKNOWN"
    if state_path.is_file():
        try:
            st = json.loads(state_path.read_text(encoding="utf-8"))
            eps = st.get("exchange_positions")
            if isinstance(eps, dict):
                local_positions = {
                    k: {
                        "positionAmt": v.get("positionAmt") if isinstance(v, dict) else v,
                    }
                    for k, v in eps.items()
                }
            bal = st.get("balance")
            if isinstance(bal, dict):
                local_balance = {
                    "total": bal.get("total_balance"),
                    "avail": bal.get("available_balance"),
                    "sync_ok": bal.get("sync_ok"),
                    "sync_error": bal.get("sync_error"),
                    "ts": _fmt_ts_ms(bal.get("timestamp")),
                }
        except Exception as e:  # noqa: BLE001
            local_positions = f"PARSE_ERROR:{e!r}"[:200]
    report["local_state"] = {
        "path": str(state_path),
        "exchange_positions": local_positions,
        "balance": local_balance,
    }

    # ---- 6) 本地最近 72h 订单/平仓事件 ----
    ev_path = out_dir / "execution_events.jsonl"
    events: list[dict[str, Any]] = []
    if ev_path.is_file():
        with open(ev_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 30_000_000))
            tail = f.read().decode("utf-8", errors="ignore")
        cutoff = time.time() - hours * 3600
        for line in tail.splitlines():
            try:
                e = json.loads(line)
            except Exception:
                continue
            if e.get("ts", 0) < cutoff:
                continue
            if e.get("event") in {"ORDER_SUBMITTED", "ORDER_FILLED", "ORDER_FAILED", "POSITION_CLOSED", "STOP_PLACED"}:
                events.append(
                    {
                        "ts": datetime.fromtimestamp(float(e.get("ts") or 0)).strftime("%m-%d %H:%M:%S"),
                        "event": e.get("event"),
                        "symbol": e.get("symbol"),
                        "side": e.get("side"),
                        "reason": str(e.get("reason") or "")[:120],
                    }
                )
    report["local_events_recent"] = {"n": len(events), "last_10": events[-10:]}

    # ---- 7) 对账结论 ----
    verdict: dict[str, Any] = {}
    ex_pos = report.get("exchange_open_positions")
    if isinstance(ex_pos, list) and ex_pos and ex_pos[0].get("state") == "UNKNOWN":
        verdict["position_state"] = "UNKNOWN — positionRisk 查询失败，禁止当作空仓"
    else:
        ex_syms = sorted(p["symbol"] for p in ex_pos or [])
        lp = report["local_state"]["exchange_positions"]
        local_syms = sorted(lp.keys()) if isinstance(lp, dict) else []
        mismatch = set(ex_syms) ^ set(local_syms)
        verdict["position_state"] = (
            f"exchange={ex_syms or 'FLAT'} local={local_syms or 'EMPTY'} mismatch={sorted(mismatch) or 'NONE'}"
        )
    if report.get("account", {}).get("state") == "UNKNOWN":
        verdict["account_state"] = "UNKNOWN — account 查询失败"
    else:
        verdict["account_state"] = "OK"
    oo = report.get("exchange_open_orders", {})
    if oo.get("unknown_symbols"):
        verdict["open_orders_state"] = f"PARTIAL_UNKNOWN ({len(oo['unknown_symbols'])} symbols)"
    else:
        verdict["open_orders_state"] = f"OK total={oo.get('total', 0)}"
    verdict["query_errors"] = errors or "NONE"
    report["verdict"] = verdict
    return report


def render_md(report: dict[str, Any]) -> str:
    lines = [
        "# 交易所权威对账报告（只读）",
        "",
        f"- 运行时间: {report['run_ts']}  模式: {report['mode']}  窗口: {report['hours']}h",
        "",
        "## 结论",
        "",
    ]
    for k, v in report["verdict"].items():
        lines.append(f"- **{k}**: `{v}`")
    lines += ["", "## 交易所账户", "", "```json", json.dumps(report.get("account"), ensure_ascii=False, indent=1), "```"]
    lines += ["", "## 交易所持仓 (positionRisk)", "", "```json", json.dumps(report.get("exchange_open_positions"), ensure_ascii=False, indent=1), "```"]
    lines += ["", "## 交易所挂单", "", "```json", json.dumps(report.get("exchange_open_orders"), ensure_ascii=False, indent=1), "```"]
    lines += ["", "## 资金流 (income)", "", "```json", json.dumps(report.get("income_since"), ensure_ascii=False, indent=1), "```"]
    lines += ["", "## 本地 state.json", "", "```json", json.dumps(report.get("local_state"), ensure_ascii=False, indent=1), "```"]
    lines += ["", "## 本地最近事件", "", "```json", json.dumps(report.get("local_events_recent"), ensure_ascii=False, indent=1), "```"]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=int, default=72)
    ap.add_argument("--out", type=str, default=str(ROOT / "state_live"))
    ap.add_argument("--symbols", type=str, default=DEFAULT_SYMBOLS)
    args = ap.parse_args()

    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    report = asyncio.run(run(args.hours, Path(args.out), symbols))

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    md_path = out_dir / f"recon_{stamp}.md"
    md_path.write_text(render_md(report), encoding="utf-8")
    (out_dir / f"recon_{stamp}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(render_md(report))
    print(f"\n[saved] {md_path}")


if __name__ == "__main__":
    main()
