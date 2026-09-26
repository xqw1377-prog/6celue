from scripts.live_audit_helpers import (
    count_positions_unknown_log_lines_since_boot,
    local_open_symbols,
    reconcile_local_exchange,
)


def test_reconcile_passes_when_local_matches_api_symbols():
    st = {
        "positions_book_status": "AUTHORITATIVE",
        "agents": {
            "ETHUSDT": {"symbol": "ETHUSDT", "position_open": True, "position_qty": 1.0},
        },
    }
    out = reconcile_local_exchange(st, exchange_symbols=["ETHUSDT"])
    assert out["status"] == "PASS"
    assert out["method"] == "live_api"


def test_reconcile_warmup_when_exchange_has_positions_local_flat():
    boot = 1_700_000_100.0
    st = {
        "positions_book_status": "AUTHORITATIVE",
        "positions_book_ts": boot - 60.0,
        "exchange_positions": {
            "HYPEUSDT": {"quantity": 1.6},
        },
        "agents": {
            "HYPEUSDT": {"symbol": "HYPEUSDT", "position_open": False, "position_qty": 0.0},
        },
    }
    import time
    from unittest.mock import patch

    with patch("scripts.live_audit_helpers.time") as mt:
        mt.time.return_value = boot + 120.0
        out = reconcile_local_exchange(
            st,
            exchange_symbols=None,
            boot_wall_ts=boot,
        )
    assert out["status"] == "WARMUP"
    assert out["exchange_symbols"] == ["HYPEUSDT"]


def test_positions_unknown_count_respects_boot_timestamp(tmp_path):
    boot = 1_700_000_000.0
    log = tmp_path / "live.out.log"
    log.write_text(
        "2023-11-14 22:13:20 [WARNING] POSITIONS_UNKNOWN reason=old\n"
        "2099-01-01 00:00:10 [WARNING] POSITIONS_UNKNOWN reason=new\n",
        encoding="utf-8",
    )
    assert count_positions_unknown_log_lines_since_boot([log], boot) == 1
