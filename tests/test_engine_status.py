"""Dashboard engine-status view model (no Streamlit)."""
from __future__ import annotations

from dashboard.engine_status import (
    build_engine_status_view,
    header_engine_chip_html,
    render_engine_status_html,
)


def test_mr_idle_does_not_show_trend_takeover():
    v = build_engine_status_view({"state": "MR_ACTIVE", "engine": "MR", "close_barrier": "NONE"})
    assert v.engine == "MR"
    assert v.engine_label == "4H 反转"
    assert v.trend_active is False
    assert v.lifecycle_index < 0
    html = render_engine_status_html(v)
    assert "4H 反转" in html
    assert "eng-mode on" in html
    assert "趋势引擎</div>" in html
    assert "eng-rail" not in html
    assert "非大趋势窗口" not in html
    chip = header_engine_chip_html(v)
    assert "4H反转" in chip


def test_high_fast_entry_budget_is_half():
    v = build_engine_status_view(
        {
            "state": "TREND_HIGH",
            "engine": "TREND",
            "direction": "LONG",
            "trend_level": "HIGH",
            "close_barrier": "PASSED",
            "trend_event_id": "trend_up_1",
            "evidence_snapshot": {"btc_return_180s": 0.024, "aligned_symbols": 19, "market_volume_ratio": 3.2},
        },
        {
            "trend_up_1": {
                "trend_event_id": "trend_up_1",
                "lifecycle": "BUILDING",
                "capital_stage": "FAST_ENTRY",
                "stages_done": ["FAST_ENTRY"],
                "selected_symbols": ["BTCUSDT", "ETHUSDT", "SOLUSDT"],
            }
        },
    )
    assert v.trend_active is True
    assert v.lifecycle == "BUILDING"
    assert abs(v.budget_used - 0.50) < 1e-9
    assert abs(v.budget_cap - 1.00) < 1e-9
    html = render_engine_status_html(v)
    assert "eng-node now" in html
    assert "width:50.0%" in html
    assert "BTC" in html and "ETH" in html
    assert "屏障 已清零" in html
    chip = header_engine_chip_html(v)
    assert "趋势HIGH多" in chip


def test_close_barrier_required_keeps_handover_copy():
    v = build_engine_status_view(
        {
            "state": "TREND_SWITCH_CLOSING",
            "engine": "NONE",
            "direction": "LONG",
            "close_barrier": "REQUIRED",
            "trend_event_id": "trend_up_1",
        }
    )
    assert v.barrier == "REQUIRED"
    assert "清零" in v.idle_hint or "清仓" in v.idle_hint
    html = render_engine_status_html(v)
    assert "清仓交接" in html or "待清仓" in html
    assert "eng-mode on warn" in html


def test_low_planned_ghost_is_30_percent():
    v = build_engine_status_view(
        {
            "state": "TREND_LOW",
            "engine": "TREND",
            "direction": "SHORT",
            "trend_level": "LOW",
            "close_barrier": "PASSED",
        },
        {"x": {"lifecycle": "ENTERING", "stages_done": [], "selected_symbols": ["BTCUSDT"]}},
    )
    assert abs(v.budget_planned - 0.30) < 1e-9
    assert v.budget_used == 0.0
    html = render_engine_status_html(v)
    assert "eng-budget__ghost" in html
    assert "width:30.0%" in html


def test_portfolio_range_fallback_is_mr():
    v = build_engine_status_view(
        {},
        portfolio={"portfolio_engine": "MR", "portfolio_regime": "RANGE"},
    )
    assert v.engine == "MR"
    assert v.engine_label == "4H 反转"
    html = render_engine_status_html(v)
    assert "eng-rail" not in html
    assert "未知" not in html


def test_engine_overlay_class():
    from dashboard.engine_status import EngineStatusView

    html = render_engine_status_html(EngineStatusView(), overlay=True)
    assert "eng-card--overlay" in html
    assert "当前引擎" in html


def test_parse_btc_klines_and_header():
    from dashboard.engine_status import parse_btc_klines, parse_btc_ticker_24h, render_btc_tape_header_html

    rows = parse_btc_klines([
        [1_700_000_000_000, "100", "110", "90", "105", "1"],
        [1_700_000_060_000, "105", "120", "104", "118", "2"],
        ["bad"],
    ])
    assert len(rows) == 2
    assert rows[-1]["close"] == 118.0
    assert parse_btc_klines(None) == []
    tk = parse_btc_ticker_24h({"lastPrice": "65000.5", "priceChangePercent": "-1.25"})
    assert abs(tk["last"] - 65000.5) < 1e-9
    html = render_btc_tape_header_html({"ticker": tk, "interval": "1m"})
    assert "BTC 永续" in html
    assert "▼" in html
    assert "-1.25%" in html


def test_btc_shock_chip_shows_extreme(tmp_path):
    from dashboard.engine_status import header_btc_shock_chip_html

    p = tmp_path / "btc_shock_reversal.json"
    p.write_text(
        '{"level":"EXTREME","event":"SHOCK_REVERSAL_DOWN","score":84,'
        '"shock_dir":"DOWN","move_60s":-0.48,"move_180s":-0.83,'
        '"volume_ratio":2.7,"breadth":0.81}',
        encoding="utf-8",
    )
    html = header_btc_shock_chip_html(tmp_path)
    assert "急反E" in html
    assert "84" in html
    assert header_btc_shock_chip_html(tmp_path / "missing") == ""


def test_btc_reversal_chip_hides_none(tmp_path):
    from dashboard.engine_status import header_btc_reversal_chip_html

    (tmp_path / "btc_reversal.json").write_text(
        '{"state":"NONE","direction":"CHOP","age_s":0}',
        encoding="utf-8",
    )
    assert header_btc_reversal_chip_html(tmp_path) == ""
    (tmp_path / "btc_reversal.json").write_text(
        '{"state":"CONFIRMED_DOWN","direction":"DOWN","age_s":900,'
        '"disp_mag":1.32,"vol_ratio":1.6,"breadth":0.78,"struct_full":true}',
        encoding="utf-8",
    )
    html = header_btc_reversal_chip_html(tmp_path)
    assert "反转C" in html
    assert "↓" in html


def test_handover_chip_stale_is_facts_not_takeover(tmp_path):
    from dashboard.engine_status import header_engine_handover_chip_html

    (tmp_path / "engine_handover.json").write_text(
        '{"state":"MR_ELIGIBLE","facts_fresh":false,"reason":"DECISION_ENGINE_STALE"}',
        encoding="utf-8",
    )
    html = header_engine_handover_chip_html(tmp_path)
    assert "事实×" in html
    assert "接管×" not in html
    (tmp_path / "engine_handover.json").write_text(
        '{"state":"MR_ELIGIBLE","facts_fresh":true,"reason":"MR_ELIGIBLE"}',
        encoding="utf-8",
    )
    assert header_engine_handover_chip_html(tmp_path) == ""


def test_book_spine_chip_hides_chop(tmp_path):
    from dashboard.engine_status import header_book_spine_chip_html

    (tmp_path / "book_spine.json").write_text(
        '{"state":"CHOP","direction":"CHOP","strength":"WEAK","age_s":0}',
        encoding="utf-8",
    )
    assert header_book_spine_chip_html(tmp_path) == ""
    (tmp_path / "book_spine.json").write_text(
        '{"state":"CLEAR_UP","direction":"UP","strength":"CLEAR","age_s":1380,"confidence":74,'
        '"up_ratio":0.72,"long_slots":4,"short_slots":1}',
        encoding="utf-8",
    )
    html = header_book_spine_chip_html(tmp_path)
    assert "主线C" in html
    assert "↑" in html


def test_stale_last_json_weak_up_header_follows_breadth_down(tmp_path):
    """Live 2026-09-20: last.json stayed WEAK_UP while MIXED 0/6/10."""
    import json

    from dashboard.engine_status import load_engine_status_view

    (tmp_path / "portfolio_regime_last.json").write_text(
        json.dumps({
            "portfolio_regime": "RANGE",
            "portfolio_engine": "MR",
            "portfolio_direction": "NONE",
            "directional_bias": "WEAK_UP",
            "raw_regime": "RANGE",
        }),
        encoding="utf-8",
    )
    (tmp_path / "orthogonal_state.json").write_text(
        json.dumps({
            "portfolio": {
                "effective_regime": "RANGE",
                "effective_engine": "MR",
                "directional_bias": "WEAK_UP",
                "pending_bias": "WEAK_UP",
                "bias_streak": 3394,
            },
            "breadth": {
                "state": "MIXED",
                "confirmation_phase": "CONFIRMED",
                "n_votes": 10,
                "n_up": 0,
                "n_down": 6,
                "n_neutral": 4,
                "median_ret": -0.014,
            },
        }),
        encoding="utf-8",
    )
    v = load_engine_status_view(tmp_path)
    assert v.engine == "MR"
    assert v.engine_label == "震荡偏空"
    assert v.trend_active is False


def test_stale_last_json_weak_down_header_follows_breadth_up(tmp_path):
    """空转多: last.json stayed WEAK_DOWN while MIXED 6/0/10."""
    import json

    from dashboard.engine_status import load_engine_status_view

    (tmp_path / "portfolio_regime_last.json").write_text(
        json.dumps({
            "portfolio_regime": "RANGE",
            "portfolio_engine": "MR",
            "portfolio_direction": "NONE",
            "directional_bias": "WEAK_DOWN",
            "raw_regime": "RANGE",
        }),
        encoding="utf-8",
    )
    (tmp_path / "orthogonal_state.json").write_text(
        json.dumps({
            "portfolio": {
                "effective_regime": "RANGE",
                "effective_engine": "MR",
                "directional_bias": "WEAK_DOWN",
                "pending_bias": "WEAK_DOWN",
                "bias_streak": 3394,
            },
            "breadth": {
                "state": "MIXED",
                "confirmation_phase": "CONFIRMED",
                "n_votes": 10,
                "n_up": 6,
                "n_down": 0,
                "n_neutral": 4,
                "median_ret": 0.014,
            },
        }),
        encoding="utf-8",
    )
    v = load_engine_status_view(tmp_path)
    assert v.engine == "MR"
    assert v.engine_label == "震荡偏多"
    assert v.trend_active is False


def test_breadth_lean_does_not_relabel_trend_down():
    from dashboard.engine_status import apply_live_breadth_lean, build_engine_status_view

    out = apply_live_breadth_lean(
        {
            "portfolio_regime": "TREND_DOWN",
            "portfolio_engine": "TREND",
            "directional_bias": "CLEAR_DOWN",
        },
        {
            "breadth": {
                "state": "MIXED",
                "confirmation_phase": "CONFIRMED",
                "n_votes": 10,
                "n_up": 0,
                "n_down": 6,
                "n_neutral": 4,
            },
        },
    )
    assert out["portfolio_engine"] == "TREND"
    assert out["directional_bias"] == "CLEAR_DOWN"
    v = build_engine_status_view(
        {},
        portfolio={
            "portfolio_engine": "TREND",
            "portfolio_regime": "TREND_DOWN",
            "portfolio_direction": "SHORT",
        },
    )
    assert v.engine == "TREND"
    assert "震荡" not in v.engine_label


def test_breadth_lean_does_not_relabel_trend_up():
    from dashboard.engine_status import apply_live_breadth_lean, build_engine_status_view

    out = apply_live_breadth_lean(
        {
            "portfolio_regime": "TREND_UP",
            "portfolio_engine": "TREND",
            "directional_bias": "CLEAR_UP",
        },
        {
            "breadth": {
                "state": "MIXED",
                "confirmation_phase": "CONFIRMED",
                "n_votes": 10,
                "n_up": 6,
                "n_down": 0,
                "n_neutral": 4,
            },
        },
    )
    assert out["portfolio_engine"] == "TREND"
    assert out["directional_bias"] == "CLEAR_UP"
    v = build_engine_status_view(
        {},
        portfolio={
            "portfolio_engine": "TREND",
            "portfolio_regime": "TREND_UP",
            "portfolio_direction": "LONG",
        },
    )
    assert v.engine == "TREND"
    assert "震荡" not in v.engine_label
