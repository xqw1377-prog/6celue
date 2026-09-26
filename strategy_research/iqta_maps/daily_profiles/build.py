"""Daily 24-coin research profiles with real maps. Missing stays missing."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from collections import defaultdict

from strategy_research.iqta_maps.contracts import research_output_envelope
from strategy_research.iqta_maps.live_reads import load_agents, load_orthogonal
from strategy_research.iqta_maps.maps.compute import compute_universe_maps, maps_missing
from strategy_research.iqta_maps.profit_ledger.accounting import classify_income_type
from strategy_research.iqta_maps.profit_ledger.build import build_profit_ledger_snapshot
from strategy_research.iqta_maps.profit_ledger.sources import load_exchange_trade_book
from strategy_research.iqta_maps.replay.build import build_replay
from strategy_research.iqta_maps.universe import load_universe_registry

MAPS_NOT_COMPUTED = maps_missing("NOT_COMPUTED")


def _maps_status_rollup(profiles: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(profiles) or 1
    n_ok = n_partial = n_missing = 0
    for p in profiles:
        q = str((p.get("maps") or {}).get("quality") or "MISSING")
        if q == "OK":
            n_ok += 1
        elif q == "MISSING":
            n_missing += 1
        else:
            n_partial += 1
    if n_missing == len(profiles):
        label = "MISSING"
    elif n_ok == len(profiles):
        label = "OK"
    else:
        label = "PARTIAL"
    return {
        "label": label,
        "n_ok": n_ok,
        "n_partial": n_partial,
        "n_missing": n_missing,
        "n_total": len(profiles),
        "coverage_ratio": round((n_ok + n_partial) / n, 4),
        "note": "OK=研究日盘中量能已入库；PARTIAL=价格/β可用但 3m 量能滞后到午夜。",
    }


def _profit_paths(state_dir: Path, start_ms: int, end_ms: int) -> dict[str, list[dict[str, Any]]]:
    paths: dict[str, list[dict[str, Any]]] = defaultdict(list)
    cum: dict[str, float] = defaultdict(float)
    for row in load_exchange_trade_book(state_dir):
        ts = float(row.get("ts") or 0.0)
        ts_ms = int(ts * 1000) if ts < 1e12 else int(ts)
        if start_ms and ts_ms < start_ms:
            continue
        if end_ms and ts_ms > end_ms:
            continue
        if classify_income_type(str(row.get("income_type") or "")) != "STRATEGY":
            continue
        sym = str(row.get("symbol") or "").upper()
        if not sym:
            continue
        amt = float(row.get("realized") or row.get("amount") or 0.0)
        cum[sym] += amt
        paths[sym].append(
            {
                "t": ts_ms,
                "amount": amt,
                "cum": round(cum[sym], 8),
                "income_type": row.get("income_type"),
                "source": "state_live/exchange_trade_book.jsonl",
            }
        )
    return dict(paths)


def _breadth_vote(ortho: dict[str, Any], symbol: str) -> dict[str, Any]:
    breadth = ortho.get("breadth") if isinstance(ortho.get("breadth"), dict) else {}
    votes = breadth.get("votes") if isinstance(breadth.get("votes"), dict) else {}
    v = votes.get(symbol) if isinstance(votes.get(symbol), dict) else {}
    if not v:
        return {"status": "MISSING", "source": "orthogonal_state.json breadth.votes"}
    return {
        "status": "OK",
        "vote": v.get("vote"),
        "ret_4h": v.get("ret_4h"),
        "ret_8h": v.get("ret_8h"),
        "notional": v.get("notional"),
        "source": "orthogonal_state.json breadth.votes",
    }


def _observations(
    *,
    maps: dict[str, Any],
    live: dict[str, Any],
    profit: dict[str, Any],
    replay_row: dict[str, Any],
) -> list[dict[str, Any]]:
    obs: list[dict[str, Any]] = []
    res = maps.get("btc_resonance") if isinstance(maps.get("btc_resonance"), dict) else {}
    live_c = res.get("corr_live_2h")
    d7 = res.get("corr_7d")
    try:
        if live_c is not None and d7 is not None:
            lc, d7f = float(live_c), float(d7)
            if lc - d7f >= 0.15:
                obs.append({
                    "title": "盘中与 BTC 关联强于 7 日",
                    "detail": f"盘中 {lc:.2f} vs 7日 {d7f:.2f}",
                    "source": res.get("source"),
                })
            elif d7f - lc >= 0.15:
                obs.append({
                    "title": "盘中与 BTC 关联弱于 7 日",
                    "detail": f"盘中 {lc:.2f} vs 7日 {d7f:.2f}，不能当成独立趋势许可",
                    "source": res.get("source"),
                })
    except (TypeError, ValueError):
        pass
    cn = (maps.get("cn_change") or {}).get("value")
    yday = (maps.get("prev_day_change") or {}).get("value")
    try:
        if cn is not None and abs(float(cn)) >= 3:
            obs.append({
                "title": f"会话波动偏大 {float(cn):+.2f}%",
                "detail": "CN 午夜开盘 vs 现价。对照拦截/成交与仓位方向。",
                "source": (maps.get("cn_change") or {}).get("source"),
            })
        elif cn is not None and yday is not None and abs(float(cn) - float(yday)) >= 1.0:
            delta = float(cn) - float(yday)
            obs.append({
                "title": "今日会话弱于昨日完整日" if delta < 0 else "今日会话强于昨日完整日",
                "detail": f"CN {float(cn):+.2f}% vs 昨日完整日 {float(yday):+.2f}%（口径不同，只作对照）",
                "source": (maps.get("cn_change") or {}).get("source"),
            })
    except (TypeError, ValueError):
        pass
    h7 = (maps.get("horizon_7d") or {}).get("value")
    try:
        if h7 is not None and abs(float(h7)) >= 8:
            obs.append({
                "title": f"7日收盘波动 {float(h7):+.2f}%",
                "detail": (maps.get("horizon_7d") or {}).get("note") or "截至最近完整K线日",
                "source": (maps.get("horizon_7d") or {}).get("source"),
            })
    except (TypeError, ValueError):
        pass
    vol = (maps.get("volume_push") or {}).get("value")
    try:
        if vol is not None and float(vol) >= 1.8:
            obs.append({
                "title": f"相对量能偏高 {float(vol):.2f}x",
                "detail": (maps.get("volume_push") or {}).get("note") or "相对 20 日中位成交量",
                "source": (maps.get("volume_push") or {}).get("source"),
            })
    except (TypeError, ValueError):
        pass
    if replay_row.get("n_intent") and not replay_row.get("n_fill"):
        obs.append({
            "title": "有意图未见成交",
            "detail": f"intent={replay_row.get('n_intent')} blocked={replay_row.get('n_gate_blocked')} last={replay_row.get('last_gate_reason') or '—'}",
            "source": "execution_events.jsonl",
        })
    elif replay_row.get("n_gate_blocked") and replay_row.get("n_fill"):
        obs.append({
            "title": "多次拦截后仍有成交",
            "detail": f"blocked={replay_row.get('n_gate_blocked')} fill={replay_row.get('n_fill')}",
            "source": "execution_events.jsonl",
        })
    if live.get("position_open"):
        obs.append({
            "title": f"当前持仓 {live.get('position_side') or '—'}",
            "detail": f"快照未实现 {live.get('position_pnl')}（非期间路径）",
            "source": "state.json agents",
        })
    net = profit.get("period_realized_net_usd")
    try:
        if net is not None and float(net) <= -1.0:
            obs.append({
                "title": f"期间已实现净 {float(net):+.2f}",
                "detail": "交易所现金流归属，不是 trades.jsonl 主真值。",
                "source": "exchange_trade_book.jsonl STRATEGY",
            })
    except (TypeError, ValueError):
        pass
    return obs[:4]


def build_daily_profiles(
    *,
    state_dir: Path,
    account_scope: str = "live_demo",
    data_root: Path | None = None,
) -> dict[str, Any]:
    state_dir = Path(state_dir).expanduser().resolve()
    universe = load_universe_registry(state_dir=state_dir)
    ledger = build_profit_ledger_snapshot(state_dir=state_dir, account_scope=account_scope)
    win = ledger.get("window_ms") if isinstance(ledger.get("window_ms"), dict) else {}
    start_ms = int(win.get("start") or 0)
    end_ms = int(win.get("end") or 0)
    replay = build_replay(
        state_dir=state_dir,
        start_ms=start_ms,
        end_ms=end_ms,
        research_day=str(ledger.get("research_day") or ""),
        symbols=list(universe.members),
    )
    agents = load_agents(state_dir)
    maps_by_sym = compute_universe_maps(
        list(universe.members),
        start_ms=start_ms,
        end_ms=end_ms,
        state_dir=state_dir,
        data_root=data_root,
        agents=agents,
    ) if universe.members else {}

    by_sym = {str(r.get("symbol")): r for r in (ledger.get("symbols") or []) if isinstance(r, dict)}
    replay_by = replay.get("by_symbol") if isinstance(replay.get("by_symbol"), dict) else {}
    ortho = load_orthogonal(state_dir)
    profit_paths = _profit_paths(state_dir, start_ms, end_ms)
    profiles: list[dict[str, Any]] = []
    for sym in universe.members:
        row = by_sym.get(sym) or {}
        ag = agents.get(sym) or {}
        maps = maps_by_sym.get(sym) or maps_missing("symbol_not_computed")
        missing: list[str] = []
        if not (state_dir / "wallet_day_ledger.json").exists():
            missing.append("wallet_day_ledger")
        if not (state_dir / "exchange_trade_book.jsonl").exists():
            missing.append("exchange_trade_book")
        if not row:
            missing.append("symbol_not_in_ledger")
        missing.extend(maps.get("missing_reasons") or [])
        live_px = ag.get("price")
        try:
            live_px_f = float(live_px) if live_px is not None else None
        except (TypeError, ValueError):
            live_px_f = None
        replay_row = replay_by.get(sym) if isinstance(replay_by.get(sym), dict) else {}
        profiles.append(
            {
                "symbol": sym,
                "role": row.get("role") or universe.by_symbol.get(sym, {}).get("role"),
                "in_registry": True,
                "missing_reasons": missing,
                "live": {
                    "price": live_px_f,
                    "price_change_pct": ag.get("price_change_pct"),
                    "position_open": bool(ag.get("position_open")),
                    "position_side": ag.get("position_side"),
                    "position_pnl": ag.get("position_pnl"),
                    "source": "state.json agents",
                    "note": "price_change_pct 为交易所 24h 涨跌，不等于 CN 0:00 会话涨跌。",
                },
                "profit": {
                    "period_realized_gross_usd": row.get("period_realized_gross_usd"),
                    "commission_usd": row.get("commission_usd"),
                    "funding_usd": row.get("funding_usd"),
                    "period_realized_net_usd": row.get("period_realized_net_usd"),
                    "period_upnl_delta_usd": row.get("period_upnl_delta_usd"),
                    "period_total_usd": row.get("period_total_usd"),
                    "pnl_r": row.get("pnl_r"),
                    "contribution_profit_usd": row.get("contribution_profit_usd"),
                    "contribution_loss_usd": row.get("contribution_loss_usd"),
                    "quality": row.get("quality") or ("MISSING" if missing else "PARTIAL"),
                    "display_hint": row.get("display_hint"),
                    "path": profit_paths.get(sym) or [],
                    "path_source": "exchange_trade_book.jsonl STRATEGY cashflows（非 trades.jsonl）",
                },
                "breadth_vote": _breadth_vote(ortho, sym),
                "coverage": {
                    "has_wallet": (state_dir / "wallet_day_ledger.json").exists(),
                    "has_book": (state_dir / "exchange_trade_book.jsonl").exists(),
                    "has_local_trades": (state_dir / "trades.jsonl").exists(),
                    "kline_exists": bool((maps.get("kline") or {}).get("exists")),
                    "kline_max_ms": (maps.get("kline") or {}).get("max_ms"),
                    "valid_observations": len((maps.get("series") or {}).get("points") or []) or None,
                },
                "reconcile_status": row.get("reconcile_status") or "UNKNOWN",
                "replay_summary": {
                    "last_gate_reason": replay_row.get("last_gate_reason"),
                    "n_gate_blocked": replay_row.get("n_gate_blocked"),
                    "n_intent": replay_row.get("n_intent"),
                    "n_fill": replay_row.get("n_fill"),
                    "position_open": replay_row.get("position_open"),
                    "status": replay.get("status"),
                },
                "maps": maps,
                "observations": _observations(maps=maps, live={
                    "price": live_px_f,
                    "position_open": bool(ag.get("position_open")),
                    "position_side": ag.get("position_side"),
                    "position_pnl": ag.get("position_pnl"),
                }, profit=row, replay_row=replay_row),
                "notes": row.get("notes") or [],
            }
        )

    maps_status = _maps_status_rollup(profiles)
    acc = replay.get("account") if isinstance(replay.get("account"), dict) else {}
    market = {
        "name": "研究池市场画像",
        "n_registry": universe.n_members,
        "n_profiles": len(profiles),
        "maps_status": maps_status,
        "account_replay": {
            "n_gate_blocked_long": acc.get("n_gate_blocked_long"),
            "n_gate_blocked_short": acc.get("n_gate_blocked_short"),
            "n_long_intent": acc.get("n_long_intent"),
            "n_short_intent": acc.get("n_short_intent"),
            "n_order_filled": acc.get("n_order_filled"),
            "status": replay.get("status"),
            "missing_reason": replay.get("missing_reason"),
        },
    }

    payload = research_output_envelope(
        schema="daily_symbol_profiles_v1",
        research_day=ledger.get("research_day"),
        window_ms=ledger.get("window_ms"),
        generated_at_utc=datetime.now(timezone.utc).isoformat(),
        universe_version=universe.universe_version,
        universe_size=universe.n_members,
        net_complete=ledger.get("net_complete"),
        net_complete_label=ledger.get("net_complete_label"),
        coverage=ledger.get("coverage"),
        account_reconcile=ledger.get("account_reconcile"),
        profit_ledger_run_id=ledger.get("run_id"),
        profit_ledger_hash=ledger.get("input_hash"),
        replay_hash=replay.get("input_hash"),
        market_profile=market,
        profiles=profiles,
        maps_status=maps_status,
        grants_entry_permission=False,
    )
    raw = json.dumps({k: v for k, v in payload.items() if k not in ("input_hash", "profiles")}, sort_keys=True, default=str)
    payload["input_hash"] = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return payload
