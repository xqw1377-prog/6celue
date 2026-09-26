"""Shadow package must not be imported by the live trading path."""
from __future__ import annotations

from pathlib import Path

import engine.three_early_shadow.engine as shadow_engine
import engine.three_early_shadow.incident as shadow_incident
import engine.three_early_shadow.p2_replay as shadow_p2_replay
import engine.three_early_shadow.p31_arm_diagnosis as shadow_p31_arm
import engine.three_early_shadow.p32_arm as shadow_p32_arm
import engine.three_early_shadow.p32_replay as shadow_p32_replay
import engine.three_early_shadow.p32_scoring as shadow_p32_scoring
import engine.three_early_shadow.p33_evaluation as shadow_p33_eval
import engine.three_early_shadow.p33_extension_origin as shadow_p33_ext
import engine.three_early_shadow.p33_isolated_2054 as shadow_p33_iso
import engine.three_early_shadow.p34_outcomes as shadow_p34_out
import engine.three_early_shadow.p34_time_layers as shadow_p34_time
import engine.three_early_shadow.p34_extension_labels as shadow_p34_ext
import engine.three_early_shadow.p34_selection as shadow_p34_sel
import engine.three_early_shadow.p35_warmup as shadow_p35_warm
import engine.three_early_shadow.p35_funnel as shadow_p35_funnel
import engine.three_early_shadow.p35_classify as shadow_p35_cls
import engine.three_early_shadow.p35_event as shadow_p35_event
import engine.three_early_shadow.p36_schema as shadow_p36_schema
import engine.three_early_shadow.p36_overlap as shadow_p36_overlap
import engine.three_early_shadow.p36_label as shadow_p36_label
import engine.three_early_shadow.p36_coverage as shadow_p36_cov
import engine.three_early_shadow.p36_legacy_p35 as shadow_p36_legacy
import engine.three_early_shadow.p36_strength_trace as shadow_p36_str
import engine.three_early_shadow.p36_corpus as shadow_p36_corpus
import engine.three_early_shadow.p36_data as shadow_p36_data
import engine.three_early_shadow.p36_clocks as shadow_p36_clocks
import engine.three_early_shadow.p36a_independence as shadow_p36a_ind
import engine.three_early_shadow.p36a_split as shadow_p36a_split
import engine.three_early_shadow.p36a_sample as shadow_p36a_sample
import engine.three_early_shadow.p36a_coverage as shadow_p36a_cov
import engine.three_early_shadow.p31_experiments as shadow_p31_experiments
import engine.three_early_shadow.p31_path_diagnosis as shadow_p31_path
import engine.three_early_shadow.p31_score_attribution as shadow_p31_score
import engine.three_early_shadow.p3_diagnostic as shadow_p3_diagnostic
import engine.three_early_shadow.p3_replay as shadow_p3_replay
import engine.three_early_shadow.pressure as shadow_pressure

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_IMPORTS = (
    "engine.live",
    "engine.trader",
    "engine.capital_opportunity",
    "engine.orthogonal.runtime",
    "engine.orthogonal.live_gate",
    "engine.orthogonal.decision_engine",
)
LIVE_FILES = [
    ROOT / "engine" / "live" / "agent.py",
    ROOT / "engine" / "trader.py",
    ROOT / "engine" / "live" / "orchestrator.py",
    ROOT / "engine" / "orthogonal" / "runtime.py",
    ROOT / "engine" / "orthogonal" / "live_gate.py",
    ROOT / "engine" / "orthogonal" / "decision_engine.py",
    ROOT / "engine" / "capital_opportunity.py",
    ROOT / "scripts" / "start_live14.ps1",
]


def test_shadow_module_has_no_live_imports():
    for mod in (
        shadow_engine,
        shadow_incident,
        shadow_pressure,
        shadow_p2_replay,
        shadow_p3_diagnostic,
        shadow_p3_replay,
        shadow_p31_arm,
        shadow_p31_score,
        shadow_p31_path,
        shadow_p31_experiments,
        shadow_p32_arm,
        shadow_p32_scoring,
        shadow_p32_replay,
        shadow_p33_eval,
        shadow_p33_ext,
        shadow_p33_iso,
        shadow_p34_out,
        shadow_p34_time,
        shadow_p34_ext,
        shadow_p34_sel,
        shadow_p35_warm,
        shadow_p35_funnel,
        shadow_p35_cls,
        shadow_p35_event,
        shadow_p36_schema,
        shadow_p36_overlap,
        shadow_p36_label,
        shadow_p36_cov,
        shadow_p36_legacy,
        shadow_p36_str,
        shadow_p36_corpus,
        shadow_p36_data,
        shadow_p36_clocks,
        shadow_p36a_ind,
        shadow_p36a_split,
        shadow_p36a_sample,
        shadow_p36a_cov,
    ):
        src = Path(mod.__file__).read_text(encoding="utf-8")
        for needle in FORBIDDEN_IMPORTS:
            assert needle not in src, f"{mod.__file__} imports {needle}"


def test_live_path_does_not_import_shadow():
    needle = "three_early_shadow"
    for path in LIVE_FILES:
        text = path.read_text(encoding="utf-8")
        assert needle not in text, f"{path} must not reference {needle}"
