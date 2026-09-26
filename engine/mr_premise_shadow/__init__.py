"""MR PREMISE VALIDITY SHADOW.

Not a trend classifier. Audits whether this 4H MR still has a reversion premise.
LIVE_IMPORT = 0. grants_entry_permission = false.
MP0 = frozen truth. MP1 = PIT evidence reconstruction. Not a gate.
"""
from __future__ import annotations

LIVE_IMPORT = 0
GRANTS_ENTRY_PERMISSION = False
EXECUTION_ORDER_ID = ""
MP_VERSION = "mp1-20260912"

from engine.mr_premise_shadow.mp0_truth import (  # noqa: E402
    NOT_EVALUABLE,
    PREMISE_BROKEN,
    PREMISE_MIXED,
    REVERSION_VALID,
    attach_dual_outcomes,
    cluster_portfolio_premise_bursts,
    cluster_symbol_premise_episodes,
    freeze_edge_levels,
    label_premise_path,
    load_mp0_prereg,
    load_mp_close_seal,
    load_mp_program,
    mp0_shadow_status,
)
from engine.mr_premise_shadow.mp1_evidence import build_evidence  # noqa: E402
from engine.mr_premise_shadow.mp1_outcome import build_outcome  # noqa: E402
from engine.mr_premise_shadow.mp1_series import load_mp1_prereg  # noqa: E402
from engine.mr_premise_shadow.mp1_tables import assemble_packet  # noqa: E402

__all__ = [
    "LIVE_IMPORT",
    "GRANTS_ENTRY_PERMISSION",
    "EXECUTION_ORDER_ID",
    "MP_VERSION",
    "REVERSION_VALID",
    "PREMISE_BROKEN",
    "PREMISE_MIXED",
    "NOT_EVALUABLE",
    "load_mp0_prereg",
    "load_mp1_prereg",
    "load_mp_close_seal",
    "load_mp_program",
    "freeze_edge_levels",
    "label_premise_path",
    "cluster_symbol_premise_episodes",
    "cluster_portfolio_premise_bursts",
    "attach_dual_outcomes",
    "mp0_shadow_status",
    "build_evidence",
    "build_outcome",
    "assemble_packet",
]
