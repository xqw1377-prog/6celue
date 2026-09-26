"""Historical three-factor replay. Strict as_of; no future bars.

Without high-frequency as_of ticks for 8/23, 8/27, 8/28-29 this file
records NO-EVIDENCE instead of inventing a confirmation.
"""
from __future__ import annotations

import json
from pathlib import Path

from engine.orthogonal.major_trend import MajorTrendDetector, MT_MAJOR_UP, MT_MAJOR_DOWN, MT_SHOCK
from engine.orthogonal.rolling_book import RollingBook

ROOT = Path(__file__).resolve().parents[1]
REPLAY_DIR = ROOT / "data" / "replay"
WINDOWS = ("2026-08-23", "2026-08-27", "2026-08-28", "2026-08-29")


def _replay_files() -> dict[str, Path]:
    found: dict[str, Path] = {}
    if not REPLAY_DIR.is_dir():
        return found
    for day in WINDOWS:
        for pat in (f"{day}*.jsonl", f"{day}*.csv", f"*{day}*"):
            hits = list(REPLAY_DIR.glob(pat))
            if hits:
                found[day] = hits[0]
                break
    return found


def test_as_of_refuses_future_ticks():
    book = RollingBook()
    book.push("BTCUSDT", ts_ms=1_000, price=100.0, quote_cum=1.0)
    book.push("BTCUSDT", ts_ms=10_000, price=103.0, quote_cum=2.0)
    win_now = book.snapshot(as_of_ms=1_000, window_s=9.0)["BTCUSDT"]
    win_future = book.snapshot(as_of_ms=10_000, window_s=9.0)["BTCUSDT"]
    assert win_now.price_now == 100.0
    assert win_future.price_now == 103.0
    # as_of=1000 must not see the later print
    assert win_now.ret == 0.0 or abs(win_now.price_now - 100.0) < 1e-9


def test_isolated_spike_is_shock_not_trend():
    det = MajorTrendDetector()
    book = RollingBook()
    t0 = 1_000_000
    book.push("BTCUSDT", ts_ms=t0, price=100.0, quote_cum=10.0)
    book.push("ETHUSDT", ts_ms=t0, price=10.0, quote_cum=5.0)
    book.push("BTCUSDT", ts_ms=t0 + 180_000, price=102.4, quote_cum=11.0)
    book.push("ETHUSDT", ts_ms=t0 + 180_000, price=10.01, quote_cum=5.1)
    snap = det.evaluate(book, t0 + 180_000)
    assert snap.state != MT_MAJOR_UP
    assert snap.state in {MT_SHOCK, "TRANSITION", "IDLE", "UNKNOWN"} or not snap.is_major


def test_historical_windows_status_is_explicit(tmp_path: Path):
    found = _replay_files()
    status = {
        "verdict": "NO-EVIDENCE" if not found else "HAS_FILES",
        "required_windows": list(WINDOWS),
        "found": {k: str(v) for k, v in found.items()},
        "missing": [d for d in WINDOWS if d not in found],
        "note": "Need same-as_of tick/1s/3s prints for impulse+resonance+volume. 3m bars are not sufficient.",
    }
    out = ROOT / "outputs" / "trend_replay_status.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(status, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if not found:
        assert status["verdict"] == "NO-EVIDENCE"
        assert "2026-08-27" in status["missing"]
