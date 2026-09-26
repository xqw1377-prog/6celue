"""Assemble MP1 tables. Evidence and outcome are joined here, never generated together."""
from __future__ import annotations

import hashlib
import json
from typing import Any

from engine.mr_premise_shadow.mp1_evidence import build_evidence
from engine.mr_premise_shadow.mp1_outcome import build_outcome
from engine.mr_premise_shadow.mp1_series import atr_at, idx_at_or_before, load_mp1_prereg, rolling_bands, slice_at_or_before, to_arrays


def episode_row(
    *,
    episode_id: str,
    symbol: str,
    side: str,
    t_touch: int | None,
    t0: int,
    t_eval: int,
    native_signal_count: int,
) -> dict[str, Any]:
    return {
        "episode_id": episode_id,
        "symbol": symbol,
        "direction": str(side).upper(),
        "touch_started_at": t_touch,
        "first_signal_at": int(t0),
        "evaluation_end_at": int(t_eval),
        "native_signal_count": int(native_signal_count),
        "table": "mr_premise_episode_v1",
        "grants_entry_permission": False,
    }


def assemble_packet(
    *,
    episode: dict[str, Any],
    bars: list[dict[str, Any]],
    pool: dict[str, list[dict[str, Any]]] | None = None,
    burst_size: int | None = None,
) -> dict[str, Any]:
    cfg = load_mp1_prereg()
    t0 = int(episode["primary_signal_time"])
    t_eval = t0 + int(cfg["horizon_ms"])
    symbol = str(episode["symbol"])
    side = str(episode["side"]).upper()
    evidence = build_evidence(
        episode_id=str(episode["episode_id"]),
        symbol=symbol,
        side=side,
        t0=t0,
        bars=bars,
        pool=pool,
        burst_size=burst_size,
    )
    past = slice_at_or_before(bars, t0)
    arr = to_arrays(past)
    i0 = idx_at_or_before(arr["t"], t0) if len(arr["t"]) else None
    hm = lm = atr = None
    entry = float((episode.get("primary_signal") or {}).get("entry_price") or (episode.get("primary_signal") or {}).get("close") or 0)
    if i0 is not None:
        h_max, l_min = rolling_bands(arr["h"], arr["l"], int(cfg["band_lookback_bars"]))
        hm = float(h_max[i0]) if not (h_max[i0] != h_max[i0]) else None
        lm = float(l_min[i0]) if not (l_min[i0] != l_min[i0]) else None
        atr = atr_at(arr["h"], arr["l"], arr["c"], i0, int(cfg["atr_lookback_bars"]))
        if not entry:
            entry = float(arr["c"][i0])
    outcome = build_outcome(
        episode_id=str(episode["episode_id"]),
        side=side,
        t0=t0,
        bars=bars,
        entry_price=entry,
        h_max_4h=hm,
        l_min_4h=lm,
        atr=atr,
        primary_signal=episode.get("primary_signal") or {},
    )
    ep = episode_row(
        episode_id=str(episode["episode_id"]),
        symbol=symbol,
        side=side,
        t_touch=evidence.get("t_touch"),
        t0=t0,
        t_eval=t_eval,
        native_signal_count=int(episode.get("n_raw_signals") or 1),
    )
    packet = {
        "episode_id": str(episode["episode_id"]),
        "anchor": {
            "touch_started_at": evidence.get("t_touch"),
            "first_mr_signal_at": t0,
            "evaluation_end_at": t_eval,
        },
        "boundary_motion": evidence["boundary_motion"],
        "reclaim": evidence["reclaim"],
        "local_structure": evidence["local_structure"],
        "market_synchrony": evidence["market_synchrony"],
        "relative_strength": evidence["relative_strength"],
        "data_quality": evidence["data_quality"],
        "provenance": evidence.get("provenance") or {},
        "premise_path_outcome": outcome["premise_path_outcome"],
        "native_strategy_outcome": outcome["native_strategy_outcome"],
        "tables": {
            "mr_premise_episode_v1": ep,
            "mr_premise_evidence_v1": evidence,
            "mr_premise_outcome_v1": outcome,
        },
        "grants_entry_permission": False,
        "execution_order_id": "",
        "live": "DENIED",
    }
    return packet


def packet_hash(packet: dict[str, Any]) -> str:
    blob = json.dumps(packet, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def split_tables(packets: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    return {
        "mr_premise_episode_v1": [p["tables"]["mr_premise_episode_v1"] for p in packets],
        "mr_premise_evidence_v1": [p["tables"]["mr_premise_evidence_v1"] for p in packets],
        "mr_premise_outcome_v1": [p["tables"]["mr_premise_outcome_v1"] for p in packets],
    }
