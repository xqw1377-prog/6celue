from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any

from engine.v8_strategy import get_v8_pack_meta


@dataclass
class StrategyPack:
    schema_version: str = "1.1"
    mother_name: str = "V8"
    mother_schema_version: str = "1.0"
    framework_scope: str = "shared_strategy_framework"
    replay_parity_enabled: bool = True
    capital_allocation_in_mother: bool = False
    pack_id: str = ""
    created_at_utc: str = ""
    git_sha: str = ""
    symbols_hash: str = ""
    generated_at: float = 0.0
    allow_tiers: str = "SA"
    signal_tier_s_omega: float = 2.0
    signal_tier_a_omega: float = 1.0
    daily_top_n: int = 0
    enable_btc_master_gate: bool = True
    enable_grm: bool = True
    wallet_balance_usd: float = 2000.0
    default_leverage: int = 50
    max_notional_usd_per_trade: float = 10.0
    strategy_only_execution: bool = True
    reference_bar_max_lag_bars: int = 2
    universe_score_snapshot_by_date: dict[str, Any] | None = None


def _read_git_sha(root: Path) -> str:
    env = str(os.environ.get("GIT_SHA") or os.environ.get("GIT_COMMIT") or "").strip()
    if env:
        return env
    try:
        head = root / ".git" / "HEAD"
        if not head.exists():
            return ""
        ref = head.read_text(encoding="utf-8").strip()
        if ref.startswith("ref:"):
            ref_path = root / ".git" / ref.replace("ref:", "").strip()
            if ref_path.exists():
                return ref_path.read_text(encoding="utf-8").strip()
        if len(ref) >= 7:
            return ref
    except Exception:
        return ""
    return ""


def _sha256_short(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:12]


def pack_from_strategy_chain_report(report: dict[str, Any]) -> StrategyPack:
    meta = report.get("meta", {}) or {}
    v8_meta = get_v8_pack_meta()
    allow_tiers = str(meta.get("allow_tiers", "SAB") or "SAB").upper().strip()
    daily_top_n = int(meta.get("daily_top_n", 0) or 0)
    enable_btc = bool(meta.get("enable_btc_master_gate", True))
    enable_grm = bool(meta.get("enable_grm", True))
    wallet = float(meta.get("wallet_balance_usd", 2000.0) or 2000.0)
    lev = int(meta.get("default_leverage", 50) or 50)
    notional = float(meta.get("max_notional_usd_per_trade", 10.0) or 10.0)
    now_utc = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    git_sha = _read_git_sha(Path(__file__).resolve().parent.parent)
    symbols = meta.get("symbols_configured") or meta.get("symbols_in_feed") or []
    symbols_norm = [str(s).upper() for s in symbols if str(s).strip()]
    symbols_norm.sort()
    symbols_hash = _sha256_short(",".join(symbols_norm))
    pack_basis = {
        "schema_version": "1.1",
        "mother_name": str(v8_meta.mother_name),
        "mother_schema_version": str(v8_meta.mother_schema_version),
        "framework_scope": str(v8_meta.framework_scope),
        "replay_parity_enabled": bool(v8_meta.replay_parity_enabled),
        "capital_allocation_in_mother": bool(v8_meta.capital_allocation_in_mother),
        "allow_tiers": allow_tiers,
        "signal_tier_s_omega": float(meta.get("signal_tier_s_omega", 2.0) or 2.0),
        "signal_tier_a_omega": float(meta.get("signal_tier_a_omega", 1.0) or 1.0),
        "daily_top_n": daily_top_n,
        "enable_btc_master_gate": enable_btc,
        "enable_grm": enable_grm,
        "wallet_balance_usd": wallet,
        "default_leverage": lev,
        "max_notional_usd_per_trade": notional,
        "strategy_only_execution": True,
        "symbols_hash": symbols_hash,
    }
    pack_id = _sha256_short(json.dumps(pack_basis, sort_keys=True, ensure_ascii=False))

    return StrategyPack(
        schema_version="1.1",
        mother_name=str(v8_meta.mother_name),
        mother_schema_version=str(v8_meta.mother_schema_version),
        framework_scope=str(v8_meta.framework_scope),
        replay_parity_enabled=bool(v8_meta.replay_parity_enabled),
        capital_allocation_in_mother=bool(v8_meta.capital_allocation_in_mother),
        pack_id=pack_id,
        created_at_utc=now_utc,
        git_sha=str(git_sha),
        symbols_hash=str(symbols_hash),
        generated_at=time.time(),
        allow_tiers=allow_tiers,
        signal_tier_s_omega=float(meta.get("signal_tier_s_omega", 2.0) or 2.0),
        signal_tier_a_omega=float(meta.get("signal_tier_a_omega", 1.0) or 1.0),
        daily_top_n=daily_top_n,
        enable_btc_master_gate=enable_btc,
        enable_grm=enable_grm,
        wallet_balance_usd=wallet,
        default_leverage=lev,
        max_notional_usd_per_trade=notional,
        strategy_only_execution=True,
        reference_bar_max_lag_bars=int(meta.get("reference_bar_max_lag_bars", 2) or 2),
        universe_score_snapshot_by_date=meta.get("universe_score_snapshot_by_date"),
    )


def write_strategy_pack(pack: StrategyPack, path: str) -> str:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(asdict(pack), ensure_ascii=False, indent=2), encoding="utf-8")
    return str(p.resolve())


def read_strategy_pack(path: str) -> StrategyPack:
    obj = json.loads(Path(path).read_text(encoding="utf-8"))
    v8_meta = get_v8_pack_meta()
    if "schema_version" not in obj:
        obj["schema_version"] = str(obj.get("version") or "1.0")
    if "mother_name" not in obj:
        obj["mother_name"] = str(v8_meta.mother_name)
    if "mother_schema_version" not in obj:
        obj["mother_schema_version"] = str(v8_meta.mother_schema_version)
    if "framework_scope" not in obj:
        obj["framework_scope"] = str(v8_meta.framework_scope)
    if "replay_parity_enabled" not in obj:
        obj["replay_parity_enabled"] = bool(v8_meta.replay_parity_enabled)
    if "capital_allocation_in_mother" not in obj:
        obj["capital_allocation_in_mother"] = bool(v8_meta.capital_allocation_in_mother)
    if "generated_at" not in obj:
        obj["generated_at"] = float(obj.get("created_at") or time.time())
    if "strategy_only_execution" not in obj:
        obj["strategy_only_execution"] = True
    return StrategyPack(**obj)
