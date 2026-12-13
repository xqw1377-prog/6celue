"""Relative-BTC ordering only batches candidates already legal to open."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from engine.live import open_selection


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    open_selection.reset_for_tests()
    monkeypatch.setenv("V5_RS_MATRIX_LIVE_SELECTION", "1")
    monkeypatch.setenv("V5_RS_SELECTION_BATCH_SEC", "0.01")
    yield
    open_selection.reset_for_tests()


def _write_frame(tmp_path):
    now_ms = int(time.time() * 1000)
    frame = {
        "minute_ms": (now_ms // 60_000 - 1) * 60_000,
        "rows": [
            {
                "symbol": "ENAUSDT",
                "quality": {"status": "OK"},
                "selection": {"long_priority_rank": 2, "short_priority_rank": None},
            },
            {
                "symbol": "WLDUSDT",
                "quality": {"status": "OK"},
                "selection": {"long_priority_rank": 1, "short_priority_rank": None},
            },
            {
                "symbol": "NEARUSDT",
                "quality": {"status": "OK"},
                "selection": {"long_priority_rank": None, "short_priority_rank": 1},
            },
        ],
    }
    (tmp_path / "relative_btc_matrix_1m_latest.json").write_text(
        json.dumps(frame), encoding="utf-8",
    )


@pytest.mark.asyncio
async def test_same_bar_legal_candidates_are_ordered_by_direction_rank(tmp_path):
    _write_frame(tmp_path)
    ena, wld = await asyncio.gather(
        open_selection.choose_open_candidate(
            state_dir=tmp_path,
            symbol="ENAUSDT",
            side="LONG",
            bar_ts_ms=123,
            slots=1,
        ),
        open_selection.choose_open_candidate(
            state_dir=tmp_path,
            symbol="WLDUSDT",
            side="LONG",
            bar_ts_ms=123,
            slots=1,
        ),
    )
    assert ena[0] is False
    assert "DEFER" in ena[1]
    assert wld[0] is True
    assert "RANK_1" in wld[1]


@pytest.mark.asyncio
async def test_single_legal_signal_outside_slot_count_still_opens(tmp_path):
    """A lone rank-2 fills the slot when the rank-1 name is not in this batch."""
    _write_frame(tmp_path)
    ok, reason = await open_selection.choose_open_candidate(
        state_dir=tmp_path,
        symbol="ENAUSDT",
        side="LONG",
        bar_ts_ms=456,
        slots=1,
    )
    assert ok is True
    assert "RANK_2" in reason


@pytest.mark.asyncio
async def test_stale_matrix_fails_closed_for_multiple_legal_candidates(tmp_path):
    stale = {
        "minute_ms": 1,
        "rows": [
            {"symbol": "ENAUSDT", "quality": {"status": "OK"}, "selection": {}},
            {"symbol": "WLDUSDT", "quality": {"status": "OK"}, "selection": {}},
        ],
    }
    (tmp_path / "relative_btc_matrix_1m_latest.json").write_text(
        json.dumps(stale), encoding="utf-8",
    )
    ena, wld = await asyncio.gather(
        open_selection.choose_open_candidate(
            state_dir=tmp_path,
            symbol="ENAUSDT",
            side="LONG",
            bar_ts_ms=789,
            slots=1,
        ),
        open_selection.choose_open_candidate(
            state_dir=tmp_path,
            symbol="WLDUSDT",
            side="LONG",
            bar_ts_ms=789,
            slots=1,
        ),
    )
    assert ena[0] is False and "DEFER" in ena[1]
    assert wld[0] is False and "DEFER" in wld[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["future", "unknown_quality"])
async def test_invalid_matrix_fails_closed_for_multiple_legal_candidates(tmp_path, case):
    now_ms = int(time.time() * 1000)
    quality = "UNKNOWN" if case == "unknown_quality" else "OK"
    minute_ms = now_ms + 60_000 if case == "future" else now_ms - 60_000
    frame = {
        "minute_ms": minute_ms,
        "rows": [
            {
                "symbol": "ENAUSDT",
                "quality": {"status": quality},
                "selection": {"long_priority_rank": 2},
            },
            {
                "symbol": "WLDUSDT",
                "quality": {"status": quality},
                "selection": {"long_priority_rank": 1},
            },
        ],
    }
    (tmp_path / "relative_btc_matrix_1m_latest.json").write_text(
        json.dumps(frame), encoding="utf-8",
    )
    results = await asyncio.gather(*[
        open_selection.choose_open_candidate(
            state_dir=tmp_path,
            symbol=symbol,
            side="LONG",
            bar_ts_ms=900 if case == "future" else 901,
            slots=1,
        )
        for symbol in ("ENAUSDT", "WLDUSDT")
    ])
    assert all((not ok) and "DEFER" in reason for ok, reason in results)


@pytest.mark.asyncio
async def test_fresh_unranked_candidates_leave_slot_empty(tmp_path):
    now_ms = int(time.time() * 1000)
    frame = {
        "minute_ms": now_ms - 60_000,
        "rows": [
            {
                "symbol": symbol,
                "quality": {"status": "OK"},
                "selection": {"long_priority_rank": None},
            }
            for symbol in ("ENAUSDT", "WLDUSDT")
        ],
    }
    (tmp_path / "relative_btc_matrix_1m_latest.json").write_text(
        json.dumps(frame), encoding="utf-8",
    )
    results = await asyncio.gather(*[
        open_selection.choose_open_candidate(
            state_dir=tmp_path,
            symbol=symbol,
            side="LONG",
            bar_ts_ms=902,
            slots=1,
        )
        for symbol in ("ENAUSDT", "WLDUSDT")
    ])
    assert all((not ok) and "DEFER" in reason for ok, reason in results)


def test_matrix_cannot_create_open_permission(tmp_path):
    _write_frame(tmp_path)
    priority, detail = open_selection.priority_from_frame(
        json.loads((tmp_path / "relative_btc_matrix_1m_latest.json").read_text()),
        symbol="NEARUSDT",
        side="LONG",
    )
    assert priority[0] == 1
    assert "NOT_PREFERRED" in detail


@pytest.mark.asyncio
async def test_single_direction_ineligible_signal_is_rejected(tmp_path):
    _write_frame(tmp_path)
    ok, reason = await open_selection.choose_open_candidate(
        state_dir=tmp_path,
        symbol="NEARUSDT",
        side="LONG",
        bar_ts_ms=903,
        slots=4,
    )
    assert ok is False
    assert "DIRECTION_NOT_PREFERRED" in reason


@pytest.mark.asyncio
@pytest.mark.parametrize("side,unranked", [("LONG", "NEARUSDT"), ("SHORT", "ENAUSDT")])
async def test_opted_in_unranked_candidate_fills_empty_slot(tmp_path, side, unranked):
    _write_frame(tmp_path)
    ok, reason = await open_selection.choose_open_candidate(
        state_dir=tmp_path, symbol=unranked, side=side, bar_ts_ms=904, slots=2, allow_fill=True,
    )
    assert ok is True and reason.startswith("RS_SELECTION_FILL")


@pytest.mark.asyncio
async def test_ranked_candidate_keeps_priority_over_fill(tmp_path):
    _write_frame(tmp_path)
    near, wld = await asyncio.gather(
        open_selection.choose_open_candidate(
            state_dir=tmp_path, symbol="NEARUSDT", side="LONG", bar_ts_ms=905, slots=1, allow_fill=True,
        ),
        open_selection.choose_open_candidate(
            state_dir=tmp_path, symbol="WLDUSDT", side="LONG", bar_ts_ms=905, slots=1, allow_fill=True,
        ),
    )
    assert wld[0] is True and "RANK_1" in wld[1]
    assert near[0] is False and "DEFER" in near[1]


@pytest.mark.asyncio
async def test_lower_rank_keeps_the_slot_ahead_of_a_fill(tmp_path):
    now_ms = int(time.time() * 1000)
    frame = {
        "minute_ms": (now_ms // 60_000 - 1) * 60_000,
        "rows": [
            {
                "symbol": "WLDUSDT",
                "quality": {"status": "OK"},
                "selection": {"long_priority_rank": 1},
            },
            {
                "symbol": "ENAUSDT",
                "quality": {"status": "OK"},
                "selection": {"long_priority_rank": 3},
            },
            {
                "symbol": "NEARUSDT",
                "quality": {"status": "OK"},
                "selection": {"long_priority_rank": None},
            },
        ],
    }
    (tmp_path / "relative_btc_matrix_1m_latest.json").write_text(
        json.dumps(frame), encoding="utf-8",
    )
    wld, ena, near = await asyncio.gather(
        open_selection.choose_open_candidate(
            state_dir=tmp_path, symbol="WLDUSDT", side="LONG", bar_ts_ms=908, slots=2, allow_fill=True,
        ),
        open_selection.choose_open_candidate(
            state_dir=tmp_path, symbol="ENAUSDT", side="LONG", bar_ts_ms=908, slots=2, allow_fill=True,
        ),
        open_selection.choose_open_candidate(
            state_dir=tmp_path, symbol="NEARUSDT", side="LONG", bar_ts_ms=908, slots=2, allow_fill=True,
        ),
    )
    assert wld[0] is True and ena[0] is True
    assert near[0] is False and "DEFER" in near[1]


@pytest.mark.asyncio
async def test_fill_needs_free_slot_after_ranked(tmp_path):
    _write_frame(tmp_path)
    near, wld = await asyncio.gather(
        open_selection.choose_open_candidate(
            state_dir=tmp_path, symbol="NEARUSDT", side="LONG", bar_ts_ms=906, slots=2, allow_fill=True,
        ),
        open_selection.choose_open_candidate(
            state_dir=tmp_path, symbol="WLDUSDT", side="LONG", bar_ts_ms=906, slots=2, allow_fill=True,
        ),
    )
    assert wld[0] is True and near[0] is True and near[1].startswith("RS_SELECTION_FILL")


@pytest.mark.asyncio
async def test_stale_matrix_never_fills(tmp_path):
    stale = {"minute_ms": 1, "rows": [{"symbol": "ENAUSDT", "quality": {"status": "OK"}, "selection": {}}]}
    (tmp_path / "relative_btc_matrix_1m_latest.json").write_text(json.dumps(stale), encoding="utf-8")
    ok, reason = await open_selection.choose_open_candidate(
        state_dir=tmp_path, symbol="ENAUSDT", side="LONG", bar_ts_ms=907, slots=4, allow_fill=True,
    )
    assert ok is False and "DEFER" in reason

