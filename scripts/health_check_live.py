#!/usr/bin/env python3
import argparse
import json
import os
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.v5_state_dir import resolve_v5_state_dir


def _read_json(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)

def _resolve_state_dir(raw: str) -> Path:
    v = str(raw or "").strip()
    if not v or v.lower() in {"auto", "default"}:
        return resolve_v5_state_dir()
    p = Path(v)
    if not p.is_absolute():
        p = (Path(__file__).resolve().parent.parent / p).resolve()
    return p

def _infer_expect_agents(*, state_dir: Path, state: dict) -> int:
    try:
        run_env_path = state_dir / "run_env.json"
        if run_env_path.exists():
            run_env = _read_json(run_env_path)
            syms = run_env.get("symbols")
            if isinstance(syms, list):
                n = len([s for s in syms if str(s).strip()])
                if n > 0:
                    return int(n)
    except Exception:
        pass
    try:
        agents = state.get("agents", {}) or {}
        if isinstance(agents, dict):
            n = len(agents)
            if n > 0:
                return int(n)
    except Exception:
        pass
    return 0


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--state-dir", default=os.environ.get("V5_STATE_DIR", "") or "auto")
    p.add_argument("--wait-seconds", type=float, default=120.0)
    p.add_argument("--poll-seconds", type=float, default=2.0)
    p.add_argument("--expect-agents", type=int, default=int(os.environ.get("V5_EXPECT_AGENTS", "0") or 0))
    p.add_argument("--max-state-age-seconds", type=float, default=15.0)
    p.add_argument("--require-balance", action="store_true", default=False)
    p.add_argument("--fail-on-reduce-only", action="store_true", default=bool(str(os.environ.get("V5_HEALTHCHECK_FAIL_ON_REDUCE_ONLY", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}))
    args = p.parse_args()

    state_dir = _resolve_state_dir(args.state_dir)
    state_path = state_dir / "state.json"
    run_env_path = state_dir / "run_env.json"
    event_state_path = state_dir / "event_state.json"

    t0 = time.time()
    last_err = ""
    while True:
        now = time.time()
        if now - t0 > float(args.wait_seconds):
            msg = {
                "ok": False,
                "reason": "timeout",
                "last_err": last_err,
                "state_path": str(state_path),
            }
            print(json.dumps(msg, ensure_ascii=False))
            return 2

        try:
            if not state_path.exists():
                last_err = "state.json missing"
                time.sleep(float(args.poll_seconds))
                continue

            s = _read_json(state_path)
            last_update = float(s.get("last_update", 0) or 0.0)
            age = now - last_update if last_update > 0 else 1e9
            agents = s.get("agents", {}) or {}
            agent_n = len(agents) if isinstance(agents, dict) else 0
            mode = (s.get("event_state", {}) or {}).get("mode") or ""
            bal = s.get("balance", {}) or {}
            total_balance = float(bal.get("total_balance", 0) or 0.0)
            expect_agents = int(args.expect_agents or 0)
            if expect_agents <= 0:
                expect_agents = _infer_expect_agents(state_dir=state_dir, state=s)

            if age > float(args.max_state_age_seconds):
                last_err = f"state too old age={age:.1f}s"
                time.sleep(float(args.poll_seconds))
                continue
            if expect_agents > 0 and agent_n < int(expect_agents):
                last_err = f"agents not ready {agent_n}/{int(expect_agents)}"
                time.sleep(float(args.poll_seconds))
                continue
            if str(mode).upper() == "REDUCE_ONLY" and bool(args.fail_on_reduce_only):
                last_err = "event_state REDUCE_ONLY"
                time.sleep(float(args.poll_seconds))
                continue
            if args.require_balance:
                if total_balance <= 0:
                    last_err = "balance not synced"
                    time.sleep(float(args.poll_seconds))
                    continue

            env_drift: list = []
            try:
                from engine.run_env_snapshot import dotenv_drift, parse_dotenv
                if run_env_path.exists():
                    run_env = _read_json(run_env_path)
                    dotenv = parse_dotenv(str(REPO_ROOT / ".env"))
                    env_drift = dotenv_drift(run_env, dotenv)
            except Exception:
                env_drift = []
            if env_drift:
                last_err = "env_drift " + ",".join(str(x.get("key") or "") for x in env_drift[:8])
                time.sleep(float(args.poll_seconds))
                continue

            out = {
                "ok": True,
                "state_age_s": round(age, 3),
                "agents": agent_n,
                "expect_agents": int(expect_agents),
                "mode": mode,
                "total_balance": total_balance,
                "state_path": str(state_path),
                "run_env_path": str(run_env_path),
                "event_state_path": str(event_state_path),
                "env_drift": env_drift,
            }
            print(json.dumps(out, ensure_ascii=False))
            return 0
        except Exception as e:
            last_err = f"{type(e).__name__}:{e}"
            time.sleep(float(args.poll_seconds))


if __name__ == "__main__":
    raise SystemExit(main())
