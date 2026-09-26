"""Read-only snapshots from state_live files. No live imports, no writes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from strategy_research.iqta_maps.profit_ledger.sources import iter_jsonl


def read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def load_agents(state_dir: Path) -> dict[str, dict[str, Any]]:
    raw = read_json(Path(state_dir) / "state.json")
    agents = raw.get("agents")
    if not isinstance(agents, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for k, v in agents.items():
        if isinstance(v, dict):
            out[str(k).upper()] = v
    return out


def load_price_history(state_dir: Path) -> dict[str, list[tuple[int, float]]]:
    raw = read_json(Path(state_dir) / "state.json")
    hist = raw.get("price_history")
    if not isinstance(hist, dict):
        return {}
    out: dict[str, list[tuple[int, float]]] = {}
    for sym, pts in hist.items():
        if not isinstance(pts, list):
            continue
        cleaned: list[tuple[int, float]] = []
        for pt in pts:
            if not isinstance(pt, (list, tuple)) or len(pt) < 2:
                continue
            try:
                ts = float(pt[0])
                px = float(pt[1])
            except (TypeError, ValueError):
                continue
            ts_ms = int(ts * 1000) if ts < 1e12 else int(ts)
            cleaned.append((ts_ms, px))
        if cleaned:
            out[str(sym).upper()] = cleaned
    return out


def load_orthogonal(state_dir: Path) -> dict[str, Any]:
    return read_json(Path(state_dir) / "orthogonal_state.json")


def load_portfolio_regime_last(state_dir: Path) -> dict[str, Any]:
    return read_json(Path(state_dir) / "portfolio_regime_last.json")


def load_cn_session_breadth(state_dir: Path) -> dict[str, Any]:
    return read_json(Path(state_dir) / "cn_session_breadth.json")


def file_mtime_utc(path: Path) -> str | None:
    if not path.exists():
        return None
    from datetime import datetime, timezone

    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()


def resample_price_to_3m(points: list[tuple[int, float]], bar_ms: int = 180_000) -> list[dict[str, Any]]:
    buckets: dict[int, float] = {}
    order: list[int] = []
    for ts_ms, px in points:
        t = (int(ts_ms) // bar_ms) * bar_ms
        if t not in buckets:
            order.append(t)
        buckets[t] = px
    return [{"t": t, "close": buckets[t]} for t in order]


def production_status_ref(state_dir: Path) -> dict[str, Any]:
    """Read-only production snapshot for the research page. Not an isolation verdict."""
    state_dir = Path(state_dir)
    ortho = load_orthogonal(state_dir)
    last = load_portfolio_regime_last(state_dir)
    portfolio = ortho.get("portfolio") if isinstance(ortho.get("portfolio"), dict) else {}
    shock = ortho.get("shock") if isinstance(ortho.get("shock"), dict) else {}
    breadth = ortho.get("breadth") if isinstance(ortho.get("breadth"), dict) else {}
    btc_q = ortho.get("btc_quality") if isinstance(ortho.get("btc_quality"), dict) else {}
    regime = str(last.get("portfolio_regime") or portfolio.get("effective_regime") or "—")
    engine = str(last.get("portfolio_engine") or portfolio.get("effective_engine") or "—")
    bias = str(last.get("directional_bias") or portfolio.get("directional_bias") or "—")
    return {
        "label": "生产状态参考",
        "note": "只读，显示来源与时间。不是研究验收，不授权开仓。",
        "regime": regime,
        "engine": engine,
        "directional_bias": bias,
        "shock": shock.get("state"),
        "breadth": breadth.get("state"),
        "n_up": breadth.get("n_up"),
        "n_down": breadth.get("n_down"),
        "n_neutral": breadth.get("n_neutral"),
        "btc_quality": btc_q.get("quality"),
        "source": "state_live/orthogonal_state.json + portfolio_regime_last.json",
        "orthogonal_mtime_utc": file_mtime_utc(state_dir / "orthogonal_state.json"),
        "regime_last_mtime_utc": file_mtime_utc(state_dir / "portfolio_regime_last.json"),
        "as_of_ms": last.get("bar_ts_ms") or shock.get("last_bar_ts") or btc_q.get("last_btc_ts"),
    }


def iter_events_in_window(state_dir: Path, start_ms: int, end_ms: int):
    path = Path(state_dir) / "execution_events.jsonl"
    for row in iter_jsonl(path):
        ts = float(row.get("ts") or 0.0)
        ts_ms = int(ts * 1000) if ts < 1e12 else int(ts)
        if start_ms and ts_ms < start_ms:
            continue
        if end_ms and ts_ms > end_ms:
            continue
        row = dict(row)
        row["_ts_ms"] = ts_ms
        yield row
