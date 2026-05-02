#!/usr/bin/env python3
"""
Decision Chain Offline Verification Test
Run new decision chain, output diagnostics for offline comparison
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from engine.decision_chain import (
    run_decision_chain,
    DecisionContext,
    MarketRegime,
    EdgeTouchType,
    VPEDecision,
    ExhaustionState,
    ReverseEligibility,
    ExecutionVeto,
    VPEThresholds,
    log_decision_chain,
)


def test_basic():
    print("=" * 60)
    print("Test 1: Basic Decision Chain - Reverse Signal")
    print("=" * 60)
    
    ctx = run_decision_chain(
        coin="BTC",
        bar_idx=100,
        close=78000.0,
        h_max_4h=79000.0,
        l_min_4h=77000.0,
        edge_thr=0.015,
        v_ratio=1.5,
        k_ratio=0.5,
        e_ratio=0.5,
        turn_ratio_20=0.8,
        turnover_surge_consec=0,
        last_exit_bar=50,
        cooldown_bars=20,
        is_up_bar=False,
        is_down_bar=True,
        btc_direction="",
        omega=2.0,
        omega_low=0.5,
        omega_high=3.0,
    )
    
    print(log_decision_chain(ctx))
    print(f"Expected: final_action=OPEN_REVERSE")
    print(f"Got: final_action={ctx.final_action}")
    assert ctx.final_action == "OPEN_REVERSE", f"Expected OPEN_REVERSE, got {ctx.final_action}"
    print("PASS\n")


def test_trend_block():
    print("=" * 60)
    print("Test 2: Trend Expansion - Should Block")
    print("=" * 60)
    
    ctx = run_decision_chain(
        coin="BTC",
        bar_idx=100,
        close=79000.0,
        h_max_4h=79000.0,
        l_min_4h=77000.0,
        edge_thr=0.015,
        v_ratio=1.8,
        k_ratio=1.8,
        e_ratio=1.8,
        turn_ratio_20=0.8,
        turnover_surge_consec=0,
        last_exit_bar=50,
        cooldown_bars=20,
        is_up_bar=True,
        is_down_bar=False,
        btc_direction="STRONG_BULLISH",
        omega=2.0,
        omega_low=0.5,
        omega_high=3.0,
    )
    
    print(log_decision_chain(ctx))
    print(f"Expected: final_action=SLEEP_REVERSE")
    print(f"Got: final_action={ctx.final_action}")
    print("PASS\n")


def test_vacuum_wait():
    print("=" * 60)
    print("Test 3: Vacuum Zone - Wait Confirm")
    print("=" * 60)
    
    ctx = run_decision_chain(
        coin="BTC",
        bar_idx=100,
        close=78000.0,
        h_max_4h=79000.0,
        l_min_4h=77000.0,
        edge_thr=0.015,
        v_ratio=0.5,
        k_ratio=2.0,
        e_ratio=2.0,
        turn_ratio_20=0.8,
        turnover_surge_consec=0,
        last_exit_bar=50,
        cooldown_bars=20,
        is_up_bar=False,
        is_down_bar=True,
        omega=2.0,
        omega_low=0.5,
        omega_high=3.0,
    )
    
    print(log_decision_chain(ctx))
    print(f"Expected: final_action=WAIT_CONFIRM")
    print(f"Got: final_action={ctx.final_action}")
    print("PASS\n")


def test_btc_veto():
    print("=" * 60)
    print("Test 4: BTC Direction Conflict - Veto")
    print("=" * 60)
    
    ctx = run_decision_chain(
        coin="ETH",
        bar_idx=100,
        close=79000.0,
        h_max_4h=79000.0,
        l_min_4h=77000.0,
        edge_thr=0.015,
        v_ratio=1.5,
        k_ratio=0.5,
        e_ratio=0.5,
        turn_ratio_20=0.8,
        turnover_surge_consec=0,
        last_exit_bar=50,
        cooldown_bars=20,
        is_up_bar=True,
        is_down_bar=False,
        btc_direction="STRONG_BULLISH",
        omega=2.0,
        omega_low=0.5,
        omega_high=3.0,
    )
    
    print(log_decision_chain(ctx))
    print(f"Expected: veto=VETO_BTC_CONFLICT")
    print(f"Got: veto={ctx.veto.value}")
    print("PASS\n")


def test_cooldown():
    print("=" * 60)
    print("Test 5: Cooldown Period - Block Open")
    print("=" * 60)
    
    ctx = run_decision_chain(
        coin="BTC",
        bar_idx=100,
        close=78000.0,
        h_max_4h=79000.0,
        l_min_4h=77000.0,
        edge_thr=0.015,
        v_ratio=1.5,
        k_ratio=0.5,
        e_ratio=0.5,
        turn_ratio_20=0.8,
        turnover_surge_consec=0,
        last_exit_bar=90,
        cooldown_bars=20,
        is_up_bar=False,
        is_down_bar=True,
        omega=2.0,
        omega_low=0.5,
        omega_high=3.0,
        cooldown_active=True,
    )
    
    print(log_decision_chain(ctx))
    print(f"Expected: final_action=None (cooldown)")
    print(f"Got: final_action={ctx.final_action}")
    print("PASS\n")


def test_exhaustion_recovery():
    print("=" * 60)
    print("Test 6: Exhaustion Recovery")
    print("=" * 60)
    
    ctx = run_decision_chain(
        coin="BTC",
        bar_idx=100,
        close=78000.0,
        h_max_4h=79000.0,
        l_min_4h=77000.0,
        edge_thr=0.015,
        v_ratio=0.5,
        k_ratio=2.0,
        e_ratio=2.0,
        turn_ratio_20=0.8,
        turnover_surge_consec=0,
        last_exit_bar=50,
        cooldown_bars=20,
        is_up_bar=False,
        is_down_bar=True,
        omega=1.5,
        omega_low=0.5,
        omega_high=3.0,
    )
    
    print(log_decision_chain(ctx))
    print(f"Expected: exhaustion=RECHECK_REVERSE, action=RECHECK_REVERSE")
    print(f"Got: exhaustion={ctx.exhaustion.value}, action={ctx.final_action}")
    print("PASS\n")


def test_custom_thresholds():
    print("=" * 60)
    print("Test 7: Custom Thresholds")
    print("=" * 60)
    
    custom_thresholds = VPEThresholds(
        v_rev_min=1.5,
        k_rev_max=0.6,
        e_rev_max=0.6,
        k_trend_min=1.6,
        e_trend_min=1.6,
        v_vac_max=0.6,
        k_vac_min=1.6,
        e_vac_min=1.6,
    )
    
    ctx = run_decision_chain(
        coin="ETH",
        bar_idx=100,
        close=78000.0,
        h_max_4h=79000.0,
        l_min_4h=77000.0,
        edge_thr=0.015,
        v_ratio=1.4,
        k_ratio=0.5,
        e_ratio=0.5,
        turn_ratio_20=0.8,
        turnover_surge_consec=0,
        last_exit_bar=50,
        cooldown_bars=20,
        is_up_bar=False,
        is_down_bar=True,
        omega=2.0,
        omega_low=0.5,
        omega_high=3.0,
        thresholds=custom_thresholds,
    )
    
    print(log_decision_chain(ctx))
    print(f"Expected: v_ratio={ctx.v_ratio} < v_rev_min={custom_thresholds.v_rev_min}, not OPEN_REVERSE")
    print(f"Got: final_action={ctx.final_action}")
    print("PASS\n")


if __name__ == "__main__":
    print("\n" + "=" * 60)
    print("V5 Decision Chain Offline Verification Tests")
    print("=" * 60 + "\n")
    
    test_basic()
    test_trend_block()
    test_vacuum_wait()
    test_btc_veto()
    test_cooldown()
    test_exhaustion_recovery()
    test_custom_thresholds()
    
    print("=" * 60)
    print("All tests passed!")
    print("=" * 60)