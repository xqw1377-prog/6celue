from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def _utc_iso() -> str:
    return datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_json(path: Path) -> dict[str, Any]:
    from engine.json_io import load_json_dict

    return load_json_dict(path)


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
        if x != x:
            return default
        return x
    except Exception:
        return default


def _write_json(path: Path, payload: Any) -> None:
    from engine.json_io import dump_json

    dump_json(path, payload)


def _symbol_to_coin(symbol: str) -> str:
    s = str(symbol or "").upper().strip()
    return s[:-4] if s.endswith("USDT") else s


def _read_last_jsonl(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            end = f.tell()
            block = bytearray()
            pos = end
            while pos > 0:
                step = min(4096, pos)
                pos -= step
                f.seek(pos)
                chunk = f.read(step)
                block[:0] = chunk
                lines = block.splitlines()
                while lines:
                    line = lines.pop()
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line.decode("utf-8", errors="ignore"))
                        return obj if isinstance(obj, dict) else {}
                    except Exception:
                        continue
            return {}
    except Exception:
        return {}


def _extract_btc_regime_from_state_file(state_path: Path) -> str:
    """从 state.json 提取 BTC regime，使用 JSON 解析替代正则。"""
    if not state_path.exists():
        return ""
    data = _read_json(state_path)
    if not data:
        return ""
    # 尝试从 agents.BTCUSDT.shadow_dc_v1.regime 提取
    agents = data.get("agents") or {}
    btc_state = agents.get("BTCUSDT") or {}
    shadow_dc = btc_state.get("shadow_dc_v1") or {}
    regime = str(shadow_dc.get("regime") or "").upper().strip()
    if regime in {"TREND", "RANGE", "PANIC", "EUPHORIA"}:
        return regime
    # 回退：直接找顶层 regime 字段
    regime2 = str(data.get("regime") or "").upper().strip()
    if regime2 in {"TREND", "RANGE", "PANIC", "EUPHORIA"}:
        return regime2
    return ""


def _extract_btc_omega_from_state_file(state_path: Path) -> float:
    """从 state.json 提取 BTC omega，使用 JSON 解析替代正则。"""
    if not state_path.exists():
        return 0.0
    data = _read_json(state_path)
    if not data:
        return 0.0
    # 尝试从 agents.BTCUSDT 提取 omega
    agents = data.get("agents") or {}
    btc_state = agents.get("BTCUSDT") or {}
    omega = _safe_float(btc_state.get("omega"))
    if omega > 0:
        return omega
    # 回退：直接找顶层 omega 字段
    return _safe_float(data.get("omega"))


def write_market_regime_snapshot(*, state_dir: Path) -> dict[str, Any]:
    state_path = state_dir / "state.json"
    regime_from_state = _extract_btc_regime_from_state_file(state_path)
    omega_btc = _extract_btc_omega_from_state_file(state_path)
    source_path = str(state_path.resolve())
    reasons: list[str] = []
    confidence = 0.55
    assessment: dict[str, Any] = {
        "ref_symbol": "BTCUSDT",
        "inputs_hash": "",
        "regime_score": 0.0,
        "rv_ratio": 0.0,
        "omega_mean_short": 0.0,
        "omega_mean_long": 0.0,
        "omega_delta": 0.0,
        "conservative_recommended": False,
        "event_state_mode": "",
        "trace_ts": 0.0,
    }

    if regime_from_state in {"TREND", "RANGE", "PANIC", "EUPHORIA"}:
        regime = regime_from_state
        reasons.append("state_shadow_dc_regime")
        confidence = 0.72
        assessment["omega_mean_short"] = round(omega_btc, 6)
    else:
        trace_path = state_dir / "hermes_audit" / "regime_trace.jsonl"
        latest = {}
        try:
            if trace_path.exists() and trace_path.stat().st_size <= 5 * 1024 * 1024:
                latest = _read_last_jsonl(trace_path)
        except Exception:
            latest = {}
        trace_assessment = latest.get("assessment") if isinstance(latest.get("assessment"), dict) else {}
        rv_ratio = float(trace_assessment.get("rv_ratio") or 0.0)
        score = float(trace_assessment.get("regime_score") or 0.0)
        omega_short = float(trace_assessment.get("omega_mean_short") or 0.0)
        omega_long = float(trace_assessment.get("omega_mean_long") or 0.0)
        omega_delta = round(float(omega_short - omega_long), 6)
        conservative = bool(trace_assessment.get("conservative_recommended"))
        if latest:
            source_path = str(trace_path)
        if conservative or score >= 70.0 or rv_ratio >= 1.5:
            regime = "PANIC"
            reasons.append("conservative_guard")
        elif omega_delta >= 0.08 and rv_ratio >= 1.15:
            regime = "EUPHORIA"
            reasons.append("trend_plus_hot_vol")
        elif omega_delta >= 0.05:
            regime = "TREND"
            reasons.append("positive_omega_delta")
        else:
            regime = "RANGE"
            reasons.append("neutral_or_low_delta")
        if rv_ratio <= 0.9:
            reasons.append("compressed_vol")
        elif rv_ratio >= 1.2:
            reasons.append("expanded_vol")
        confidence += min(abs(omega_delta) * 3.0, 0.2)
        confidence += min(abs(rv_ratio - 1.0) * 0.35, 0.15)
        confidence += min(score / 250.0, 0.15)
        confidence = round(min(0.95, max(0.4, confidence)), 4)
        assessment = {
            "ref_symbol": str(latest.get("ref_symbol") or trace_assessment.get("ref_symbol") or "BTCUSDT"),
            "inputs_hash": str(latest.get("inputs_hash") or trace_assessment.get("inputs_hash") or ""),
            "regime_score": round(score, 4),
            "rv_ratio": round(rv_ratio, 6),
            "omega_mean_short": round(omega_short, 6),
            "omega_mean_long": round(omega_long, 6),
            "omega_delta": omega_delta,
            "conservative_recommended": conservative,
            "event_state_mode": str(trace_assessment.get("event_state_mode") or ""),
            "trace_ts": float(latest.get("ts") or 0.0),
        }

    payload = {
        "generated_at_utc": _utc_iso(),
        "source_path": source_path,
        "market_regime": regime,
        "confidence": confidence,
        "reason_codes": list(dict.fromkeys(reasons)),
        "assessment": assessment,
    }
    _write_json(state_dir / "market_regime.json", payload)
    return payload


def update_agent_registry(
    *,
    state_dir: Path,
    blocked_coins: dict[str, str] | None = None,
    market_regime: dict[str, Any] | None = None,
) -> dict[str, Any]:
    existing = _read_json(state_dir / "agent_registry.json")
    existing_agents = existing.get("agents") if isinstance(existing.get("agents"), dict) else {}
    allow = _read_json(state_dir / "open_allow_symbols.json")
    allow_symbols = {
        str(s).upper().strip()
        for s in (allow.get("symbols") or [])
        if str(s).strip()
    }
    strategy_paths = _read_json(state_dir / "strategy_paths.json")
    path_map = strategy_paths.get("paths") if isinstance(strategy_paths.get("paths"), dict) else {}
    state = _read_json(state_dir / "state.json")
    state_agents = state.get("agents") if isinstance(state.get("agents"), dict) else {}
    losing_agents = _read_json(state_dir / "losing_agents.json")
    selected_rows = losing_agents.get("selected") if isinstance(losing_agents.get("selected"), list) else []
    selected_by_coin = {
        str(row.get("coin") or "").upper().strip(): row
        for row in selected_rows
        if isinstance(row, dict) and str(row.get("coin") or "").strip()
    }
    blocked_map = {str(k).upper(): str(v) for k, v in (blocked_coins or {}).items() if str(k).strip()}
    regime = market_regime or _read_json(state_dir / "market_regime.json")
    regime_name = str(regime.get("market_regime") or "RANGE")

    universe = set(allow_symbols) | {str(k).upper().strip() for k in path_map.keys()} | {str(k).upper().strip() for k in state_agents.keys()}
    agents_out: dict[str, Any] = {}
    counts = {"ACTIVE": 0, "WATCHLIST": 0, "FROZEN": 0, "RETIRED": 0}
    for symbol in sorted(sym for sym in universe if sym):
        prev = existing_agents.get(symbol) if isinstance(existing_agents.get(symbol), dict) else {}
        coin = _symbol_to_coin(symbol)
        state_row = state_agents.get(symbol) if isinstance(state_agents.get(symbol), dict) else {}
        manual_override = bool(prev.get("manual_override"))
        prev_state = str(prev.get("state") or "ACTIVE").upper()
        reasons: list[str] = []
        if manual_override and prev_state in {"ACTIVE", "WATCHLIST", "FROZEN", "RETIRED"}:
            agent_state = prev_state
            reasons.append("manual_override")
        elif prev_state == "RETIRED":
            agent_state = "RETIRED"
            reasons.append("retained_retired")
        elif coin in blocked_map:
            agent_state = "FROZEN"
            reasons.append(blocked_map[coin])
        elif coin in selected_by_coin:
            agent_state = "WATCHLIST"
            reasons.extend([str(x) for x in (selected_by_coin[coin].get("triggers") or []) if str(x)])
        else:
            agent_state = "ACTIVE"
            reasons.append("healthy_or_idle")
        role = "master_only" if symbol == "BTCUSDT" else ("tradeable" if symbol in allow_symbols else "observer")
        trading_enabled = bool(symbol in allow_symbols and agent_state in {"ACTIVE", "WATCHLIST"})
        if symbol == "BTCUSDT":
            trading_enabled = False
        updated = {
            "symbol": symbol,
            "coin": coin,
            "state": agent_state,
            "prev_state": prev_state,
            "manual_override": manual_override,
            "role": role,
            "trading_enabled": trading_enabled,
            "candidate_path": str(path_map.get(symbol) or ""),
            "market_regime": regime_name,
            "reason_codes": list(dict.fromkeys(reasons)),
            "consecutive_sl": int(state_row.get("consecutive_sl") or 0),
            "total_trades": int(state_row.get("total_trades") or 0),
            "winning_trades": int(state_row.get("winning_trades") or 0),
            "watch_metrics": {
                "last_opt_hours_ago": selected_by_coin.get(coin, {}).get("last_opt_hours_ago"),
                "stats_24h": selected_by_coin.get(coin, {}).get("stats_24h"),
                "stats_3d": selected_by_coin.get(coin, {}).get("stats_3d"),
            },
            "updated_at_utc": _utc_iso(),
        }
        if prev_state != agent_state:
            updated["transition"] = {
                "from": prev_state,
                "to": agent_state,
                "at_utc": _utc_iso(),
            }
        counts[agent_state] = counts.get(agent_state, 0) + 1
        agents_out[symbol] = updated

    payload = {
        "updated_at_utc": _utc_iso(),
        "market_regime": regime_name,
        "summary": counts,
        "agents": agents_out,
    }
    _write_json(state_dir / "agent_registry.json", payload)
    return {"path": str(state_dir / "agent_registry.json"), "summary": counts}


def _hash_strategy_config(paths: dict[str, str]) -> str:
    h = hashlib.sha256()
    for symbol, cfg_path in sorted(paths.items()):
        h.update(symbol.encode("utf-8"))
        h.update(b"\0")
        h.update(str(cfg_path).encode("utf-8"))
        h.update(b"\0")
        path_obj = Path(str(cfg_path))
        try:
            if not path_obj.is_absolute():
                path_obj = (ROOT / str(cfg_path)).resolve()
            if path_obj.exists():
                h.update(hashlib.sha256(path_obj.read_bytes()).hexdigest().encode("utf-8"))
            else:
                h.update(b"MISSING")
        except Exception:
            h.update(b"ERROR")
        h.update(b"\0")
    return h.hexdigest()[:16]


def append_strategy_release_registry(
    *,
    state_dir: Path,
    summary_path: Path,
    synced_paths: dict[str, str],
    sync_name: str,
    gated_skipped: list[dict[str, Any]] | None = None,
    market_regime: dict[str, Any] | None = None,
) -> dict[str, Any]:
    registry_path = state_dir / "strategy_release_registry.json"
    existing = _read_json(registry_path)
    releases = existing.get("releases") if isinstance(existing.get("releases"), list) else []
    summary = _read_json(summary_path)
    run_id = str(summary.get("run_id") or summary_path.parent.name or "")
    dt = datetime.now(tz=timezone.utc)
    same_day = [
        x for x in releases
        if isinstance(x, dict) and str(x.get("strategy_version") or "").startswith(f"V6.{dt.strftime('%Y%m%d')}.")
    ]
    strategy_version = f"V6.{dt.strftime('%Y%m%d')}.{len(same_day) + 1}"

    from engine.strategy_chain_automation import build_run_env_fingerprint  # noqa: PLC0415

    env_fp = build_run_env_fingerprint(state_dir=state_dir)
    config_hash = _hash_strategy_config(synced_paths)
    parity_latest = _read_json(ROOT / "outputs" / "strategy_chain_replay_24h" / "latest.json")
    market = market_regime or _read_json(state_dir / "market_regime.json")
    release = {
        "release_id": f"release_{dt.strftime('%Y%m%d_%H%M%S')}_{config_hash[:8]}",
        "strategy_version": strategy_version,
        "release_time_utc": _utc_iso(),
        "symbols": sorted(synced_paths.keys()),
        "symbol_count": len(synced_paths),
        "config_hash": config_hash,
        "env_hash": str(env_fp.get("param_hash") or ""),
        "run_id": run_id,
        "summary_path": str(summary_path),
        "sync_name": sync_name,
        "market_regime": str(market.get("market_regime") or ""),
        "parity_id": str(parity_latest.get("day_key") or parity_latest.get("generated_at_utc") or ""),
        "parity_path": str((ROOT / "outputs" / "strategy_chain_replay_24h" / "latest.json").resolve()),
        "drift_report_path": str((ROOT / "outputs" / "optimizer_drift" / run_id / "drift_report.json").resolve()),
        "survival_report_path": str((ROOT / "outputs" / "survival_guard" / run_id / "survival_guard.json").resolve()),
        "gated_skipped": gated_skipped or [],
    }
    if releases:
        last = releases[-1] if isinstance(releases[-1], dict) else {}
        if (
            str(last.get("config_hash") or "") == release["config_hash"]
            and str(last.get("env_hash") or "") == release["env_hash"]
            and str(last.get("summary_path") or "") == release["summary_path"]
        ):
            return {"path": str(registry_path), "release": last, "deduped": True}

    releases.append(release)
    payload = {
        "updated_at_utc": _utc_iso(),
        "latest_strategy_version": strategy_version,
        "releases": releases[-120:],
    }
    _write_json(registry_path, payload)
    return {"path": str(registry_path), "release": release, "deduped": False}


def update_governance_after_sync(
    *,
    state_dir: Path,
    summary_path: Path,
    synced_paths: dict[str, str],
    sync_name: str,
    gated_skipped: list[dict[str, Any]] | None = None,
    blocked_coins: dict[str, str] | None = None,
) -> dict[str, Any]:
    market = write_market_regime_snapshot(state_dir=state_dir)
    agent = update_agent_registry(state_dir=state_dir, blocked_coins=blocked_coins, market_regime=market)
    release = append_strategy_release_registry(
        state_dir=state_dir,
        summary_path=summary_path,
        synced_paths=synced_paths,
        sync_name=sync_name,
        gated_skipped=gated_skipped,
        market_regime=market,
    )
    return {
        "market_regime_path": str(state_dir / "market_regime.json"),
        "agent_registry_path": agent["path"],
        "strategy_release_registry_path": release["path"],
        "market_regime": market.get("market_regime"),
        "agent_summary": agent.get("summary", {}),
        "strategy_version": (release.get("release") or {}).get("strategy_version", ""),
        "release_deduped": bool(release.get("deduped")),
    }
