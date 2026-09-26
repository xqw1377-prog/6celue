from dashboard.health_alerts import hermes_parity_warnings


def test_missing_parity_report_is_not_a_banner():
    review = {
        "review_count": 22,
        "inputs": {
            "parity_report": "",
            "parity_report_selection": {"coverage": 0, "strict_linked_matched": 0},
        },
    }
    assert hermes_parity_warnings(review) == []


def test_explicit_unavailable_is_not_a_banner():
    review = {
        "review_count": 22,
        "inputs": {
            "parity_report": "docs/baselines/parity_daily/old.json",
            "parity_report_selection": {"available": False, "coverage": 0, "expected": 0},
        },
    }
    assert hermes_parity_warnings(review) == []


def test_real_parity_gap_still_warns():
    review = {
        "review_count": 22,
        "inputs": {
            "parity_report": "outputs/strategy_chain_replay_24h/latest.json",
            "parity_report_selection": {
                "available": True,
                "coverage": 4,
                "expected": 23,
                "live_closes": 9,
                "strict_linked_matched": 0,
            },
        },
    }
    msgs = hermes_parity_warnings(review)
    assert len(msgs) == 2
    assert "覆盖不足：4/23" in msgs[0][1]
    assert "strict linked" in msgs[1][1]
