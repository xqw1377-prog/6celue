from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from engine.strategy_chain_automation import get_state_dir, is_live_trading_active, truthy_env


def _utc_iso() -> str:
    return datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_json(path: Path, default: Any) -> Any:
    try:
        if path.exists():
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
    except Exception:
        return default
    return default


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    tmp.replace(path)


def _copy_if_exists(src: Path, dst: Path) -> None:
    if src.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def build_pruning_decisions_payload(
    survival_scores: dict[str, Any],
    *,
    previous_payload: dict[str, Any] | None = None,
    source: str = "",
    cycle_id: str = "",
) -> dict[str, Any]:
    previous_symbols = {}
    if isinstance(previous_payload, dict):
        previous_symbols = previous_payload.get("symbols") if isinstance(previous_payload.get("symbols"), dict) else {}
    current_symbols = survival_scores.get("symbols") if isinstance(survival_scores.get("symbols"), dict) else {}
    decisions: list[dict[str, Any]] = []
    for symbol, row in sorted(current_symbols.items(), key=lambda item: item[0]):
        if not isinstance(row, dict):
            continue
        prev_status = ""
        if isinstance(previous_symbols.get(symbol), dict):
            prev_status = str(previous_symbols[symbol].get("status") or "")
        decisions.append(
            {
                "symbol": symbol,
                "previous_status": prev_status,
                "new_status": str(row.get("status") or ""),
                "suggested_status": str(row.get("suggested_status") or ""),
                "survival_score": float(row.get("survival_score", 0.0) or 0.0),
                "effective_alpha": float(row.get("effective_alpha", 0.0) or 0.0),
                "reason_codes": list(row.get("reason_codes") or []),
                "cooldown_cycles_required": 2 if str(row.get("status") or "") == "DISABLE_CANDIDATE" else 0,
                "applied_now": bool(row.get("applied_now", True)),
            }
        )
    return {
        "generated_at_utc": _utc_iso(),
        "scope": "spes_v3",
        "cycle_id": cycle_id,
        "source": source,
        "window": survival_scores.get("window") if isinstance(survival_scores.get("window"), dict) else {},
        "decisions": decisions,
    }


def append_policy_release_registry(
    *,
    state_dir: Path,
    release_id: str,
    files: dict[str, str],
    summary: dict[str, Any],
    mode: str,
    rollback_from: str = "",
    note: str = "",
) -> dict[str, Any]:
    registry_path = state_dir / "policy_release_registry.json"
    existing = _read_json(registry_path, {})
    releases = existing.get("releases") if isinstance(existing.get("releases"), list) else []
    deduped = False
    release = {
        "release_id": release_id,
        "generated_at_utc": _utc_iso(),
        "status": "active" if mode == "publish" else "rolled_back",
        "mode": mode,
        "source": files,
        "summary": summary,
        "rollback_from": rollback_from,
        "approved_by": "auto",
        "note": note,
    }
    for idx, item in enumerate(releases):
        if not isinstance(item, dict):
            continue
        if str(item.get("release_id") or "") == release_id and str(item.get("mode") or "") == mode:
            releases[idx] = release
            deduped = True
            break
    if not deduped:
        releases.append(release)
    payload = {
        "updated_at_utc": _utc_iso(),
        "latest_release_id": release_id,
        "releases": releases[-120:],
    }
    _write_json(registry_path, payload)
    return {"path": str(registry_path), "release": release, "deduped": deduped}


def validate_spes_v3_payloads(
    *,
    survival_scores: dict[str, Any],
    capital_policy: dict[str, Any],
    pruning_decisions: dict[str, Any],
) -> list[str]:
    errors: list[str] = []
    capital_symbols = capital_policy.get("symbols") if isinstance(capital_policy.get("symbols"), dict) else {}
    survival_symbols = survival_scores.get("symbols") if isinstance(survival_scores.get("symbols"), dict) else {}
    if set(capital_symbols.keys()) != set(survival_symbols.keys()):
        errors.append("capital_policy_symbols_mismatch")
    portfolio = capital_policy.get("portfolio") if isinstance(capital_policy.get("portfolio"), dict) else {}
    weight_sum = float(portfolio.get("weight_sum", 0.0) or 0.0)
    if abs(weight_sum - 1.0) > 0.0001:
        errors.append("capital_weight_sum_not_1")
    decisions = pruning_decisions.get("decisions") if isinstance(pruning_decisions.get("decisions"), list) else []
    if len(decisions) != len(survival_symbols):
        errors.append("pruning_decision_count_mismatch")
    for symbol, row in survival_symbols.items():
        if not list(row.get("reason_codes") or []):
            errors.append(f"missing_reason_codes:{symbol}")
    return errors


def publish_spes_v3_release(
    release_dir: Path,
    *,
    state_dir: Path | None = None,
    force: bool = False,
    note: str = "",
) -> dict[str, Any]:
    sd = state_dir or get_state_dir()
    if is_live_trading_active(sd) and (not force) and (not truthy_env("V5_ALLOW_LIVE_STATE_WRITE")):
        return {"ok": False, "reason": "live_trading_active", "written": 0}

    survival_path = release_dir / "survival_scores.json"
    capital_path = release_dir / "capital_policy.json"
    pruning_path = release_dir / "pruning_decisions.json"
    latest_path = release_dir / "latest.json"
    survival_scores = _read_json(survival_path, {})
    capital_policy = _read_json(capital_path, {})
    pruning_decisions = _read_json(pruning_path, {})
    latest_payload = _read_json(latest_path, {})
    errors = validate_spes_v3_payloads(
        survival_scores=survival_scores,
        capital_policy=capital_policy,
        pruning_decisions=pruning_decisions,
    )
    if errors:
        return {"ok": False, "reason": "validation_failed", "errors": errors}

    release_id = str(latest_payload.get("release_id") or f"spes_v3_{datetime.now(tz=timezone.utc).strftime('%Y%m%d_%H%M%S')}")
    history_dir = sd / "policy_history"
    history_dir.mkdir(parents=True, exist_ok=True)
    current_files = {
        "survival_scores": sd / "survival_scores.json",
        "capital_policy": sd / "capital_policy.json",
        "pruning_decisions": sd / "pruning_decisions.json",
    }
    prev_files = {
        "survival_scores": sd / "survival_scores.prev.json",
        "capital_policy": sd / "capital_policy.prev.json",
        "pruning_decisions": sd / "pruning_decisions.prev.json",
    }
    for key, path in current_files.items():
        _copy_if_exists(path, prev_files[key])

    next_files = {
        "survival_scores": sd / "survival_scores.next.json",
        "capital_policy": sd / "capital_policy.next.json",
        "pruning_decisions": sd / "pruning_decisions.next.json",
    }
    _write_json(next_files["survival_scores"], survival_scores)
    _write_json(next_files["capital_policy"], capital_policy)
    _write_json(next_files["pruning_decisions"], pruning_decisions)
    next_files["survival_scores"].replace(current_files["survival_scores"])
    next_files["capital_policy"].replace(current_files["capital_policy"])
    next_files["pruning_decisions"].replace(current_files["pruning_decisions"])

    _copy_if_exists(current_files["survival_scores"], history_dir / f"{release_id}_survival_scores.json")
    _copy_if_exists(current_files["capital_policy"], history_dir / f"{release_id}_capital_policy.json")
    _copy_if_exists(current_files["pruning_decisions"], history_dir / f"{release_id}_pruning_decisions.json")

    files = {
        "survival_scores": str(current_files["survival_scores"]),
        "capital_policy": str(current_files["capital_policy"]),
        "pruning_decisions": str(current_files["pruning_decisions"]),
        "release_dir": str(release_dir),
    }
    registry = append_policy_release_registry(
        state_dir=sd,
        release_id=release_id,
        files=files,
        summary=latest_payload.get("summary") if isinstance(latest_payload.get("summary"), dict) else {},
        mode="publish",
        note=note,
    )
    return {"ok": True, "release_id": release_id, "files": files, "registry": registry}


def rollback_spes_v3_release(
    *,
    state_dir: Path | None = None,
    note: str = "",
) -> dict[str, Any]:
    sd = state_dir or get_state_dir()
    prev_survival = sd / "survival_scores.prev.json"
    prev_capital = sd / "capital_policy.prev.json"
    prev_pruning = sd / "pruning_decisions.prev.json"
    if not (prev_survival.exists() and prev_capital.exists() and prev_pruning.exists()):
        return {"ok": False, "reason": "missing_prev_files"}

    existing_registry = _read_json(sd / "policy_release_registry.json", {})
    releases = existing_registry.get("releases") if isinstance(existing_registry.get("releases"), list) else []
    rollback_from = ""
    for item in reversed(releases):
        if isinstance(item, dict) and str(item.get("mode") or "") == "publish":
            rollback_from = str(item.get("release_id") or "")
            break

    current_survival = sd / "survival_scores.json"
    current_capital = sd / "capital_policy.json"
    current_pruning = sd / "pruning_decisions.json"
    _copy_if_exists(prev_survival, current_survival)
    _copy_if_exists(prev_capital, current_capital)
    _copy_if_exists(prev_pruning, current_pruning)
    registry = append_policy_release_registry(
        state_dir=sd,
        release_id=f"rollback_{datetime.now(tz=timezone.utc).strftime('%Y%m%d_%H%M%S')}",
        files={
            "survival_scores": str(current_survival),
            "capital_policy": str(current_capital),
            "pruning_decisions": str(current_pruning),
        },
        summary={"rolled_back": True},
        mode="rollback",
        rollback_from=rollback_from,
        note=note,
    )
    return {"ok": True, "registry": registry}
