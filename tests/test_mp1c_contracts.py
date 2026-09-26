"""MP1-C / MP1R contracts. No live. No gates."""
from __future__ import annotations

from engine.mr_premise_shadow.mp1_corpus import load_mp1c_prereg, load_mp1r_prereg, sha_canonical
from engine.mr_premise_shadow.mp1_series import load_mp1_prereg
from engine.mr_premise_shadow.mp0_truth import load_mp_program


def test_program_status_after_mp1r():
    prog = load_mp_program()
    assert prog["status"] == "CLOSED"
    assert prog["mp0"] == "PASS"
    assert prog["mp1"] == "PASS"
    assert prog["mp1c"] == "PASS"
    assert prog["mp0_contract"] == "FROZEN"
    assert prog["real_corpus_build"] == "FROZEN"
    assert prog["mp1r"] == "COMPLETE"
    assert prog["early_premise_information"] == "NO-EVIDENCE"
    assert prog["mp_early_premise_gate"] == "NO-EVIDENCE / CLOSED"
    assert prog["mp2"] == "STOP"
    assert prog["continue_mp2"] == "FORBIDDEN"
    assert prog["mr_pre_order_gate"] == "DO_NOT_CONNECT"
    assert prog["live"] == "DENIED"
    assert prog["grants_entry_permission"] is False
    assert prog["weak_mean_shift_is_not_a_gate"] is True
    assert prog["can_answer"]["premise_broken_definition"] is True
    assert prog["can_answer"]["which_real_episodes_are_knives"] is True
    assert prog["can_answer"]["early_evidence_at_first_core_signal"] is True
    assert prog["can_answer"]["can_block_bad_mr_before_entry"] is False


def test_mp1c_is_not_separation():
    c = load_mp1c_prereg()
    assert "separation_analysis" in c["mp1c_is_not"]
    assert c["input"]["expected_raw_signal_count"] == 707005
    assert "rebuild_digest" in c["required_digests"]


def test_mp1r_stop_frozen_before_results():
    r = load_mp1r_prereg()
    assert r["status"] == "NOT-STARTED"
    assert r["frozen_before_results"] is True
    assert r["threshold_search"] is False
    assert r["combination_search"] is False
    assert r["forward_regime_may_be_feature"] is False
    assert r["primary_label"] == "PREMISE_BROKEN_vs_REVERSION_VALID"
    assert r["otherwise"]["mp2"] == "STOP"
    assert r["otherwise"]["early_premise_information"] == "NO-EVIDENCE"


def test_mp1_still_not_a_gate():
    cfg = load_mp1_prereg()
    assert cfg["enter_mp2"] is False
    assert "gate" in cfg["mp1_is_not"]


def test_digest_is_stable():
    a = sha_canonical([("a", 1), ("b", None)])
    b = sha_canonical([("a", 1), ("b", None)])
    assert a == b
    assert a != sha_canonical([("a", 2)])


def test_mp1c_seal_excludes_btc_and_matches_707k():
    from pathlib import Path
    import json
    seal = json.loads(Path("tests/fixtures/mr_premise/mp1c_seal.json").read_text(encoding="utf-8"))
    assert seal["raw_signal_count"] == 707005
    assert seal["raw_signal_count_match"] is True
    assert seal["btc_in_mr_universe"] is False
    assert seal["mp1r"] == "NOT-STARTED"
    assert seal["separation_analysis"] is False
    assert seal["grants_entry_permission"] is False


def test_mp1r_seal_is_no_evidence_stop():
    from pathlib import Path
    import json
    seal = json.loads(Path("tests/fixtures/mr_premise/mp1r_seal.json").read_text(encoding="utf-8"))
    assert seal["mp1r"] == "COMPLETE"
    assert seal["early_premise_information"] == "NO-EVIDENCE"
    assert seal["mp2"] == "STOP"
    assert seal["repeatable_fields"] == []
    assert seal["implement_abc_gate"] is False
    assert seal["grants_entry_permission"] is False
    assert seal["live"] == "DENIED"
    assert seal["program_closed"] is True
    assert seal["continue_mp2"] == "FORBIDDEN"
    assert seal["weak_mean_shift_is_not_a_gate"] is True


def test_close_seal_forbids_mp2_and_expansion():
    from pathlib import Path
    import json
    close = json.loads(Path("tests/fixtures/mr_premise/mp_close_seal.json").read_text(encoding="utf-8"))
    assert close["status"] == "CLOSED"
    assert close["mp2"] == "STOP"
    assert close["continue_mp2"] == "FORBIDDEN"
    assert close["mr_pre_order_gate"] == "DO_NOT_CONNECT"
    assert close["pid_54060"] == "UNCHANGED_BY_MP1R"
    assert close["if_research_continues"]["status"] == "NOT-STARTED"
    assert close["if_research_continues"]["may_not_continue_as_mp2"] is True
    assert "MR has no value" in close["must_not_expand_to"]
    assert close["immutable"] is True
    assert close["if_research_continues"]["name"] == "MR_POST_SIGNAL_RESOLUTION"
    assert "生产阻断门" in close["accurate_conclusion_zh"]


def test_closed_program_cannot_reopen_mp2(tmp_path):
    import json
    from pathlib import Path
    from engine.mr_premise_shadow.mp0_truth import load_mp_program
    src = json.loads(Path("tests/fixtures/mr_premise/mp_program.json").read_text(encoding="utf-8"))
    src["mp2"] = "GO"
    bad = tmp_path / "mp_program.json"
    bad.write_text(json.dumps(src), encoding="utf-8")
    try:
        load_mp_program(bad)
    except ValueError as e:
        assert "cannot reopen MP2" in str(e)
    else:
        raise AssertionError("closed program must refuse MP2 reopen")


def test_cannot_reopen_by_changing_status_off_closed(tmp_path):
    import json
    from pathlib import Path
    from engine.mr_premise_shadow.mp0_truth import load_mp_program
    src = json.loads(Path("tests/fixtures/mr_premise/mp_program.json").read_text(encoding="utf-8"))
    src["status"] = "IN_PROGRESS"
    bad = tmp_path / "mp_program.json"
    bad.write_text(json.dumps(src), encoding="utf-8")
    try:
        load_mp_program(bad)
    except ValueError as e:
        assert "cannot reopen closed MP program" in str(e)
    else:
        raise AssertionError("close seal must block status rollback")


def test_cannot_drop_continue_mp2_forbidden(tmp_path):
    import json
    from pathlib import Path
    from engine.mr_premise_shadow.mp0_truth import load_mp_program
    src = json.loads(Path("tests/fixtures/mr_premise/mp_program.json").read_text(encoding="utf-8"))
    src.pop("continue_mp2", None)
    bad = tmp_path / "mp_program.json"
    bad.write_text(json.dumps(src), encoding="utf-8")
    try:
        load_mp_program(bad)
    except ValueError as e:
        assert "cannot continue MP2" in str(e)
    else:
        raise AssertionError("continue_mp2 FORBIDDEN cannot be dropped")


def test_rerun_mp1r_blocked_while_closed():
    from engine.mr_premise_shadow.mp1_diagnose import run_mp1r
    try:
        run_mp1r(out_dir="analysis/mr_premise_mp1r_must_not_rerun")
    except ValueError as e:
        assert "CLOSED" in str(e)
        assert "reopen MP2" in str(e)
    else:
        raise AssertionError("CLOSED program must refuse MP1R rerun")

