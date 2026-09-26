from engine.orthogonal.btc_shock import BTCShockMachine
from engine.orthogonal.constants import SHOCK_NORMAL


def test_large_timestamp_gap_does_not_create_synthetic_shock():
    machine = BTCShockMachine()
    machine.on_btc_3m(
        ts_ms=1_000_000,
        open_=70_000,
        high=70_100,
        low=69_900,
        close=70_000,
        volume=100,
    )

    state = machine.on_btc_3m(
        ts_ms=1_000_000 + 443 * 180_000,
        open_=80_000,
        high=80_100,
        low=79_900,
        close=80_000,
        volume=100,
    )

    assert state.state == SHOCK_NORMAL
    assert state.event_id == ""
