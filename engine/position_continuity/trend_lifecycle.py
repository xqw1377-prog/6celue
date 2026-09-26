"""三阶段趋势组合生命周期 — 合同常量（POSITION CONTINUITY / 敞口连续率）。

DUAL CLOCK CONTRACT = IMPLEMENTED / NEEDS HARDENING
HARD EVENT SHADOW WIRING = PASS（见 hard_event_shadow.py）
POSITION CONTINUITY = SHADOW | ENFORCE = DENIED
"""

from __future__ import annotations

# 组合级模式（与 per-lot management_mode 区分；见 portfolio_mode_fsm）
PORTFOLIO_RANGE = "RANGE"
PORTFOLIO_BUILD = "TREND_BUILD"  # 建仓期：新鲜位置 + 量能，逐步填槽
PORTFOLIO_HOLD_LOCKED = "TREND_HOLD_LOCKED"  # 持有期：冻结已有品种，禁止轮换；空槽可补
PORTFOLIO_RELEASE = "TREND_RELEASE"  # 解除期：反转/结构失效后释放槽位

# 建仓期 phase（入场门影子字段，阈值 HOLD）
PHASE_FRESH = "FRESH"
PHASE_EXPANSION = "EXPANSION"
PHASE_EXTENDED = "EXTENDED"
PHASE_EXHAUSTION = "EXHAUSTION"

# 影子指标键（jsonl / dashboard 后续接入）
METRIC_EXPOSURE_CONTINUITY = "trend_exposure_continuity_ratio"
METRIC_REENTRY_COUNT = "trend_reentry_count_per_episode"
METRIC_REENTRY_PRICE_SLIPPAGE = "avg_reentry_price_slippage_pct"
METRIC_CHOP_EXIT_COUNT = "chop_discretionary_exit_count"
METRIC_BLOCKED_ROTATION = "blocked_rotation_exit_count"
METRIC_TREND_PROFIT_CAPTURE = "trend_profit_capture_ratio"
METRIC_FEE_DRAG_ON_GROSS = "fee_slippage_vs_gross_trend_pnl"
