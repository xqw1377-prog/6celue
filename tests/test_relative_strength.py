"""Relative-strength shadow: four readings, UNKNOWN stays unknown, rank is not an open."""

from engine.orthogonal import relative_strength as rs


def setup_function() -> None:
    rs.reset_for_tests()


def _feed(n: int, btc_mul, coin_mul, *, coin: str = "ETHUSDT", ts0: int = 1_700_000_000_000):
    btc = 100.0
    px = 50.0
    for i in range(n):
        ts = ts0 + i * rs.BAR_MS
        btc *= btc_mul(i) if callable(btc_mul) else float(btc_mul)
        px *= coin_mul(i) if callable(coin_mul) else float(coin_mul)
        rs.note_completed_bar("BTCUSDT", ts, btc)
        rs.note_completed_bar(coin, ts, px)
    return rs.snapshot(coin)


def test_short_beta_sample_is_unknown_not_zero():
    assert rs.estimate_beta([0.01] * 7, [0.02] * 7) is None
    snap = _feed(12, 1.001, 1.002)
    assert snap["beta_status"] == rs.UNKNOWN
    assert snap["beta_1h"] is None
    assert snap["residual_1h"] is None


def test_residual_catches_under_follow_after_high_beta():
    def btc_mul(i):
        return 1.004 if i % 2 == 0 else 0.997

    def coin_mul(i):
        if i < 30:
            return 1.008 if i % 2 == 0 else 0.994
        return 1.005 if i % 2 == 0 else 0.9965

    snap = _feed(50, btc_mul, coin_mul)
    assert snap["beta_status"] == "OK"
    assert snap["beta_1h"] is not None and snap["beta_1h"] > 1.5
    assert snap["rel_1h"] is not None and snap["rel_1h"] > 0
    assert snap["residual_1h"] is not None and snap["residual_1h"] < 0


def test_flat_btc_variance_does_not_invent_a_beta():
    assert rs.estimate_beta([0.01] * 12, [0.02] * 12) is None


def test_two_horizon_resilience_is_only_a_sort_label():
    snap = _feed(81, 0.998, 0.999)
    assert snap["rel_1h"] is not None and snap["rel_1h"] > 0
    assert snap["rel_4h"] is not None and snap["rel_4h"] > 0
    assert snap["portrait"] == rs.STRONG
    assert snap["priority_long"] == rs.PRIORITY
    assert snap["opens_affected"] is False


def test_one_episode_does_not_become_a_rate():
    snap = _feed(21, 0.998, 0.999)
    assert snap["down_events"] == 1
    assert snap["down_resilient_rate"] is None


def test_three_down_episodes_record_resilience():
    snap = _feed(61, 0.998, 0.999)
    assert snap["down_events"] >= 3
    assert snap["down_resilient_rate"] == 1.0
    assert snap["down_amplified_rate"] == 0.0


def test_gap_does_not_shift_the_window():
    ts0 = 1_700_000_000_000
    for i in range(16):
        if i == 12:
            continue
        ts = ts0 + i * rs.BAR_MS
        rs.note_completed_bar("BTCUSDT", ts, 100 + i)
        rs.note_completed_bar("SOLUSDT", ts, 10 + i)
    snap = rs.snapshot("SOLUSDT")
    assert snap["rel_15m"] is None
    assert snap["portrait"] == rs.CONFLICT
    assert snap["priority_long"] == rs.NO_PRIORITY
    assert snap["priority_short"] == rs.NO_PRIORITY


def test_fading_while_price_still_rises():
    def btc_mul(_i):
        return 1.0005

    def coin_mul(i):
        return 1.003 if i < 70 else 1.001

    snap = _feed(81, btc_mul, coin_mul)
    assert snap["change"] == rs.FADING
    assert snap["priority_long"] in {rs.PRIORITY, rs.UNCHANGED, rs.DEFER, rs.NO_PRIORITY}


def test_conflict_gets_no_priority_and_rank_is_not_an_allow():
    def btc_mul(_i):
        return 1.0

    def coin_mul(i):
        return 1.002 if i < 61 else 0.998

    snap = _feed(81, btc_mul, coin_mul)
    assert snap["portrait"] == rs.CONFLICT
    assert snap["priority_long"] == rs.NO_PRIORITY
    assert snap["priority_short"] == rs.NO_PRIORITY
    assert "allow" not in snap
    assert rs.trend_priority(rs.WEAK, "SHORT") == rs.PRIORITY
    assert rs.trend_priority(rs.WEAK, "LONG") == rs.DEFER


def test_open_filter_only_vetoes_relative_direction_mismatch():
    strong = _feed(81, 0.998, 0.999, coin="ENAUSDT")
    assert strong["portrait"] == rs.STRONG
    assert rs.open_filter("ENAUSDT", "LONG", enabled=True)[0] is True
    ok, reason = rs.open_filter("ENAUSDT", "SHORT", enabled=True)
    assert ok is False
    assert "RELATIVE_STRENGTH_DEFER" in reason

    # UNKNOWN cannot create or remove an existing permission.
    assert rs.open_filter("NEWUSDT", "LONG", enabled=True)[0] is True
    assert rs.open_filter("NEWUSDT", "SHORT", enabled=True)[0] is True


def test_restart_persist_restores_relative_strength_without_unknown_reset():
    before = _feed(81, 0.998, 0.999, coin="WLDUSDT")
    saved = rs.to_persist()
    rs.reset_for_tests()
    assert rs.snapshot("WLDUSDT")["portrait"] == rs.CONFLICT
    rs.load_persist(saved)
    after = rs.snapshot("WLDUSDT")
    assert after["portrait"] == rs.STRONG
    assert after["rel_1h"] == before["rel_1h"]
    assert after["rel_4h"] == before["rel_4h"]


def test_startup_history_seed_is_immediately_rankable():
    ts0 = 1_700_000_000_000
    btc = [(ts0 + i * rs.BAR_MS, 100.0 * (0.999 ** i)) for i in range(81)]
    coin = [(ts0 + i * rs.BAR_MS, 50.0 * (1.0005 ** i)) for i in range(81)]
    assert rs.seed_history("BTCUSDT", btc) == 81
    assert rs.seed_history("NEARUSDT", coin) == 81
    snap = rs.snapshot("NEARUSDT")
    assert snap["portrait"] == rs.STRONG
    assert snap["priority_long"] == rs.PRIORITY
    assert snap["priority_short"] == rs.DEFER


def test_duplicate_bar_timestamp_is_ignored(tmp_path):
    ts = 1_700_000_000_000
    rs.note_completed_bar("BTCUSDT", ts, 100.0, state_dir=tmp_path)
    first = rs.note_completed_bar("ETHUSDT", ts, 10.0, state_dir=tmp_path)
    again = rs.note_completed_bar("ETHUSDT", ts, 11.0, state_dir=tmp_path)
    assert first is not None
    assert again is None
    snap = rs.snapshot("ETHUSDT")
    assert snap["rel_15m"] is None
    lines = (tmp_path / "relative_strength_shadow.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1


def test_completed_bar_hook_does_not_change_permission(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_ORTHOGONAL_SHADOW", "0")
    monkeypatch.setenv("V5_ORTHOGONAL_ENFORCE", "0")
    from engine.orthogonal.runtime import maybe_record_orthogonal_shadow

    class Bar:
        close = 10.0

    out = maybe_record_orthogonal_shadow(
        state_dir=tmp_path,
        symbol="ETHUSDT",
        price=10.0,
        bar=Bar(),
        bar_ts_ms=1_700_000_000_000,
    )
    assert out is None
    text = (tmp_path / "relative_strength_shadow.jsonl").read_text(encoding="utf-8")
    assert '"opens_affected": false' in text
    assert '"shadow": true' in text


def test_shadow_row_does_not_claim_to_affect_opens(tmp_path):
    ts = 1_700_000_000_000
    rs.note_completed_bar("BTCUSDT", ts, 100.0, state_dir=tmp_path)
    row = rs.note_completed_bar("ETHUSDT", ts, 10.0, state_dir=tmp_path)
    assert row is not None
    assert row["opens_affected"] is False
    text = (tmp_path / "relative_strength_shadow.jsonl").read_text(encoding="utf-8")
    assert "ETHUSDT" in text
    assert "BTCUSDT" not in text
