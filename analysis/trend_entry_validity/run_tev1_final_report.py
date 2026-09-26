"""Aggregate TEV1/D1/D2; offline counterfactual candidates; manifest-backed completion."""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from analysis.trend_entry_validity.tev1_pipeline_contract import OUT, expected_window_jobs, validate_pipeline
EXTENDED_ATR4H = 3.0
RR_MIN = 1.0

D3_ROW_AUTH = {
    "generation_mode": "OFFLINE_COUNTERFACTUAL",
    "grants_entry_permission": False,
    "execution_order_id": "",
    "live_shadow": False,
    "note": "LIVE_SHADOW requires real-time bypass stream with same fields and still no orders",
}

RR_RULES = {
    "target_from_future_mfe": "FORBIDDEN",
    "rr_uses_as_of_target_and_invalidation_only": True,
    "intrabar_both_touched": "INTRABAR_UNKNOWN",
    "earlier_than_native_counts_as_value_only_if": (
        "D setup pre-extension, executable, cost-adjusted RR>=1; time-alone insufficient"
    ),
}


def load_glob(pattern: str) -> list[dict]:
    rows = []
    for p in sorted(OUT.glob(pattern)):
        if p.name in {"tev1_final_report.json", "tev1_pipeline_completion_manifest.json"}:
            continue
        try:
            rows.append(json.loads(p.read_text(encoding="utf-8")))
        except Exception:
            pass
    return rows


def tev1_metrics(tev1: dict) -> dict[str, Any]:
    s_all = tev1.get("summary", {})
    cands = [r for r in tev1.get("rows", []) if str(r.get("record", "")).startswith("CANDIDATE")]
    skipped = [r for r in tev1.get("rows", []) if str(r.get("record", "")).startswith("SKIPPED")]

    def side_metrics(side: str) -> dict[str, Any]:
        sc = [r for r in cands if r.get("side") == side]
        no_setup = [r for r in sc if r.get("record") == "CANDIDATE_NO_SETUP"]
        setups = [r for r in sc if r.get("record") == "CANDIDATE_WITH_SETUP"]
        # Denominator: all candidates including NO_SETUP; UNKNOWN targets stay in numerators explicitly.
        execs = [r for r in setups if isinstance(r.get("rr_after_cost"), (int, float)) and r["rr_after_cost"] >= RR_MIN]
        pre_ext_exec = [
            r for r in execs
            if isinstance(r.get("extension_atr4h_at_candidate"), (int, float))
            and r["extension_atr4h_at_candidate"] < EXTENDED_ATR4H
        ]
        unknown_tgt = sum(1 for r in setups if str(r.get("target_source", "")).startswith("UNKNOWN"))
        intrabar = sum(1 for r in setups if (r.get("post_hoc") or {}).get("first_touch") == "INTRABAR_UNKNOWN")
        return {
            "candidate_denominator_includes_no_setup": len(sc),
            "no_setup": len(no_setup),
            "with_setup": len(setups),
            "executable_rr_ge_1": len(execs),
            "pre_extension_executable": len(pre_ext_exec),
            "target_unknown_among_setups": unknown_tgt,
            "intrabar_unknown_among_setups": intrabar,
            "side_data_sufficient": len(sc) > 0,
        }

    long_m, short_m = side_metrics("LONG"), side_metrics("SHORT")
    return {
        "rr_measurement_rules": RR_RULES,
        "skipped_symbols": len(skipped),
        "LONG": long_m,
        "SHORT": short_m,
        "layer2_native_gap": (s_all.get("all", {}).get("no_setup_share") or 0) >= 0.5,
        "both_sides_reported_separately": True,
        "sides_compensation_allowed": False,
    }


def d1_family_metrics(d1: dict) -> dict[str, Any]:
    rows = d1.get("rows", [])
    by_f: dict[str, list] = {}
    for r in rows:
        by_f.setdefault(r.get("family", "?"), []).append(r)
    out: dict[str, Any] = {}
    for fam, xs in by_f.items():
        rr = [x["cost_adjusted_RR"] for x in xs if isinstance(x.get("cost_adjusted_RR"), (int, float))]
        pre_exec = [
            x for x in xs
            if isinstance(x.get("extension_atr4h"), (int, float))
            and x["extension_atr4h"] < EXTENDED_ATR4H
            and isinstance(x.get("cost_adjusted_RR"), (int, float))
            and x["cost_adjusted_RR"] >= RR_MIN
        ]
        inv = sum(1 for x in xs if (x.get("post_hoc") or {}).get("first_touch") == "INVALIDATION")
        intrabar = sum(1 for x in xs if (x.get("post_hoc") or {}).get("first_touch") == "INTRABAR_UNKNOWN")
        out[fam] = {
            "n": len(xs),
            "pre_extension_executable": len(pre_exec),
            "rr_median_as_of": statistics.median(rr) if rr else None,
            "invalidation_first_rate": round(inv / len(xs), 3) if xs else None,
            "intrabar_unknown_rate": round(intrabar / len(xs), 3) if xs else None,
            "fake_breakout_proxy_rate": d1.get("summary_by_family", {}).get(fam, {}).get("fake_breakout_proxy_rate"),
        }
    return out


def match_d1(label: str, d1_files: list[dict]) -> dict | None:
    key = str(label).lower()
    for d in d1_files:
        dl = str(d.get("label", "")).lower()
        if dl == key.replace("ctrl_", "").lower() or key.lower().endswith(dl) or dl in key.lower():
            return d
    return None


def _d_signal_on_window(lw: dict) -> bool:
    fams = lw.get("d1_families") or {}
    return any((st.get("pre_extension_executable") or 0) > 0 for st in fams.values())


def classify_d_research(
    pipeline_complete: bool,
    contract: dict,
    dev: dict | None,
    controls: list[dict],
) -> tuple[str, str]:
    """Final states: PIPELINE_INCOMPLETE | D_NO_CANDIDATE | D_CANDIDATE_FOR_VALIDATION | D_MIXED | D_REJECTED_ON_DEV."""
    if not pipeline_complete:
        return "PIPELINE_INCOMPLETE", "await manifest-complete windows, hashes, non-overlap, row conservation"

    dev_sig = _d_signal_on_window(dev) if dev else False
    ctrl_sig = [w for w in controls if _d_signal_on_window(w)]
    ctrl_fake = [w for w in controls if "FAKE_BREAKOUT" in str(w.get("label", ""))]
    ctrl_chop = [w for w in controls if "CHOP" in str(w.get("label", ""))]

    # UP/DOWN: require both sides reported somewhere in control TEV1 (not compensating).
    long_any = any(w.get("tev1", {}).get("LONG", {}).get("side_data_sufficient") for w in controls)
    short_any = any(w.get("tev1", {}).get("SHORT", {}).get("side_data_sufficient") for w in controls)
    if not (long_any and short_any):
        return "D_MIXED_REQUIRES_MORE_DEV", "control windows lack both LONG and SHORT denominators; extend sample"

    if dev_sig and not ctrl_sig:
        return "D_REJECTED_ON_DEV", "structure signal only on development sample; stop before live shadow"

    if ctrl_sig and ctrl_fake:
        fake_hits = sum(
            sum((st.get("n") or 0) for st in (w.get("d1_families") or {}).values())
            for w in ctrl_fake if _d_signal_on_window(w)
        )
        if fake_hits > 0:
            return "D_MIXED_REQUIRES_MORE_DEV", "fake-breakout windows show D triggers; refine structure families"

    if len(ctrl_sig) >= 2 and not dev_sig:
        return "D_CANDIDATE_FOR_VALIDATION", (
            "freeze D rules → unseen holdout read-once → then LIVE_SHADOW → then L1+D chain; production DENIED"
        )
    if len(ctrl_sig) >= 1 and dev_sig:
        return "D_CANDIDATE_FOR_VALIDATION", "candidate on dev+controls; still requires unseen holdout before value claim"

    if ctrl_chop and any(_d_signal_on_window(w) for w in ctrl_chop):
        return "D_MIXED_REQUIRES_MORE_DEV", "chop windows trigger D setups"

    return "D_NO_CANDIDATE", "no pre-extension executable D setups on independent controls"


def d3_aggregation_status(contract: dict, d3_rows: int) -> str:
    if not contract.get("complete_windows"):
        return "NOT_YET_AGGREGATED"
    if contract.get("d1_rows_total", 0) == 0:
        return "NOT_YET_AGGREGATED"
    if d3_rows == 0:
        return "NOT_YET_AGGREGATED"
    if contract.get("row_conservation_d1_to_d3"):
        return "CONSERVATION_OK"
    return "CONSERVATION_FAIL"


def main() -> None:
    manifest_path = OUT / "tev1_window_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {"windows": {}}
    contract = validate_pipeline(manifest)
    completion_path = OUT / "tev1_pipeline_completion_manifest.json"
    completion_path.write_text(json.dumps(contract, ensure_ascii=False, indent=2), encoding="utf-8")

    tev1_files = load_glob("tev1_*.json")
    d1_files = load_glob("d1_*.json")

    by_window: list[dict] = []
    dev_row: dict | None = None
    controls: list[dict] = []
    for job in expected_window_jobs(manifest):
        label = job["label"]
        t = next((x for x in tev1_files if x.get("label") == label), None)
        if t is None:
            continue
        lw: dict[str, Any] = {"label": label, "class": job["class"], "tev1": tev1_metrics(t)}
        d1 = match_d1(label, d1_files)
        if d1:
            lw["d1_families"] = d1_family_metrics(d1)
            lw["d2_row_counts"] = {
                "native_executable": lw["tev1"]["LONG"]["executable_rr_ge_1"] + lw["tev1"]["SHORT"]["executable_rr_ge_1"],
                "d1_rows": len(d1.get("rows", [])),
            }
        by_window.append(lw)
        if label == "DEV_TODAY":
            dev_row = lw
        elif label.startswith("CTRL_"):
            controls.append(lw)

    shadow_path = OUT / "d3_offline_counterfactual_candidates.jsonl"
    n_shadow = 0
    with shadow_path.open("w", encoding="utf-8") as f:
        for d in d1_files:
            for r in d.get("rows", []):
                row = {**D3_ROW_AUTH, "program": "TEV1_D1_OFFLINE_COUNTERFACTUAL", "window_label": d.get("label"),
                       **{k: r[k] for k in r if k != "post_hoc"}}
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
                n_shadow += 1

    # Re-validate conservation after write
    contract = validate_pipeline(manifest)
    agg_status = d3_aggregation_status(contract, n_shadow)

    d_state, d_next = classify_d_research(contract["pipeline_complete"], contract, dev_row, controls)

    ruling_path = OUT / "tev1_frozen_ruling_20260918.json"
    ruling = json.loads(ruling_path.read_text(encoding="utf-8")) if ruling_path.exists() else {}

    report = {
        "generated": "tev1_final_report",
        "pipeline_complete": contract["pipeline_complete"],
        "pipeline_completion_manifest": str(completion_path.name),
        "completion_summary": {
            "expected_windows": contract["expected_windows"],
            "complete_windows": contract["complete_windows"],
            "gaps": contract["gaps"],
            "overlap_violations": contract["process_overlap_violations"],
            "d1_rows_total": contract["d1_rows_total"],
            "d3_rows": n_shadow,
            "row_conservation_d1_to_d3": contract["row_conservation_d1_to_d3"],
        },
        "d_research_final_state": d_state,
        "d_research_next_step": d_next,
        "rr_and_timing_rules": RR_RULES,
        "per_window": by_window,
        "d_research_status": {
            "offline_d1_d2": "RUNNING" if not contract["pipeline_complete"] else "COMPLETE_AWAITING_RULING",
            "live_shadow_d3": "NOT_STARTED",
            "l1_live_shadow_permit": "NOT_STARTED",
            "production_trend_handover": "DENIED",
        },
        "frozen_operational_status": ruling.get("frozen_operational_status", {}),
        "d3_offline_counterfactual": {
            **D3_ROW_AUTH,
            "artifact": shadow_path.name,
            "rows": n_shadow,
            "aggregation_status": agg_status,
            "not_to_be_confused_with": "LIVE_SHADOW",
            "note": "rows=0 with NOT_YET_AGGREGATED is neither failure nor silent success",
        },
        "verdicts": ruling.get("verdicts", {}),
        "post_validation_chain_if_candidate": [
            "freeze D rules",
            "unseen holdout read-once",
            "LIVE_SHADOW bypass",
            "evaluate L1 permit + D chain",
            "production remains DENIED until separate gate",
        ],
    }
    rp = OUT / "tev1_final_report.json"
    rp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\nwrote {rp}\n{completion_path}\n{shadow_path} rows={n_shadow} agg={agg_status}")


if __name__ == "__main__":
    main()
