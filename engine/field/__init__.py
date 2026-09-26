"""SPES v2 Field Engine — Market dynamics control system.

Replaces discrete regime classification (TREND/CHOP/HYBRID) with
continuous R/V/A field dynamics for entry, sizing, and exit decisions.

Architecture:
    regime_field_engine.py  — R(t), V(t), A(t) computation
    field_state.py          — Per-symbol state cache
    field_policy.py         — Entry policy (driven by R/V/A)
    field_sizing.py         — Position sizing (field-driven)
    field_exit.py           — Exit policy (field-driven)
    field_explainer.py      — Explainability layer
"""
