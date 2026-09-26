"""Read-only Module 05 artifacts for the strategy-chain page (no live writes)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
_RESEARCH = _ROOT / "research_state" / "iqta_maps"


def research_root() -> Path:
    return _RESEARCH


def _read_json(path: Path) -> dict[str, Any]:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def load_inventory() -> dict[str, Any]:
    return _read_json(_RESEARCH / "r0" / "inventory_latest.json")


def load_isolation_gate() -> dict[str, Any]:
    return _read_json(_RESEARCH / "r0" / "isolation_gate_latest.json")


def load_profit_ledger() -> dict[str, Any]:
    return _read_json(_RESEARCH / "profit_ledger" / "latest.json")


def load_daily_profiles() -> dict[str, Any]:
    return _read_json(_RESEARCH / "daily_profiles" / "latest.json")


def load_pipeline_bundle() -> dict[str, Any]:
    return _read_json(_RESEARCH / "pipeline" / "latest.json")


def load_overview() -> dict[str, Any]:
    return _read_json(_RESEARCH / "overview" / "latest.json")


def load_replay() -> dict[str, Any]:
    return _read_json(_RESEARCH / "replay" / "latest.json")


def list_research_days() -> list[str]:
    days: set[str] = set()
    for folder, prefix in (
        ("overview", "overview_"),
        ("daily_profiles", "profiles_"),
        ("replay", "replay_"),
        ("profit_ledger", "snapshot_"),
    ):
        d = _RESEARCH / folder
        if not d.exists():
            continue
        for p in d.glob(f"{prefix}*.json"):
            day = p.stem[len(prefix) :]
            if day and day[0].isdigit():
                days.add(day)
    latest = load_overview().get("research_day") or load_profit_ledger().get("research_day")
    if latest:
        days.add(str(latest))
    return sorted(days)


def load_day_artifacts(day: str) -> dict[str, dict[str, Any]]:
    day = str(day or "").strip()
    if not day:
        return {
            "overview": load_overview(),
            "profiles": load_daily_profiles(),
            "replay": load_replay(),
            "ledger": load_profit_ledger(),
        }
    overview = _read_json(_RESEARCH / "overview" / f"overview_{day}.json") or load_overview()
    profiles = _read_json(_RESEARCH / "daily_profiles" / f"profiles_{day}.json") or load_daily_profiles()
    replay = _read_json(_RESEARCH / "replay" / f"replay_{day}.json") or load_replay()
    ledger = _read_json(_RESEARCH / "profit_ledger" / f"snapshot_{day}.json") or load_profit_ledger()
    return {"overview": overview, "profiles": profiles, "replay": replay, "ledger": ledger}


def heat_bg(v: Any, *, scale: float = 3.0) -> str:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return "transparent"
    mag = max(-1.0, min(1.0, n / scale))
    if mag >= 0:
        return f"rgba(52,211,153,{0.12 + 0.45 * mag})"
    return f"rgba(251,113,133,{0.12 + 0.45 * (-mag)})"


def envelope_ok(payload: dict[str, Any]) -> bool:
    return bool(payload.get("research_only")) and payload.get("grants_entry_permission") is False


def fmt_usd(v: Any) -> str:
    if v is None or v == "":
        return "—"
    try:
        n = float(v)
    except (TypeError, ValueError):
        return "—"
    sign = "+" if n > 0 else ""
    return f"{sign}{n:.2f}"


def fmt_pct(v: Any, digits: int = 2) -> str:
    if v is None or v == "":
        return "—"
    try:
        n = float(v)
    except (TypeError, ValueError):
        return "—"
    return f"{n:+.{digits}f}%"


def fmt_num(v: Any, digits: int = 2) -> str:
    if v is None or v == "":
        return "—"
    try:
        n = float(v)
    except (TypeError, ValueError):
        return "—"
    return f"{n:.{digits}f}"


def gate_status(gate: dict[str, Any]) -> tuple[str, str]:
    if not gate:
        return "未生成", "warn"
    ok = bool(
        gate.get("live_import_research_ok")
        and gate.get("research_import_execution_ok")
        and gate.get("import_idle_ok")
        and gate.get("protected_hashes_match")
    )
    return ("PASS", "ok") if ok else ("FAIL", "bad")


def maps_value(profile: dict[str, Any], key: str) -> Any:
    block = (profile.get("maps") or {}).get(key)
    if isinstance(block, dict):
        return block.get("value")
    return None


def heat_pnl(v: Any) -> str:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return "#8A8580"
    if n > 0:
        return "#34D399"
    if n < 0:
        return "#FB7185"
    return "#8A8580"


def spark_svg(vals: list[Any], *, up_color: str = "#34D399", down_color: str = "#FB7185") -> str:
    nums: list[float] = []
    for v in vals or []:
        try:
            nums.append(float(v))
        except (TypeError, ValueError):
            continue
    if len(nums) < 2:
        return ""
    lo, hi = min(nums), max(nums)
    span = (hi - lo) or 1.0
    w, h = 72, 22
    pts = []
    for i, n in enumerate(nums):
        x = i / (len(nums) - 1) * w
        y = h - 2 - (n - lo) / span * (h - 4)
        pts.append(f"{x:.1f},{y:.1f}")
    color = up_color if nums[-1] >= nums[0] else down_color
    return (
        f"<svg width='{w}' height='{h}' viewBox='0 0 {w} {h}' xmlns='http://www.w3.org/2000/svg'>"
        f"<polyline fill='none' stroke='{color}' stroke-width='1.4' points='{' '.join(pts)}'/></svg>"
    )
