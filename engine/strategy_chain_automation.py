"""策略链三大自动化任务的共享工具：币种范围、状态读取、latest 产物、Hermes 调用、指纹富化。"""
from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

RUN24_COINS = [
    "BTC", "ETH", "SOL", "BNB", "DOGE", "XRP",
    "ADA", "LINK", "LTC", "AVAX", "TAO", "AAVE",
    "WLD", "NEAR", "SUI", "BCH", "OP", "FET",
    "XMR", "ENA", "HYPE", "RENDER", "TIA", "ORDI",
]


def truthy_env(name: str, default: str = "") -> bool:
    return str(os.environ.get(name, default) or "").strip().lower() in {"1", "true", "yes", "y", "on"}


def get_state_dir() -> Path:
    raw = str(os.environ.get("V5_STATE_DIR") or os.environ.get("STATE_DIR") or "").strip()
    return Path(raw) if raw else (ROOT / "state_live")


def read_json(path: Path) -> dict[str, Any]:
    from engine.json_io import load_json_dict

    return load_json_dict(path)


def write_json(path: Path, payload: Any) -> None:
    from engine.json_io import dump_json

    dump_json(path, payload)


def write_latest(output_dir: Path, payload: dict[str, Any]) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    latest = output_dir / "latest.json"
    write_json(latest, payload)
    ts = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
    stamped = output_dir / f"run_{ts}.json"
    write_json(stamped, payload)
    return latest


def utc_iso() -> str:
    return datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def coin_to_symbol(coin: str) -> str:
    c = str(coin or "").upper().strip()
    if c.endswith("USDT"):
        return c
    return f"{c}USDT"


def symbol_to_coin(symbol: str) -> str:
    s = str(symbol or "").upper().strip()
    return s[:-4] if s.endswith("USDT") else s


def run24_symbols() -> list[str]:
    syms = [coin_to_symbol(c) for c in RUN24_COINS if c and c != "BTC"]
    syms.append("BTCUSDT")
    return syms


def resolve_scope_coins(scope: str, *, state_dir: Path | None = None) -> tuple[list[str], str]:
    """scope: run24 | chain。返回 (COIN 列表, 来源说明)。"""
    sc = str(scope or "run24").strip().lower()
    sd = state_dir or get_state_dir()
    if sc in {"chain", "trade", "live", "allow"}:
        run_env = read_json(sd / "run_env.json")
        syms = [str(s).upper().strip() for s in (run_env.get("symbols") or []) if s]
        syms = [s for s in syms if s.endswith("USDT")]
        if syms:
            coins = sorted({symbol_to_coin(s) for s in syms if symbol_to_coin(s)})
            return coins, "run_env.symbols"
        allow = read_json(sd / "open_allow_symbols.json")
        items = allow.get("symbols") if isinstance(allow.get("symbols"), list) else allow.get("items")
        if isinstance(items, list) and items:
            syms2 = [str(x).upper().strip() for x in items if x]
            coins = sorted({symbol_to_coin(s) for s in syms2 if symbol_to_coin(s)})
            if coins:
                return coins, "open_allow_symbols"
        state = read_json(sd / "state.json")
        agents = state.get("agents") if isinstance(state.get("agents"), dict) else {}
        coins3 = sorted({symbol_to_coin(k) for k in agents.keys() if symbol_to_coin(k)})
        if coins3:
            return coins3, "state.agents"
        return [c for c in RUN24_COINS], "fallback_run24"
    return list(RUN24_COINS), "run24_pool"


def is_live_trading_active(state_dir: Path | None = None) -> bool:
    sd = state_dir or get_state_dir()
    try:
        run_env = read_json(sd / "run_env.json")
        live = str(run_env.get("LIVE_TRADING", "") or "").strip().lower() in {"1", "true", "yes", "y", "on"}
        if not live:
            return False
        state = read_json(sd / "state.json")
        last_update = float(state.get("last_update") or 0.0)
        if last_update <= 0:
            return False
        return (time.time() - last_update) <= 120.0
    except Exception:
        return False


def local_day_window_ts(*, tz_offset_hours: float | None = None) -> tuple[float, float, str]:
    if tz_offset_hours is None:
        try:
            tz_offset_hours = float(os.environ.get("V5_DASHBOARD_TZ_OFFSET_HOURS", "8") or 8)
        except Exception:
            tz_offset_hours = 8.0
    now_utc = datetime.now(tz=timezone.utc)
    local = now_utc.timestamp() + tz_offset_hours * 3600.0
    day_start_local = int(local // 86400) * 86400
    day_end_local = day_start_local + 86400
    start_ts = day_start_local - tz_offset_hours * 3600.0
    end_ts = day_end_local - tz_offset_hours * 3600.0
    day_key = datetime.fromtimestamp(start_ts + tz_offset_hours * 3600.0, tz=timezone.utc).strftime("%Y-%m-%d")
    return start_ts, end_ts, day_key


def _trade_closed_ts(t: dict[str, Any]) -> float:
    ts = float(t.get("closed_at") or t.get("close_fill_ts") or t.get("ts") or t.get("exit_ts") or 0.0)
    if ts > 1e11:
        ts /= 1000.0
    return ts


def collect_trades_in_window(state_dir: Path, start_ts: float, end_ts: float) -> list[dict[str, Any]]:
    """Collect closed trades from state.json and trades.jsonl (state.trades is often empty)."""
    seen: set[str] = set()
    out: list[dict[str, Any]] = []

    def _add(t: dict[str, Any]) -> None:
        closed_at = _trade_closed_ts(t)
        if closed_at <= 0 or not (start_ts <= closed_at < end_ts):
            return
        key = str(
            t.get("position_lifecycle_id")
            or t.get("close_client_order_id")
            or t.get("order_id")
            or f"{t.get('symbol')}|{closed_at}|{t.get('pnl_usd')}"
        )
        if key in seen:
            return
        seen.add(key)
        row = dict(t)
        row["closed_at"] = closed_at
        out.append(row)

    state = read_json(state_dir / "state.json")
    for t in state.get("trades") if isinstance(state.get("trades"), list) else []:
        if isinstance(t, dict):
            _add(t)

    jsonl = Path(state_dir) / "trades.jsonl"
    if jsonl.exists():
        try:
            with jsonl.open("r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    if isinstance(obj, dict):
                        _add(obj)
        except Exception:
            pass
    out.sort(key=lambda x: float(x.get("closed_at") or 0.0))
    return out


def summarize_trades_by_symbol(trades: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    by_sym: dict[str, dict[str, Any]] = {}
    for t in trades:
        sym = str(t.get("symbol") or "").upper().strip()
        if not sym:
            continue
        pnl = float(t.get("pnl_usd") or 0.0)
        bucket = by_sym.setdefault(
            sym,
            {
                "symbol": sym,
                "coin": symbol_to_coin(sym),
                "trade_count": 0,
                "win_count": 0,
                "loss_count": 0,
                "total_pnl_usd": 0.0,
                "trades": [],
            },
        )
        bucket["trade_count"] += 1
        bucket["total_pnl_usd"] += pnl
        if pnl >= 0:
            bucket["win_count"] += 1
        else:
            bucket["loss_count"] += 1
        bucket["trades"].append(
            {
                "signal_type": str(t.get("signal_type") or ""),
                "side": str(t.get("side") or ""),
                "pnl_usd": round(pnl, 4),
                "outcome": str(t.get("outcome") or ""),
                "closed_at": float(t.get("closed_at") or 0.0),
            }
        )
    return by_sym


def read_jsonl_tail(path: Path, *, limit: int = 500) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for line in reversed(lines[-max(limit * 3, limit) :]):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                out.append(obj)
        except Exception:
            continue
        if len(out) >= limit:
            break
    out.reverse()
    return out


def audit_rows_for_coin(state_dir: Path, coin: str, *, day_start_ts: float) -> dict[str, Any]:
    coin_u = str(coin or "").upper().strip()
    audit_dir = state_dir / "hermes_audit"
    entry = [x for x in read_jsonl_tail(audit_dir / "entry_audit.jsonl", limit=2000)
             if str(x.get("coin") or "").upper() == coin_u and float(x.get("ts") or 0) >= day_start_ts]
    sl = [x for x in read_jsonl_tail(audit_dir / "stoploss_audit.jsonl", limit=2000)
          if str(x.get("coin") or "").upper() == coin_u and float(x.get("ts") or 0) >= day_start_ts]
    tp = [x for x in read_jsonl_tail(audit_dir / "takeprofit_audit.jsonl", limit=2000)
          if str(x.get("coin") or "").upper() == coin_u and float(x.get("ts") or 0) >= day_start_ts]
    return {"entry": entry[-12:], "stoploss": sl[-12:], "takeprofit": tp[-12:]}


def agent_snapshot_for_symbol(state_dir: Path, symbol: str) -> dict[str, Any]:
    state = read_json(state_dir / "state.json")
    agents = state.get("agents") if isinstance(state.get("agents"), dict) else {}
    snap = agents.get(symbol.upper()) if isinstance(agents.get(symbol.upper()), dict) else {}
    if not snap:
        return {}
    v5 = snap.get("v5_state") if isinstance(snap.get("v5_state"), dict) else {}
    return {
        "omega": float(snap.get("omega") or 0.0),
        "last_reject_reason": str(snap.get("last_reject_reason") or ""),
        "consecutive_sl": int(snap.get("consecutive_sl") or 0),
        "position_open": bool(snap.get("position_open")),
        "position_side": str(snap.get("position_side") or ""),
        "total_trades": int(snap.get("total_trades") or 0),
        "winning_trades": int(snap.get("winning_trades") or 0),
        "v5_regime": str(v5.get("regime") or v5.get("last_regime") or ""),
    }


def hermes_analyze(*, system: str, user: str, use_llm: bool) -> dict[str, Any]:
    if not use_llm:
        return {"ok": False, "text": "", "reason": "llm_disabled"}
    try:
        from engine.hermes_auditor import hermes_chat_completion
        res = hermes_chat_completion(system_prompt=system, user_prompt=user)
        if isinstance(res, dict):
            text = str(res.get("content") or res.get("text") or "").strip()
            if text and res.get("ok") is not False:
                return {"ok": True, "text": text, "model": str(res.get("model_used") or "")}
            err = str(res.get("error") or res.get("reason") or "empty_response")
            return {"ok": False, "text": "", "reason": err}
        return {"ok": False, "text": "", "reason": "unexpected_response_type"}
    except Exception as e:
        return {"ok": False, "text": "", "reason": str(e)}


def sync_strategy_paths_from_summary(
    summary_path: Path,
    *,
    state_dir: Path | None = None,
    force: bool = False,
    name: str = "coin_optimize_30d_sync",
    blocked_coins: dict[str, str] | None = None,
) -> dict[str, Any]:
    """从 optimize summary.json 一键同步 strategy_paths.json。"""
    sd = state_dir or get_state_dir()
    if is_live_trading_active(sd) and (not force) and (not truthy_env("V5_ALLOW_LIVE_STATE_WRITE")):
        return {"ok": False, "reason": "live_trading_active", "written": 0}

    summary = read_json(summary_path)
    by_coin = summary.get("by_coin") if isinstance(summary.get("by_coin"), dict) else {}
    paths: dict[str, str] = {}
    gated_skipped: list[dict[str, Any]] = []
    try:
        from engine.strategy_chain_gate import screen_candidate as _screen_candidate
    except Exception:
        _screen_candidate = None
    blocked_map = {str(k).upper(): str(v) for k, v in (blocked_coins or {}).items() if str(k).strip()}
    for coin, row in by_coin.items():
        if not isinstance(row, dict):
            continue
        best = row.get("best") if isinstance(row.get("best"), dict) else {}
        if best.get("ok") is not True:
            continue
        coin_u = str(coin).upper()
        if coin_u in blocked_map:
            gated_skipped.append({"coin": coin_u, "reason": blocked_map[coin_u], "reject": ["GuardrailsBlocked"]})
            continue
        cand = str(row.get("candidate_path") or "").strip().replace("\\", "/")
        if not cand:
            gated_skipped.append({"coin": str(coin).upper(), "reason": "missing_candidate_path"})
            continue
        if _screen_candidate is not None:
            base = row.get("base") if isinstance(row.get("base"), dict) else {}
            m = best.get("metrics") if isinstance(best.get("metrics"), dict) else {}
            original_metrics = {
                "pf": float(base.get("pf", 0.0) or 0.0),
                "wr_pct": float(base.get("wr_pct", 0.0) or 0.0),
                "cl": int(base.get("max_cl", 99) or 99),
                "dd_pct": float(base.get("dd_pct", 0.0) or 0.0),
                "ann_pct": float(base.get("ann_pct", 0.0) or 0.0),
                "rdd": float(base.get("r_dd", 0.0) or 0.0),
                "trade_count": int(base.get("n_trades", 0) or 0),
            }
            metrics = {
                "pf": float(m.get("pf", 0.0) or 0.0),
                "wr_pct": float(m.get("wr_pct", 0.0) or 0.0),
                "cl": int(m.get("max_cl", 99) or 99),
                "dd_pct": float(m.get("dd_pct", 0.0) or 0.0),
                "ann_pct": float(m.get("ann_pct", 0.0) or 0.0),
                "rdd": float(m.get("r_dd", 0.0) or 0.0),
                "trade_count": int(m.get("n_trades", m.get("trade_count", 0)) or 0),
            }
            cr = _screen_candidate(str(coin), metrics, original_metrics=original_metrics, candidate_path=cand)
            if str(cr.suggested_action) != "allow":
                gated_skipped.append(
                    {
                        "coin": str(coin).upper(),
                        "reason": str(cr.action_reason or "")[:220],
                        "reject": list(cr.reject_reasons)[:6],
                    }
                )
                continue
        paths[coin_to_symbol(coin)] = cand

    if not paths:
        return {"ok": False, "reason": "no_passed_candidates", "written": 0, "gated_skipped": gated_skipped}

    existing = read_json(sd / "strategy_paths.json")
    merged = dict(existing.get("paths") if isinstance(existing.get("paths"), dict) else existing)
    merged.update(paths)
    payload = {
        "updated_at_utc": utc_iso(),
        "name": name,
        "writer": {"tool": "engine.strategy_chain_automation.sync_strategy_paths_from_summary"},
        "paths": {k: merged[k] for k in sorted(merged.keys())},
        "synced_from": str(summary_path),
        "synced_count": len(paths),
        "gated_skipped": gated_skipped,
    }
    write_json(sd / "strategy_paths.json", payload)
    governance: dict[str, Any] = {}
    try:
        from engine.governance import update_governance_after_sync

        governance = update_governance_after_sync(
            state_dir=sd,
            summary_path=summary_path,
            synced_paths=paths,
            sync_name=name,
            gated_skipped=gated_skipped,
            blocked_coins=blocked_map,
        )
    except Exception as e:
        governance = {"ok": False, "error": str(e)}
    return {
        "ok": True,
        "written": len(paths),
        "paths": paths,
        "strategy_paths": str(sd / "strategy_paths.json"),
        "gated_skipped": gated_skipped,
        "governance": governance,
    }


def sync_symbol_policy_to_state(
    policy_path: Path,
    *,
    state_dir: Path | None = None,
    force: bool = False,
    name: str = "alpha_density_policy_sync",
) -> dict[str, Any]:
    """同步 Alpha Density 的 symbol_policy 到 state_live。"""
    sd = state_dir or get_state_dir()
    if is_live_trading_active(sd) and (not force) and (not truthy_env("V5_ALLOW_LIVE_STATE_WRITE")):
        return {"ok": False, "reason": "live_trading_active", "written": 0}

    payload = read_json(policy_path)
    symbols_map = payload.get("symbols") if isinstance(payload.get("symbols"), dict) else {}
    if not symbols_map and isinstance(payload.get("symbol_policy"), dict):
        nested = payload.get("symbol_policy")
        symbols_map = nested.get("symbols") if isinstance(nested.get("symbols"), dict) else {}
        if not payload.get("generated_at_utc"):
            payload["generated_at_utc"] = nested.get("generated_at_utc")
    if not symbols_map:
        return {"ok": False, "reason": "no_symbol_policy", "written": 0}

    normalized: dict[str, dict[str, Any]] = {}
    allow_symbols: list[str] = []
    blocked: list[dict[str, Any]] = []
    for symbol, row in sorted(symbols_map.items(), key=lambda item: item[0]):
        if not isinstance(row, dict):
            continue
        sym_u = str(symbol or "").upper().strip()
        if not sym_u:
            continue
        action = str(row.get("action") or "").upper()
        mode_v31 = str(row.get("mode_v31") or row.get("mode") or "").upper()
        if mode_v31:
            trading_enabled = mode_v31 != "OBSERVE"
        else:
            trading_enabled = bool(row.get("trading_enabled", action != "DISABLE"))
        item = {
            "symbol": sym_u,
            "action": action,
            "mode_v31": mode_v31 or action,
            "trading_enabled": trading_enabled,
            "leverage_mult": float(row.get("leverage_mult", 0.0) or 0.0),
            "reason_codes": list(row.get("reason_codes") or []),
            "metrics": row.get("metrics") if isinstance(row.get("metrics"), dict) else {},
        }
        normalized[sym_u] = item
        if trading_enabled:
            allow_symbols.append(sym_u)
        else:
            blocked.append({"symbol": sym_u, "reason_codes": item["reason_codes"]})

    symbol_policy_payload = {
        "generated_at_utc": payload.get("generated_at_utc") or utc_iso(),
        "name": name,
        "writer": {"tool": "engine.strategy_chain_automation.sync_symbol_policy_to_state"},
        "scope": payload.get("scope") or "alpha_density_engine_v1",
        "source": str(policy_path),
        "summary": payload.get("summary") if isinstance(payload.get("summary"), dict) else {},
        "thresholds": payload.get("thresholds") if isinstance(payload.get("thresholds"), dict) else {},
        "symbols": normalized,
    }
    open_allow_payload = {
        "baseline": name,
        "generated_at_utc": payload.get("generated_at_utc") or utc_iso(),
        "rules": {
            "mode": "alpha_density_symbol_policy",
            "source_policy": str(policy_path),
            "enabled_count": len(allow_symbols),
            "disabled_count": len(blocked),
        },
        "symbols": allow_symbols,
        "blocked": blocked,
    }
    write_json(sd / "symbol_policy.json", symbol_policy_payload)
    write_json(sd / "open_allow_symbols.json", open_allow_payload)
    return {
        "ok": True,
        "written": len(normalized),
        "enabled_symbols": allow_symbols,
        "blocked": blocked,
        "symbol_policy": str(sd / "symbol_policy.json"),
        "open_allow_symbols": str(sd / "open_allow_symbols.json"),
    }


# ─── 策略链统一输出规范：指纹富化 ─────────────────────────────────


def compute_run_fingerprint(run_env: dict[str, Any]) -> str:
    """计算策略链运行的参数指纹，用于可复现性追踪。

    对 15 个关键参数做 SHA256 摘要，输出前 16 位 hex。
    """
    relevant_keys = [
        "symbols", "BTC_MASTER_READY_BARS", "V5_DAILY_ALLOWLIST_TOP_N",
        "V5_LIVE_VOL_MAX_FLOOR", "V5_LIVE_VOL_MAX_CAP",
        "V5_MAX_CONCURRENT_POSITIONS", "V5_GRM_TOTAL_SLOTS",
        "OPEN_ALLOW_TIERS", "V5_TREND_CAPTURE_ENABLE",
        "V5_HERMES_STOPLOSS_ENABLE", "V5_HERMES_TAKEPROFIT_ENABLE",
        "V5_PROFIT_MAX_DRAWDOWN_PCT", "MAX_NOTIONAL_USD_PER_TRADE",
        "LIVE_TRADING", "V5_ALLOW_PROXY",
    ]
    relevant = {}
    for k in relevant_keys:
        v = run_env.get(k)
        if v is not None:
            relevant[k] = v
    raw = json.dumps(relevant, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def build_run_env_fingerprint(state_dir: Path | None = None) -> dict[str, Any]:
    """构建运行环境指纹，写入 latest.json 用于可复现性追踪。"""
    sd = state_dir or get_state_dir()
    run_env = read_json(sd / "run_env.json")
    param_hash = compute_run_fingerprint(run_env)
    return {
        "param_hash": param_hash,
        "symbols": [str(s).upper().strip() for s in (run_env.get("symbols") or []) if s],
        "data_window": "30d",
        "data_source": "exchange_rest",
        "generated_at_utc": utc_iso(),
    }


def enrich_latest_with_fingerprint(
    latest: dict[str, Any],
    *,
    state_dir: Path | None = None,
    gate_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """为 latest.json 产物添加可复现指纹和 gate 信息。

    Args:
        latest: 原始 latest.json payload
        state_dir: 状态目录
        gate_summary: 可选的 gate 摘要（如已生成 daily_universe.json）

    Returns:
        富化后的 payload（直接修改传入的 dict）
    """
    sd = state_dir or get_state_dir()
    fingerprint = build_run_env_fingerprint(state_dir=sd)

    # 如果未传入 gate_summary，尝试从 daily_universe.json 读取
    if gate_summary is None:
        universe = read_json(sd / "daily_universe.json")
        gate_summary = universe.get("summary", {}) if isinstance(universe.get("summary"), dict) else {}

    latest["run_env"] = {
        **fingerprint,
        "generated_at_utc": utc_iso(),
    }
    latest["gate"] = {
        "daily_universe_path": str(sd / "daily_universe.json"),
        "active": gate_summary.get("active", 0),
        "blocked": gate_summary.get("blocked", 0),
        "wait": gate_summary.get("wait", 0),
        "total": gate_summary.get("total", 0),
    }
    return latest
