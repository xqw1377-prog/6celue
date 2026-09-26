"""Orchestrator startup gate + docs note."""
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


p = ROOT / "engine" / "live" / "orchestrator.py"
must_replace(
    p,
    "from engine.live.kline_warmup import rest_refresh_stale_local_klines\n",
    "from engine.live.kline_warmup import rest_refresh_stale_local_klines\n"
    "from engine.orthogonal.coverage import evaluate_startup_warmup, validate_required_windows\n"
    "from engine.orthogonal.constants import BTC_Q_READY, COVERAGE_RULE_VERSION\n",
)
must_replace(
    p,
    "        logger.info(\"All %d V5 agents initialized\", len(agents))\n",
    "        logger.info(\"All %d V5 agents initialized\", len(agents))\n"
    "        try:\n"
    "            from engine.orthogonal.runtime import get_runtime\n"
    "            from engine.orthogonal.btc_quality import get_btc_quality\n"
    "            rt = get_runtime()\n"
    "            q = get_btc_quality().snapshot()\n"
    "            coin_ok = {}\n"
    "            htf_ok = {}\n"
    "            marks = {}\n"
    "            for _sym, _ag in agents.items():\n"
    "                kl = list(getattr(_ag, \"_init_klines_3m\", None) or [])\n"
    "                ok, r4, _r8 = validate_required_windows(kl)\n"
    "                coin_ok[str(_sym).upper()] = bool(ok)\n"
    "                marks[str(_sym).upper()] = int(getattr(r4, \"latest_completed_ts\", 0) or 0)\n"
    "                try:\n"
    "                    htf_ok[str(_sym).upper()] = bool(_ag.trader._htf.snapshot().ready)\n"
    "                except Exception:\n"
    "                    htf_ok[str(_sym).upper()] = False\n"
    "            marks[\"BTCUSDT\"] = int(getattr(q, \"last_btc_ts\", 0) or getattr(q, \"last_event_ts\", 0) or 0)\n"
    "            if marks[\"BTCUSDT\"] <= 0:\n"
    "                marks[\"BTCUSDT\"] = int(getattr(get_btc_quality().state, \"last_btc_ts\", 0) or 0)\n"
    "            btc_ready = str(getattr(q, \"quality\", \"\") or \"\").upper() == BTC_Q_READY\n"
    "            rt.save(state_dir)\n"
    "            stw = evaluate_startup_warmup(\n"
    "                btc_ready=btc_ready,\n"
    "                coin_window_ok=coin_ok,\n"
    "                htf_ready=htf_ok,\n"
    "                watermarks=marks,\n"
    "                new_rules_persisted=True,\n"
    "            )\n"
    "            rt.startup_warmup_ok = bool(stw.ok)\n"
    "            rt.coverage_rule_version = COVERAGE_RULE_VERSION\n"
    "            if not stw.ok:\n"
    "                rt.portfolio.state.effective_engine = \"NONE\"\n"
    "            rt.save(state_dir)\n"
    "            logger.warning(\n"
    "                \"[STARTUP_WARMUP] ok=%s btc_ready=%s windows=%s/%s htf=%s wm=%s aligned=%s reason=%s\",\n"
    "                stw.ok, stw.btc_ready, stw.coins_windows_complete, stw.coins_required,\n"
    "                stw.htf_warmup_ok, stw.watermark, stw.watermark_aligned, stw.reason,\n"
    "            )\n"
    "        except Exception as _e:\n"
    "            EXCEPTION_LOG.record(\"main.startup_warmup_gate\", _e)\n",
)

doc = ROOT / "docs" / "COVERAGE_AUDIT_20260824.md"
txt = doc.read_text(encoding="utf-8")
note = """

## DATA-INTEGRITY P0 reason codes (event-time windows)

Last-bar-fresh is not window-complete. Required 3m continuity is an event-time
slice, not last-N=80/160. Unfilled holes do not pad. REST HTTP 200 is not filled.

| Code | Meaning |
|---|---|
| `BAR_GAP_IN_REQUIRED_WINDOW` | Per-symbol vote UNKNOWN: hole in [end_ts-4h, end_ts] or [end_ts-8h, end_ts] |
| `BREADTH_COVERAGE_INSUFFICIENT` | Valid-voter coverage too low → MarketBreadth/PortfolioRegime UNKNOWN, engine NONE, entry BLOCKED. Must not emit reduced TREND_UP |
| `STARTUP_WARMUP_INCOMPLETE` | Until BTC READY + 23-coin required windows + HTF warmup + same watermark + first persist of new rules → engine NONE. Disk leftover TREND_UP does not authorize opens |

Landed in code 2026-08-24. Live PID must be restarted to load this gate. This landing did not restart live.
"""
if "BAR_GAP_IN_REQUIRED_WINDOW" not in txt:
    doc.write_text(txt.rstrip() + note, encoding="utf-8")
    print("docs appended")
else:
    print("docs already has note")
