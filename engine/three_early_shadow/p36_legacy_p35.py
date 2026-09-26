"""P3.5 label-quality overlay. Does not rewrite the P3.5 diagnostic JSON."""
from __future__ import annotations

from engine.three_early_shadow.p36_schema import LEGACY_LABEL_QUALITY_FAIL, LEGACY_P35_OVERLAP_GROUPS


def p35_status_overlay(scenario_id: str, p35_class: str) -> dict[str, str]:
    if scenario_id in LEGACY_LABEL_QUALITY_FAIL:
        return {
            "p35_diagnostic_class": p35_class,
            "status": "LABEL_QUALITY_FAIL",
            "model_usage": "EXCLUDED_DEV_OVERLAP",
            "reason": "operational_side disagrees with the assigned trend label, or the window is not a same-side breakout",
        }
    for group, members in LEGACY_P35_OVERLAP_GROUPS.items():
        if scenario_id in members:
            return {
                "p35_diagnostic_class": p35_class,
                "status": "LABEL_CONFLICTED",
                "model_usage": "EXCLUDED_DEV_OVERLAP",
                "overlap_group": group,
                "reason": "same market process split into conflicting positive/negative windows",
            }
    return {
        "p35_diagnostic_class": p35_class,
        "status": p35_class,
        "model_usage": "REGRESSION" if scenario_id == "INCIDENT_TRUE_TREND_DOWN" else "EXCLUDED_DEV_OVERLAP",
    }
