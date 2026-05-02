import json
from engine.decision_chain import run_decision_chain

params = json.load(open('dc_v1_params.json'))['BTC']['params']
print(f'Params: {params}')

# Test edge touch at LOW (close very close to l_min_4h)
print(f'\nTest 1: Close at 49000, l_min_4h=49000 (distance=0%)')
ctx = run_decision_chain(
    coin='BTC', bar_idx=0, close=49000, h_max_4h=52000, l_min_4h=49000, edge_thr=0.02,
    v_ratio=1.5, k_ratio=0.5, e_ratio=0.5,
    turn_ratio_20=0.8, turnover_surge_consec=0, last_exit_bar=-999, cooldown_bars=20,
    is_up_bar=False, is_down_bar=True,
    v_rev_min=params['v_rev_min'], k_rev_max=params['k_rev_max'], e_rev_max=params['e_rev_max'],
    k_trend_min=params['k_trend_min'], e_trend_min=params['e_trend_min'],
    v_vac_max=0.7, k_vac_min=1.5, e_vac_min=1.5,
)
print(f'  edge_touch: {ctx.edge_touch}, vpe_decision: {ctx.vpe_decision}, reason: {ctx.vpe_reason}')

# Test edge touch at HIGH
print(f'\nTest 2: Close at 51000, h_max_4h=51000 (SHORT reverse)')
ctx2 = run_decision_chain(
    coin='BTC', bar_idx=0, close=51000, h_max_4h=51000, l_min_4h=49000, edge_thr=0.02,
    v_ratio=1.5, k_ratio=0.5, e_ratio=0.5,
    turn_ratio_20=0.8, turnover_surge_consec=0, last_exit_bar=-999, cooldown_bars=20,
    is_up_bar=True, is_down_bar=False,
    v_rev_min=params['v_rev_min'], k_rev_max=params['k_rev_max'], e_rev_max=params['e_rev_max'],
    k_trend_min=params['k_trend_min'], e_trend_min=params['e_trend_min'],
    v_vac_max=0.7, k_vac_min=1.5, e_vac_min=1.5,
)
print(f'  edge_touch: {ctx2.edge_touch}, vpe_decision: {ctx2.vpe_decision}, reason: {ctx2.vpe_reason}')

# Test with k_ratio too high (fails reverse, triggers sleep_reverse)
print(f'\nTest 3: k_ratio=0.9 (too high, should block reverse)')
ctx3 = run_decision_chain(
    coin='BTC', bar_idx=0, close=49000, h_max_4h=52000, l_min_4h=49000, edge_thr=0.02,
    v_ratio=1.5, k_ratio=0.9, e_ratio=0.9,
    turn_ratio_20=0.8, turnover_surge_consec=0, last_exit_bar=-999, cooldown_bars=20,
    is_up_bar=False, is_down_bar=True,
    v_rev_min=params['v_rev_min'], k_rev_max=params['k_rev_max'], e_rev_max=params['e_rev_max'],
    k_trend_min=params['k_trend_min'], e_trend_min=params['e_trend_min'],
    v_vac_max=0.7, k_vac_min=1.5, e_vac_min=1.5,
)
print(f'  edge_touch: {ctx3.edge_touch}, vpe_decision: {ctx3.vpe_decision}, reason: {ctx3.vpe_reason}')