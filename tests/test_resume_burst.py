"""Resume long after a down bar, short after an up bar, only on a volume burst."""
from engine.btc_reversal import (
    DIR_DOWN,
    DIR_UP,
    ST_CFM_DOWN,
    ST_CFM_UP,
    BtcReversalSnapshot,
    blocks_new_open,
)
from engine.orthogonal.resume_burst import resume_side, volume_burst


def _burst_vols():
    return [100.0] * 25 + [400.0] * 5


def test_volume_burst_needs_all_three_windows():
    vols = _burst_vols()
    assert volume_burst(vols) is True
    quiet = [100.0] * 30
    assert volume_burst(quiet) is False
    only3 = [100.0] * 29 + [250.0]
    assert volume_burst(only3) is False


def test_resume_is_symmetric():
    vols = _burst_vols()
    assert resume_side("UP", prev_up=False, this_up=True, vols=vols) == "LONG"
    assert resume_side("DOWN", prev_up=True, this_up=False, vols=vols) == "SHORT"
    assert resume_side("UP", prev_up=False, this_up=True, vols=[100.0] * 30) == ""
    assert resume_side("UP", prev_up=True, this_up=True, vols=vols) == ""
    assert resume_side("DOWN", prev_up=False, this_up=True, vols=vols) == ""
    assert resume_side("UP", prev_up=None, this_up=True, vols=vols) == ""
    assert resume_side("DOWN", prev_up=True, this_up=None, vols=vols) == ""


def test_confirming_down_lifts_only_the_resume_long():
    snap = BtcReversalSnapshot(state=ST_CFM_DOWN, direction=DIR_DOWN, event="REVERSAL_DOWN", disp_mag=0.012)
    assert blocks_new_open("LONG", snap) is True
    assert blocks_new_open("LONG", snap, resume_with_trend=True) is False
    assert blocks_new_open("SHORT", snap, resume_with_trend=True) is False
    assert blocks_new_open("SHORT", snap) is False


def test_confirming_up_lifts_only_the_resume_short():
    snap = BtcReversalSnapshot(state=ST_CFM_UP, direction=DIR_UP, event="REVERSAL_UP", disp_mag=0.012)
    assert blocks_new_open("SHORT", snap) is True
    assert blocks_new_open("SHORT", snap, resume_with_trend=True) is False
    assert blocks_new_open("LONG", snap, resume_with_trend=True) is False
    assert blocks_new_open("LONG", snap) is False
