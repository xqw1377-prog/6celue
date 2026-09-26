"""Strategy-chain dashboard reads research_state only."""

from dashboard.strategy_chain_research_view import (
    envelope_ok,
    fmt_usd,
    gate_status,
)


def test_envelope_requires_research_only():
    assert envelope_ok({"research_only": True, "grants_entry_permission": False}) is True
    assert envelope_ok({"research_only": True, "grants_entry_permission": True}) is False
    assert envelope_ok({}) is False


def test_overview_loader_exists():
    from dashboard.strategy_chain_research_view import load_overview, load_replay, list_research_days, spark_svg

    assert callable(load_overview) and callable(load_replay)
    assert callable(list_research_days)
    assert "polyline" in spark_svg([1, 2, 3, 2.5])


def test_gate_status_and_usd_format():
    assert gate_status({}) == ("未生成", "warn")
    ok, tone = gate_status({
        "live_import_research_ok": True,
        "research_import_execution_ok": True,
        "import_idle_ok": True,
        "protected_hashes_match": True,
    })
    assert ok == "PASS" and tone == "ok"
    assert fmt_usd(None) == "—"
    assert fmt_usd(1.2).startswith("+")
