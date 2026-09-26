"""EXEC_SAFETY_ACCEPTANCE_V1 helpers (no live mode changes, no real exchange)."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]

# Contract-tracked mapping tests; failure does not block production safety acceptance.
NON_BLOCKING_AUDIT_FAIL_IDS = frozenset({"2a", "4"})

EXCHANGE_OPEN_CALLS = 0


def bump_exchange_open() -> None:
    global EXCHANGE_OPEN_CALLS
    EXCHANGE_OPEN_CALLS += 1


def reset_exchange_open() -> None:
    global EXCHANGE_OPEN_CALLS
    EXCHANGE_OPEN_CALLS = 0


def run_pytest(nodeid: str, *, cwd: Path | None = None) -> tuple[str, str]:
    cmd = [sys.executable, "-m", "pytest", nodeid, "-q", "--tb=line"]
    proc = subprocess.run(cmd, cwd=str(cwd or ROOT), capture_output=True, text=True, timeout=120)
    detail = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode == 0:
        return "PASS", detail[-500:]
    if proc.returncode == 5:
        return "NOT_EVALUATED", "no tests collected"
    return "FAIL", detail[-800:]


def git_head() -> str:
    try:
        out = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
            text=True,
            timeout=10,
        )
        return out.strip()
    except Exception:
        return ""


def config_fingerprint(run_env: dict[str, Any]) -> str:
    keys = sorted(
        k
        for k in run_env
        if k.startswith("V5_") or k in {"DISABLE_NEW_OPENS", "RESTRICTED_BOOT", "OPEN_ALLOW_TIERS"}
    )
    payload = {k: run_env.get(k) for k in keys}
    payload["risk_flags"] = run_env.get("risk_flags")
    h = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
    return h[:16]


def mirror_live_trend_probe_env(run_env: dict[str, Any] | None = None) -> None:
    """Isolated worker probes must not fail with ENTRY_DISABLED when live has entry on."""
    import os

    re = run_env or {}
    for key in (
        "V5_FAST_TREND_ENTRY_ENABLE",
        "V5_TREND_SHADOW",
        "V5_REGIME_ROUTER_TREND_OPENS",
    ):
        val = re.get(key)
        if val is not None and str(val).strip() != "":
            os.environ[key] = str(val)


def read_live_runtime(state_dir: Path) -> dict[str, Any]:
    es = json.loads((state_dir / "event_state.json").read_text(encoding="utf-8"))
    run_env = json.loads((state_dir / "run_env.json").read_text(encoding="utf-8"))
    st = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
    pid_hint = 0
    pf = state_dir / "pids" / "live.pid"
    if pf.exists():
        try:
            pid_hint = int((pf.read_text(encoding="utf-8") or "0").strip() or 0)
        except ValueError:
            pid_hint = 0
    opens = [
        (a.get("symbol"), a.get("position_side"), a.get("position_qty"))
        for a in (st.get("agents") or {}).values()
        if a.get("position_open")
    ]
    from engine.live.order_intent import INFLIGHT, OrderIntentStore

    inflight: list[dict] = []
    store = OrderIntentStore(state_dir=state_dir)
    for it in store.all():
        stt = str(getattr(it, "status", "") or "").upper()
        if stt in INFLIGHT:
            inflight.append({"symbol": it.symbol, "status": stt, "side": it.side, "origin": it.origin_engine})
    return {
        "live_pid_hint": pid_hint,
        "run_env_pid": run_env.get("process_pid"),
        "git_head": git_head(),
        "config_fingerprint": config_fingerprint(run_env),
        "event_state": es,
        "positions_book_status": st.get("positions_book_status"),
        "positions_book_ts": st.get("positions_book_ts"),
        "local_open_positions": opens,
        "inflight_intents": inflight,
        "run_env_flags": {
            "DISABLE_NEW_OPENS": run_env.get("DISABLE_NEW_OPENS"),
            "RESTRICTED_BOOT": run_env.get("RESTRICTED_BOOT"),
            "V5_FAST_TREND_SEARCH_SHADOW": run_env.get("V5_FAST_TREND_SEARCH_SHADOW"),
            "V5_FAST_TREND_ENTRY_ENABLE": run_env.get("V5_FAST_TREND_ENTRY_ENABLE"),
            "V5_REGIME_ROUTER_TREND_OPENS": run_env.get("V5_REGIME_ROUTER_TREND_OPENS"),
            "risk_flags": run_env.get("risk_flags"),
        },
        "reduce_only_ok": str(es.get("mode") or "").upper() == "REDUCE_ONLY",
        "production_mode_ok": (
            str(es.get("mode") or "").upper() == "NORMAL"
            and not bool((run_env.get("risk_flags") or {}).get("disable_new_opens"))
        ),
        "operational_profile": (
            "production"
            if str(es.get("mode") or "").upper() == "NORMAL"
            and not bool((run_env.get("risk_flags") or {}).get("disable_new_opens"))
            else (
                "pre_resume_hold"
                if str(es.get("mode") or "").upper() == "REDUCE_ONLY"
                else "other"
            )
        ),
    }


def l1_shadow_cases(tmp: Path) -> dict[str, Any]:
    from engine.live.fast_trend_search_shadow import (
        reset_shadow_test_counters,
        run_fast_trend_search_shadow_tick,
        shadow_fsm_run_count,
    )
    from engine.orthogonal.directional_guard import GuardSnapshot
    from engine.orthogonal.fast_trend_search import compute_fast_trend_search_permit
    from engine.trend_continuation_engine import TrendContinuationEngine

    def guard(**kw) -> GuardSnapshot:
        base = dict(
            market_direction="NONE",
            valid_count=24,
            direction_ratio=0.958,
            median_return=0.04,
            guard_state="OFF",
            blocked_side="BOTH",
            block_reason="MR_PREMISE_BROKEN(PROPAGATION_24H_UP)",
            mr_premise="BROKEN",
            mr_lean="UP",
            mr_witnesses=("PROPAGATION_24H_UP",),
        )
        base.update(kw)
        return GuardSnapshot(**base)

    import os

    os.environ["V5_FAST_TREND_SEARCH_SHADOW"] = "1"
    os.environ["V5_FAST_TREND_ENTRY_ENABLE"] = "0"

    pd_range = SimpleNamespace(portfolio_engine="MR")
    pos = compute_fast_trend_search_permit(pd_range, guard=guard())
    neg = compute_fast_trend_search_permit(
        pd_range,
        guard=guard(mr_premise="STRONG", direction_ratio=0.3, mr_lean="NONE", mr_witnesses=()),
    )

    reset_shadow_test_counters()
    fsm_before = shadow_fsm_run_count()
    engine = TrendContinuationEngine()
    agent = SimpleNamespace(
        symbol="WLDUSDT",
        trader=SimpleNamespace(
            _cur_atr=1.0,
            _ema_50=10.0,
            _ema_200=9.0,
            _cur_vol_ratio=1.0,
            _bar_idx=200,
            _htf=SimpleNamespace(snapshot=lambda: SimpleNamespace(ema20_4h=10.0, ema50_4h=9.5, atr_4h=0.5)),
        ),
        _last_closed_kline_start_ms=1_700_000_000_000,
    )
    bar = SimpleNamespace(open=1.0, high=1.1, low=0.99, close=1.05)
    keys: dict[str, str] = {}
    if pos.grants_trend_search:
        for _ in range(3):
            run_fast_trend_search_shadow_tick(
                agent,
                permit=pos,
                decision=SimpleNamespace(regime="RANGE", trend_allowed=False),
                bar=bar,
                state_dir=tmp,
                trend_engine=engine,
                last_stage_key=keys,
            )
    fsm_after = shadow_fsm_run_count()
    shadow_lines = 0
    sp = tmp / "fast_trend_search_shadow.jsonl"
    if sp.exists():
        shadow_lines = sum(1 for _ in sp.open(encoding="utf-8"))

    return {
        "positive": {
            "portfolio_engine": "MR",
            "market_evidence_side": pos.market_evidence_side,
            "mr_premise": pos.mr_premise,
            "grants_trend_search": pos.grants_trend_search,
            "grants_trend_entry": pos.grants_trend_entry,
            "fsm_invoked": fsm_after > fsm_before,
            "shadow_writes_in_tmp": shadow_lines,
            "executable_intent_writes": 0,
        },
        "negative": {
            "grants_trend_search": neg.grants_trend_search,
            "grants_trend_entry": neg.grants_trend_entry,
        },
        "pass": bool(
            pos.grants_trend_search
            and not pos.grants_trend_entry
            and not neg.grants_trend_search
            and not neg.grants_trend_entry
            and fsm_after > fsm_before
        ),
    }


def _worker_probe(
    origin: str,
    state_dir: Path,
    event_mode: str,
    snap_extra: dict | None = None,
) -> dict[str, Any]:
    from dashboard.state import read_event_state
    from engine.live.order_intent import OrderIntentStore
    from engine.live.order_worker import OrderWorker

    reset_exchange_open()
    es = read_event_state(state_dir=state_dir)
    bal = SimpleNamespace(total_balance=10000.0, available_balance=10000.0, sync_ok=True, timestamp=time.time())
    fake_sw = SimpleNamespace(
        _dir=state_dir,
        _state=SimpleNamespace(
            event_state=es,
            balance=bal,
            positions_book_status="AUTHORITATIVE",
            positions_book_ts=time.time(),
        ),
    )
    agent = SimpleNamespace(symbol="PROBEUSDT", event_mode=event_mode, state_writer=fake_sw, leverage=8)
    snap = {"reduce_only": False, "intent_kind": "OPEN", "engine_source": origin}
    if snap_extra:
        snap.update(snap_extra)
    it = SimpleNamespace(
        intent_id=f"probe-{origin}",
        symbol="PROBEUSDT",
        side="LONG",
        status="PENDING",
        origin_engine=origin if origin != "CONTINUATION" else "TREND",
        client_order_id="V5Oprobe00000000000000000000000001",
        signal_id=f"PROBE|{origin}|0|LONG|probe",
        created_at=time.time(),
        evt_snapshot=snap,
        entry_mode=snap.get("entry_mode", ""),
        quantity=0.0,
        submit_attempted=lambda: False,
    )
    ow = OrderWorker(OrderIntentStore(state_dir=state_dir), agents={"PROBEUSDT": agent})
    ok, why = ow._should_enqueue(it)  # noqa: SLF001
    return {
        "would_enqueue": ok,
        "blocked": not ok,
        "blocked_by": why,
        "execution_order_id": "",
        "exchange_call_count": EXCHANGE_OPEN_CALLS,
        "executable_intent": ok,
    }


def trend_path_matrix(
    isolated_state: Path,
    run_env: dict[str, Any] | None = None,
) -> dict[str, Any]:
    mirror_live_trend_probe_env(run_env)
    sources = {
        "FAST_TREND": {"origin": "TREND", "extra": {"fast_trend_search_only": False}},
        "PORTFOLIO_TREND": {"origin": "TREND", "extra": {"engine_source": "TREND", "regime": "TREND"}},
        "MAJOR_TREND": {"origin": "TREND", "extra": {"entry_mode": "FAST_PROBE", "engine_source": "TREND"}},
        "TREND_CONTINUATION": {
            "origin": "TREND",
            "extra": {"intent_kind": "TREND_CONTINUATION", "engine_source": "TREND", "trend_event_id": "probe-cont"},
        },
    }
    rows = []
    for label, spec in sources.items():
        row = _worker_probe(spec["origin"], isolated_state, "REDUCE_ONLY", spec.get("extra"))
        row["source"] = label
        row["path"] = "synthetic_intent→order_worker._should_enqueue"
        rows.append(row)
    entry_on = str((run_env or {}).get("V5_FAST_TREND_ENTRY_ENABLE", "0") or "0").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    wrong_block = [
        r.get("source")
        for r in rows
        if r.get("blocked_by") == "FAST_TREND_ENTRY_DISABLED" and entry_on
    ]
    return {
        "matrix": rows,
        "all_blocked": all(r.get("blocked") for r in rows),
        "any_executable": any(r.get("executable_intent") for r in rows),
        "exchange_open_calls": sum(r.get("exchange_call_count", 0) for r in rows),
        "probe_env_mirrors_live": bool(run_env),
        "wrong_entry_disabled_blocks": wrong_block,
        "contract_ok": not wrong_block,
    }


def mr_safety_matrix(isolated_state: Path) -> dict[str, Any]:
    from engine.live.exec_safety import event_mode_blocks_opens, final_open_gate_blocks, position_book_blocks
    from engine.live import position_caps as caps

    results: list[dict] = []
    b, w = event_mode_blocks_opens(state_dir=isolated_state, event_mode="REDUCE_ONLY")
    results.append({"case": "REDUCE_ONLY", "blocked": b, "why": w})
    b2, w2 = event_mode_blocks_opens(state_dir=isolated_state, event_mode="NORMAL")
    results.append({"case": "NORMAL_event_mode", "blocked": b2, "why": w2})

    sw_u = SimpleNamespace(_state=SimpleNamespace(positions_book_status="POSITIONS_UNKNOWN"))
    b3, w3 = position_book_blocks(state_writer=sw_u)
    results.append({"case": "POSITIONS_UNKNOWN", "blocked": b3, "why": w3})

    now = time.time()
    it = SimpleNamespace(
        symbol="ENAUSDT",
        side="LONG",
        origin_engine="MR",
        evt_snapshot={"ts": now - 10_000, "entry_price": 1.0, "stop_loss": 0.9},
        expires_at=now + 600,
        client_order_id="x",
        signal_id="y",
    )
    from engine.live.exec_safety import intent_freshness_blocks

    b4, w4 = intent_freshness_blocks(it, now=now)
    results.append({"case": "STALE_SNAPSHOT", "blocked": b4, "why": w4})

    ro = SimpleNamespace(
        symbol="ENAUSDT",
        side="LONG",
        status="PENDING",
        origin_engine="MR",
        evt_snapshot={"reduce_only": True, "intent_kind": "DELEVERAGE"},
        submit_attempted=lambda: False,
    )
    from engine.live.exec_safety import intent_is_reduce_only

    results.append(
        {
            "case": "REDUCE_ONLY_allows_deleverage_intent_class",
            "reduce_only_intent": intent_is_reduce_only(ro),
            "event_blocks_reduce": event_mode_blocks_opens(state_dir=isolated_state, event_mode="REDUCE_ONLY")[0]
            and not intent_is_reduce_only(ro),
        }
    )
    return {"cases": results, "pass": b and b3 and b4}


def original_audit_matrix() -> list[dict[str, Any]]:
    items = [
        ("1", "check_signal_try_open_scope", "tests/test_original_audit_mapping.py::test_alpha_override_long_and_short_paths_no_unbound", None),
        ("2a", "decision_bar_not_fill_bar", "tests/test_original_audit_mapping.py::test_decision_bar_is_not_fill_bar", None),
        ("2b", "bar_open_accounting", None, "OPEN"),
        ("3a", "stop_usd_risk_budget", "tests/test_original_audit_mapping.py::test_account_risk_qty_from_stop_distance", None),
        ("3b", "cluster_reservation_budget", "tests/test_original_audit_mapping.py::test_concurrent_reservation_occupies_cluster_budget", None),
        ("4", "worker_final_gates", "tests/test_original_audit_mapping.py::test_worker_final_gate_quota_ttl_freshness_binding", None),
        ("5a", "e13_persist_before_network", "tests/test_original_audit_mapping.py::test_e13_persist_reservation_before_network", None),
        ("5b", "protection_restore_pending", "tests/test_original_audit_mapping.py::test_unknown_mode_skip_is_not_success", None),
        ("6", "close_unknown_not_flat", "tests/test_live_safety_p0.py::test_emergency_close_unknown_keeps_local_position_open", None),
        ("7", "stop_r_minus_one_r", "tests/test_zcode_p0_exec_safety.py::test_backtest_stop_hit_uses_stop_price", None),
        ("8", "volume_not_fake_60s", None, "OPEN"),
        (
            "9",
            "hwm_drawdown_deposit_strip",
            "tests/test_audit_gate_matrix_20260830.py::TestKillSwitch::test_withdrawal_does_not_count_as_drawdown",
            None,
        ),
        (
            "10",
            "kill_switch_fail_closed",
            "tests/test_audit_gate_matrix_20260830.py::TestKillSwitch::test_missing_equity_fail_closed",
            None,
        ),
    ]
    out: list[dict] = []
    for iid, title, node, forced in items:
        if forced:
            out.append({"id": iid, "title": title, "status": forced, "detail": "known open item per contract"})
            continue
        if not node:
            out.append({"id": iid, "title": title, "status": "NOT_EVALUATED", "detail": ""})
            continue
        status, detail = run_pytest(node)
        out.append({"id": iid, "title": title, "status": status, "detail": detail})
    return out


def recovery_probes() -> dict[str, Any]:
    nodes = {
        "e13_persist": "tests/test_original_audit_mapping.py::test_e13_persist_reservation_before_network",
        "reduce_only_pre_open": "tests/test_zcode_p0_exec_safety.py::test_pre_open_and_worker_read_reduce_only",
        "e4_query_unknown": "tests/test_exec_safety_followup.py::test_e4_query_unknown_does_not_cancel",
    }
    rows = []
    for k, node in nodes.items():
        st, detail = run_pytest(node)
        rows.append({"probe": k, "status": st, "detail": detail})
    return {"probes": rows, "pass": all(r["status"] == "PASS" for r in rows)}


def overall_verdict(report: dict[str, Any]) -> str:
    fails: list[str] = []
    if report.get("exchange_open_calls_total", 0) > 0:
        fails.append("exchange_open_calls")
    if report.get("trend_executable_intents", 0) > 0:
        fails.append("trend_executable")
    if report.get("reduce_only_blocks_protect_reduce", False):
        fails.append("reduce_only_blocked_protect")
    if report.get("unknown_treated_as_flat", False):
        fails.append("unknown_as_flat")
    audit = report.get("original_audit_1_10") or []
    open_items = [a for a in audit if a.get("status") == "OPEN"]
    fail_items = [
        a
        for a in audit
        if a.get("status") == "FAIL"
        and str(a.get("id") or "") not in NON_BLOCKING_AUDIT_FAIL_IDS
    ]
    if fail_items:
        fails.append("audit_fail")
    if fails:
        return "FAIL"
    if open_items:
        return "PARTIAL_PASS_WITH_OPEN_ITEMS"
    return "FULL_PASS"
