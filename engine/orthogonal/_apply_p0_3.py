"""Patch runtime.py coverage + startup gate."""
from __future__ import annotations
from pathlib import Path
import sys

ROOT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()


def must_replace(path: Path, old: str, new: str) -> None:
    t = path.read_text(encoding="utf-8")
    if old not in t:
        raise SystemExit(f"MISSING in {path}:\n{old[:240]!r}")
    path.write_text(t.replace(old, new, 1), encoding="utf-8")
    print("patched", path)


p = ROOT / "engine" / "orthogonal" / "runtime.py"
must_replace(
    p,
    "    REASON_INSUFFICIENT_COVERAGE,\n    enforce_enabled,\n",
    "    REASON_INSUFFICIENT_COVERAGE,\n    REASON_BAR_GAP_IN_REQUIRED_WINDOW,\n"
    "    REASON_BREADTH_COVERAGE_INSUFFICIENT,\n    REASON_STARTUP_WARMUP_INCOMPLETE,\n"
    "    COVERAGE_RULE_VERSION,\n    enforce_enabled,\n",
)
must_replace(
    p,
    "        self.lots = ProvenanceBook()\n        self._loaded_from: str = \"\"\n",
    "        self.lots = ProvenanceBook()\n        self._loaded_from: str = \"\"\n"
    "        self.caches_need_recompute = False\n"
    "        self.startup_warmup_ok = False\n"
    "        self.coverage_rule_version = COVERAGE_RULE_VERSION\n",
)
must_replace(
    p,
    "            \"lots\": self.lots.to_persist(),\n            \"probe_open\": dict(_PROBE_OPEN),\n",
    "            \"lots\": self.lots.to_persist(),\n"
    "            \"coverage_rule_version\": COVERAGE_RULE_VERSION,\n"
    "            \"startup_warmup_ok\": bool(self.startup_warmup_ok),\n"
    "            \"probe_open\": dict(_PROBE_OPEN),\n",
)
must_replace(
    p,
    "        self.lots.load_persist(d.get(\"lots\"))\n",
    "        self.lots.load_persist(d.get(\"lots\"))\n"
    "        incoming_cov = str(d.get(\"coverage_rule_version\") or \"\")\n"
    "        self.startup_warmup_ok = bool(d.get(\"startup_warmup_ok\")) and incoming_cov == COVERAGE_RULE_VERSION\n"
    "        # Leftover TREND_UP from disk never authorizes opens during warmup.\n"
    "        if not self.startup_warmup_ok:\n"
    "            try:\n"
    "                self.portfolio.state.effective_engine = ENGINE_NONE\n"
    "            except Exception:\n"
    "                pass\n",
)
must_replace(
    p,
        "        _COVERAGE_HOLE.clear()\n",
        "        _COVERAGE_HOLE.clear()\n"
        "        try:\n"
        "            _RUNTIME.caches_need_recompute = False\n"
        "            _RUNTIME.startup_warmup_ok = False\n"
        "        except Exception:\n"
        "            pass\n",
)

# vote path: event-time windows before publish
must_replace(
    p,
    "    contig = True\n    if snap is not None and hasattr(snap, \"contiguous_4h\"):\n        contig = bool(getattr(snap, \"contiguous_4h\"))\n        if int(getattr(snap, \"max_gap_bars_4h\", 0) or 0) > 2:\n            contig = False\n    prev_ts = int(_LAST_EVENT_TS.get(sym, 0) or 0)\n    ev_ts = int(bar_ts_ms or 0)\n    if prev_ts > 0 and ev_ts > 0 and (ev_ts - prev_ts) > 360_000:\n        contig = False\n        _COVERAGE_HOLE[sym] = True\n    if ev_ts > 0:\n        _LAST_EVENT_TS[sym] = ev_ts\n    if _COVERAGE_HOLE.get(sym):\n        contig = False\n    if (not is_btc_symbol(sym)) and (not contig):\n        rt.breadth._votes.pop(sym, None)\n    elif not is_btc_symbol(sym):\n        rt.breadth.publish_vote(\n            sym, ret=ret, vol=vol, coin_trend=ct.state.state,\n            notional=notional, volume=volume,\n            ret_4h=ret_4h if (ret_4h or ret_8h) else None,\n            ret_8h=ret_8h if (ret_4h or ret_8h) else None,\n        )\n",
    "    contig = True\n    win_ok = True\n    win_reason = \"\"\n    if snap is not None:\n        if hasattr(snap, \"window_4h_ok\") or hasattr(snap, \"window_8h_ok\"):\n            win_ok = bool(getattr(snap, \"window_4h_ok\", False)) and bool(getattr(snap, \"window_8h_ok\", False))\n        elif hasattr(snap, \"contiguous_4h\"):\n            win_ok = bool(getattr(snap, \"contiguous_4h\"))\n        if int(getattr(snap, \"max_gap_bars_4h\", 0) or 0) > 1:\n            win_ok = False\n        if int(getattr(snap, \"gap_count_4h\", 0) or 0) > 0 or int(getattr(snap, \"gap_count_8h\", 0) or 0) > 0:\n            win_ok = False\n        contig = win_ok\n    if not win_ok:\n        win_reason = REASON_BAR_GAP_IN_REQUIRED_WINDOW\n        _COVERAGE_HOLE[sym] = True\n    prev_ts = int(_LAST_EVENT_TS.get(sym, 0) or 0)\n    ev_ts = int(bar_ts_ms or 0)\n    if prev_ts > 0 and ev_ts > 0 and (ev_ts - prev_ts) > 360_000:\n        contig = False\n        win_ok = False\n        win_reason = REASON_BAR_GAP_IN_REQUIRED_WINDOW\n        _COVERAGE_HOLE[sym] = True\n    if ev_ts > 0:\n        _LAST_EVENT_TS[sym] = ev_ts\n    if _COVERAGE_HOLE.get(sym):\n        contig = False\n        win_ok = False\n        win_reason = win_reason or REASON_BAR_GAP_IN_REQUIRED_WINDOW\n    if (not is_btc_symbol(sym)) and (not win_ok):\n        rt.breadth.publish_vote(\n            sym, vote=\"UNKNOWN\", reason=win_reason or REASON_BAR_GAP_IN_REQUIRED_WINDOW,\n        )\n    elif not is_btc_symbol(sym):\n        rt.breadth.publish_vote(\n            sym, ret=ret, vol=vol, coin_trend=ct.state.state,\n            notional=notional, volume=volume,\n            ret_4h=ret_4h if (ret_4h or ret_8h) else None,\n            ret_8h=ret_8h if (ret_4h or ret_8h) else None,\n        )\n",
)

must_replace(
    p,
    "    n3 = int(getattr(snap, \"n_3m\", 0) or 0) if snap is not None else 0\n    has_near = snap is not None and (hasattr(snap, \"ret_4h\") or n3 >= 80)\n    if has_near:\n        near_4h = dir_from_ret(ret_4h, vol) if (n3 >= 80 or abs(ret_4h) > 0) else DIR_INSUFFICIENT\n        near_8h = dir_from_ret(ret_8h, vol) if (n3 >= 160 or abs(ret_8h) > 0) else DIR_INSUFFICIENT\n        day_1d = dir_from_ret(ret_24h, vol) if (n3 >= 480 or abs(ret_24h) > 0) else DIR_INSUFFICIENT\n    else:\n        near_4h = near_8h = day_1d = None\n",
    "    n3 = int(getattr(snap, \"n_3m\", 0) or 0) if snap is not None else 0\n    has_near = snap is not None and (hasattr(snap, \"ret_4h\") or n3 >= 80)\n    win4 = bool(getattr(snap, \"window_4h_ok\", False)) if snap is not None else False\n    win8 = bool(getattr(snap, \"window_8h_ok\", False)) if snap is not None else False\n    if has_near:\n        near_4h = dir_from_ret(ret_4h, vol) if win4 else DIR_INSUFFICIENT\n        near_8h = dir_from_ret(ret_8h, vol) if win8 else DIR_INSUFFICIENT\n        day_1d = dir_from_ret(ret_24h, vol) if (n3 >= 480 or abs(ret_24h) > 0) else DIR_INSUFFICIENT\n    else:\n        near_4h = near_8h = day_1d = None\n",
)

must_replace(
    p,
    "        n_ok = 0\n        n_seen = 0\n        for k in rt.coins:\n            if is_btc_symbol(k):\n                continue\n            n_seen += 1\n            if not _COVERAGE_HOLE.get(k) and k in getattr(rt.breadth, \"_votes\", {}):\n                n_ok += 1\n        min_cov = env_int(\"V5_ORTHO_BREADTH_MIN\", 8)\n        coverage_ok = n_ok >= min_cov\n        portfolio_dec = rt.portfolio.update(\n            breadth=rt.breadth.state,\n            shock=rt.shock.state,\n            coins=rt.coins,\n            bar_ts_ms=int(bar_ts_ms or 0),\n            deteriorating=deteriorating,\n            btc_quality=btc_q,\n            last_btc_ts=last_btc,\n            coverage_ok=coverage_ok,\n        )\n",
    "        n_ok = 0\n        n_seen = 0\n        votes = getattr(rt.breadth, \"_votes\", {}) or {}\n        for k in rt.coins:\n            if is_btc_symbol(k):\n                continue\n            n_seen += 1\n            v = votes.get(k)\n            valid = (\n                v is not None\n                and str(getattr(v, \"vote\", \"\")).upper() != \"UNKNOWN\"\n                and not _COVERAGE_HOLE.get(k)\n            )\n            if valid:\n                n_ok += 1\n        min_cov = env_int(\"V5_ORTHO_BREADTH_MIN\", 8)\n        coverage_ok = n_ok >= min_cov and not bool(getattr(rt, \"caches_need_recompute\", False))\n        startup_ok = bool(getattr(rt, \"startup_warmup_ok\", False))\n        portfolio_dec = rt.portfolio.update(\n            breadth=rt.breadth.state,\n            shock=rt.shock.state,\n            coins=rt.coins,\n            bar_ts_ms=int(bar_ts_ms or 0),\n            deteriorating=deteriorating,\n            btc_quality=btc_q,\n            last_btc_ts=last_btc,\n            coverage_ok=coverage_ok,\n            startup_warmup_ok=startup_ok,\n        )\n",
)

print("runtime patched")
