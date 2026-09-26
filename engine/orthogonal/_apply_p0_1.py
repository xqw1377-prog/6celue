"""Apply DATA-INTEGRITY P0 surgical edits. Run from repo root."""
from __future__ import annotations
from pathlib import Path
import sys

ROOT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()


def must_replace(path: Path, old: str, new: str) -> None:
    t = path.read_text(encoding="utf-8")
    if old not in t:
        raise SystemExit(f"MISSING in {path}:\n{old[:200]!r}")
    path.write_text(t.replace(old, new, 1), encoding="utf-8")
    print("patched", path)


p = ROOT / "engine" / "orthogonal" / "constants.py"
must_replace(
    p,
    'REASON_INSUFFICIENT_COVERAGE = "INSUFFICIENT_COVERAGE"\n',
    'REASON_INSUFFICIENT_COVERAGE = "INSUFFICIENT_COVERAGE"\n'
    'REASON_BAR_GAP_IN_REQUIRED_WINDOW = "BAR_GAP_IN_REQUIRED_WINDOW"\n'
    'REASON_BREADTH_COVERAGE_INSUFFICIENT = "BREADTH_COVERAGE_INSUFFICIENT"\n'
    'REASON_STARTUP_WARMUP_INCOMPLETE = "STARTUP_WARMUP_INCOMPLETE"\n'
    'COVERAGE_RULE_VERSION = "coverage-event-window-20260824"\n',
)

p = ROOT / "engine" / "orthogonal" / "market_breadth.py"
must_replace(
    p,
    "    BREADTH_UNKNOWN,\n",
    "    BREADTH_UNKNOWN,\n    REASON_BREADTH_COVERAGE_INSUFFICIENT,\n",
)
must_replace(
    p,
    "    vote: str  # UP / NEUTRAL / DOWN\n",
    "    vote: str  # UP / NEUTRAL / DOWN / UNKNOWN\n",
)
must_replace(
    p,
    "    volume: float = 0.0\n",
    "    volume: float = 0.0\n    reason: str = \"\"\n",
)
must_replace(
    p,
    "        ret_72h: float | None = None,\n    ) -> None:\n        if is_btc_symbol(symbol):\n            return\n        s = str(symbol or \"\").upper()\n        if not s:\n            return\n        # 72h is ignored here on purpose (CoinTrend slow input only).\n        _ = ret_72h\n",
    "        ret_72h: float | None = None,\n        vote: str | None = None,\n        reason: str = \"\",\n    ) -> None:\n        if is_btc_symbol(symbol):\n            return\n        s = str(symbol or \"\").upper()\n        if not s:\n            return\n        # 72h is ignored here on purpose (CoinTrend slow input only).\n        _ = ret_72h\n        if str(vote or \"\").upper() == \"UNKNOWN\":\n            self._votes[s] = CoinVote(\n                symbol=s, vote=\"UNKNOWN\", reason=str(reason or \"BAR_GAP_IN_REQUIRED_WINDOW\"),\n            )\n            return\n",
)
must_replace(
    p,
    "            volume=max(_safe(volume), 0.0),\n        )\n",
    "            volume=max(_safe(volume), 0.0),\n            reason=str(reason or \"\"),\n        )\n",
)
must_replace(
    p,
    "        return [v for k, v in self._votes.items() if not is_btc_symbol(k)]\n",
    "        return [v for k, v in self._votes.items() if not is_btc_symbol(k) and str(v.vote).upper() != \"UNKNOWN\"]\n",
)
must_replace(
    p,
    '                reason=f"insufficient_votes n={len(votes)}<{min_n}",\n',
    '                reason=f"{REASON_BREADTH_COVERAGE_INSUFFICIENT} insufficient_votes n={len(votes)}<{min_n}",\n',
)
must_replace(
    p,
    '                ret_8h=_safe((v or {}).get("ret_8h")),\n            )\n',
    '                ret_8h=_safe((v or {}).get("ret_8h")),\n                reason=str((v or {}).get("reason") or ""),\n            )\n',
)

p = ROOT / "engine" / "orthogonal" / "portfolio_regime.py"
must_replace(
    p,
    "    REASON_INSUFFICIENT_COVERAGE,\n    SHOCK_UNKNOWN,\n)\n",
    "    REASON_INSUFFICIENT_COVERAGE,\n    REASON_BREADTH_COVERAGE_INSUFFICIENT,\n    REASON_STARTUP_WARMUP_INCOMPLETE,\n    SHOCK_UNKNOWN,\n)\n",
)
must_replace(
    p,
    "    coverage_ok: bool = True,\n) -> tuple[str, str, str, tuple[str, ...]]:\n    \"\"\"Return raw_regime, confirmation_source, confirmation_phase, reason_codes.\"\"\"\n    reasons: list[str] = []\n\n    if last_btc_ts is not None and int(last_btc_ts) <= 0:\n",
    "    coverage_ok: bool = True,\n    startup_warmup_ok: bool = True,\n) -> tuple[str, str, str, tuple[str, ...]]:\n    \"\"\"Return raw_regime, confirmation_source, confirmation_phase, reason_codes.\"\"\"\n    reasons: list[str] = []\n\n    if startup_warmup_ok is False:\n        return PR_UNKNOWN, SRC_SLOW, breadth.confirmation_phase, (REASON_STARTUP_WARMUP_INCOMPLETE,)\n\n    if last_btc_ts is not None and int(last_btc_ts) <= 0:\n",
)
must_replace(
    p,
    "    if coverage_ok is False:\n        return PR_UNKNOWN, SRC_SLOW, breadth.confirmation_phase, (REASON_INSUFFICIENT_COVERAGE,)\n",
    "    if coverage_ok is False:\n        return PR_UNKNOWN, SRC_SLOW, breadth.confirmation_phase, (\n            REASON_BREADTH_COVERAGE_INSUFFICIENT, REASON_INSUFFICIENT_COVERAGE,\n        )\n",
)
must_replace(
    p,
    "        coverage_ok: bool = True,\n    ) -> PortfolioDecision:\n        dist = compute_coin_distribution(coins)\n        raw, src, phase, raw_reasons = classify_raw_portfolio(\n            breadth=breadth, shock=shock, dist=dist, bridge=self.state,\n            deteriorating=deteriorating or bool(getattr(breadth, \"deteriorating\", False)),\n            btc_quality=btc_quality,\n            last_btc_ts=last_btc_ts,\n            coverage_ok=coverage_ok,\n        )\n",
    "        coverage_ok: bool = True,\n        startup_warmup_ok: bool = True,\n    ) -> PortfolioDecision:\n        dist = compute_coin_distribution(coins)\n        raw, src, phase, raw_reasons = classify_raw_portfolio(\n            breadth=breadth, shock=shock, dist=dist, bridge=self.state,\n            deteriorating=deteriorating or bool(getattr(breadth, \"deteriorating\", False)),\n            btc_quality=btc_quality,\n            last_btc_ts=last_btc_ts,\n            coverage_ok=coverage_ok,\n            startup_warmup_ok=startup_warmup_ok,\n        )\n",
)
must_replace(
    p,
    "            or REASON_INSUFFICIENT_COVERAGE in raw_reasons\n            or raw == PR_UNKNOWN\n        ):\n",
    "            or REASON_INSUFFICIENT_COVERAGE in raw_reasons\n            or REASON_BREADTH_COVERAGE_INSUFFICIENT in raw_reasons\n            or REASON_STARTUP_WARMUP_INCOMPLETE in raw_reasons\n            or raw == PR_UNKNOWN\n        ):\n",
)

p = ROOT / "engine" / "orthogonal" / "live_gate.py"
must_replace(
    p,
    "    REASON_POSITION_PROVENANCE_UNKNOWN,\n    SIDE_NONE,\n",
    "    REASON_POSITION_PROVENANCE_UNKNOWN,\n    REASON_BREADTH_COVERAGE_INSUFFICIENT,\n    REASON_STARTUP_WARMUP_INCOMPLETE,\n    REASON_BAR_GAP_IN_REQUIRED_WINDOW,\n    SIDE_NONE,\n",
)
must_replace(
    p,
    "    if REASON_BTC_DATA_UNKNOWN in reasons or gate == GATE_UNKNOWN:\n        return False, \"Orthogonal_BTC_DATA_UNKNOWN\"\n",
    "    if REASON_STARTUP_WARMUP_INCOMPLETE in reasons:\n        return False, \"Orthogonal_STARTUP_WARMUP_INCOMPLETE\"\n    if REASON_BREADTH_COVERAGE_INSUFFICIENT in reasons or REASON_BAR_GAP_IN_REQUIRED_WINDOW in reasons:\n        return False, \"Orthogonal_BREADTH_COVERAGE_INSUFFICIENT\"\n    if REASON_BTC_DATA_UNKNOWN in reasons or gate == GATE_UNKNOWN:\n        return False, \"Orthogonal_BTC_DATA_UNKNOWN\"\n",
)

print("core patches ok")
