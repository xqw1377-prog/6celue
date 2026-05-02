#!/usr/bin/env python3
"""Generate per-coin parity fix tickets from live state.

Output is a JSON worklist prioritized by exchange trade count and risk stage.
"""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
STATE_PATH = ROOT / "state_live" / "state.json"
EX_TYPES = {"V5_HIST_SYNC", "V5_SYNC_TRADE_MATCH", "V5_SYNC_ORDER_MATCH"}


def _load_state() -> dict[str, Any]:
    if not STATE_PATH.exists():
        raise FileNotFoundError(f"state file not found: {STATE_PATH}")
    return json.loads(STATE_PATH.read_text(encoding="utf-8"))


def _norm_side(x: str) -> str:
    s = str(x or "").upper().strip()
    if s in {"BUY", "LONG"}:
        return "LONG"
    if s in {"SELL", "SHORT"}:
        return "SHORT"
    return s


def _trade_key(t: dict[str, Any]) -> str:
    k = str(t.get("position_lifecycle_id") or "").strip()
    if k:
        return k
    k = str(t.get("open_client_order_id") or "").strip()
    if k:
        return k
    return ""


def _safe_f(v: Any) -> float:
    try:
        return float(v or 0.0)
    except Exception:
        return 0.0


def main() -> None:
    p = argparse.ArgumentParser(description="Generate parity fix tickets by coin")
    p.add_argument("--hours", type=float, default=24.0)
    p.add_argument("--out", type=str, default="")
    args = p.parse_args()

    state = _load_state()
    now = time.time()
    w0 = now - float(args.hours) * 3600.0
    w1 = now

    # Build valid strategy trade lookup by lifecycle key.
    strategy_by_key: dict[str, dict[str, Any]] = {}
    for t in state.get("trades") or []:
        closed_at = _safe_f(t.get("closed_at"))
        if not (w0 <= closed_at < w1):
            continue
        st = str(t.get("signal_type") or "").upper().strip()
        if st in EX_TYPES:
            continue
        if bool(t.get("invalid_for_parity", False)):
            continue
        k = _trade_key(t)
        if k:
            strategy_by_key[k] = t

    by_coin: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "exchange_trades": 0,
            "linked_trades": 0,
            "strict_4d_trades": 0,
            "unlinked_trades": 0,
            "missing_fields": Counter(),
            "mismatch_counts": {"entry_ts": 0, "side": 0, "exit_ts": 0, "outcome": 0},
            "example_keys": [],
        }
    )

    ts_tol = 120.0
    for t in state.get("trades") or []:
        closed_at = _safe_f(t.get("closed_at"))
        if not (w0 <= closed_at < w1):
            continue
        st = str(t.get("signal_type") or "").upper().strip()
        if st not in EX_TYPES:
            continue
        sym = str(t.get("symbol") or "").upper().strip()
        coin = sym[:-4] if sym.endswith("USDT") else sym
        row = by_coin[coin]
        row["exchange_trades"] += 1

        # Missing field scan on exchange-truth trade
        if not str(t.get("signal_id") or "").strip():
            row["missing_fields"]["signal_id"] += 1
        if not str(t.get("position_lifecycle_id") or "").strip():
            row["missing_fields"]["position_lifecycle_id"] += 1
        if not str(t.get("open_client_order_id") or "").strip():
            row["missing_fields"]["open_client_order_id"] += 1
        if not str(t.get("close_client_order_id") or "").strip():
            row["missing_fields"]["close_client_order_id"] += 1
        if _safe_f(t.get("open_fill_ts")) <= 0 or _safe_f(t.get("open_fill_price")) <= 0 or _safe_f(t.get("open_fill_qty")) <= 0:
            row["missing_fields"]["open_fill"] += 1
        if _safe_f(t.get("close_fill_ts")) <= 0 or _safe_f(t.get("close_fill_price")) <= 0 or _safe_f(t.get("close_fill_qty")) <= 0:
            row["missing_fields"]["close_fill"] += 1

        k = _trade_key(t)
        if not k:
            row["unlinked_trades"] += 1
            continue
        row["linked_trades"] += 1
        if len(row["example_keys"]) < 5:
            row["example_keys"].append(k)

        st_t = strategy_by_key.get(k)
        if not st_t:
            row["mismatch_counts"]["side"] += 1
            continue
        ex_entry = _safe_f(t.get("open_fill_ts") or t.get("opened_at"))
        st_entry = _safe_f(st_t.get("open_fill_ts") or st_t.get("opened_at"))
        ex_exit = _safe_f(t.get("close_fill_ts") or t.get("closed_at"))
        st_exit = _safe_f(st_t.get("close_fill_ts") or st_t.get("closed_at"))
        ex_side = _norm_side(t.get("side"))
        st_side = _norm_side(st_t.get("side"))
        ex_out = str(t.get("outcome") or "").lower().strip()
        st_out = str(st_t.get("outcome") or "").lower().strip()

        entry_ok = ex_entry > 0 and st_entry > 0 and abs(ex_entry - st_entry) <= ts_tol
        side_ok = ex_side in {"LONG", "SHORT"} and ex_side == st_side
        exit_ok = ex_exit > 0 and st_exit > 0 and abs(ex_exit - st_exit) <= ts_tol
        outcome_ok = bool(ex_out) and ex_out == st_out
        if entry_ok and side_ok and exit_ok and outcome_ok:
            row["strict_4d_trades"] += 1
        else:
            if not entry_ok:
                row["mismatch_counts"]["entry_ts"] += 1
            if not side_ok:
                row["mismatch_counts"]["side"] += 1
            if not exit_ok:
                row["mismatch_counts"]["exit_ts"] += 1
            if not outcome_ok:
                row["mismatch_counts"]["outcome"] += 1

    tickets: list[dict[str, Any]] = []
    for coin, row in by_coin.items():
        ex_n = int(row["exchange_trades"])
        linked_n = int(row["linked_trades"])
        strict_n = int(row["strict_4d_trades"])
        unlinked_n = int(row["unlinked_trades"])
        strict_rate = round((strict_n / linked_n * 100.0) if linked_n > 0 else 0.0, 2)

        stage = "ok"
        if unlinked_n > 0:
            stage = "order_link"
        elif row["mismatch_counts"]["side"] > 0:
            stage = "gate/order_side"
        elif row["mismatch_counts"]["entry_ts"] > 0:
            stage = "signal/entry_timing"
        elif row["mismatch_counts"]["exit_ts"] > 0 or row["mismatch_counts"]["outcome"] > 0:
            stage = "close/fill_outcome"

        priority = "P2"
        if ex_n >= 8 or unlinked_n >= 4:
            priority = "P0"
        elif ex_n >= 4 or unlinked_n >= 2:
            priority = "P1"

        actions = []
        if stage == "order_link":
            actions.extend(
                [
                    "在开仓成功路径强制写 open_client_order_id 与 position_lifecycle_id",
                    "在平仓成功路径强制写 close_client_order_id 与 close_fill_*",
                    "补账/同步路径禁止空 open_client_order_id，必要时用 close coid 回填并标注来源",
                ]
            )
        elif stage == "gate/order_side":
            actions.extend(
                [
                    "对齐 live/replay 的 gate 判定函数，重点检查 BTC_MASTER 与 DuplicateOpen 路径",
                    "输出 gate 决策事件日志（含 reason）并纳入回放比对",
                ]
            )
        elif stage == "signal/entry_timing":
            actions.extend(
                [
                    "检查信号确认 bar 与入场时刻计算（confirm_bars/entry_ts）",
                    "校验 websocket 重连后首根可交易 bar 的时序对齐",
                ]
            )
        elif stage == "close/fill_outcome":
            actions.extend(
                [
                    "统一 close_fill_ts/fill_price 来源，避免 close 端回填延迟",
                    "对齐 outcome 映射规则（tp/sl）与手续费/滑点口径",
                ]
            )

        tickets.append(
            {
                "coin": coin,
                "priority": priority,
                "first_divergence_stage": stage,
                "exchange_trades": ex_n,
                "linked_trades": linked_n,
                "strict_4d_trades": strict_n,
                "unlinked_trades": unlinked_n,
                "strict_4d_rate_pct": strict_rate,
                "top_missing_fields": row["missing_fields"].most_common(6),
                "mismatch_counts": row["mismatch_counts"],
                "example_lifecycle_keys": row["example_keys"],
                "suggested_actions": actions,
            }
        )

    tickets.sort(key=lambda x: (x["priority"], -x["exchange_trades"], -x["unlinked_trades"]))
    p0 = sum(1 for t in tickets if t["priority"] == "P0")
    p1 = sum(1 for t in tickets if t["priority"] == "P1")
    p2 = sum(1 for t in tickets if t["priority"] == "P2")

    report = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "window_hours": float(args.hours),
        "window_start_utc": datetime.fromtimestamp(w0, tz=timezone.utc).isoformat(),
        "window_end_utc": datetime.fromtimestamp(w1, tz=timezone.utc).isoformat(),
        "summary": {
            "coins": len(tickets),
            "p0": p0,
            "p1": p1,
            "p2": p2,
        },
        "tickets": tickets,
    }

    out_path = Path(str(args.out).strip() or "")
    if not str(out_path):
        stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
        out_path = ROOT / "docs" / "baselines" / "parity_daily" / f"fix_tickets_{stamp}.json"
    if not out_path.is_absolute():
        out_path = ROOT / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path}")
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
