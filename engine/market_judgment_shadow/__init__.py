"""MARKET JUDGMENT SHADOW — JQ0/JQ1/JQ2A/JQ2R.

LIVE_IMPORT = 0. grants_entry_permission = false.
JQ production promotion ENDED. L3 MODEL REJECTED. Do not retune.
Next program: engine.mr_premise_shadow (MP0), still not live.
"""
from __future__ import annotations

LIVE_IMPORT = 0
GRANTS_ENTRY_PERMISSION = False
EXECUTION_ORDER_ID = ""
JQ_VERSION = "jq0-jq1-jq2a-real-20260912"

from engine.market_judgment_shadow.evidence_ledger import (  # noqa: E402
    DomainRecord,
    EvidenceLedger,
    build_evidence_ledger,
)
from engine.market_judgment_shadow.jq2_descriptive import describe_five_level
from engine.market_judgment_shadow.jq2_l3_timing import (
    evaluate_jq2a,
    evaluate_process,
    classify_counter_mr,
)
from engine.market_judgment_shadow.level_classifier import classify_level
from engine.market_judgment_shadow.phase_classifier import classify_phase
from engine.market_judgment_shadow.snapshot import (
    DecisionSnapshot,
    MarketEpisode,
    group_episodes,
)
from engine.market_judgment_shadow.truth_contract import (
    INTRABAR_NOT_VALIDATED,
    ForwardWindowLabel,
    MRCounterfactual,
    evaluate_l3_counterfactual,
    label_forward_horizons,
    load_jq0_prereg,
)

__all__ = [
    "LIVE_IMPORT",
    "GRANTS_ENTRY_PERMISSION",
    "EXECUTION_ORDER_ID",
    "JQ_VERSION",
    "INTRABAR_NOT_VALIDATED",
    "DecisionSnapshot",
    "MarketEpisode",
    "group_episodes",
    "ForwardWindowLabel",
    "label_forward_horizons",
    "load_jq0_prereg",
    "evaluate_l3_counterfactual",
    "MRCounterfactual",
    "DomainRecord",
    "EvidenceLedger",
    "build_evidence_ledger",
    "classify_level",
    "classify_phase",
    "evaluate_jq2a",
    "evaluate_process",
    "classify_counter_mr",
    "describe_five_level",
]
