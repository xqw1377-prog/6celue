"""影子退出验收。夹具都是示例，差额不能当成实盘收益改善。"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

from shadow_exit_overlay.config import ConfigError, canonical_hash, load_config
from shadow_exit_overlay.metrics import max_drawdown
from shadow_exit_overlay.overlay import evaluate
from shadow_exit_overlay.pricing import execution_window
from shadow_exit_overlay.rules import evaluate_rules
from shadow_exit_overlay.schema import Event, parse_event
from tests.shadow_exit_overlay.builders import (
    BASE,
    DUR,
    bar,
    close_ts,
    engine_sort,
    entry,
    exit_fill,
    funding,
    open_ts,
    unit_bar,
)

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "shadow_exit_overlay"


def _run(events, **kw):
    book, summary = evaluate(events, **kw)
    return book, summary, {row["position_id"]: row for row in book.rows()}


def _reversal_events(symbol: str = "BTCUSDT", position_id: str = "rev", sample_role: str | None = "synthetic_example"):
    events = []
    for i in range(26):
        if i == 5:
            events.append(bar(i, 100, 100.5, 50, 100, symbol, sample_role=sample_role))
        else:
            events.append(unit_bar(i, 100, symbol, sample_role=sample_role))
    events.append(bar(26, 100, 100.2, 97.8, 98, symbol, sample_role=sample_role))
    events.append(bar(27, 98.4, 130, 97, 98, symbol, sample_role=sample_role))
    for i in range(28, 31):
        events.append(unit_bar(i, 98, symbol, sample_role=sample_role))
    events.append(
        entry(
            position_id,
            close_ts(20),
            symbol=symbol,
            hard_stop=90,
            sample_role=sample_role,
        )
    )
    events.append(funding(position_id, open_ts(29), -0.02, symbol, sample_role=sample_role))
    events.append(
        exit_fill(
            position_id,
            close_ts(30),
            97,
            symbol=symbol,
            sample_role=sample_role,
            decision_basis="exchange_fill",
        )
    )
    return events


def test_frozen_parameters_are_the_hypothesis_not_a_search():
    config = load_config()
    params = config.parameters
    assert config.version == "shadow_exit_overlay_v1"
    assert config.rules_frozen_at == "2026-11-14T08:42:16Z"
    assert config.commissioned_at == "2026-11-14T16:34:00+08:00"
    assert config.doc["collection_started_at"] is None
    assert config.doc["forward_effective"] is False
    assert config.doc["parameters_selected_by_historical_search"] is False
    assert params["atr_lookback"] == 14
    assert params["reversal_break_bars"] == 3
    assert params["impulse_window_bars"] == 4
    assert params["impulse_atr_mult"] == 1.6
    assert params["impulse_min_return"] == 0.004
    assert params["confirm_body_atr_frac"] == 0.35
    assert params["giveback_min_mfe_atr"] == 1.2
    assert params["giveback_fraction"] == 0.55
    assert params["giveback_min_distance_atr"] == 0.9
    assert params["min_bars_after_entry"] == 2
    assert params["primary_extra_slippage_bps"] == 0
    assert params["stress_extra_slippage_bps"] == 5
    assert params["scenario_fee_bps_per_side"] == 4
    assert config.config_hash == canonical_hash(config.doc)
    again = load_config()
    assert again.config_hash == config.config_hash


def test_config_hash_rejects_tampering(tmp_path):
    config = load_config()
    doc = json.loads((PACKAGE / "config_v1.json").read_text(encoding="utf-8"))
    doc["config_hash"] = config.config_hash
    doc["parameters"]["impulse_atr_mult"] = 0.1
    path = tmp_path / "config.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)


def test_fast_reversal_fills_next_open_not_same_bar_or_future_wick():
    book, summary, rows = _run(_reversal_events())
    row = rows["rev"]
    shadow = row["shadow_exit"]
    assert shadow["rules"] == ["R_REV"]
    assert shadow["exec_kind"] == "next_open"
    assert shadow["price"] == pytest.approx(98.4)
    assert shadow["ts_ms"] == open_ts(27)
    assert shadow["decision_close_ts"] == close_ts(26)
    assert shadow["ts_ms"] >= shadow["decision_close_ts"]
    assert shadow["price"] != 100  # 决策根开盘
    assert shadow["price"] != 130  # 下一根的有利高点
    assert shadow["price"] != 97  # 下一根低点，也不是 baseline 的 97 被拿来当影子价
    assert row["pnl_price_shadow"] == pytest.approx(-1.6)
    assert row["pnl_price_baseline"] == pytest.approx(-3)
    assert row["paired_price_diff_usd"] == pytest.approx(1.4)
    assert row["mfe_usd_shadow"] < 2
    assert row["mfe_usd_baseline"] > 20
    assert row["mae_usd_baseline"] < 10  # 入场前的 50 低点不能算 MAE
    assert row["post_shadow_favorable_runup_usd"] > 20
    assert row["hard_stop_unchanged"] == 90
    assert "kept_baseline_exit" not in row["flags"]
    role = summary["paired_by_sample_role"]["synthetic_example"]
    assert role["n_price_eligible"] == 1
    assert role["paired_price_diff_usd"] == pytest.approx(1.4)
    assert role["n_realized_net"] == 0
    assert role["paired_realized_net_diff_usd"] is None
    assert row["shadow_exit"]["fee_source"] == "transferred_observed_rate"
    assert row["counterfactual_realized_profit"] is False
    rate = 0.04 / 97
    shadow_fee = 98.4 * rate
    net_s = -1.6 - 0.05 - shadow_fee
    net_b = -3 - 0.05 - 0.04 - 0.02
    assert row["paired_counterfactual_net_diff_usd"] == pytest.approx(net_s - net_b)
    assert summary["validated_edge_claim"] is None
    assert summary["improvement_pct"] is None
    assert summary["headline_paired_net_diff_usd"] is None
    assert summary["forward_effective"] is False
    assert "实验假设" in summary["claim_reason_zh"]
    scenario = summary["scenario_not_realized"]
    assert scenario["realized_profit"] is False
    assert scenario["includes_funding"] is False
    fee_s = (100 + 98.4) * 4 / 10_000
    fee_b = (100 + 97) * 4 / 10_000
    assert scenario["paired_diff_usd"] == pytest.approx((-1.6 - fee_s) - (-3 - fee_b))
    stressed = 98.4 * (1 - 5 / 10_000)
    assert summary["stress_slippage_not_realized"]["paired_price_diff_usd"] == pytest.approx((stressed - 100) - (97 - 100))
    assert summary["stress_slippage_not_realized"]["realized_profit"] is False
    assert summary["annualized"] is False
    assert summary["return_denominator"] == "entry_notional_usd"


def test_short_mirror_matches_long_reversal():
    long_events = _reversal_events()
    short_events = []
    for ev in long_events:
        copied = dict(ev)
        copied["symbol"] = "ETHUSDT"
        copied["event_id"] = ev["event_id"] + "-short"
        if ev["event_type"] == "market_bar":
            copied["open"] = 200 - ev["open"]
            copied["close"] = 200 - ev["close"]
            copied["high"] = 200 - ev["low"]
            copied["low"] = 200 - ev["high"]
        elif ev["event_type"] in {"entry", "exit"}:
            copied["position_id"] = "rev-short"
            copied["side"] = "SHORT"
            copied["price"] = 200 - ev["price"]
            if "hard_stop" in copied and copied["hard_stop"] is not None:
                copied["hard_stop"] = 200 - ev["hard_stop"]
        elif ev["event_type"] == "funding":
            copied["position_id"] = "rev-short"
        short_events.append(copied)
    _, _, rows = _run(long_events + short_events)
    assert rows["rev-short"]["shadow_exit"]["rules"] == ["R_REV"]
    assert rows["rev-short"]["pnl_price_shadow"] == pytest.approx(rows["rev"]["pnl_price_shadow"])
    assert rows["rev-short"]["pnl_price_baseline"] == pytest.approx(rows["rev"]["pnl_price_baseline"])
    assert rows["rev-short"]["shadow_exit"]["price"] == pytest.approx(200 - 98.4)
    assert rows["rev-short"]["side"] == "SHORT"


def test_giveback_exits_early_and_records_truncated_runup():
    symbol = "BTCUSDT"
    events = [unit_bar(i, 100, symbol) for i in range(17)]
    events += [
        bar(17, 100, 101, 100, 100.8, symbol),
        bar(18, 100.8, 101.8, 100.8, 101.6, symbol),
        bar(19, 101.6, 102.6, 101.6, 102.4, symbol),
        bar(20, 102.4, 102.5, 100.9, 101.0, symbol),
        bar(21, 101.0, 112, 100.5, 110, symbol),
        bar(22, 110, 111, 109, 110, symbol),
    ]
    events.append(entry("gb", close_ts(16), hard_stop=90))
    events.append(exit_fill("gb", close_ts(22), 110, decision_basis="exchange_fill"))
    _, summary, rows = _run(events)
    row = rows["gb"]
    assert row["shadow_exit"]["rules"] == ["R_GB"]
    assert row["shadow_exit"]["price"] == pytest.approx(101)
    assert row["shadow_exit"]["exec_kind"] == "next_open"
    assert row["pnl_price_shadow"] == pytest.approx(1)
    assert row["pnl_price_baseline"] == pytest.approx(10)
    assert row["paired_price_diff_usd"] == pytest.approx(-9)
    assert row["post_shadow_favorable_runup_usd"] >= 11
    role = summary["paired_by_sample_role"]["synthetic_example"]
    assert role["worsened_price_count"] == 1
    assert role["truncated_winner_count"] == 1
    assert summary["validated_edge_claim"] is None


def test_quiet_path_keeps_baseline_exit_and_can_be_realized():
    events = [unit_bar(i, 100) for i in range(8)]
    # 零波动：ATR 退化，规则不得因为除零或空阈值而开火。
    events = [bar(i, 100, 100, 100, 100) for i in range(8)]
    events.append(entry("quiet", close_ts(2), hard_stop=90, fee=0.05))
    events.append(funding("quiet", close_ts(4), 0.0))
    events.append(exit_fill("quiet", close_ts(6), 99, fee=0.01, decision_basis="exchange_fill", realized_pnl_usd=-1))
    _, summary, rows = _run(events)
    row = rows["quiet"]
    assert row["shadow_exit"]["exec_kind"] == "baseline_fill"
    assert row["shadow_exit"]["rules"] == []
    assert row["paired_price_diff_usd"] == pytest.approx(0)
    assert row["paired_realized_net_diff_usd"] == pytest.approx(0)
    assert row["counterfactual_realized_profit"] is True
    role = summary["paired_by_sample_role"]["synthetic_example"]
    assert role["n_realized_net"] == 1
    assert role["realized_profit"] is True
    assert summary["headline_paired_net_diff_usd"] is None


def test_missing_fee_is_scenario_not_realized_net():
    events = [bar(i, 100, 100, 100, 100) for i in range(6)]
    events.append(entry("nofee", close_ts(1), fee=None, hard_stop=90))
    events.append(exit_fill("nofee", close_ts(4), 99, fee=None, decision_basis="exchange_fill"))
    _, summary, rows = _run(events)
    row = rows["nofee"]
    assert row["paired_counterfactual_net_diff_usd"] is None
    assert row["paired_realized_net_diff_usd"] is None
    assert "fee_missing" in row["flags"]
    assert summary["scenario_not_realized"]["realized_profit"] is False
    assert summary["scenario_not_realized"]["n"] == 1


def test_no_exit_does_not_invent_future_close():
    events = [unit_bar(i, 100) for i in range(4)]
    events.append(bar(4, 150, 180, 140, 170))
    events.append(entry("open1", close_ts(1), hard_stop=90))
    _, summary, rows = _run(events)
    row = rows["open1"]
    assert row["status"] == "open"
    assert row["pnl_price_baseline"] is None
    assert row["pnl_price_shadow"] is None
    assert row["shadow_exit"] is None
    assert summary["open_positions"] == 1
    blob = json.dumps(row)
    assert "170" not in blob


def test_hard_stop_gap_and_intrabar_do_not_take_the_better_price():
    events = [
        bar(0, 100, 101, 99, 100),
        bar(1, 94, 96, 93, 94.5),  # 开盘跳过 95
        entry("gap", close_ts(0), hard_stop=95),
        exit_fill("gap", close_ts(1), 94, decision_basis="exchange_fill"),
        bar(2, 100, 101, 99, 100, symbol="ETHUSDT", event_id="eth-bar-2"),
        bar(3, 100, 101, 94, 99, symbol="ETHUSDT", event_id="eth-bar-3"),
        entry("intra", close_ts(2, ), symbol="ETHUSDT", hard_stop=95),
        exit_fill("intra", close_ts(3), 99, symbol="ETHUSDT", side="LONG", decision_basis="exchange_fill"),
    ]
    # entry ts for intra uses close of bar index 2 on the BTC clock; ETH bars use the same index clock.
    _, _, rows = _run(events)
    assert rows["gap"]["shadow_exit"]["price"] == pytest.approx(94)
    assert rows["gap"]["shadow_exit"]["exec_kind"] == "hard_stop_gap_open"
    assert rows["gap"]["shadow_exit"]["price"] != pytest.approx(95)
    assert rows["intra"]["shadow_exit"]["price"] == pytest.approx(95)
    assert rows["intra"]["shadow_exit"]["price"] != pytest.approx(99)
    assert rows["intra"]["shadow_exit"]["price"] != pytest.approx(94)


def test_stop_and_favorable_target_on_same_bar_are_excluded_and_conservative():
    events = [
        bar(0, 100, 100, 100, 100),
        bar(1, 100, 105, 95, 100),
        entry("amb", close_ts(0), hard_stop=96, favorable_level=104),
        exit_fill("amb", close_ts(1), 105, decision_basis="exchange_fill"),
    ]
    _, summary, rows = _run(events)
    row = rows["amb"]
    assert row["shadow_exit"]["price"] == pytest.approx(96)
    assert "same_bar_unorderable" in row["eligibility_blockers"]
    assert summary["paired_by_sample_role"]["synthetic_example"]["n_price_eligible"] == 0
    assert summary["paired_by_sample_role"]["synthetic_example"]["paired_price_diff_usd"] is None


def test_same_bar_open_fill_is_not_treated_as_a_close_decision():
    events = [bar(i, 100, 100.2, 99.8, 100, symbol="BTCUSDT") for i in range(6)]
    events.append(bar(6, 105, 105.2, 99, 100, symbol="BTCUSDT"))
    events += [bar(i, 100, 100.2, 99.8, 100, symbol="ETHUSDT") for i in range(6)]
    events.append(bar(6, 105, 105.2, 99, 100, symbol="ETHUSDT"))
    events.append(entry("c01", close_ts(2), symbol="BTCUSDT", hard_stop=90))
    events.append(exit_fill("c01", close_ts(6), 105, symbol="BTCUSDT"))
    events.append(entry("realopen", close_ts(2), symbol="ETHUSDT", hard_stop=90))
    events.append(exit_fill("realopen", close_ts(6), 105, symbol="ETHUSDT", decision_basis="exchange_fill"))
    _, _, rows = _run(events)
    assert "same_bar_open_fill_suspected" in rows["c01"]["eligibility_blockers"]
    assert "same_bar_open_fill_suspected" not in rows["realopen"]["eligibility_blockers"]


def test_execution_window_rejects_the_decision_bar_open():
    decision = Event(
        event_id="d",
        event_type="market_bar",
        ts_ms=close_ts(3),
        symbol="BTCUSDT",
        open_ts_ms=open_ts(3),
        close_ts_ms=close_ts(3),
        open=100,
        high=101,
        low=90,
        close=95,
        closed=True,
    )
    assert execution_window(close_ts(3), decision, DUR, 0.1) == "same_bar"


def test_rule_function_rejects_a_future_bar():
    config = load_config()
    bars = []
    for i in range(5):
        ev, err = parse_event(unit_bar(i))
        assert err is None and ev is not None
        bars.append(ev)
    future, err = parse_event(unit_bar(8))
    assert future is not None and err is None
    with pytest.raises(RuntimeError, match="lookahead"):
        evaluate_rules(
            side="LONG",
            entry_price=100,
            entry_ts=close_ts(1),
            bars=bars + [future],
            decision=bars[-1],
            config=config,
            duration_ok=True,
            gap_blocked=False,
        )


def test_groups_keep_losses_manual_closes_and_external_rows():
    events = [
        entry("sys", BASE + 20_000_000_000, price=100, hard_stop=90),
        exit_fill("sys", BASE + 20_000_000_000 + DUR, 90, decision_basis="exchange_fill"),
        entry("man", BASE + 21_000_000_000, price=100, hard_stop=90),
        exit_fill("man", BASE + 21_000_000_000 + DUR, 80, source="manual", exit_reason="手工", decision_basis="exchange_fill"),
        entry("ext", BASE + 22_000_000_000, price=100, hard_stop=90, source="external"),
        exit_fill("ext", BASE + 22_000_000_000 + DUR, 110, source="external", decision_basis="exchange_fill"),
        exit_fill("ghost", BASE + 23_000_000_000, 50, source="unknown"),
    ]
    _, summary, rows = _run(events)
    assert rows["sys"]["group"] == "system_open_system_close"
    assert rows["sys"]["pnl_price_baseline"] < 0
    assert rows["man"]["group"] == "system_open_manual_close"
    assert "manual_close" in rows["man"]["flags"]
    assert rows["man"]["pnl_price_baseline"] < 0
    assert rows["ext"]["group"] == "external_unknown"
    assert rows["ghost"]["group"] == "external_unknown"
    assert rows["ghost"]["pnl_price_baseline"] is None
    groups = summary["groups"]
    assert set(groups) == {"system_open_system_close", "system_open_manual_close", "external_unknown"}
    assert groups["system_open_system_close"]["n"] == 1
    assert groups["system_open_system_close"]["n_baseline_losses"] == 1
    assert groups["system_open_manual_close"]["n_baseline_losses"] == 1
    assert groups["external_unknown"]["n"] == 2


def test_stale_missing_duplicate_and_late_do_not_invent_prices():
    events = _reversal_events()
    # 把本应成交的下一根改成陈旧行情，开盘价很漂亮也不能用。
    events = [ev for ev in events if ev["event_id"] != "bar-BTCUSDT-27-180000"]
    events.append(bar(27, 200, 210, 190, 205, quality="stale"))
    _, _, rows = _run(events)
    shadow = rows["rev"]["shadow_exit"] or {}
    assert shadow.get("price") is None
    assert rows["rev"]["status"] in {"baseline_closed_shadow_pending", "shadow_unpriced"}
    assert shadow.get("price") != 200

    gappy = [ev for ev in _reversal_events(position_id="gaplate") if ev["event_id"] != "bar-BTCUSDT-22-180000"]
    first, _ = evaluate(engine_sort(gappy))
    before = first.rows()[0]["shadow_exit"]["price"]
    late = bar(22, 100, 100.5, 10, 100, event_id="bar-BTCUSDT-22-180000")
    second, _ = evaluate([late], state=first.to_dict())
    row = second.rows()[0]
    assert row["shadow_exit"]["price"] == before
    assert "tape_late_bar" in row["flags"]
    assert before != pytest.approx(10)

    conflict = [unit_bar(i) for i in range(6)]
    conflict.append(entry("dup", close_ts(1), hard_stop=90))
    conflict.append(bar(3, 100, 140, 99, 100, event_id="bar-BTCUSDT-3-180000-other"))
    _, _, rows = _run(conflict)
    assert "duplicate_bar_conflict" in rows["dup"]["eligibility_blockers"]
    assert rows["dup"]["mfe_usd_baseline"] < 5

    invalid = [unit_bar(i) for i in range(2)]
    invalid.append(entry("badbar", close_ts(1), hard_stop=90))
    invalid.append(bar(2, 100, 90, 110, 100))
    _, _, rows = _run(invalid)
    assert "invalid_ohlc_during_hold" in rows["badbar"]["flags"]


def test_hour_bars_do_not_reuse_the_three_minute_thresholds():
    events = []
    for i in range(12):
        events.append(bar(i, 100, 100.5, 99.5, 100, duration=3_600_000))
    events.append(bar(12, 100, 100, 80, 80, duration=3_600_000))
    events.append(bar(13, 70, 70, 70, 70, duration=3_600_000))
    events.append(entry("hour", close_ts(4, 3_600_000), hard_stop=50))
    events.append(exit_fill("hour", close_ts(13, 3_600_000), 70, decision_basis="exchange_fill"))
    _, summary, rows = _run(events)
    assert rows["hour"]["shadow_exit"]["exec_kind"] == "baseline_fill"
    assert "bar_duration_not_v1" in rows["hour"]["eligibility_blockers"]
    assert summary["paired_by_sample_role"]["synthetic_example"]["paired_price_diff_usd"] is None


def test_gap_after_signal_does_not_use_a_later_favorable_open():
    events = _reversal_events(position_id="miss")
    events = [ev for ev in events if ev["event_id"] != "bar-BTCUSDT-27-180000"]
    events.append(bar(40, 150, 160, 140, 155, event_id="bar-BTCUSDT-40-180000"))
    _, _, rows = _run(events)
    row = rows["miss"]
    assert row["pnl_price_shadow"] is None
    assert "shadow_exec_unpriced" in row["flags"]
    assert row["shadow_exit"]["price"] is None


def test_duplicate_events_and_restart_are_idempotent():
    events = engine_sort(_reversal_events())
    once, summary, _ = _run(events)
    twice, _, _ = _run(events + events)
    assert [row["paired_price_diff_usd"] for row in once.rows()] == [row["paired_price_diff_usd"] for row in twice.rows()]
    assert len(twice.positions) == 1
    mid = len(events) // 2
    part, _ = evaluate(events[:mid])
    rest_book, rest_summary = evaluate(events[mid:], state=part.to_dict())
    assert rest_book.rows() == once.rows()
    assert rest_summary["paired_by_sample_role"]["synthetic_example"]["paired_price_diff_usd"] == pytest.approx(
        summary["paired_by_sample_role"]["synthetic_example"]["paired_price_diff_usd"]
    )
    again, _ = evaluate([], state=rest_book.to_dict())
    assert again.rows() == once.rows()
    bad_state = part.to_dict()
    bad_state["config_hash"] = "0" * 64
    with pytest.raises(ValueError, match="config_hash"):
        evaluate([], state=bad_state)


def test_no_reentry_add_or_reverse_after_shadow_exit():
    events = _reversal_events()
    again = entry("rev", close_ts(28), price=50, side="SHORT", hard_stop=80)
    again["event_id"] = "entry-rev-again"
    events.append(again)
    _, _, rows = _run(events)
    assert rows["rev"]["side"] == "LONG"
    assert rows["rev"]["entry"]["qty"] == 1
    assert "add_or_reentry_forbidden" in rows["rev"]["flags"]
    assert len(rows) == 1


def test_multi_position_drawdown_uses_one_timeline():
    events = _reversal_events()
    for i in range(8):
        events.append(unit_bar(i + 20, 100, "ETHUSDT"))
    events.append(entry("eth", close_ts(20), symbol="ETHUSDT", hard_stop=90))
    events.append(exit_fill("eth", close_ts(30), 100, symbol="ETHUSDT", decision_basis="exchange_fill"))
    book, summary, _ = _run(events)
    exposures = [
        (point["baseline_exposure_usd"], point["shadow_exposure_usd"])
        for point in book.equity
    ]
    assert any(shadow + 1 < baseline for baseline, shadow in exposures)
    assert summary["max_dd"]["n_points"] > summary["max_dd"]["n_same_exposure_points"] >= 1
    assert summary["max_dd"]["annualized"] is False
    assert summary["max_dd"]["baseline_usd"] is not None
    assert summary["max_dd"]["same_exposure_baseline_usd"] is not None


def test_max_drawdown_unit():
    assert max_drawdown([]) is None
    assert max_drawdown([0, 5, 4, 7, 1]) == 6


def test_forward_is_not_an_automatic_improvement_claim():
    config = load_config()
    events = _reversal_events(sample_role=None)
    book, summary, rows = _run(
        events,
        collection_started_at=config.rules_frozen_at,
        code_sha="deadbeef",
    )
    assert rows["rev"]["sample_role"] == "forward"
    assert summary["sample_role"] == "forward"
    assert summary["forward_effective"] is True
    assert summary["paired_by_sample_role"]["forward"]["paired_price_diff_usd"] == pytest.approx(1.4)
    assert summary["validated_edge_claim"] is None
    assert summary["improvement_pct"] is None
    assert summary["headline_paired_net_diff_usd"] is None

    early = [
        entry("old", config.rules_frozen_at_ms - 60_000, hard_stop=90, sample_role=None),
        exit_fill("old", config.rules_frozen_at_ms - 1_000, 90, decision_basis="exchange_fill", sample_role=None),
    ]
    _, early_summary, early_rows = _run(
        early,
        collection_started_at=config.rules_frozen_at,
        code_sha="deadbeef",
    )
    assert early_rows["old"]["sample_role"] == "exploratory_replay"
    assert early_summary["forward_effective"] is False
    assert early_summary["paired_by_sample_role"]["forward"]["n_price_eligible"] == 0


def test_package_has_no_trading_write_path_and_live_code_is_untouched():
    forbidden_imports = {
        "engine",
        "exchange",
        "ccxt",
        "requests",
        "urllib",
        "http",
        "socket",
        "aiohttp",
        "websocket",
        "binance",
        "dashboard",
    }
    forbidden_calls = {
        "place_order",
        "create_order",
        "cancel_order",
        "new_order",
        "submit_order",
        "send_order",
        "transfer",
        "withdraw",
        "set_leverage",
    }
    for path in PACKAGE.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    assert root not in forbidden_imports, path
            elif isinstance(node, ast.ImportFrom):
                root = (node.module or "").split(".")[0]
                assert root not in forbidden_imports, path
            elif isinstance(node, ast.Call):
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                assert name not in forbidden_calls, path
    for live in [ROOT / "engine", ROOT / "exchange", ROOT / "main_v5.py", ROOT / "run_v5.py"]:
        files = [live] if live.is_file() else list(live.rglob("*.py"))
        for path in files:
            text = path.read_text(encoding="utf-8", errors="ignore")
            assert "shadow_exit_overlay" not in text

    events = [entry("x", BASE + 30_000_000_000, hard_stop=90)]
    events.append(
        {
            "event_id": "order-1",
            "event_type": "place_order",
            "symbol": "BTCUSDT",
            "ts_ms": BASE + 30_000_000_000,
            "side": "SHORT",
            "qty": 5,
            "price": 1,
        }
    )
    book, _, _ = _run(events)
    assert len(book.positions) == 1
    assert book.positions["x"].side == "LONG"
    assert any(row.get("reason") == "unsupported_event_type" for row in book.audits)


def test_cli_is_idempotent_and_rejects_a_json_array(tmp_path):
    from shadow_exit_overlay.cli import main

    events = engine_sort(_reversal_events())
    src = tmp_path / "events.jsonl"
    src.write_text("".join(json.dumps(ev, ensure_ascii=False) + "\n" for ev in events), encoding="utf-8")
    out = tmp_path / "out"
    assert main(["run", "--events", str(src), "--out", str(out), "--synthetic"]) == 0
    ledger = (out / "position_ledger.jsonl").read_bytes()
    summary = json.loads((out / "daily_summary.json").read_text(encoding="utf-8"))
    assert summary["validated_edge_claim"] is None
    assert summary["sample_role"] == "synthetic_example"
    assert main(["run", "--events", str(src), "--out", str(out), "--synthetic"]) == 0
    assert (out / "position_ledger.jsonl").read_bytes() == ledger
    array = tmp_path / "array.json"
    array.write_text("[]", encoding="utf-8")
    assert main(["run", "--events", str(array), "--out", str(tmp_path / "bad")]) == 2
    assert main(["hash"]) == 0


def _rule_hit(first_low: float, rolling_low: float, decision_close: float):
    events = [unit_bar(i, 100) for i in range(16)]
    for i in range(16, 19):
        events.append(bar(i, 100, 100.5, first_low, 100))
    for i in range(19, 22):
        events.append(bar(i, 100, 100.5, rolling_low, 100))
    events.append(bar(22, 100, 100.2, min(decision_close, rolling_low) - 0.2, decision_close))
    parsed = []
    for raw in events:
        ev, err = parse_event(raw)
        assert err is None and ev is not None
        parsed.append(ev)
    return evaluate_rules(
        side="LONG",
        entry_price=100,
        entry_ts=close_ts(15),
        bars=parsed,
        decision=parsed[-1],
        config=load_config(),
        duration_ok=True,
        gap_blocked=False,
    )


def test_r_rev_is_the_rolling_three_bars_before_the_decision():
    # 头 3 根的 low 是 97，收盘 97.2 破不了它们；紧邻决策根的 3 根 low 是 99.5，破得了。
    rolling = _rule_hit(first_low=97, rolling_low=99.5, decision_close=97.2)
    assert rolling.rules == ["R_REV"]
    assert rolling.evidence["structure_break"] is True
    # 头 3 根 low 是 99.5，若锁的是入场后固定前 3 根，这里会破；紧邻的 3 根 low 是 90，收盘 95 破不了。
    fixed_would_fire = _rule_hit(first_low=99.5, rolling_low=90, decision_close=95)
    assert fixed_would_fire.fired is False


def test_documented_cli_entries_do_not_exit_zero_without_work(tmp_path):
    env = dict(**{k: v for k, v in __import__("os").environ.items()})
    env["PYTHONPATH"] = str(ROOT)
    for module in ("shadow_exit_overlay", "shadow_exit_overlay.cli"):
        bare = subprocess.run(
            [sys.executable, "-m", module],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
        )
        assert bare.returncode != 0, module
        assert bare.stdout.strip() or bare.stderr.strip()
        hashed = subprocess.run(
            [sys.executable, "-m", module, "hash"],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
        )
        assert hashed.returncode == 0, hashed.stderr
        body = json.loads(hashed.stdout)
        assert body["config_hash"] == load_config().config_hash
        assert body["forward_effective"] is False
        assert body["collection_started_at"] is None
        assert hashed.stdout.strip() != ""

    events = tmp_path / "events.jsonl"
    events.write_text("", encoding="utf-8")
    out = tmp_path / "cli-out"
    run = subprocess.run(
        [sys.executable, "-m", "shadow_exit_overlay.cli", "run", "--events", str(events), "--out", str(out)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stderr
    summary = json.loads((out / "daily_summary.json").read_text(encoding="utf-8"))
    assert summary["validated_edge_claim"] is None
    assert summary["forward_effective"] is False
    assert summary["collection_started_at"] is None
    assert (out / "position_ledger.jsonl").exists()


def test_source_manifest_lists_file_bytes_without_equating_other_hashes():
    from shadow_exit_overlay.source_manifest import MANIFEST_PATH, build_manifest

    committed = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    fresh = build_manifest()
    assert committed["files"] == fresh["files"]
    assert committed["config_semantic_hash"] == "aa746639a01bc331d17b3880285725a54144d09183dd8c28b2bc0bfe3e4cc5b5"
    assert committed["config_semantic_hash"] == fresh["config_semantic_hash"]
    assert committed["config_file_sha256"] == fresh["config_file_sha256"]
    assert committed["config_semantic_hash"] != committed["config_file_sha256"]
    assert committed["git_commit"] is None
    assert committed["git_tree"] is None
    assert committed["archive_sha256"] is None
    assert committed["collection_started_at"] is None
    assert committed["forward_effective"] is False
    paths = [row["path"] for row in committed["files"]]
    assert "shadow_exit_overlay/config_v1.json" in paths
    assert "shadow_exit_overlay/SOURCE_MANIFEST.json" not in paths
    assert "shadow_exit_overlay/rules.py" in paths
    assert len(paths) == len(set(paths))


def test_empty_input_does_not_invent_a_result():
    _, summary, rows = _run([])
    assert rows == {}
    assert summary["sample_role"] == "empty"
    assert summary["headline_paired_net_diff_usd"] is None
    assert summary["improvement_pct"] is None
    assert summary["validated_edge_claim"] is None
    assert summary["groups"]["system_open_manual_close"]["n"] == 0
    assert summary["max_dd"]["baseline_usd"] is None
    assert summary["days_shanghai"] == []
