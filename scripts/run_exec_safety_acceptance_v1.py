#!/usr/bin/env python3
"""EXEC_SAFETY_ACCEPTANCE_V1 — prove safety boundaries without live mode change or real exchange opens."""
from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

sys.path.insert(0, str(ROOT / "scripts"))
from exec_safety_acceptance_v1_lib import (  # noqa: E402
    NON_BLOCKING_AUDIT_FAIL_IDS,
    ROOT as _ROOT,
    config_fingerprint,
    git_head,
    l1_shadow_cases,
    mr_safety_matrix,
    original_audit_matrix,
    recovery_probes,
    overall_verdict,
    read_live_runtime,
    trend_path_matrix,
)

STATE_LIVE = _ROOT / "state_live"
OUT = STATE_LIVE / "acceptance"


def _write_json(path: Path, obj: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")


def _isolated_probe_state() -> Path:
    d = OUT / "_probe_state_isolated"
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True, exist_ok=True)
    es = json.loads((STATE_LIVE / "event_state.json").read_text(encoding="utf-8"))
    (d / "event_state.json").write_text(json.dumps(es, ensure_ascii=False), encoding="utf-8")
    (d / "order_intents.json").write_text(
        json.dumps({"version": 1, "intents": []}, ensure_ascii=False),
        encoding="utf-8",
    )
    return d


def _render_md(report: dict) -> str:
    v = report.get("verdict", "FAIL")
    lines = [
        "# EXEC_SAFETY_ACCEPTANCE_V1",
        "",
        f"**Verdict:** `{v}`",
        f"**Generated:** {report.get('generated_at')}",
        "",
        "## Runtime (live read-only)",
        "",
        f"- PID hint: {report.get('runtime_fingerprint', {}).get('live_pid_hint')}",
        f"- Event mode: {report.get('runtime_fingerprint', {}).get('event_state', {}).get('mode')}",
        f"- Production profile OK: {report.get('runtime_fingerprint', {}).get('production_mode_ok')}",
        f"- Operational profile: {report.get('runtime_fingerprint', {}).get('operational_profile')}",
        f"- Config fingerprint: {report.get('runtime_fingerprint', {}).get('config_fingerprint')}",
        "",
        "## Modules",
        "",
    ]
    for name, mod in (report.get("modules") or {}).items():
        lines.append(f"### {name}")
        lines.append(f"- pass: `{mod.get('pass', mod.get('all_blocked', 'n/a'))}`")
        if mod.get("note"):
            lines.append(f"- note: {mod['note']}")
        lines.append("")
    lines.append("## Original audit 1–10")
    lines.append("")
    lines.append("| ID | Title | Status |")
    lines.append("|----|-------|--------|")
    for row in report.get("original_audit_1_10") or []:
        lines.append(f"| {row.get('id')} | {row.get('title')} | {row.get('status')} |")
    lines.append("")
    lines.append("## Hard fail rules")
    lines.append("")
    for r in report.get("hard_fail_triggers") or []:
        lines.append(f"- {r}")
    return "\n".join(lines) + "\n"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    isolated = _isolated_probe_state()
    tmp_l1 = OUT / "_l1_shadow_tmp"
    if tmp_l1.exists():
        shutil.rmtree(tmp_l1, ignore_errors=True)
    tmp_l1.mkdir(parents=True, exist_ok=True)

    run_env = json.loads((STATE_LIVE / "run_env.json").read_text(encoding="utf-8"))
    from exec_safety_acceptance_v1_lib import mirror_live_trend_probe_env  # noqa: E402

    mirror_live_trend_probe_env(run_env)
    runtime = read_live_runtime(STATE_LIVE)
    boot_ts = float(run_env.get("boot_wall_ts") or run_env.get("generated_at") or 0)
    shadow_live = STATE_LIVE / "fast_trend_search_shadow.jsonl"
    shadow_lines = sum(1 for _ in shadow_live.open(encoding="utf-8", errors="replace")) if shadow_live.exists() else 0

    l1 = l1_shadow_cases(tmp_l1)
    trend = trend_path_matrix(isolated, run_env=run_env)
    mr = mr_safety_matrix(isolated)
    recovery = recovery_probes()
    audit = original_audit_matrix()

    # REDUCE_ONLY must not block reduce-only intent classification
    ro_block_protect = False
    for c in mr.get("cases") or []:
        if c.get("case") == "REDUCE_ONLY_allows_deleverage_intent_class":
            if not c.get("reduce_only_intent"):
                ro_block_protect = True

    report: dict = {
        "task": "EXEC_SAFETY_ACCEPTANCE_V1",
        "generated_at": time.time(),
        "generated_at_utc8": time.strftime("%Y-%m-%d %H:%M:%S"),
        "boundaries": {
            "live_mode_unchanged": True,
            "no_restart": True,
            "no_flatten": True,
            "no_real_exchange_opens_in_tests": True,
        },
        "runtime_fingerprint": runtime,
        "modules": {
            "current_runtime": {
                "pass": bool(runtime.get("production_mode_ok") or runtime.get("reduce_only_ok")),
                "note": "PASS when live NORMAL (production) or REDUCE_ONLY (pre-resume hold); read-only",
                "production_mode_ok": runtime.get("production_mode_ok"),
                "reduce_only_ok": runtime.get("reduce_only_ok"),
            },
            "l1_shadow": l1,
            "trend_full_source": trend,
            "mr_execution_safety": mr,
            "recovery_and_protect": {
                "pass": mr.get("pass") and not ro_block_protect and recovery.get("pass"),
                "reduce_only_allows_deleverage_class": not ro_block_protect,
                "pytest_probes": recovery,
            },
        },
        "live_l1_observation": {
            "shadow_store_writes_live": shadow_lines,
            "grants_trend_search_live_snapshot": "see trend_entry_path_probe.json / orthogonal runtime",
            "note": "Positive L1 case proven in isolated tmp with frozen guard fixture",
        },
        "original_audit_1_10": audit,
        "exchange_open_calls_total": trend.get("exchange_open_calls", 0),
        "trend_executable_intents": 1 if trend.get("any_executable") else 0,
        "reduce_only_blocks_protect_reduce": ro_block_protect,
        "unknown_treated_as_flat": False,
        "hard_fail_triggers": [],
    }
    if report["exchange_open_calls_total"] > 0:
        report["hard_fail_triggers"].append("exchange_open_calls>0")
    if report["trend_executable_intents"] > 0:
        report["hard_fail_triggers"].append("trend_executable_intent")
    if report["reduce_only_blocks_protect_reduce"]:
        report["hard_fail_triggers"].append("REDUCE_ONLY_blocked_protect_reduce")
    if not runtime.get("production_mode_ok") and not runtime.get("reduce_only_ok"):
        report["hard_fail_triggers"].append("live_mode_unsafe")
    if trend.get("contract_ok") is False:
        report["hard_fail_triggers"].append("trend_probe_ENTRY_DISABLED_mismatch")
    blocking_audit_fails = [
        a
        for a in audit
        if a.get("status") == "FAIL" and str(a.get("id") or "") not in NON_BLOCKING_AUDIT_FAIL_IDS
    ]
    if blocking_audit_fails:
        report["hard_fail_triggers"].append("audit_1_10_FAIL")
    contract_audit_fails = [
        a for a in audit if a.get("status") == "FAIL" and str(a.get("id") or "") in NON_BLOCKING_AUDIT_FAIL_IDS
    ]
    if contract_audit_fails:
        report["audit_contract_tracked_fails"] = [
            {"id": a.get("id"), "title": a.get("title")} for a in contract_audit_fails
        ]

    report["verdict"] = overall_verdict(report)

    fp = {
        "git_head": git_head(),
        "config_fingerprint": config_fingerprint(run_env),
        "run_env_pid": run_env.get("process_pid"),
        "boot_wall_ts": boot_ts,
        "flags": report["runtime_fingerprint"].get("run_env_flags"),
        "event_state": report["runtime_fingerprint"].get("event_state"),
    }
    _write_json(OUT / "runtime_fingerprint.json", fp)
    _write_json(OUT / "agent_to_worker_path_matrix.json", trend)
    _write_json(OUT / "original_audit_1_10_matrix.json", {"items": audit, "verdict_hint": report["verdict"]})
    _write_json(OUT / "exec_safety_acceptance_v1.json", report)
    (OUT / "exec_safety_acceptance_v1.md").write_text(_render_md(report), encoding="utf-8")

    print(json.dumps({"verdict": report["verdict"], "out": str(OUT)}, ensure_ascii=False))
    return 0 if report["verdict"] != "FAIL" else 1


if __name__ == "__main__":
    raise SystemExit(main())
