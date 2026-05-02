from __future__ import annotations

import json
import os
import time
from collections import Counter, defaultdict
from pathlib import Path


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


def _fmt_ts(ts: float) -> str:
    if not ts:
        return ""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def _norm_reason(s: str, limit: int = 90) -> str:
    s = (s or "").strip().replace("\n", " ")
    if len(s) > limit:
        return s[:limit] + "…"
    return s


def main() -> int:
    try:
        import main_v5

        expected_symbols = [str(s).upper() for s in (getattr(main_v5, "DEFAULT_SYMBOLS", []) or [])]
    except Exception:
        expected_symbols = []

    state_path = _get_state_path()
    if not state_path.exists():
        print(f"ERROR: state.json not found: {state_path}")
        return 2

    with open(state_path, "r", encoding="utf-8") as f:
        state = json.load(f)

    signals = state.get("signals", []) or []
    now = time.time()
    since_h = float(os.environ.get("SINCE_HOURS", "24") or 24)
    since_ts = now - since_h * 3600.0

    by_symbol_action: dict[str, Counter] = defaultdict(Counter)
    by_symbol_side: dict[str, Counter] = defaultdict(Counter)
    by_symbol_reason: dict[str, Counter] = defaultdict(Counter)
    last_seen: dict[str, float] = {}

    for r in signals:
        sym = str(r.get("symbol", "") or "").upper()
        ts = float(r.get("timestamp", 0.0) or 0.0)
        if ts < since_ts:
            continue
        action = str(r.get("action", "") or "").lower()
        side = str(r.get("side", "") or "").upper()
        reason = _norm_reason(str(r.get("reject_reason", "") or ""))
        by_symbol_action[sym][action] += 1
        if side:
            by_symbol_side[sym][side] += 1
        if action in {"rejected", "cooldown", "filtered", "pending"}:
            if reason:
                by_symbol_reason[sym][reason] += 1
        prev = last_seen.get(sym, 0.0)
        if ts > prev:
            last_seen[sym] = ts

    symbols = expected_symbols if expected_symbols else sorted(by_symbol_action.keys())

    print(f"state_path={state_path}")
    print(f"window=last {since_h:.0f}h  since={_fmt_ts(since_ts)}")
    print("")
    for sym in symbols:
        act = by_symbol_action.get(sym, Counter())
        sd = by_symbol_side.get(sym, Counter())
        lr = last_seen.get(sym, 0.0)
        total = sum(act.values())
        if total == 0:
            print(f"{sym:10s} total=0")
            continue
        top_reasons = by_symbol_reason.get(sym, Counter()).most_common(3)
        top_reasons_s = " | ".join([f"{n}×{k}" for k, n in top_reasons]) if top_reasons else ""
        print(
            f"{sym:10s} total={total:4d} "
            f"executed={act.get('executed',0):3d} rejected={act.get('rejected',0):3d} cooldown={act.get('cooldown',0):3d} "
            f"filtered={act.get('filtered',0):3d} pending={act.get('pending',0):3d} "
            f"side={dict(sd)} last={_fmt_ts(lr)}"
        )
        if top_reasons_s:
            print(f"           top_rejects: {top_reasons_s}")

    print("")
    print("global_top_rejects:")
    global_reasons = Counter()
    for rc in by_symbol_reason.values():
        global_reasons.update(rc)
    for reason, n in global_reasons.most_common(25):
        print(f"{n:4d}  {reason}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

