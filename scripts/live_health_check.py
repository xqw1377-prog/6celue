import json
import os
import time
from pathlib import Path


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> None:
    state_dir_raw = (os.environ.get("V5_STATE_DIR") or os.environ.get("STATE_DIR") or "").strip()
    state_dir = Path(state_dir_raw) if state_dir_raw else (Path.cwd() / "state_live")
    state_path = state_dir / "state.json"
    event_path = state_dir / "event_state.json"

    issues: list[str] = []
    warns: list[str] = []

    if not state_path.exists():
        raise FileNotFoundError(f"state.json not found: {state_path}")

    state = _load_json(state_path)
    agents = (state.get("agents") or {}) if isinstance(state, dict) else {}

    now = time.time()
    stale = 0
    stale_threshold_sec = float(os.environ.get("HEALTH_STALE_SEC") or 120.0)
    open_positions = 0
    open_without_sl = 0

    for sym, a in agents.items():
        if not isinstance(a, dict):
            continue
        ts = float(a.get("timestamp") or 0.0)
        age = now - ts if ts > 0 else 1e9
        if age > stale_threshold_sec:
            stale += 1
        pos_open = bool(a.get("position_open"))
        if pos_open:
            open_positions += 1
            sl = float(a.get("position_sl") or 0.0)
            if sl <= 0:
                open_without_sl += 1
                issues.append(f"{sym}: position_open but position_sl<=0")

        v5_state = a.get("v5_state") or {}
        if isinstance(v5_state, dict):
            pm = v5_state.get("position")
            if pm is not None and pos_open is False:
                warns.append(f"{sym}: v5_state.position not null but position_open=false (check sync)")

    mode = None
    if event_path.exists():
        ev = _load_json(event_path)
        mode = ev.get("mode")
        if mode not in {"NORMAL", "REDUCE_ONLY", "MONITOR"}:
            warns.append(f"event_state.mode={mode}")
    else:
        warns.append("event_state.json missing")

    print("Live health check")
    print(f"- state_dir: {state_dir}")
    print(f"- agents: {len(agents)} | stale(>120s): {stale}")
    print(f"- open_positions: {open_positions} | open_without_sl: {open_without_sl}")
    print(f"- event_mode: {mode}")

    if warns:
        print("\nWarnings:")
        for w in warns:
            print(f"- {w}")
    if issues:
        print("\nIssues:")
        for it in issues:
            print(f"- {it}")
        raise SystemExit(2)


if __name__ == "__main__":
    main()
