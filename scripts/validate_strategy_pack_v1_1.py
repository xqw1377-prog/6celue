from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any


HEX_RE = re.compile(r"^[0-9a-f]+$")
ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def _fail(msg: str, errors: list[str]) -> None:
    errors.append(msg)


def _is_num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def validate_pack(pack: dict[str, Any], *, require_sa_default: bool) -> list[str]:
    errors: list[str] = []
    required = [
        "schema_version",
        "pack_id",
        "created_at_utc",
        "git_sha",
        "symbols_hash",
        "generated_at",
        "allow_tiers",
        "signal_tier_s_omega",
        "signal_tier_a_omega",
        "daily_top_n",
        "enable_btc_master_gate",
        "enable_grm",
        "wallet_balance_usd",
        "default_leverage",
        "max_notional_usd_per_trade",
        "strategy_only_execution",
        "reference_bar_max_lag_bars",
    ]
    for k in required:
        if k not in pack:
            _fail(f"missing required field: {k}", errors)

    if errors:
        return errors

    if str(pack["schema_version"]) != "1.1":
        _fail("schema_version must be 1.1", errors)
    if not ISO_UTC_RE.match(str(pack["created_at_utc"] or "").strip()):
        _fail("created_at_utc must be ISO UTC format like 2026-04-26T06:08:45Z", errors)

    pack_id = str(pack["pack_id"] or "").strip()
    if len(pack_id) != 12 or not HEX_RE.match(pack_id):
        _fail("pack_id must be 12-char lowercase hex", errors)
    symbols_hash = str(pack["symbols_hash"] or "").strip()
    if len(symbols_hash) != 12 or not HEX_RE.match(symbols_hash):
        _fail("symbols_hash must be 12-char lowercase hex", errors)

    git_sha = str(pack["git_sha"] or "").strip()
    if not git_sha:
        _fail("git_sha must not be empty", errors)
    elif not HEX_RE.match(git_sha) or len(git_sha) < 7:
        _fail("git_sha must be hex string (>=7 chars)", errors)

    allow = str(pack["allow_tiers"] or "").upper().strip()
    if allow not in {"S", "SA", "SAB"}:
        _fail("allow_tiers must be one of S/SA/SAB", errors)
    if require_sa_default and allow != "SA":
        _fail("allow_tiers must be SA (policy default)", errors)

    if not _is_num(pack["generated_at"]) or float(pack["generated_at"]) <= 0:
        _fail("generated_at must be positive timestamp", errors)
    if not _is_num(pack["signal_tier_s_omega"]) or float(pack["signal_tier_s_omega"]) <= 0:
        _fail("signal_tier_s_omega must be positive", errors)
    if not _is_num(pack["signal_tier_a_omega"]) or float(pack["signal_tier_a_omega"]) <= 0:
        _fail("signal_tier_a_omega must be positive", errors)
    if _is_num(pack["signal_tier_s_omega"]) and _is_num(pack["signal_tier_a_omega"]):
        if float(pack["signal_tier_s_omega"]) < float(pack["signal_tier_a_omega"]):
            _fail("signal_tier_s_omega must be >= signal_tier_a_omega", errors)

    if not isinstance(pack["enable_btc_master_gate"], bool):
        _fail("enable_btc_master_gate must be bool", errors)
    if not isinstance(pack["enable_grm"], bool):
        _fail("enable_grm must be bool", errors)
    if not isinstance(pack["strategy_only_execution"], bool):
        _fail("strategy_only_execution must be bool", errors)
    elif pack["strategy_only_execution"] is not True:
        _fail("strategy_only_execution must be true", errors)

    if not _is_num(pack["daily_top_n"]) or int(pack["daily_top_n"]) < 0:
        _fail("daily_top_n must be >= 0", errors)
    if not _is_num(pack["wallet_balance_usd"]) or float(pack["wallet_balance_usd"]) <= 0:
        _fail("wallet_balance_usd must be > 0", errors)
    if not _is_num(pack["default_leverage"]) or int(pack["default_leverage"]) < 1:
        _fail("default_leverage must be >= 1", errors)
    if not _is_num(pack["max_notional_usd_per_trade"]) or float(pack["max_notional_usd_per_trade"]) <= 0:
        _fail("max_notional_usd_per_trade must be > 0", errors)
    if not _is_num(pack["reference_bar_max_lag_bars"]) or int(pack["reference_bar_max_lag_bars"]) < 0:
        _fail("reference_bar_max_lag_bars must be >= 0", errors)

    u = pack.get("universe_score_snapshot_by_date")
    if u is not None and not isinstance(u, dict):
        _fail("universe_score_snapshot_by_date must be dict or null", errors)
    return errors


def main() -> None:
    p = argparse.ArgumentParser(description="Validate strategy_pack.json against v1.1 policy")
    p.add_argument("--pack", default="state_live/strategy_pack.json")
    p.add_argument("--require-sa-default", action="store_true", help="Enforce allow_tiers == SA")
    args = p.parse_args()

    path = Path(args.pack)
    if not path.exists():
        print(json.dumps({"ok": False, "error": f"pack not found: {path}"}, ensure_ascii=False, indent=2))
        raise SystemExit(2)
    try:
        pack = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        print(json.dumps({"ok": False, "error": f"invalid json: {e}"}, ensure_ascii=False, indent=2))
        raise SystemExit(2)

    errors = validate_pack(pack, require_sa_default=bool(args.require_sa_default))
    out = {"ok": len(errors) == 0, "pack": str(path), "errors": errors}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

