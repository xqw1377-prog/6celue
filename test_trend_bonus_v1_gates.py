import numpy as np

from engine.backtest import apply_signal_gates


def _arr(x, dtype):
    return np.array(x, dtype=dtype)


def test_apply_signal_gates_trend_blocks_countertrend_reversal():
    n = 32
    rows = _arr([10], np.int64)
    entry = _arr([11], np.int64)
    stype_rev = _arr([0], np.int8)
    btc_master_neutral = _arr([0] * n, np.int8)

    regime_long = _arr([0] * n, np.int8)
    regime_long[10] = 1

    out = apply_signal_gates(
        rows,
        entry,
        _arr([1], np.int64),
        stype_rev,
        regime_long,
        btc_master_neutral,
        allow_reversal_in_trend_same_dir=True,
        strict_reversal_block_in_trend=False,
    )
    assert len(out[0]) == 0


def test_apply_signal_gates_trend_allows_same_dir_reversal_when_enabled():
    n = 32
    rows = _arr([10], np.int64)
    entry = _arr([11], np.int64)
    stype_rev = _arr([0], np.int8)
    btc_master_neutral = _arr([0] * n, np.int8)

    regime_long = _arr([0] * n, np.int8)
    regime_long[10] = 1

    out = apply_signal_gates(
        rows,
        entry,
        _arr([0], np.int64),
        stype_rev,
        regime_long,
        btc_master_neutral,
        allow_reversal_in_trend_same_dir=True,
        strict_reversal_block_in_trend=False,
    )
    assert len(out[0]) == 1


def test_apply_signal_gates_strict_mode_blocks_all_reversal_in_trend():
    n = 32
    rows = _arr([10], np.int64)
    entry = _arr([11], np.int64)
    stype_rev = _arr([0], np.int8)
    btc_master_neutral = _arr([0] * n, np.int8)

    regime_long = _arr([0] * n, np.int8)
    regime_long[10] = 1

    out = apply_signal_gates(
        rows,
        entry,
        _arr([0], np.int64),
        stype_rev,
        regime_long,
        btc_master_neutral,
        allow_reversal_in_trend_same_dir=True,
        strict_reversal_block_in_trend=True,
    )
    assert len(out[0]) == 0


def test_apply_signal_gates_blocks_against_btc_master_direction():
    n = 32
    rows = _arr([10], np.int64)
    entry = _arr([11], np.int64)
    stype_rev = _arr([0], np.int8)

    regime_range = _arr([0] * n, np.int8)
    btc_master_long = _arr([0] * n, np.int8)
    btc_master_long[10] = 1

    out = apply_signal_gates(
        rows,
        entry,
        _arr([1], np.int64),
        stype_rev,
        regime_range,
        btc_master_long,
        allow_reversal_in_trend_same_dir=True,
        strict_reversal_block_in_trend=False,
    )
    assert len(out[0]) == 0


if __name__ == "__main__":
    test_apply_signal_gates_trend_blocks_countertrend_reversal()
    test_apply_signal_gates_trend_allows_same_dir_reversal_when_enabled()
    test_apply_signal_gates_strict_mode_blocks_all_reversal_in_trend()
    test_apply_signal_gates_blocks_against_btc_master_direction()
    print("ok")

