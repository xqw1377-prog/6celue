"""BOOK_SPINE_V1 — market-fact state machine, entry gate only."""

from __future__ import annotations

from engine.book_spine import (
    DIR_CHOP,
    DIR_DOWN,
    DIR_UP,
    ST_CAND_UP,
    ST_CHOP,
    ST_CLEAR_DOWN,
    ST_CLEAR_UP,
    ST_DECAY_UP,
    ST_STRONG_UP,
    BookSpineManager,
    BookSpineSnapshot,
    MarketFacts,
    blocks_counter_entry,
    cn_invalidated,
    observe_direction,
    promote_strong,
    step_state,
)


def _up_facts(**kw) -> MarketFacts:
    base = dict(
        ts=1_700_000_000.0,
        n_valid=22,
        n_up=16,
        n_down=6,
        up_ratio=0.72,
        btc_change_pct=0.8,
        btc_session_dir="UP",
        btc_structure="BULLISH",
        majors_up=4,
        majors_down=1,
        majors_n=5,
        cn_consensus=False,
        cn_dir="FLAT",
        session_age_h=1.0,
        regime_dir="CHOP",
    )
    base.update(kw)
    return MarketFacts(**base)


def _down_facts(**kw) -> MarketFacts:
    return _up_facts(
        n_up=6,
        n_down=16,
        up_ratio=0.28,
        btc_change_pct=-0.8,
        btc_session_dir="DOWN",
        btc_structure="BEARISH",
        majors_up=1,
        majors_down=4,
        **kw,
    )


def test_market_facts_has_no_position_fields():
    names = set(MarketFacts.__dataclass_fields__)
    forbidden = {
        "pnl", "positions", "n_long", "n_short", "net_exposure",
        "long_pnl", "short_pnl", "open_count",
    }
    assert not (names & forbidden)


def test_cn_alone_cannot_create_up_observation():
    facts = MarketFacts(
        n_valid=22,
        n_up=11,
        n_down=11,
        up_ratio=0.50,
        btc_structure="FLAT",
        majors_up=2,
        majors_down=2,
        majors_n=4,
        cn_consensus=True,
        cn_dir="UP",
        session_age_h=0.5,
    )
    d, _, detail = observe_direction(facts)
    assert d == DIR_CHOP
    assert detail["why"] == "breadth_mixed"


def test_stale_cn_does_not_make_strong():
    facts = _up_facts(cn_consensus=True, cn_dir="UP", session_age_h=10.0, up_ratio=0.68)
    assert promote_strong(ST_CLEAR_UP, facts, DIR_UP) == ST_CLEAR_UP


def test_invalidated_morning_cn_is_not_authority():
    facts = _up_facts(cn_consensus=True, cn_dir="UP", session_age_h=1.0, up_ratio=0.30, n_up=6, n_down=16)
    assert cn_invalidated(facts, DIR_UP) is True
    assert promote_strong(ST_CLEAR_UP, facts, DIR_UP) == ST_CLEAR_UP


def test_clear_plus_fresh_cn_can_promote_strong():
    facts = _up_facts(cn_consensus=True, cn_dir="UP", session_age_h=1.0, up_ratio=0.70)
    assert promote_strong(ST_CLEAR_UP, facts, DIR_UP) == ST_STRONG_UP


def test_live_80pct_breadth_promotes_strong():
    facts = _up_facts(up_ratio=0.84, n_up=19, n_down=3)
    assert promote_strong(ST_CLEAR_UP, facts, DIR_UP) == ST_STRONG_UP


def test_hysteresis_three_obs_to_clear():
    st, ok, fail = ST_CHOP, 0, 0
    facts = _up_facts()
    st, ok, fail = step_state(st, DIR_UP, consec_ok=ok, consec_fail=fail, facts=facts)
    assert st == ST_CAND_UP
    assert blocks_counter_entry("SHORT", BookSpineSnapshot(state=st)) is False
    st, ok, fail = step_state(st, DIR_UP, consec_ok=ok, consec_fail=fail, facts=facts)
    assert st == ST_CAND_UP
    st, ok, fail = step_state(st, DIR_UP, consec_ok=ok, consec_fail=fail, facts=facts)
    assert st == ST_CLEAR_UP
    snap = BookSpineSnapshot(state=ST_CLEAR_UP, direction=DIR_UP, strength="CLEAR")
    assert blocks_counter_entry("SHORT", snap) is True
    assert blocks_counter_entry("LONG", snap) is False


def test_cannot_jump_clear_up_to_clear_down():
    facts = _down_facts()
    st, ok, fail = step_state(ST_CLEAR_UP, DIR_DOWN, consec_ok=3, consec_fail=0, facts=facts)
    assert st == ST_DECAY_UP
    st, ok, fail = step_state(st, DIR_DOWN, consec_ok=ok, consec_fail=fail, facts=facts)
    assert st == ST_CHOP
    assert st != ST_CLEAR_DOWN


def test_candidate_fail_returns_chop():
    facts = _up_facts()
    st, ok, fail = step_state(ST_CAND_UP, DIR_CHOP, consec_ok=1, consec_fail=0, facts=facts)
    assert st == ST_CHOP


def test_chop_allows_both_sides():
    snap = BookSpineSnapshot(state=ST_CHOP, direction=DIR_CHOP, strength="WEAK")
    assert blocks_counter_entry("LONG", snap) is False
    assert blocks_counter_entry("SHORT", snap) is False


def test_manager_force_path_to_clear_and_block():
    BookSpineManager.reset()
    mgr = BookSpineManager.get()
    t = 1_700_000_000.0
    snap = None
    for i in range(3):
        snap = mgr.observe(_up_facts(ts=t + i * 300), force=True)
    assert snap is not None
    assert snap.state == ST_CLEAR_UP
    assert blocks_counter_entry("SHORT", snap) is True
    assert blocks_counter_entry("LONG", snap) is False
    BookSpineManager.reset()


def test_disabled_never_blocks(monkeypatch):
    monkeypatch.setenv("V5_BOOK_SPINE_ENABLE", "0")
    snap = BookSpineSnapshot(state=ST_CLEAR_UP, direction=DIR_UP, strength="CLEAR")
    assert blocks_counter_entry("SHORT", snap) is False
