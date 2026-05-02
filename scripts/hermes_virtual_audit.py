from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.hermes_stoploss_audit import maybe_stoploss_audit


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
        if x != x:
            return default
        return x
    except Exception:
        return default


def _side_norm(side: str) -> str:
    s = str(side or "").upper().strip()
    if s in {"BUY", "LONG"}:
        return "LONG"
    if s in {"SELL", "SHORT"}:
        return "SHORT"
    return s or "LONG"


def _target_mark_price(*, entry_price: float, leverage: float, side: str, step_pct: float) -> float:
    ep = float(entry_price or 0.0)
    lev = float(leverage or 0.0)
    if ep <= 0 or lev <= 0:
        return 0.0
    ml = float(step_pct) / 100.0
    dist = ml * ep / lev
    if _side_norm(side) == "SHORT":
        return ep + dist
    return ep - dist


def main() -> int:
    p = argparse.ArgumentParser(description="Hermes 虚空审计模式：对持仓/候选币模拟 -10/-20/-35/-50/-70 档位并输出决策")
    p.add_argument("--state-json", type=str, default=str(ROOT / "state_live" / "state.json"))
    p.add_argument("--symbols", type=str, default="", help="逗号分隔；为空则使用 state.json 的 exchange_positions")
    p.add_argument("--steps", type=str, default="10,20,35,50,70")
    p.add_argument("--use-llm", action="store_true")
    p.add_argument("--out-dir", type=str, default=str(ROOT / "outputs" / "hermes_virtual_audit"))
    args = p.parse_args()

    state = json.loads(Path(args.state_json).read_text(encoding="utf-8"))
    ex_pos = state.get("exchange_positions") or {}
    agents = state.get("agents") or {}

    steps = []
    for raw in str(args.steps or "").split(","):
        raw = raw.strip()
        if not raw:
            continue
        try:
            steps.append(float(raw))
        except Exception:
            continue
    if not steps:
        steps = [10.0, 20.0, 35.0, 50.0, 70.0]

    if str(args.symbols or "").strip():
        want = [s.strip().upper() for s in str(args.symbols).split(",") if s.strip()]
    else:
        want = [str(k).upper().strip() for k in ex_pos.keys()]

    ts = int(time.time() * 1000)
    out_dir = Path(args.out_dir) / f"run_{ts}"
    out_dir.mkdir(parents=True, exist_ok=True)

    os.environ["V5_HERMES_STOPLOSS_ENABLE"] = "1"
    os.environ["V5_HERMES_STOPLOSS_USE_LLM"] = "1" if bool(args.use_llm) else "0"
    os.environ["V5_STATE_DIR"] = str(out_dir)

    results: list[dict[str, Any]] = []
    score_template: list[dict[str, Any]] = []

    now = time.time()
    bar_ts_ms = int(now * 1000)

    for sym in want:
        p0 = ex_pos.get(sym)
        if not isinstance(p0, dict):
            continue
        qty = _safe_float(p0.get("quantity"), 0.0)
        if abs(qty) <= 1e-12:
            continue
        coin = str(sym).replace("USDT", "").upper()
        side = _side_norm(str(p0.get("side") or ""))
        ep = _safe_float(p0.get("entry_price"), 0.0)
        sl0 = 0.0
        isl0 = 0.0
        lev = _safe_float(p0.get("leverage"), 0.0)
        mp_now = _safe_float(p0.get("mark_price"), 0.0)
        a0 = agents.get(sym) or {}
        v5s = (a0.get("v5_state") or {}) if isinstance(a0, dict) else {}
        ind = (v5s.get("indicators") or {}) if isinstance(v5s, dict) else {}

        snapshot_extra = {}
        for k in ("symbol_bias", "omega", "vol_ratio", "h_max_4h", "l_min_4h"):
            if k in ind:
                snapshot_extra[k] = ind.get(k)

        pos_id = f"{coin}:{ts}"
        for step in steps:
            mp = _target_mark_price(entry_price=ep, leverage=lev, side=side, step_pct=step)
            if mp <= 0:
                continue
            d = maybe_stoploss_audit(
                coin=coin,
                side=side,
                pos_id=pos_id,
                entry_price=ep,
                mark_price=mp,
                stop_loss=sl0,
                initial_stop_loss=isl0,
                best_r=0.0,
                best_gain_pct=0.0,
                hold_bars=0,
                bar_ts_ms=bar_ts_ms,
                now_ts=now,
                leverage=lev,
                last_step_pct=0.0,
                last_audit_ts=0.0,
                policy_llm_enabled=bool(args.use_llm),
                snapshot_extra={**snapshot_extra, "mark_price_now": mp_now},
            )
            if d is None:
                continue
            rec = {
                "symbol": sym,
                "coin": coin,
                "side": side,
                "entry_price": ep,
                "mark_price_now": mp_now,
                "leverage": lev,
                "sim_step_pct": float(step),
                "sim_mark_price": float(mp),
                "audit_id": d.audit_id,
                "score": d.score,
                "decision": d.decision,
                "tighten_pct": d.tighten_pct,
                "model_used": d.model_used,
                "reason": d.reason,
            }
            results.append(rec)
            score_template.append({"audit_id": d.audit_id, "human_score_0_100": None, "note": ""})

    payload = {
        "generated_at_ts": float(time.time()),
        "state_json": str(Path(args.state_json)),
        "catalog_id": str((state.get("run_env") or {}).get("catalog_id") or ""),
        "param_hash": str((state.get("run_env") or {}).get("param_hash") or ""),
        "symbols": want,
        "steps": steps,
        "use_llm": bool(args.use_llm),
        "results": results,
        "score_template": score_template,
    }

    (out_dir / "virtual_audit_results.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "human_scores_template.json").write_text(json.dumps(score_template, ensure_ascii=False, indent=2), encoding="utf-8")
    print(str(out_dir / "virtual_audit_results.json"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

