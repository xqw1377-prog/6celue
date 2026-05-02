from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
STATE_DIR = ROOT / "state_live"


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
        if x != x:
            return default
        return x
    except Exception:
        return default


def _safe_int(v: Any, default: int = 0) -> int:
    try:
        return int(v)
    except Exception:
        return default


def _utc_now_stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S")


def _detect_feed_record_dir(run_env: dict[str, Any]) -> str:
    p = str(run_env.get("V5_LIVE_FEED_RECORD_DIR") or "").strip()
    if p:
        return p
    base = ROOT / "outputs" / "live_feed_snapshots"
    if not base.exists():
        return ""
    dirs = sorted([d for d in base.glob("trading_chain_*") if d.is_dir()], key=lambda x: x.stat().st_mtime, reverse=True)
    return str(dirs[0]) if dirs else ""


def _load_strategy_paths() -> dict[str, str]:
    p = STATE_DIR / "strategy_paths.json"
    if not p.exists():
        return {}
    raw = _read_json(p)
    if isinstance(raw, dict) and isinstance(raw.get("paths"), dict):
        raw = raw.get("paths") or {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        if not k or not v:
            continue
        out[str(k).upper().strip()] = str(v).strip()
    return out


def _resolve_cfg_path(symbol: str, strategy_paths: dict[str, str]) -> Path:
    sym = str(symbol).upper().strip()
    coin = sym.replace("USDT", "")
    if sym in strategy_paths:
        p = Path(strategy_paths[sym])
        return p if p.is_absolute() else (ROOT / p)
    if coin in strategy_paths:
        p = Path(strategy_paths[coin])
        return p if p.is_absolute() else (ROOT / p)
    return ROOT / "config" / "strategies" / f"{coin.lower()}02_golden.json"


def _extract_param_snapshot(cfg: dict[str, Any]) -> dict[str, Any]:
    return {
        "strategy_id": str(cfg.get("strategy_id") or ""),
        "display_name": str(cfg.get("display_name") or ""),
        "version": cfg.get("version"),
        "status": str(cfg.get("status") or ""),
        "signal": cfg.get("signal") or {},
        "exit_rules": cfg.get("exit_rules") or {},
        "cost_model": cfg.get("cost_model") or {},
        "description": str(cfg.get("description") or ""),
    }


def _summarize_logic(cfg: dict[str, Any]) -> str:
    sig = cfg.get("signal") or {}
    ex = cfg.get("exit_rules") or {}
    parts: list[str] = []
    parts.append("3m 反转/回撤策略（Ω/κ + 边缘触碰 + VPE过滤）")
    parts.append(f"confirm_bars={_safe_int(ex.get('confirm_bars'), 0)}")
    parts.append(f"cooldown_bars={_safe_int(ex.get('cooldown_bars'), 0)}")
    parts.append(f"max_hold_bars={_safe_int(ex.get('max_hold_bars'), 0)}")
    parts.append(f"omega_range={sig.get('omega_range')}")
    parts.append(f"edge_threshold={_safe_float(sig.get('edge_threshold'), 0.0):.6f}")
    parts.append(f"volume_ratio_max={_safe_float(sig.get('volume_ratio_max'), 0.0):.4f}")
    return ", ".join(parts)


def _slot_ranges_with_step(catalog: dict[str, Any]) -> dict[str, Any]:
    floating = (catalog.get("floating") or {})
    slot_ranges = (floating.get("slot_ranges") or {})
    if not isinstance(slot_ranges, dict):
        return {}

    out: dict[str, Any] = {}
    for k, spec in slot_ranges.items():
        if not isinstance(spec, dict):
            continue
        spec2 = dict(spec)
        count = _safe_int(spec.get("count"), 0)
        minv = spec.get("min")
        maxv = spec.get("max")
        step: Any = None
        if count >= 2 and minv is not None and maxv is not None:
            if isinstance(minv, (int, float)) and isinstance(maxv, (int, float)):
                step = (float(maxv) - float(minv)) / float(count - 1)
                if spec.get("type") == "int":
                    step = 1
            elif isinstance(minv, list) and isinstance(maxv, list) and len(minv) == len(maxv):
                step = []
                for a, b in zip(minv, maxv, strict=False):
                    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
                        step.append((float(b) - float(a)) / float(count - 1))
                    else:
                        step.append(None)
        if step is not None:
            spec2["step"] = step
        out[str(k)] = spec2
    return out


def _load_gate_rows(gate_path: Path) -> list[dict[str, Any]]:
    if not gate_path.exists():
        return []
    raw = _read_json(gate_path)
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)]
    if isinstance(raw, dict) and isinstance(raw.get("coins"), list):
        return [x for x in raw.get("coins") if isinstance(x, dict)]
    return []


def _build_baseline_map(rows: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for r in rows:
        coin = str(r.get("coin") or "").upper().strip()
        if not coin:
            continue
        actual = r.get("actual") or {}
        out[coin] = {
            "wr_pct": _safe_float(actual.get("wr_pct"), 0.0),
            "pf": _safe_float(actual.get("pf"), 0.0),
            "max_cl": _safe_int(actual.get("max_cl"), 0),
            "dd_pct": _safe_float(actual.get("dd_pct"), 0.0),
            "ann_pct": _safe_float(actual.get("ann_pct"), 0.0),
            "r_dd": _safe_float(actual.get("r_dd"), 0.0),
            "n_trades": _safe_int(actual.get("n_trades"), 0),
            "ok_vs_baseline": bool(r.get("ok")),
            "fails": list(r.get("fails") or []),
        }
    return out


def _compute_live_stats(trades: list[dict[str, Any]], *, lookback_sec: float) -> dict[str, Any]:
    now_ts = dt.datetime.now(dt.timezone.utc).timestamp()
    start_ts = now_ts - float(lookback_sec or 0.0)
    by_sym: dict[str, list[dict[str, Any]]] = {}
    for t in trades:
        if not isinstance(t, dict):
            continue
        closed_at = _safe_float(t.get("closed_at"), 0.0)
        if closed_at <= 0 or closed_at < start_ts:
            continue
        sym = str(t.get("symbol") or "").upper().strip()
        if not sym:
            continue
        by_sym.setdefault(sym, []).append(t)

    out: dict[str, Any] = {}
    for sym, arr in by_sym.items():
        wins = [x for x in arr if str(x.get("outcome") or "").lower() == "tp"]
        losses = [x for x in arr if str(x.get("outcome") or "").lower() == "sl"]
        n = len(arr)
        wr = (len(wins) / n) if n > 0 else 0.0
        win_rs = [_safe_float(x.get("pnl_r"), 0.0) for x in wins if _safe_float(x.get("pnl_r"), 0.0) > 0]
        loss_rs = [abs(_safe_float(x.get("pnl_r"), 0.0)) for x in losses if _safe_float(x.get("pnl_r"), 0.0) < 0]
        avg_win_r = sum(win_rs) / len(win_rs) if win_rs else 0.0
        avg_loss_r = sum(loss_rs) / len(loss_rs) if loss_rs else 0.0
        odds = (avg_win_r / avg_loss_r) if avg_loss_r > 1e-12 else (float("inf") if avg_win_r > 0 else 0.0)
        out[sym] = {
            "trades": n,
            "wins": len(wins),
            "losses": len(losses),
            "wr_pct": round(wr * 100.0, 2),
            "avg_win_r": round(avg_win_r, 4),
            "avg_loss_r": round(avg_loss_r, 4),
            "avg_odds": (round(odds, 4) if math.isfinite(odds) else "inf"),
            "window_sec": float(lookback_sec),
        }
    return out


def build_pack(*, out_dir: Path, gate_path: Path) -> dict[str, Any]:
    run_env = _read_json(STATE_DIR / "run_env.json")
    state = _read_json(STATE_DIR / "state.json")
    allowlist = _read_json(STATE_DIR / "open_allow_symbols.json") if (STATE_DIR / "open_allow_symbols.json").exists() else {}
    strategy_paths = _load_strategy_paths()

    symbols = [str(s).upper().strip() for s in (run_env.get("symbols") or []) if s]
    trade_symbols = [s for s in symbols if s != "BTCUSDT"]
    feed_dir = _detect_feed_record_dir(run_env)

    gate_rows = _load_gate_rows(gate_path)
    baseline_map = _build_baseline_map(gate_rows)
    live_stats_24h = _compute_live_stats(list(state.get("trades") or []), lookback_sec=86400.0)
    low_wr = []
    for sym, m in live_stats_24h.items():
        if _safe_float(m.get("wr_pct"), 0.0) < 50.0 and _safe_int(m.get("trades"), 0) >= 3:
            low_wr.append({"symbol": sym, "wr_pct": _safe_float(m.get("wr_pct"), 0.0), "trades": _safe_int(m.get("trades"), 0)})
    low_wr = sorted(low_wr, key=lambda x: (x["wr_pct"], -x["trades"]))

    per_symbol_snapshot: dict[str, Any] = {}
    for sym in symbols:
        cfg_path = _resolve_cfg_path(sym, strategy_paths)
        cfg = _read_json(cfg_path) if cfg_path.exists() else {}
        per_symbol_snapshot[sym] = {
            "symbol": sym,
            "coin": sym.replace("USDT", ""),
            "config_path": str(cfg_path.relative_to(ROOT)) if cfg_path.is_absolute() and str(cfg_path).startswith(str(ROOT)) else str(cfg_path),
            "params": _extract_param_snapshot(cfg) if isinstance(cfg, dict) else {},
            "logic_brief": _summarize_logic(cfg) if isinstance(cfg, dict) else "",
        }

    catalog_path = ROOT / "outputs" / "v8_mother_catalog" / "latest.json"
    catalog = _read_json(catalog_path) if catalog_path.exists() else {}
    slot_ranges = _slot_ranges_with_step(catalog if isinstance(catalog, dict) else {})

    pack = {
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "state_dir": str(STATE_DIR),
        "run_env": {
            "exchange": run_env.get("exchange"),
            "fee_rate": run_env.get("fee_rate"),
            "slippage": run_env.get("slippage"),
            "margin_mode": run_env.get("margin_mode"),
            "catalog_id": run_env.get("catalog_id"),
            "param_hash": run_env.get("param_hash"),
            "last_opt": run_env.get("last_opt"),
            "runtime_version": run_env.get("runtime_version"),
            "leverage": run_env.get("leverage"),
            "risk_usd": run_env.get("risk_usd"),
            "max_notional_usd": run_env.get("max_notional_usd"),
            "symbols": symbols,
            "trade_symbols": trade_symbols,
            "allowlist_symbols": allowlist.get("symbols") if isinstance(allowlist, dict) else None,
            "strategy_paths": strategy_paths,
            "live_feed_record_dir": feed_dir,
        },
        "targets_wr_lt_50": low_wr,
        "live_performance_last_24h": live_stats_24h,
        "params_snapshot": per_symbol_snapshot,
        "catalog_slot_ranges": slot_ranges,
        "baseline_performance": baseline_map,
        "baseline_metric_notes": {
            "wr_pct": "来自 run_24_dc_baseline_gate.py 的 actual.wr_pct（run_v5/bt_v4 的 win_rate * 100）",
            "pf": "Profit Factor（本项目中等价于“赔率/盈亏比强度”展示项）",
            "max_cl": "最大连亏笔数（CL）",
            "dd_pct": "最大回撤百分比（DD%）",
        },
        "shadow_replay_contract": {
            "input_recording": {
                "bars_jsonl_dir": str(Path(feed_dir) / "bars") if feed_dir else "",
                "line_schema_example": {
                    "event_type": "bar",
                    "symbol": "BTCUSDT",
                    "timestamp": "bar open ts_ms (int)",
                    "open": "float",
                    "high": "float",
                    "low": "float",
                    "close": "float",
                    "volume": "float",
                    "close_time": "bar close ts_ms (int)",
                    "source": "rest_init/rest_backfill/ws",
                },
                "time_base": "timestamp (ms, UTC)",
                "interval": "3m",
            },
        },
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "pack.json").write_text(json.dumps(pack, ensure_ascii=False, indent=2), encoding="utf-8")

    (out_dir / "targets_wr_lt_50.json").write_text(json.dumps(low_wr, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "trade_symbols.json").write_text(json.dumps(trade_symbols, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "catalog_slot_ranges.json").write_text(json.dumps(slot_ranges, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "baseline_performance.json").write_text(json.dumps(baseline_map, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "live_performance_last_24h.json").write_text(json.dumps(live_stats_24h, ensure_ascii=False, indent=2), encoding="utf-8")

    return pack


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", type=str, default="")
    ap.add_argument("--gate-path", type=str, default=str(ROOT / "outputs" / "gate_all24_v5_20260429.json"))
    args = ap.parse_args()

    out_dir = Path(args.out_dir) if args.out_dir else (ROOT / "outputs" / f"hermes_sync_pack_{_utc_now_stamp()}")
    gate_path = Path(args.gate_path)
    _ = build_pack(out_dir=out_dir, gate_path=gate_path)
    print(str(out_dir))


if __name__ == "__main__":
    main()
