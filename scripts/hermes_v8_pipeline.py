from __future__ import annotations

import argparse
import copy
import json
import logging
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.hermes_auditor import hermes_chat_completion, hermes_system_prompt_v1  # noqa: E402
from engine.strategy_chain import run_strategy_chain  # noqa: E402

BAR_MS = 180000


@dataclass
class CoinDiagnosis:
    symbol: str
    wr_baseline: float
    wr_v8: float
    wr_drop: float
    pf_v8: float
    cl_v8: int
    dd_v8: float
    gate_intercept_ratio: float
    btc_master_gate_ratio: float
    trend_gate_ratio: float
    avg_signal_fill_lag_bars: float | None
    avg_trade_interval_hours: float | None
    stage1_prompt: str


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def _safe_float(v: Any, d: float = 0.0) -> float:
    try:
        x = float(v)
        if x != x:
            return d
        return x
    except Exception:
        return d


def _safe_int(v: Any, d: int = 0) -> int:
    try:
        return int(v)
    except Exception:
        return d


def _load_mistake_book(mistake_book_path: Path, max_items: int = 6) -> list[str]:
    if not mistake_book_path.exists():
        return []
    try:
        lines = mistake_book_path.read_text(encoding="utf-8").splitlines()
    except Exception:
        return []
    out: list[str] = []
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if s.startswith(("- ", "* ")):
            out.append(s[2:].strip())
        elif s[0].isdigit() and ". " in s:
            out.append(s.split(". ", 1)[1].strip())
        if len(out) >= max_items:
            break
    return out


def _mistake_injection_text(items: list[str]) -> str:
    if not items:
        return ""
    rows = "\n".join([f"- {x}" for x in items])
    return f"以下是最近错题本，请避免重复踩坑：\n{rows}\n"


def _build_blackbox_item(item: dict[str, Any]) -> dict[str, Any]:
    symbol = str(item.get("symbol", "")).upper()
    v8 = item.get("v8_metrics") or {}
    gate = item.get("gate_penetration") or {}
    by_symbol = (gate.get("by_symbol") or {}).get(symbol) or {}
    chain = item.get("strategy_chain_summary") or {}
    top_reject = chain.get("top_reject_reasons") or []
    top_raw = by_symbol.get("top_raw_block_reasons") or []
    return {
        "symbol": symbol,
        "scope": "loss_incident_snapshot",
        "snapshot_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "v8_metrics": {
            "wr_pct": _safe_float(v8.get("wr_pct"), 0.0),
            "pf": _safe_float(v8.get("pf"), 0.0),
            "max_consec_losses": _safe_int(v8.get("max_consec_losses"), 0),
            "max_dd_pct": _safe_float(v8.get("max_dd_pct"), 0.0),
            "ann_return_pct": _safe_float(v8.get("ann_return_pct"), 0.0),
        },
        "execution_context": {
            "executed_opens": _safe_int(chain.get("executed_opens"), _safe_int(chain.get("executed_opens"), 0)),
            "rejected_opens": _safe_int(chain.get("rejected_opens"), 0),
            "close_events": _safe_int(chain.get("close_events"), 0),
            "order_matching": chain.get("order_matching") or {},
        },
        "gate_context": {
            "open_block_hits_by_bucket": by_symbol.get("open_block_bar_hits_by_bucket") or {},
            "open_block_hits_total": _safe_int(by_symbol.get("open_block_bar_hits_total"), 0),
            "top_reject_reasons": top_reject[:8],
            "top_raw_block_reasons": top_raw[:8],
        },
        "strategy_snapshot": {
            "signal": ((item.get("strategy_json") or {}).get("signal") or {}),
            "exit_rules": ((item.get("strategy_json") or {}).get("exit_rules") or {}),
        },
    }


def _conviction_from_eval(eval_res: dict[str, Any]) -> dict[str, Any]:
    wr = _safe_float(eval_res.get("wr_pct"), 0.0)
    odds = _safe_float(eval_res.get("odds"), 0.0)
    n = _safe_int(eval_res.get("close_events"), 0)
    sample_bonus = min(10.0, n / 20.0)
    score = 0.0
    score += max(0.0, min(50.0, (wr - 40.0) * 1.5))
    score += max(0.0, min(40.0, (odds - 1.0) * 40.0))
    score += sample_bonus
    score = round(max(0.0, min(100.0, score)), 2)
    if score > 70:
        band = "heavy"
    elif score >= 60:
        band = "light"
    else:
        band = "block"
    return {"score": score, "band": band}


def _load_sync_lock_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"symbols": {}}
    try:
        d = _read_json(path)
    except Exception:
        return {"symbols": {}}
    if not isinstance(d, dict):
        return {"symbols": {}}
    syms = d.get("symbols")
    if not isinstance(syms, dict):
        d["symbols"] = {}
    return d


def _parse_iso_utc(s: Any) -> datetime | None:
    try:
        t = str(s or "").strip()
        if not t:
            return None
        if t.endswith("Z"):
            t = t[:-1] + "+00:00"
        dt = datetime.fromisoformat(t)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _btc_obi_proxy_from_report(report: dict[str, Any]) -> float | None:
    gp = report.get("gate_penetration") or {}
    by_symbol = (gp.get("by_symbol") or {}).get("BTCUSDT") or {}
    buckets = by_symbol.get("open_block_bar_hits_by_bucket") or {}
    block_total = _safe_int(by_symbol.get("open_block_bar_hits_total"), 0)
    btc_hits = _safe_int(buckets.get("BTCMasterGate"), 0)
    if block_total <= 0:
        return None
    gate_ratio = btc_hits / block_total
    return max(0.0, min(1.0, 1.0 - gate_ratio))


def _load_catalog_ranges(catalog_path: Path) -> dict[str, tuple[float, float]]:
    cat = _read_json(catalog_path)
    slots = ((cat.get("floating") or {}).get("slot_ranges") or {})
    out: dict[str, tuple[float, float]] = {}
    for k in ("signal.edge_threshold", "signal.volume_ratio_max"):
        s = slots.get(k) or {}
        out[k] = (_safe_float(s.get("min"), 0.0), _safe_float(s.get("max"), 1.0))
    return out


def _extract_trade_context(loss_trade_file: Path) -> tuple[float | None, float | None]:
    if not loss_trade_file.exists():
        return None, None
    d = _read_json(loss_trade_file)
    rows: list[dict[str, Any]] = []
    for key in ("profit_trades", "loss_trades"):
        arr = d.get(key) or []
        if isinstance(arr, list):
            rows.extend([x for x in arr if isinstance(x, dict)])
    if not rows:
        return None, None

    lags: list[float] = []
    ts: list[int] = []
    for r in rows:
        signal_ts = _safe_int(r.get("signal_ts_ms"), 0)
        fill_ts = _safe_int(r.get("fill_ts_ms"), 0)
        if signal_ts > 0 and fill_ts >= signal_ts:
            lags.append((fill_ts - signal_ts) / BAR_MS)
        t = _safe_int(r.get("ts_ms"), 0)
        if t > 0:
            ts.append(t)

    avg_lag = mean(lags) if lags else None
    avg_interval_h = None
    if len(ts) >= 2:
        ts.sort()
        diffs_h = [(ts[i] - ts[i - 1]) / 3600000.0 for i in range(1, len(ts))]
        avg_interval_h = mean(diffs_h) if diffs_h else None
    return avg_lag, avg_interval_h


def stage1_diagnose(
    results_path: Path,
    loss_trades_dir: Path,
    out_path: Path,
    *,
    use_llm: bool = False,
    llm_model: str = "",
    mistake_book_path: Path | None = None,
) -> dict[str, Any]:
    res = _read_json(results_path)
    rows = res.get("results") or []
    mistakes = _load_mistake_book(mistake_book_path or (ROOT / "docs" / "hermes_mistakes.md"))
    mistake_ctx = _mistake_injection_text(mistakes)
    out_rows: list[dict[str, Any]] = []
    for item in rows:
        symbol = str(item.get("symbol") or "").upper()
        if not symbol:
            continue
        baseline = item.get("baseline") or {}
        v8 = item.get("v8_metrics") or {}
        chain = item.get("strategy_chain_summary") or {}
        gp = item.get("gate_penetration") or {}
        by_symbol = (gp.get("by_symbol") or {}).get(symbol) or {}
        buckets = by_symbol.get("open_block_bar_hits_by_bucket") or {}
        block_total = _safe_int(by_symbol.get("open_block_bar_hits_total"), 0)
        executed = _safe_int(chain.get("executed_opens"), 0)
        rejected = _safe_int(chain.get("rejected_opens"), 0)
        intercept = (rejected / (executed + rejected)) if (executed + rejected) > 0 else 0.0
        btc_ratio = (_safe_int(buckets.get("BTCMasterGate"), 0) / block_total) if block_total > 0 else 0.0
        trend_ratio = (_safe_int(buckets.get("TrendGate"), 0) / block_total) if block_total > 0 else 0.0

        lf = loss_trades_dir / f"{symbol.replace('USDT', '').lower()}_loss_trades_20220426_20260426.json"
        lag_bars, interval_h = _extract_trade_context(lf)

        wr_base = _safe_float(baseline.get("wr"), 0.0)
        wr_v8 = _safe_float(v8.get("wr_pct"), 0.0)
        wr_drop = wr_base - wr_v8
        prompt = (
            f"Hermes，分析 {symbol}。它的胜率从 {wr_base:.2f}% 掉到 {wr_v8:.2f}%（下降 {wr_drop:.2f}%）。"
            f"Gate 拦截率约 {intercept*100:.2f}%，其中 BTCMasterGate 占 {btc_ratio*100:.2f}%，TrendGate 占 {trend_ratio*100:.2f}%。"
            f"{'' if lag_bars is None else f'平均 signal->fill 延迟 {lag_bars:.2f} bars。'}"
            f"{'' if interval_h is None else f'平均成交间隔 {interval_h:.2f} 小时。'}"
            "请判断是环境漂移还是参数失效，并给出3组Catalog内参数候选。"
        )
        if mistake_ctx:
            prompt = f"{prompt}\n\n{mistake_ctx}"

        llm = None
        if use_llm:
            llm = hermes_chat_completion(
                user_prompt=prompt,
                system_prompt=hermes_system_prompt_v1(),
                model=str(llm_model or "").strip(),
                task_type="DEEP_AUDIT",
            )

        diag = CoinDiagnosis(
            symbol=symbol,
            wr_baseline=wr_base,
            wr_v8=wr_v8,
            wr_drop=wr_drop,
            pf_v8=_safe_float(v8.get("pf"), 0.0),
            cl_v8=_safe_int(v8.get("max_consec_losses"), 999),
            dd_v8=_safe_float(v8.get("max_dd_pct"), 0.0),
            gate_intercept_ratio=intercept,
            btc_master_gate_ratio=btc_ratio,
            trend_gate_ratio=trend_ratio,
            avg_signal_fill_lag_bars=lag_bars,
            avg_trade_interval_hours=interval_h,
            stage1_prompt=prompt,
        )
        row = diag.__dict__
        if llm is not None:
            row["llm_analysis"] = {"ok": bool(llm.get("ok")), "error": llm.get("error"), "content": llm.get("content", "")}
        out_rows.append(row)

    out_rows.sort(key=lambda x: x["wr_drop"], reverse=True)
    payload = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "input_results": str(results_path),
        "mistake_book_used": str(mistake_book_path or (ROOT / "docs" / "hermes_mistakes.md")),
        "mistake_items": mistakes,
        "coins": out_rows,
    }
    _write_json(out_path, payload)
    return payload


def _clamp(v: float, lo: float, hi: float) -> float:
    return min(hi, max(lo, v))


def _build_candidate_configs(strategy_json: dict[str, Any], ranges: dict[str, tuple[float, float]]) -> list[tuple[str, dict[str, Any]]]:
    base = copy.deepcopy(strategy_json)
    sig = base.setdefault("signal", {})
    edge = _safe_float(sig.get("edge_threshold"), 0.003)
    vol = _safe_float(sig.get("volume_ratio_max"), 0.2)
    edge_lo, edge_hi = ranges.get("signal.edge_threshold", (0.0005, 0.05))
    vol_lo, vol_hi = ranges.get("signal.volume_ratio_max", (0.05, 1.0))
    specs = [
        ("c1_conservative", 1.02, 0.95),
        ("c2_balanced", 1.05, 0.90),
        ("c3_aggressive", 1.08, 0.85),
    ]
    out: list[tuple[str, dict[str, Any]]] = []
    for name, em, vm in specs:
        c = copy.deepcopy(base)
        c["signal"]["edge_threshold"] = round(_clamp(edge * em, edge_lo, edge_hi), 7)
        c["signal"]["volume_ratio_max"] = round(_clamp(vol * vm, vol_lo, vol_hi), 6)
        out.append((name, c))
    return out


def _eval_candidate_30d(
    symbol: str,
    strategy_file: Path,
    *,
    min_wr_pct: float = 60.0,
    min_odds: float = 2.0,
    min_recovery_factor: float = 2.5,
    btc_obi_pause_threshold: float = 0.4,
) -> dict[str, Any]:
    end_dt = datetime.now(tz=timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    start_dt = end_dt - timedelta(days=30)
    report = run_strategy_chain(
        replay_feed_dir="",
        window_start_utc=start_dt.strftime("%Y-%m-%dT%H:%M:%S+00:00"),
        window_end_utc=end_dt.strftime("%Y-%m-%dT%H:%M:%S+00:00"),
        strategy_dir="config/strategies",
        strategy_paths={symbol: str(strategy_file)},
        warmup_bars=480,
        allow_tiers="SAB",
        daily_top_n=0,
        enable_btc_master_gate=True,
        enable_grm=True,
        wallet_balance_usd=2000.0,
        wallet_rolling=True,
        default_leverage=60,
        max_notional_usd_per_trade=10.0,
        signal_tier_s_omega=2.0,
        signal_tier_a_omega=1.0,
        emit_events=True,
        strict_live_parity=True,
        enable_order_matching=True,
        order_ttl_bars=3,
        symbols=["BTCUSDT", symbol],
    )
    events = report.get("events") or []
    closes = [e for e in events if str(e.get("symbol", "")).upper() == symbol and str(e.get("event", "")).startswith("CLOSE_")]
    wins = [e for e in closes if _safe_float(e.get("realized_pnl_usd"), 0.0) > 0]
    losses = [e for e in closes if _safe_float(e.get("realized_pnl_usd"), 0.0) < 0]
    wr = (len(wins) / len(closes) * 100.0) if closes else 0.0
    win_avg = mean([_safe_float(x.get("realized_pnl_usd"), 0.0) for x in wins]) if wins else 0.0
    loss_avg_abs = abs(mean([_safe_float(x.get("realized_pnl_usd"), 0.0) for x in losses])) if losses else 0.0
    odds = (win_avg / loss_avg_abs) if loss_avg_abs > 0 else 0.0
    metrics = ((report.get("metrics") or {}).get("by_symbol") or {}).get(symbol) or {}
    recovery_factor = _safe_float(metrics.get("r_over_dd"), 0.0)
    ann_return_pct = _safe_float(metrics.get("ann_return_pct"), 0.0)
    max_dd_pct = _safe_float(metrics.get("max_dd_pct"), 0.0)
    btc_obi_proxy = _btc_obi_proxy_from_report(report)
    btc_master_alert = bool(btc_obi_proxy is not None and btc_obi_proxy < float(btc_obi_pause_threshold))
    verified = bool((wr > min_wr_pct) and (odds > min_odds) and (recovery_factor > min_recovery_factor))
    return {
        "close_events": len(closes),
        "wr_pct": round(wr, 2),
        "odds": round(odds, 3),
        "recovery_factor": round(recovery_factor, 3),
        "ann_return_pct": round(ann_return_pct, 3),
        "max_dd_pct": round(max_dd_pct, 3),
        "btc_obi_proxy": (round(btc_obi_proxy, 4) if btc_obi_proxy is not None else None),
        "btc_master_alert": btc_master_alert,
        "verified": verified,
    }


def stage2_optimize(
    diag_payload: dict[str, Any],
    results_path: Path,
    catalog_path: Path,
    out_dir: Path,
    target_wr_below: float = 50.0,
    min_wr_pct: float = 60.0,
    min_odds: float = 2.0,
    min_recovery_factor: float = 2.5,
    btc_obi_pause_threshold: float = 0.4,
    alt_downweight_when_btc_alert: float = 0.5,
    sync_lock_hours: int = 48,
    sync_lock_fail_streak: int = 3,
) -> dict[str, Any]:
    results = _read_json(results_path)
    by_symbol = {str(x.get("symbol")).upper(): x for x in (results.get("results") or []) if isinstance(x, dict)}
    ranges = _load_catalog_ranges(catalog_path)
    sync_state_path = out_dir.parent / "sync_lock_state.json"
    sync_state = _load_sync_lock_state(sync_state_path)
    now_utc = datetime.now(tz=timezone.utc)
    symbol_state = sync_state.setdefault("symbols", {})
    out: list[dict[str, Any]] = []
    for d in diag_payload.get("coins", []):
        symbol = str(d.get("symbol", "")).upper()
        if _safe_float(d.get("wr_v8"), 999.0) >= target_wr_below:
            continue
        st = symbol_state.get(symbol) or {}
        lock_until_dt = _parse_iso_utc(st.get("lock_until_utc"))
        if lock_until_dt is not None and lock_until_dt > now_utc:
            out.append(
                {
                    "symbol": symbol,
                    "candidates": [],
                    "sync_lock": {
                        "locked": True,
                        "lock_until_utc": lock_until_dt.isoformat(),
                        "fail_streak": _safe_int(st.get("fail_streak"), 0),
                        "reason": str(st.get("reason") or "shadow_replay_failed_streak"),
                    },
                }
            )
            continue
        item = by_symbol.get(symbol) or {}
        strategy_json = item.get("strategy_json") or {}
        if not strategy_json:
            continue
        cands = _build_candidate_configs(strategy_json, ranges)
        one = {"symbol": symbol, "candidates": [], "sync_lock": {"locked": False, "fail_streak": _safe_int(st.get("fail_streak"), 0)}}
        for name, cfg in cands:
            f = out_dir / symbol / f"{name}.json"
            _write_json(f, cfg)
            eval_res = _eval_candidate_30d(
                symbol,
                f,
                min_wr_pct=min_wr_pct,
                min_odds=min_odds,
                min_recovery_factor=min_recovery_factor,
                btc_obi_pause_threshold=btc_obi_pause_threshold,
            )
            conviction = _conviction_from_eval(eval_res)
            if symbol != "BTCUSDT" and bool(eval_res.get("btc_master_alert")):
                raw_score = _safe_float(conviction.get("score"), 0.0)
                down = max(0.0, min(1.0, float(alt_downweight_when_btc_alert)))
                new_score = round(raw_score * down, 2)
                conviction = {
                    **conviction,
                    "score_raw": raw_score,
                    "score": new_score,
                    "band": ("heavy" if new_score > 70 else ("light" if new_score >= 60 else "block")),
                    "btc_master_downweight_applied": True,
                    "btc_master_downweight_factor": down,
                }
            one["candidates"].append(
                {
                    "name": name,
                    "file": str(f),
                    "params": cfg.get("signal", {}),
                    "eval_30d": eval_res,
                    "conviction_shadow": conviction,
                }
            )
        verified_now = [c for c in one["candidates"] if bool(((c.get("eval_30d") or {}).get("verified")))]
        prev_streak = _safe_int(st.get("fail_streak"), 0)
        cur_streak = 0 if verified_now else (prev_streak + 1)
        lock_until_new: datetime | None = None
        if cur_streak >= int(sync_lock_fail_streak):
            lock_until_new = now_utc + timedelta(hours=int(sync_lock_hours))
            cur_streak = 0
        symbol_state[symbol] = {
            "fail_streak": cur_streak,
            "last_checked_utc": now_utc.isoformat(),
            "lock_until_utc": (lock_until_new.isoformat() if lock_until_new else ""),
            "reason": ("shadow_replay_failed_streak" if lock_until_new else ""),
        }
        one["sync_lock"] = {
            "locked": bool(lock_until_new),
            "lock_until_utc": (lock_until_new.isoformat() if lock_until_new else ""),
            "fail_streak": cur_streak,
            "trigger_fail_streak": int(sync_lock_fail_streak),
        }
        out.append(one)
    payload = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "target_wr_below": target_wr_below,
        "hard_constraints": {
            "wr_gt": float(min_wr_pct),
            "odds_gt": float(min_odds),
            "recovery_factor_gt": float(min_recovery_factor),
        },
        "btc_master_fence": {
            "obi_pause_threshold": float(btc_obi_pause_threshold),
            "alt_downweight_factor": float(alt_downweight_when_btc_alert),
        },
        "sync_lock_fence": {
            "fail_streak_trigger": int(sync_lock_fail_streak),
            "lock_hours": int(sync_lock_hours),
        },
        "results": out,
    }
    _write_json(out_dir / "stage2_verified.json", payload)
    _write_json(sync_state_path, sync_state)
    return payload


def stage_blackbox(results_path: Path, out_dir: Path) -> dict[str, Any]:
    res = _read_json(results_path)
    rows = res.get("results") or []
    boxes: list[dict[str, Any]] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        boxes.append(_build_blackbox_item(item))
    payload = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "input_results": str(results_path),
        "blackboxes": boxes,
    }
    _write_json(out_dir / "stage1_blackbox.json", payload)
    return payload


def stage3_weekly_review(stage2_payload: dict[str, Any], out_path: Path) -> dict[str, Any]:
    decisions: list[dict[str, Any]] = []
    for item in stage2_payload.get("results", []):
        symbol = item.get("symbol")
        sync_lock = item.get("sync_lock") or {}
        if bool(sync_lock.get("locked")):
            decisions.append(
                {
                    "symbol": symbol,
                    "action": "Reject",
                    "reason": f"Sync lock active until {sync_lock.get('lock_until_utc')}.",
                    "selected_candidate": None,
                }
            )
            continue
        verified = [c for c in item.get("candidates", []) if ((c.get("eval_30d") or {}).get("verified"))]
        if verified:
            action = "Refine"
            pick = sorted(verified, key=lambda x: ((x.get("eval_30d") or {}).get("wr_pct", 0), (x.get("eval_30d") or {}).get("odds", 0)), reverse=True)[0]
            reason = "Found verified candidate in 30d shadow test (WR/Odds/RecoveryFactor hard constraints passed)."
        else:
            action = "Reject"
            pick = None
            reason = "No candidate passed WR>60, odds>2, and RecoveryFactor>2.5 in 30d shadow test."
        decisions.append({"symbol": symbol, "action": action, "reason": reason, "selected_candidate": pick})
    payload = {"generated_at_utc": datetime.now(tz=timezone.utc).isoformat(), "decisions": decisions}
    _write_json(out_path, payload)
    return payload


def main() -> int:
    logging.disable(logging.CRITICAL)
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default="outputs/v8_library_build/v8_run24_per_coin_20260429_052110/results.json")
    ap.add_argument("--catalog", default="outputs/v8_mother_catalog/latest.json")
    ap.add_argument("--loss-trades-dir", default="outputs/v8_loss_trades")
    ap.add_argument("--out-dir", default="outputs/hermes_pipeline")
    ap.add_argument("--target-wr-below", type=float, default=50.0)
    ap.add_argument("--min-wr-pct", type=float, default=60.0)
    ap.add_argument("--min-odds", type=float, default=2.0)
    ap.add_argument("--min-recovery-factor", type=float, default=2.5)
    ap.add_argument("--btc-obi-pause-threshold", type=float, default=0.4)
    ap.add_argument("--alt-downweight-when-btc-alert", type=float, default=0.5)
    ap.add_argument("--sync-lock-hours", type=int, default=48)
    ap.add_argument("--sync-lock-fail-streak", type=int, default=3)
    ap.add_argument("--use-llm", action="store_true", help="Stage1 调用 DeepSeek 官方 API 生成 llm_analysis")
    ap.add_argument(
        "--llm-model",
        default="",
        help="覆盖分流首选模型；留空则 DEEP_AUDIT 用 deepseek-v4-pro，再回退 v4 / preview / chat",
    )
    ap.add_argument("--mistake-book", default="docs/hermes_mistakes.md")
    args = ap.parse_args()

    out_dir = (ROOT / args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    blackbox = stage_blackbox((ROOT / args.results).resolve(), out_dir)
    diag = stage1_diagnose(
        (ROOT / args.results).resolve(),
        (ROOT / args.loss_trades_dir).resolve(),
        out_dir / "stage1_diagnosis.json",
        use_llm=bool(args.use_llm),
        llm_model=str(args.llm_model or ""),
        mistake_book_path=(ROOT / args.mistake_book).resolve(),
    )
    stage2 = stage2_optimize(
        diag,
        (ROOT / args.results).resolve(),
        (ROOT / args.catalog).resolve(),
        out_dir / "candidates",
        target_wr_below=float(args.target_wr_below),
        min_wr_pct=float(args.min_wr_pct),
        min_odds=float(args.min_odds),
        min_recovery_factor=float(args.min_recovery_factor),
        btc_obi_pause_threshold=float(args.btc_obi_pause_threshold),
        alt_downweight_when_btc_alert=float(args.alt_downweight_when_btc_alert),
        sync_lock_hours=int(args.sync_lock_hours),
        sync_lock_fail_streak=int(args.sync_lock_fail_streak),
    )
    stage3 = stage3_weekly_review(stage2, out_dir / "stage3_weekly_decision.json")
    print(
        json.dumps(
            {
                "ok": True,
                "out_dir": str(out_dir),
                "stage1_blackboxes": len(blackbox.get("blackboxes", [])),
                "stage1_coins": len(diag.get("coins", [])),
                "stage2_symbols": len(stage2.get("results", [])),
                "stage3_decisions": len(stage3.get("decisions", [])),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

