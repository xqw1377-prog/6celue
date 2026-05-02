from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent


def _sha1_file(p: Path) -> str:
    h = hashlib.sha1()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _get_state_path() -> Path:
    state_dir_env = (os.environ.get("V5_STATE_DIR") or "").strip()
    if state_dir_env:
        state_dir = Path(state_dir_env)
    else:
        local_appdata = os.environ.get("LOCALAPPDATA")
        if local_appdata:
            state_dir = Path(local_appdata) / "6celue" / "dashboard_state"
        else:
            state_dir = Path.home() / "AppData" / "Local" / "6celue" / "dashboard_state"
    return state_dir / "state.json"


def _safe_get(d: dict[str, Any], path: str, default: Any = None) -> Any:
    cur: Any = d
    for k in path.split("."):
        if not isinstance(cur, dict):
            return default
        if k not in cur:
            return default
        cur = cur[k]
    return cur


def _fmt_ts(ts: float) -> str:
    if not ts:
        return ""
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
    except Exception:
        return str(ts)


def _load_expected_symbols() -> list[str]:
    try:
        import main_v5

        syms = list(getattr(main_v5, "DEFAULT_SYMBOLS", []) or [])
        return [str(s).upper() for s in syms]
    except Exception:
        return []


def main() -> int:
    expected_symbols = _load_expected_symbols()
    if not expected_symbols:
        print("ERROR: cannot import main_v5.DEFAULT_SYMBOLS")
        return 2

    expected_coins = [s.replace("USDT", "") for s in expected_symbols]
    config_dir = ROOT / "config" / "strategies"
    strategy_files = sorted([p for p in config_dir.glob("*.json") if p.is_file()])
    expected_config_files = {config_dir / f"{c.lower()}02_golden.json" for c in expected_coins}

    missing_configs = sorted([str(p) for p in expected_config_files if not p.exists()])
    extra_configs = sorted([str(p) for p in strategy_files if p not in expected_config_files])

    state_path = _get_state_path()
    state: dict[str, Any] = {}
    if state_path.exists():
        with open(state_path, "r", encoding="utf-8") as f:
            state = json.load(f)

    agents: dict[str, Any] = state.get("agents", {}) or {}
    signals: list[dict[str, Any]] = state.get("signals", []) or []
    trades: list[dict[str, Any]] = state.get("trades", []) or []

    now = time.time()
    since_s = float(os.environ.get("AUDIT_SINCE_S", str(72 * 3600)) or (72 * 3600))
    since_ts = now - since_s

    symbols_in_state = sorted([str(s).upper() for s in agents.keys()])
    missing_agents = sorted([s for s in expected_symbols if s not in agents])
    extra_agents = sorted([s for s in symbols_in_state if s not in expected_symbols])

    print(f"expected_symbols={len(expected_symbols)} state_agents={len(symbols_in_state)}")
    print(f"state_path={state_path}")
    if missing_configs:
        print("MISSING_CONFIGS:")
        for p in missing_configs:
            print(f"  - {p}")
    if extra_configs:
        print("EXTRA_CONFIGS_IN_CONFIG_DIR:")
        for p in extra_configs:
            print(f"  - {p}")
    if missing_agents:
        print("MISSING_AGENTS_IN_STATE:")
        for s in missing_agents:
            print(f"  - {s}")
    if extra_agents:
        print("EXTRA_AGENTS_IN_STATE:")
        for s in extra_agents:
            print(f"  - {s}")

    cfg_digest: dict[str, dict[str, Any]] = {}
    for sym in expected_symbols:
        coin = sym.replace("USDT", "")
        p = config_dir / f"{coin.lower()}02_golden.json"
        if not p.exists():
            continue
        with open(p, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        exit_rules = cfg.get("exit_rules", {}) or {}
        cfg_digest[sym] = {
            "config_file": str(p),
            "sha1": _sha1_file(p),
            "strategy_id": str(cfg.get("strategy_id", "") or ""),
            "signal": cfg.get("signal", {}) or {},
            "exit_rules": {
                "atr_period": exit_rules.get("atr_period"),
                "atr_sl_multiplier": exit_rules.get("atr_sl_multiplier"),
                "trailing_step": exit_rules.get("trailing_step"),
                "max_rr": exit_rules.get("max_rr"),
                "max_hold_bars": exit_rules.get("max_hold_bars"),
                "cooldown_bars": exit_rules.get("cooldown_bars"),
                "confirm_bars": exit_rules.get("confirm_bars"),
                "risk_pct": exit_rules.get("risk_pct"),
                "principal_out_gain_pct": exit_rules.get("principal_out_gain_pct"),
                "principal_out_ratio": exit_rules.get("principal_out_ratio"),
                "principal_out_r": exit_rules.get("principal_out_r"),
                "drawdown_tp_hwm_gain_pct": exit_rules.get("drawdown_tp_hwm_gain_pct"),
                "drawdown_tp_min_best_gain_pct": exit_rules.get("drawdown_tp_min_best_gain_pct"),
                "drawdown_tp_pct": exit_rules.get("drawdown_tp_pct"),
                "drawdown_tp_min_hwm_r": exit_rules.get("drawdown_tp_min_hwm_r"),
            },
            "mtime": p.stat().st_mtime,
        }

    sig_counts: dict[str, dict[str, int]] = {s: {"executed": 0, "rejected": 0, "cooldown": 0, "total": 0} for s in expected_symbols}
    last_sig: dict[str, dict[str, Any]] = {}
    for r in signals:
        sym = str(r.get("symbol", "") or "").upper()
        ts = float(r.get("timestamp", 0.0) or 0.0)
        if sym not in sig_counts:
            continue
        if ts < since_ts:
            continue
        action = str(r.get("action", "") or "").lower()
        sig_counts[sym]["total"] += 1
        if action in sig_counts[sym]:
            sig_counts[sym][action] += 1
        prev = last_sig.get(sym)
        if not prev or ts >= float(prev.get("timestamp", 0.0) or 0.0):
            last_sig[sym] = r

    trade_counts: dict[str, int] = {s: 0 for s in expected_symbols}
    exit_reason_counts: dict[str, dict[str, int]] = {s: {} for s in expected_symbols}
    last_trade: dict[str, dict[str, Any]] = {}
    for t in trades:
        sym = str(t.get("symbol", "") or "").upper()
        closed_at = float(t.get("closed_at", 0.0) or 0.0)
        if sym not in trade_counts:
            continue
        if closed_at and closed_at < since_ts:
            continue
        trade_counts[sym] += 1
        reason = str(t.get("exit_reason_cn", "") or "")
        exit_reason_counts[sym][reason] = exit_reason_counts[sym].get(reason, 0) + 1
        prev = last_trade.get(sym)
        if not prev or closed_at >= float(prev.get("closed_at", 0.0) or 0.0):
            last_trade[sym] = t

    issues: list[str] = []
    print("")
    print(f"=== per-symbol summary (since {since_s/3600:.0f}h) ===")
    for sym in expected_symbols:
        snap = agents.get(sym, {}) or {}
        ready = bool(snap.get("ready", False))
        bar_count = int(snap.get("bar_count", 0) or 0)
        position_open = bool(snap.get("position_open", False))
        position_side = str(snap.get("position_side", "") or "")
        v5_pos = _safe_get(snap, "v5_state.position", {}) or {}
        snap_sl = float(snap.get("position_sl", 0.0) or 0.0)
        v5_sl = float(v5_pos.get("stop_loss", 0.0) or 0.0) if isinstance(v5_pos, dict) else 0.0
        stop_loss = snap_sl if snap_sl > 0 else v5_sl
        entry = float(v5_pos.get("entry_price", 0.0) or 0.0) if isinstance(v5_pos, dict) else 0.0
        last_reject = str(snap.get("last_reject_reason", "") or "")
        last_sig_row = last_sig.get(sym) or {}
        last_sig_ts = float(last_sig_row.get("timestamp", 0.0) or 0.0)
        last_sig_action = str(last_sig_row.get("action", "") or "")
        last_sig_side = str(last_sig_row.get("side", "") or "")
        last_sig_rej = str(last_sig_row.get("reject_reason", "") or "")

        sigc = sig_counts.get(sym, {})
        tc = trade_counts.get(sym, 0)
        lt = last_trade.get(sym) or {}
        lt_reason = str(lt.get("exit_reason_cn", "") or "")
        lt_pnl = float(lt.get("pnl_usd", 0.0) or 0.0)
        lt_closed = float(lt.get("closed_at", 0.0) or 0.0)

        if sym not in agents:
            issues.append(f"{sym}: missing agent snapshot in state.json")
        if bar_count == 0:
            issues.append(f"{sym}: bar_count=0 (no feed/agent not running)")
        if position_open and stop_loss <= 0:
            issues.append(f"{sym}: position_open but stop_loss<=0 in v5_state.position")
        if position_open and entry > 0 and stop_loss > 0:
            if position_side == "BUY" and stop_loss >= entry:
                issues.append(f"{sym}: LONG stop_loss>=entry (sl={stop_loss:.6g} entry={entry:.6g})")
            if position_side == "SELL" and stop_loss <= entry:
                issues.append(f"{sym}: SHORT stop_loss<=entry (sl={stop_loss:.6g} entry={entry:.6g})")
        if (not position_open) and sigc.get("total", 0) == 0:
            issues.append(f"{sym}: no signals in last {since_s/3600:.0f}h (while flat)")

        print(
            f"{sym:10s} ready={str(ready):5s} bars={bar_count:5d} "
            f"pos={str(position_open):5s} {position_side:5s} entry={entry:.6g} sl={stop_loss:.6g} "
            f"sig={sigc.get('total',0):4d} ex={sigc.get('executed',0):3d} rj={sigc.get('rejected',0):3d} cd={sigc.get('cooldown',0):3d} "
            f"trades={tc:3d} last_trade=({_fmt_ts(lt_closed)} {lt_reason} pnl={lt_pnl:.2f}) "
            f"last_sig=({_fmt_ts(last_sig_ts)} {last_sig_action} {last_sig_side} {last_sig_rej[:60]}) "
            f"last_reject={last_reject[:60]}"
        )

    print("")
    print("=== exit_reason coverage (since window) ===")
    merged: dict[str, int] = {}
    for sym, rc in exit_reason_counts.items():
        for reason, n in rc.items():
            merged[reason] = merged.get(reason, 0) + n
    for reason, n in sorted(merged.items(), key=lambda kv: (-kv[1], kv[0])):
        print(f"{n:4d}  {reason}")

    print("")
    print("=== config digest (sha1) ===")
    for sym in expected_symbols:
        d = cfg_digest.get(sym)
        if not d:
            continue
        er = d["exit_rules"]
        print(
            f"{sym:10s} {d['sha1'][:10]} strategy_id={d['strategy_id']} "
            f"atrx={er['atr_sl_multiplier']} trail={er['trailing_step']} max_rr={er['max_rr']} max_hold={er['max_hold_bars']} "
            f"pout_gain%={er['principal_out_gain_pct']} pout_ratio={er['principal_out_ratio']} "
            f"dd_hwm%={er['drawdown_tp_hwm_gain_pct']} dd_min_gain%={er['drawdown_tp_min_best_gain_pct']}"
        )

    if issues:
        print("")
        print("=== ISSUES ===")
        for it in issues:
            print(f"- {it}")
        return 1

    print("")
    print("OK: no issues detected by this audit window.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
