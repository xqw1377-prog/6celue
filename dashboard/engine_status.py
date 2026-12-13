"""Decision / Trend engine status for the live dashboard (no Streamlit import at module top)."""
from __future__ import annotations

import html
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from dashboard.state import STATE_DIR

CN_TZ = timezone(timedelta(hours=8))
BTC_FAPI_BASE = "https://fapi.binance.com"

LIFE_STEPS: tuple[tuple[str, str], ...] = (
    ("ARMED", "待命"),
    ("SELECTING", "选币"),
    ("ENTERING", "入场"),
    ("PROTECTED", "保护"),
    ("BUILDING", "加仓"),
    ("HOLDING", "持有"),
    ("REDUCING", "减仓"),
    ("EXITING", "退出"),
    ("CLOSED", "关闭"),
)

STATE_LABEL = {
    "UNKNOWN": "未知",
    "MR_ACTIVE": "4H 反转",
    "TREND_CANDIDATE": "趋势候选",
    "TREND_LOW": "趋势 · 低",
    "TREND_MEDIUM": "趋势 · 中",
    "TREND_HIGH": "趋势 · 高",
    "TREND_SWITCH_CLOSING": "清仓交接",
    "TRANSITION": "过渡交接",
    "SHOCK": "孤立冲击",
}

DIR_LABEL = {"LONG": "多", "SHORT": "空", "UP": "多", "DOWN": "空", "NONE": "—"}
BARRIER_LABEL = {"PASSED": "已清零", "REQUIRED": "待清仓", "NONE": "—"}
STAGE_LABEL = {
    "FAST_ENTRY": "第一层",
    "FOLLOW_THROUGH": "延续加仓",
    "FIRST_PULLBACK": "回踩加仓",
}
LEVEL_CAP = {"LOW": 0.30, "MEDIUM": 0.60, "HIGH": 1.00}
LEVEL_EXCHANGE_LEV = {"LOW": 20, "MEDIUM": 30, "HIGH": 50}
STAGE_FRAC = {
    "LOW": {"FAST_ENTRY": 1.00},
    "MEDIUM": {"FAST_ENTRY": 0.70, "FOLLOW_THROUGH": 1.00},
    "HIGH": {"FAST_ENTRY": 0.50, "FOLLOW_THROUGH": 0.80, "FIRST_PULLBACK": 1.00},
}
TREND_LIVE = frozenset({"TREND_LOW", "TREND_MEDIUM", "TREND_HIGH"})


@dataclass
class EngineStatusView:
    engine: str = "NONE"
    engine_label: str = "未判定"
    state: str = "UNKNOWN"
    state_label: str = "未知"
    direction: str = ""
    direction_label: str = "—"
    level: str = ""
    barrier: str = "NONE"
    barrier_label: str = "—"
    event_id: str = ""
    lifecycle: str = ""
    lifecycle_index: int = -1
    capital_stage: str = ""
    stages_done: list[str] = field(default_factory=list)
    selected_symbols: list[str] = field(default_factory=list)
    budget_used: float = 0.0
    budget_cap: float = 0.0
    budget_planned: float = 0.0
    evidence: dict[str, Any] = field(default_factory=dict)
    trend_active: bool = False
    idle_hint: str = "默认引擎是 4H 反转；非大趋势窗口不调用趋势引擎。"
    reason_codes: list[str] = field(default_factory=list)
    requested_exchange_leverage: int = 0


def _read_json(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_decision(state_dir: Path | None = None) -> dict[str, Any]:
    d = Path(state_dir or STATE_DIR)
    return _read_json(d / "decision_engine_last.json")


def load_trend_book(state_dir: Path | None = None) -> dict[str, Any]:
    d = Path(state_dir or STATE_DIR)
    return _read_json(d / "trend_engine.json")


def load_major_trend(state_dir: Path | None = None) -> dict[str, Any]:
    d = Path(state_dir or STATE_DIR)
    return _read_json(d / "major_trend_last.json")


def apply_live_breadth_lean(pf: dict[str, Any], ortho: dict[str, Any] | None) -> dict[str, Any]:
    """Header uses the portfolio book. Breadth must not paint the opposite side."""
    out = dict(pf or {})
    ortho = ortho if isinstance(ortho, dict) else {}
    port = ortho.get("portfolio") if isinstance(ortho.get("portfolio"), dict) else {}
    bias = str(out.get("directional_bias") or port.get("directional_bias") or "").upper()
    if bias:
        out["directional_bias"] = bias
        return out
    regime = str(out.get("portfolio_regime") or port.get("effective_regime") or "").upper()
    engine = str(out.get("portfolio_engine") or port.get("effective_engine") or "").upper()
    if regime in {"TREND_UP", "TREND_DOWN", "MAJOR_TREND_UP", "MAJOR_TREND_DOWN"} or engine == "TREND":
        return out
    try:
        from engine.orthogonal.constants import BIAS_WEAK
        from engine.orthogonal.market_breadth import MarketBreadthState
        from engine.orthogonal.portfolio_regime import _weak_bias_from_breadth

        raw_br = dict(ortho.get("breadth") or {})
        raw_br.pop("votes", None)
        bb = _weak_bias_from_breadth(MarketBreadthState.from_dict(raw_br))
        if bb in BIAS_WEAK:
            out["directional_bias"] = bb
    except Exception:
        pass
    return out


def load_portfolio_regime(state_dir: Path | None = None) -> dict[str, Any]:
    d = Path(state_dir or STATE_DIR)
    pf = _read_json(d / "portfolio_regime_last.json")
    ortho = _read_json(d / "orthogonal_state.json")
    return apply_live_breadth_lean(pf, ortho)


def _portfolio_as_decision(pf: dict[str, Any]) -> dict[str, Any]:
    """Map PortfolioRegime → DecisionEngine-shaped view when no major-trend latch."""
    pe = str(pf.get("portfolio_engine") or "").upper()
    pr = str(pf.get("portfolio_regime") or pf.get("raw_regime") or "").upper()
    direction = str(pf.get("portfolio_direction") or "").upper()
    reasons = [str(x) for x in (pf.get("reason_codes") or ()) if x]
    out: dict[str, Any] = {"reason_codes": reasons, "close_barrier": "NONE"}
    if pe == "MR" or pr == "RANGE":
        bias = str(pf.get("directional_bias") or "").upper()
        out.update({
            "state": "MR_ACTIVE",
            "engine": "MR",
            "direction": direction or "NONE",
            "directional_bias": bias,
        })
        return out
    if pe == "TREND" or pr in {
        "TREND_UP", "TREND_DOWN", "MAJOR_TREND_UP", "MAJOR_TREND_DOWN",
    }:
        if "DOWN" in pr or direction in {"SHORT", "DOWN"}:
            direction = "SHORT"
        elif "UP" in pr or direction in {"LONG", "UP"}:
            direction = "LONG"
        out.update({"state": pr or "TREND_LOW", "engine": "TREND", "direction": direction or "NONE"})
        return out
    if pr == "TRANSITION" or pe == "NONE":
        out.update({"state": "TRANSITION" if pr == "TRANSITION" else "UNKNOWN", "engine": "NONE"})
        return out
    if pr == "UNKNOWN":
        out.update({"state": "UNKNOWN", "engine": "NONE"})
        return out
    return {}


def _pick_event(book: dict[str, Any], event_id: str) -> dict[str, Any]:
    if event_id and isinstance(book.get(event_id), dict):
        return dict(book[event_id])
    latest: dict[str, Any] = {}
    latest_ts = -1.0
    for row in book.values():
        if not isinstance(row, dict):
            continue
        ts = float(row.get("opened_at") or row.get("closed_at") or 0.0)
        if ts >= latest_ts:
            latest_ts = ts
            latest = dict(row)
    return latest


def _life_index(code: str) -> int:
    keys = [k for k, _ in LIFE_STEPS]
    try:
        return keys.index(str(code or "").upper())
    except ValueError:
        return -1


def _budget_used(level: str, stages_done: list[str], capital_stage: str) -> float:
    lv = str(level or "").upper()
    cap = float(LEVEL_CAP.get(lv, 0.0))
    fracs = STAGE_FRAC.get(lv, {})
    done = [str(s).upper() for s in (stages_done or [])]
    if capital_stage:
        done.append(str(capital_stage).upper())
    used_frac = 0.0
    for s in done:
        used_frac = max(used_frac, float(fracs.get(s, 0.0)))
    return cap * used_frac


def _budget_planned(level: str) -> float:
    lv = str(level or "").upper()
    cap = float(LEVEL_CAP.get(lv, 0.0))
    first = float(STAGE_FRAC.get(lv, {}).get("FAST_ENTRY", 0.0))
    return cap * first


def build_engine_status_view(
    decision: dict[str, Any] | None = None,
    book: dict[str, Any] | None = None,
    major: dict[str, Any] | None = None,
    portfolio: dict[str, Any] | None = None,
) -> EngineStatusView:
    dec = dict(decision or {})
    st0 = str(dec.get("state") or "").upper()
    if (not st0 or st0 == "UNKNOWN") and portfolio:
        fb = _portfolio_as_decision(portfolio)
        if fb:
            dec = fb
    state = str(dec.get("state") or "UNKNOWN").upper()
    engine = str(dec.get("engine") or "").upper() or (
        "TREND" if state in TREND_LIVE else "MR" if state == "MR_ACTIVE" else "NONE"
    )
    direction = str(dec.get("direction") or "").upper()
    level = str(dec.get("trend_level") or "").upper()
    if state == "TREND_LOW":
        level = level or "LOW"
    elif state == "TREND_MEDIUM":
        level = level or "MEDIUM"
    elif state == "TREND_HIGH":
        level = level or "HIGH"
    barrier = str(dec.get("close_barrier") or "NONE").upper()
    event_id = str(dec.get("trend_event_id") or "")
    ev = _pick_event(book or {}, event_id)
    if not event_id:
        event_id = str(ev.get("trend_event_id") or "")
    life = str(ev.get("lifecycle") or "").upper()
    if not life:
        if state in TREND_LIVE and barrier == "PASSED":
            life = "ARMED"
        elif state == "TREND_SWITCH_CLOSING":
            life = "EXITING"
        elif state == "TRANSITION":
            life = "EXITING"
    stages_done = [str(x).upper() for x in (ev.get("stages_done") or [])]
    capital_stage = str(ev.get("capital_stage") or "").upper()
    symbols = [str(x).upper() for x in (ev.get("selected_symbols") or [])]
    evidence = dict(dec.get("evidence_snapshot") or ev.get("evidence_snapshot") or {})
    if major and not evidence.get("btc_return_180s"):
        evidence.setdefault("btc_return_180s", major.get("btc_return_180s"))
        evidence.setdefault("aligned_symbols", major.get("aligned_count") or major.get("aligned_symbols"))
        evidence.setdefault("market_volume_ratio", major.get("market_volume_ratio"))
    trend_active = state in TREND_LIVE or state == "TREND_SWITCH_CLOSING"
    if engine == "TREND":
        eng_label = "趋势引擎"
    elif engine == "MR":
        pf_bias = str((portfolio or {}).get("directional_bias") or "").upper()
        dec_bias = str(dec.get("directional_bias") or "").upper()
        bias = pf_bias if pf_bias in {"WEAK_UP", "WEAK_DOWN"} else dec_bias
        if bias == "WEAK_DOWN":
            eng_label = "震荡偏空"
        elif bias == "WEAK_UP":
            eng_label = "震荡偏多"
        else:
            eng_label = "4H 反转"
    elif state == "TREND_SWITCH_CLOSING":
        eng_label = "趋势交接"
        engine = "TREND"
        trend_active = True
    elif state == "TRANSITION":
        eng_label = "过渡交接"
    elif state == "TREND_CANDIDATE":
        eng_label = "趋势候选"
    elif state == "SHOCK":
        eng_label = "冲击观察"
    elif state == "UNKNOWN":
        reasons_u = {str(x) for x in (dec.get("reason_codes") or ())}
        if any(
            "STARTUP_WARMUP" in r or "BTC_DATA_UNKNOWN" in r or r.startswith("STARTUP")
            for r in reasons_u
        ):
            eng_label = "预热中"
        else:
            eng_label = "未判定"
    else:
        eng_label = "未判定"
    idle = ""
    if state in TREND_LIVE and barrier == "REQUIRED":
        idle = "大趋势已确认，等待非同向仓清零后趋势引擎才可开仓。"
    elif state in TREND_LIVE:
        idle = ""
    elif state == "TREND_SWITCH_CLOSING":
        idle = "趋势失效或反向确认：reduce-only 清仓，交易所确认后才进入 TRANSITION。"
    elif state == "TRANSITION":
        idle = "趋势账本关闭中，不得立刻反向做 MR。"
    elif state == "TREND_CANDIDATE":
        idle = "仅有冲击或共振不足，尚未把交易权交给趋势引擎。"
    elif state == "SHOCK":
        idle = "孤立冲击，不切换趋势引擎。"
    return EngineStatusView(
        engine=engine,
        engine_label=eng_label,
        state=state,
        state_label=STATE_LABEL.get(state, state or "未知"),
        direction=direction,
        direction_label=DIR_LABEL.get(direction, direction or "—"),
        level=level,
        barrier=barrier,
        barrier_label=BARRIER_LABEL.get(barrier, barrier or "—"),
        event_id=event_id,
        lifecycle=life,
        lifecycle_index=_life_index(life),
        capital_stage=capital_stage,
        stages_done=stages_done,
        selected_symbols=symbols,
        budget_used=_budget_used(level, stages_done, capital_stage),
        budget_cap=float(LEVEL_CAP.get(level, 0.0)),
        budget_planned=_budget_planned(level),
        evidence=evidence,
        trend_active=trend_active,
        idle_hint=idle,
        reason_codes=[str(x) for x in (dec.get("reason_codes") or ())],
        requested_exchange_leverage=int(
            dec.get("requested_exchange_leverage")
            or LEVEL_EXCHANGE_LEV.get(level, 0)
            or 0
        ),
    )


def load_engine_status_view(state_dir: Path | None = None) -> EngineStatusView:
    return build_engine_status_view(
        load_decision(state_dir),
        load_trend_book(state_dir),
        load_major_trend(state_dir),
        load_portfolio_regime(state_dir),
    )


def _esc(v: Any) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def _sym_short(sym: str) -> str:
    s = str(sym or "").upper()
    return s[:-4] if s.endswith("USDT") else s


def load_cn_session_breadth(state_dir: Path | None = None) -> dict[str, Any]:
    d = Path(state_dir or STATE_DIR)
    p = d / "cn_session_breadth.json"
    if not p.exists():
        return {}
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return obj if isinstance(obj, dict) else {}


def load_btc_shock_reversal(state_dir: Path | None = None) -> dict[str, Any]:
    d = Path(state_dir or STATE_DIR)
    p = d / "btc_shock_reversal.json"
    if not p.exists():
        return {}
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return obj if isinstance(obj, dict) else {}


def header_btc_shock_chip_html(state_dir: Path | None = None) -> str:
    obj = load_btc_shock_reversal(state_dir)
    if not obj:
        return ""
    level = str(obj.get("level") or "NORMAL").upper()
    event = str(obj.get("event") or "NONE")
    try:
        score = float(obj.get("score") or 0.0)
    except (TypeError, ValueError):
        score = 0.0
    shock_dir = str(obj.get("shock_dir") or "").upper()
    if level == "NORMAL" and score < 50:
        return ""
    if level == "EXTREME":
        color, tag = "#fb7185", "急反E"
    elif level == "CONFIRMED":
        color, tag = "#f59e0b", "急反C"
    elif level == "WATCH":
        color, tag = "#c5a059", "急反W"
    else:
        color, tag = "#8a8580", "急反"
    arrow = "↓" if shock_dir == "DOWN" else "↑" if shock_dir == "UP" else ""
    txt = f"{tag}{arrow}{score:.0f}"
    title = (
        f"BTC市场急反 · {event} · {level} · score={score:.0f}"
        f" · 60s={obj.get('move_60s')}% 180s={obj.get('move_180s')}%"
        f" · vol={obj.get('volume_ratio')}x · breadth={obj.get('breadth')}"
    )
    return (
        f"<span class='eng-chip' title='{_esc(title)}' "
        f"style='color:{color};border-color:{color}'>{_esc(txt)}</span>"
    )


def load_btc_reversal(state_dir: Path | None = None) -> dict[str, Any]:
    d = Path(state_dir or STATE_DIR)
    p = d / "btc_reversal.json"
    if not p.exists():
        return {}
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return obj if isinstance(obj, dict) else {}


def header_btc_reversal_chip_html(state_dir: Path | None = None) -> str:
    obj = load_btc_reversal(state_dir)
    if not obj:
        return ""
    state = str(obj.get("state") or "NONE").upper()
    if state in {"", "NONE"}:
        return ""
    direction = str(obj.get("direction") or "").upper()
    try:
        age_m = float(obj.get("age_s") or 0.0) / 60.0
    except (TypeError, ValueError):
        age_m = 0.0
    if state.startswith("CONFIRMED_"):
        color, tag = "#fb7185", "反转C"
    elif state.startswith("CONFIRMING_"):
        color, tag = "#f59e0b", "反转G"
    elif state.startswith("CANDIDATE_"):
        color, tag = "#c5a059", "反转?"
    else:
        color, tag = "#8a8580", "反转"
    arrow = "↓" if direction == "DOWN" else "↑" if direction == "UP" else ""
    txt = f"{tag}{arrow}{age_m:.0f}m"
    title = (
        f"BTC_REVERSAL · {state}"
        f" · age={age_m:.0f}m · disp={obj.get('disp_mag')}%"
        f" · vol={obj.get('vol_ratio')}x · breadth={obj.get('breadth')}"
        f" · struct={obj.get('struct_full')}"
    )
    return (
        f"<span class='eng-chip' title='{_esc(title)}' "
        f"style='color:{color};border-color:{color}'>{_esc(txt)}</span>"
    )


def load_engine_handover(state_dir: Path | None = None) -> dict[str, Any]:
    d = Path(state_dir or STATE_DIR)
    p = d / "engine_handover.json"
    if not p.exists():
        return {}
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return obj if isinstance(obj, dict) else {}


def header_engine_handover_chip_html(state_dir: Path | None = None) -> str:
    obj = load_engine_handover(state_dir)
    if not obj:
        return ""
    fresh = bool(obj.get("facts_fresh", True))
    state = str(obj.get("state") or "MR_ELIGIBLE").upper()
    if not fresh:
        color, tag = "#fb7185", "事实×"
    elif state in {"TREND_ACTIVE", "TREND_HANDOVER"}:
        color, tag = "#f59e0b", "接管T"
    elif state == "TREND_DECAY":
        color, tag = "#c5a059", "接管↓"
    elif state == "MR_ELIGIBLE":
        return ""
    else:
        color, tag = "#8a8580", "接管"
    title = (
        f"ENGINE_HANDOVER · {state}"
        f" · fresh={fresh} · rev={obj.get('rev_state')}"
        f" · regime={obj.get('regime')} · {obj.get('reason')}"
    )
    return (
        f"<span class='eng-chip' title='{_esc(title)}' "
        f"style='color:{color};border-color:{color}'>{_esc(tag)}</span>"
    )


def load_book_spine(state_dir: Path | None = None) -> dict[str, Any]:
    d = Path(state_dir or STATE_DIR)
    p = d / "book_spine.json"
    if not p.exists():
        return {}
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return obj if isinstance(obj, dict) else {}


def header_book_spine_chip_html(state_dir: Path | None = None) -> str:
    obj = load_book_spine(state_dir)
    if not obj:
        return ""
    state = str(obj.get("state") or "CHOP").upper()
    if state in {"", "CHOP"}:
        return ""
    direction = str(obj.get("direction") or "").upper()
    strength = str(obj.get("strength") or "WEAK").upper()
    try:
        age_m = float(obj.get("age_s") or 0.0) / 60.0
    except (TypeError, ValueError):
        age_m = 0.0
    if strength == "STRONG":
        color, tag = "#fb7185", "主线S"
    elif strength == "CLEAR":
        color, tag = "#f59e0b", "主线C"
    elif "DECAY" in state:
        color, tag = "#c5a059", "主线↓"
    else:
        color, tag = "#8a8580", "主线"
    arrow = "↑" if direction == "UP" else "↓" if direction == "DOWN" else ""
    txt = f"{tag}{arrow}{age_m:.0f}m"
    title = (
        f"BOOK_SPINE · {state} · {strength}"
        f" · age={age_m:.0f}m · conf={obj.get('confidence')}"
        f" · breadth={obj.get('up_ratio')} · 预算多{obj.get('long_slots')}/空{obj.get('short_slots')}"
    )
    return (
        f"<span class='eng-chip' title='{_esc(title)}' "
        f"style='color:{color};border-color:{color}'>{_esc(txt)}</span>"
    )


def load_p0_directional_guard(state_dir: Path | None = None) -> dict[str, Any]:
    d = Path(state_dir or STATE_DIR)
    p = d / "p0_directional_guard.json"
    if not p.exists():
        return {}
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return obj if isinstance(obj, dict) else {}


def header_p0_guard_chip_html(state_dir: Path | None = None) -> str:
    obj = load_p0_directional_guard(state_dir)
    if not obj:
        return (
            "<span class='eng-chip' title='P0 DIRECTIONAL GUARD 未刷新' "
            "style='color:#fb7185;border-color:#fb7185'>防守:STALE</span>"
        )
    state = str(obj.get("guard_state") or "STALE").upper()
    lean = str(obj.get("mr_lean") or "").upper()
    short_perm = str(obj.get("mr_short_permission") or "").upper()
    long_perm = str(obj.get("mr_long_permission") or "").upper()
    if state == "DIRECTIONAL_DOWN":
        color, txt = "#fb7185", "防守↓逆多加难"
    elif state == "DIRECTIONAL_UP":
        color, txt = "#34d399", "防守↑逆空加难"
    elif state == "TRANSITION_LOCK":
        color, txt = "#f59e0b", "冷静锁"
    elif state == "OFF":
        if lean == "DOWN" and short_perm == "ALLOW":
            color, txt = "#fb7185", "偏空·空可开"
        elif lean == "UP" and long_perm == "ALLOW":
            color, txt = "#34d399", "偏多·多可开"
        else:
            color, txt = "#8a8580", "防守OFF"
    else:
        color, txt = "#fb7185", "防守STALE"
    lines = obj.get("first_screen_lines") or []
    title = "P0 DIRECTIONAL GUARD · " + " | ".join(str(x) for x in lines)
    return (
        f"<span class='eng-chip' title='{_esc(title)}' "
        f"style='color:{color};border-color:{color};font-weight:700'>{_esc(txt)}</span>"
    )


def load_judgment_router_j1(state_dir: Path | None = None) -> dict[str, Any]:
    d = Path(state_dir or STATE_DIR)
    p = d / "judgment_router_j1.json"
    if not p.exists():
        return {}
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return obj if isinstance(obj, dict) else {}


def header_j1_chip_html(state_dir: Path | None = None) -> str:
    obj = load_judgment_router_j1(state_dir)
    if not obj:
        return ""
    level = str(obj.get("committed_level") or obj.get("level") or "L1")
    side = str(obj.get("committed_side") or obj.get("side") or "NONE")
    engine = str(obj.get("suggested_entry_engine") or "NONE")
    arrow = "↓" if side == "DOWN" else "↑" if side == "UP" else ""
    color = "#8a8580"
    if str(obj.get("committed_state") or obj.get("machine_state") or "") == "TRANSITION":
        color = "#f59e0b"
    elif side == "DOWN":
        color = "#fb7185"
    elif side == "UP":
        color = "#34d399"
    txt = f"J1影子 {level}{arrow}→{engine}"
    title = (
        f"NO AUTHORITY · 观察 {obj.get('observed_side')}/{obj.get('observed_level')}"
        f" · 提交 {obj.get('committed_state')}"
        f" · {obj.get('transition_reason')}"
        f" · grants={obj.get('grants_entry_permission')}"
    )
    return (
        f"<span class='eng-chip' title='{_esc(title)}' "
        f"style='color:{color};border-color:{color}'>{_esc(txt)}</span>"
    )


def render_p0_first_screen_html(state_dir: Path | None = None) -> str:
    obj = load_p0_directional_guard(state_dir)
    lines = obj.get("first_screen_lines") if obj else None
    if not lines:
        lines = [
            "市场：方向未知·STALE",
            "动作：所有新开fail-closed",
            "趋势：尚未授权",
            "追单：禁止",
            "现有仓位：原退出合同管理",
        ]
    body = "<br/>".join(_esc(x) for x in lines)
    return (
        "<div class='eng-first-screen' style='margin:8px 0 12px;padding:10px 12px;"
        "border:1px solid #3a4250;background:#12161c;font-family:JetBrains Mono,Consolas,monospace;"
        "font-size:13px;line-height:1.55;color:#e8eaed'>"
        "<div style='color:#c5a059;font-size:11px;letter-spacing:.08em;margin-bottom:6px'>"
        "P0 DIRECTIONAL DEFENSE · EXECUTING</div>"
        f"{body}</div>"
    )


def render_j1_first_screen_html(state_dir: Path | None = None) -> str:
    obj = load_judgment_router_j1(state_dir)
    if not obj:
        return ""
    lines = obj.get("first_screen_lines") or [
        "权威：NO AUTHORITY",
        f"观察：{obj.get('observed_side')}/{obj.get('observed_level')}",
        f"提交：{obj.get('committed_side')}/{obj.get('committed_level')}",
        (
            f"建议：{obj.get('suggested_entry_engine')} "
            f"允许{obj.get('suggested_allowed_side')} 禁止{obj.get('suggested_blocked_side')}"
        ),
        f"原因：{obj.get('transition_reason')} · 新鲜度：{obj.get('data_freshness')}",
    ]
    body = "<br/>".join(_esc(x) for x in lines)
    return (
        "<div class='eng-first-screen' style='margin:0 0 12px;padding:10px 12px;"
        "border:1px dashed #3a4250;background:#12161c;font-family:JetBrains Mono,Consolas,monospace;"
        "font-size:13px;line-height:1.55;color:#c8ccd2'>"
        "<div style='color:#8a8580;font-size:11px;letter-spacing:.08em;margin-bottom:6px'>"
        "MARKET JUDGMENT ROUTER J1 · NO AUTHORITY</div>"
        f"{body}</div>"
    )


def render_p0_j1_pair_html(state_dir: Path | None = None) -> str:
    p0 = load_p0_directional_guard(state_dir)
    j1 = load_judgment_router_j1(state_dir)
    p0_state = str((p0 or {}).get("guard_state") or "STALE")
    p0_block = str((p0 or {}).get("blocked_side") or "BOTH")
    p0_reason = str((p0 or {}).get("block_reason") or "UNTICKED")
    p0_fresh = "FRESH" if p0_state not in {"STALE", ""} else "STALE"
    j1_block = str((j1 or {}).get("suggested_blocked_side") or "BOTH")
    j1_obs = f"{(j1 or {}).get('observed_side') or 'NONE'}/{(j1 or {}).get('observed_level') or 'L1'}"
    j1_cmt = f"{(j1 or {}).get('committed_side') or 'NONE'}/{(j1 or {}).get('committed_level') or 'L1'}"
    j1_reason = str((j1 or {}).get("transition_reason") or "UNTICKED")
    j1_fresh = str((j1 or {}).get("data_freshness") or "STALE")
    disagree = ""
    dj = (j1 or {}).get("p0_j1_disagreement") or {}
    if isinstance(dj, dict) and dj.get("code"):
        disagree = (
            "<div style='margin-top:8px;color:#f59e0b;font-size:12px'>"
            "P0_J1_DISAGREEMENT · 记录但不覆盖 · 现网仍由 P0 执行</div>"
        )
    cell = (
        "border:1px solid #3a4250;padding:10px 12px;vertical-align:top;"
        "font-family:JetBrains Mono,Consolas,monospace;font-size:13px;line-height:1.55"
    )
    return (
        "<table style='width:100%;border-collapse:separate;border-spacing:8px 0;margin:8px 0 12px'>"
        "<tr>"
        f"<td style='{cell};background:#12161c;color:#e8eaed;width:50%'>"
        "<div style='color:#c5a059;font-size:11px;letter-spacing:.08em;margin-bottom:6px'>"
        "P0 执行状态 · EXECUTING</div>"
        f"权威：当前真正控制开仓<br/>"
        f"状态：{_esc(p0_state)}<br/>"
        f"blocked side：{_esc(p0_block)}<br/>"
        f"当前生效原因：{_esc(p0_reason)}<br/>"
        f"数据新鲜度：{_esc(p0_fresh)}"
        "</td>"
        f"<td style='{cell};background:#12161c;color:#c8ccd2;width:50%;border-style:dashed'>"
        "<div style='color:#8a8580;font-size:11px;letter-spacing:.08em;margin-bottom:6px'>"
        "J1 影子判断 · NO AUTHORITY</div>"
        f"权威：只读建议<br/>"
        f"观察 / 提交：{_esc(j1_obs)} → {_esc(j1_cmt)}<br/>"
        f"suggested blocked：{_esc(j1_block)}<br/>"
        f"J1证据与阶段：{_esc(j1_reason)}<br/>"
        f"数据新鲜度：{_esc(j1_fresh)}"
        f"{disagree}"
        "</td>"
        "</tr></table>"
    )


def header_cn_breadth_chip_html(state_dir: Path | None = None) -> str:
    obj = load_cn_session_breadth(state_dir)
    if not obj:
        return ""
    n_same = int(obj.get("n_same") or 0)
    n_valid = int(obj.get("n_valid") or 0)
    btc = str(obj.get("btc_dir") or "FLAT").upper()
    consensus = bool(obj.get("consensus"))
    if consensus and btc == "UP":
        color, arrow, txt = "#34d399", "↑", f"亚0 {n_same}/{n_valid}↑"
    elif consensus and btc == "DOWN":
        color, arrow, txt = "#fb7185", "↓", f"亚0 {n_same}/{n_valid}↓"
    elif n_valid > 0:
        color, arrow, txt = "#8a8580", "", f"亚0 {n_same}/{n_valid}"
    else:
        return ""
    _ = arrow
    try:
        mult = float(obj.get("reverse_omega_mult") or 1.5)
    except (TypeError, ValueError):
        mult = 1.5
    title = (
        f"亚洲0点涨跌幅 · BTC {btc} · 同向 {n_same}/{n_valid}"
        + (f" · 反向开仓×{mult:.1f}" if consensus else "")
    )
    return (
        f"<span class='eng-chip' title='{_esc(title)}' "
        f"style='color:{color};border-color:{color}'>{_esc(txt)}</span>"
    )


def header_engine_chip_html(view: EngineStatusView | None = None) -> str:
    v = view or load_engine_status_view()
    if v.engine == "TREND" or v.state in TREND_LIVE:
        color = "#22d3ee"
        txt = f"趋势{v.level or ''}{v.direction_label}"
    elif v.state == "TREND_SWITCH_CLOSING":
        color = "#f59e0b"
        txt = "清仓交接"
    elif v.state == "TRANSITION":
        color = "#f59e0b"
        txt = "过渡"
    elif v.state == "SHOCK":
        color = "#fb7185"
        txt = "冲击"
    elif v.engine == "MR" or v.state == "MR_ACTIVE":
        color = "#c5a059"
        if v.engine_label in {"震荡偏空", "震荡偏多"}:
            p0 = load_p0_directional_guard()
            lean = str((p0 or {}).get("mr_lean") or "").upper()
            short_ok = str((p0 or {}).get("mr_short_permission") or "").upper() == "ALLOW"
            long_ok = str((p0 or {}).get("mr_long_permission") or "").upper() == "ALLOW"
            split = (
                (v.engine_label == "震荡偏多" and lean == "DOWN" and short_ok)
                or (v.engine_label == "震荡偏空" and lean == "UP" and long_ok)
            )
            txt = "4H反转" if split else v.engine_label
        else:
            txt = "4H反转"
    elif v.engine_label == "预热中":
        color = "#f59e0b"
        txt = "预热中"
    else:
        color = "#8a8580"
        txt = v.engine_label
    return (
        f"<span class='eng-chip' style='color:{color};border-color:{color}'>"
        f"引擎:{_esc(txt)}</span>"
    )


def render_engine_status_html(view: EngineStatusView, *, overlay: bool = False) -> str:
    mr_on = view.engine == "MR" or view.state == "MR_ACTIVE"
    tr_on = view.trend_active or view.engine == "TREND"
    mr_cls = "eng-mode on" if mr_on and not tr_on else "eng-mode"
    tr_cls = "eng-mode on trend" if tr_on else "eng-mode"
    if view.state == "TREND_SWITCH_CLOSING":
        tr_cls = "eng-mode on warn"
    dir_color = "#34d399" if view.direction in {"LONG", "UP"} else (
        "#fb7185" if view.direction in {"SHORT", "DOWN"} else "#8a8580"
    )
    bar_color = "#34d399" if view.barrier == "PASSED" else (
        "#f59e0b" if view.barrier == "REQUIRED" else "#8a8580"
    )
    pill_bits: list[str] = []
    if view.state_label and view.state not in {"UNKNOWN", "MR_ACTIVE"}:
        pill_bits.append(f'<span class="eng-pill">{_esc(view.state_label)}</span>')
    if view.direction in {"LONG", "UP", "SHORT", "DOWN"}:
        pill_bits.append(
            f'<span class="eng-pill" style="color:{dir_color}">方向 {_esc(view.direction_label)}</span>'
        )
    if view.level:
        pill_bits.append(f'<span class="eng-pill">等级 {_esc(view.level)}</span>')
    if view.requested_exchange_leverage:
        pill_bits.append(
            f'<span class="eng-pill">合约杠杆 {int(view.requested_exchange_leverage)}x</span>'
        )
    if view.barrier in {"PASSED", "REQUIRED"}:
        pill_bits.append(
            f'<span class="eng-pill" style="color:{bar_color}">屏障 {_esc(view.barrier_label)}</span>'
        )
    if view.event_id:
        pill_bits.append(
            f'<span class="eng-pill dim" title="{_esc(view.event_id)}">事件 {_esc(view.event_id[-16:])}</span>'
        )
    pills_block = f'<div class="eng-pills">{"".join(pill_bits)}</div>' if pill_bits else ""
    show_rail = view.lifecycle_index >= 0
    nodes: list[str] = []
    if show_rail:
        for i, (_code, label) in enumerate(LIFE_STEPS):
            cls = "eng-node"
            if i < view.lifecycle_index:
                cls += " done"
            elif i == view.lifecycle_index:
                cls += " now"
            if i < len(LIFE_STEPS) - 1:
                line = "eng-line done" if i < view.lifecycle_index else "eng-line"
                nodes.append(
                    f'<div class="{cls}"><i></i><b>{_esc(label)}</b></div><div class="{line}"></div>'
                )
            else:
                nodes.append(f'<div class="{cls}"><i></i><b>{_esc(label)}</b></div>')
    used_pct = max(0.0, min(100.0, view.budget_used * 100.0))
    plan_pct = max(0.0, min(100.0, view.budget_planned * 100.0))
    cap_pct = max(0.0, min(100.0, view.budget_cap * 100.0))
    stage_txt = STAGE_LABEL.get(view.capital_stage, view.capital_stage or "未建仓")
    coins = "".join(
        f'<span class="eng-coin">{_esc(_sym_short(s))}</span>' for s in view.selected_symbols[:6]
    ) or '<span class="eng-coin dim">尚未选币</span>'
    ev = view.evidence or {}
    try:
        btc_r = float(ev.get("btc_return_180s") or 0.0) * 100.0
        btc_s = f"{btc_r:+.2f}%"
    except (TypeError, ValueError):
        btc_s = "—"
    align = ev.get("aligned_symbols") or ev.get("aligned_count") or "—"
    mvol = ev.get("market_volume_ratio")
    try:
        mvol_s = f"{float(mvol):.2f}x" if mvol not in (None, "") else "—"
    except (TypeError, ValueError):
        mvol_s = "—"
    budget_block = ""
    if view.trend_active or view.lifecycle_index >= 0:
        ghost = ""
        if used_pct <= 0.05 and plan_pct > 0 and view.lifecycle in {"ARMED", "SELECTING", "ENTERING"}:
            ghost = f'<div class="eng-budget__ghost" style="width:{plan_pct:.1f}%"></div>'
        budget_block = (
            f'<div class="eng-budget-wrap">'
            f'<div class="eng-budget-meta">'
            f'<span>风险预算 · { _esc(stage_txt) }</span>'
            f'<span>已用 {used_pct:.0f}% / 等级上限 {cap_pct:.0f}%</span>'
            f'</div>'
            f'<div class="eng-budget">'
            f'{ghost}'
            f'<div class="eng-budget__fill" style="width:{used_pct:.1f}%"></div>'
            f'<i class="eng-budget__tick" style="left:30%" title="LOW 30%"></i>'
            f'<i class="eng-budget__tick" style="left:60%" title="MEDIUM 60%"></i>'
            f'<i class="eng-budget__tick last" style="left:100%" title="HIGH 100%"></i>'
            f'<span class="eng-budget__lab" style="left:30%">L</span>'
            f'<span class="eng-budget__lab" style="left:60%">M</span>'
            f'<span class="eng-budget__lab last" style="left:99%">H</span>'
            f'</div>'
            f'<div class="eng-coins">{coins}</div>'
            f'</div>'
        )
    hint = f'<div class="eng-hint">{_esc(view.idle_hint)}</div>' if view.idle_hint else ""
    ev_line = (
        f'<div class="eng-ev">BTC 180s { _esc(btc_s) } · 共振 { _esc(align) } · 量能 { _esc(mvol_s) }</div>'
        if view.trend_active or view.state in {"TREND_CANDIDATE", "SHOCK"}
        else ""
    )
    rail = f'<div class="eng-rail">{"".join(nodes)}</div>' if show_rail else ""
    card_cls = "eng-card kpi-card eng-card--overlay" if overlay else "eng-card kpi-card"
    return (
        f'<div class="{card_cls}">'
        '<div class="kpi-card__head">'
        "<span>当前引擎</span>"
        f'<span class="kpi-card__meta">{_esc(view.engine_label)}</span>'
        "</div>"
        '<div class="eng-top">'
        f'<div class="{mr_cls}">4H 反转</div>'
        f'<div class="{tr_cls}">趋势引擎</div>'
        f"{pills_block}"
        "</div>"
        f"{ev_line}"
        f"{hint}"
        f"{rail}"
        f"{budget_block}"
        "</div>"
    )


def parse_btc_klines(raw: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return rows
    for k in raw:
        if not isinstance(k, (list, tuple)) or len(k) < 5:
            continue
        try:
            ts = int(k[0])
            o, h, l, c = float(k[1]), float(k[2]), float(k[3]), float(k[4])
        except (TypeError, ValueError):
            continue
        if c <= 0 or h <= 0 or l <= 0:
            continue
        rows.append({"ts": ts, "open": o, "high": h, "low": l, "close": c})
    return rows


def parse_btc_ticker_24h(raw: Any) -> dict[str, float]:
    if not isinstance(raw, dict):
        return {}
    try:
        last = float(raw.get("lastPrice") or 0.0)
        chg = float(raw.get("priceChangePercent") or 0.0)
    except (TypeError, ValueError):
        return {}
    if last <= 0:
        return {}
    return {"last": last, "change_pct": chg}


def _http_json(url: str, *, timeout: float = 6.0, opener: Callable[..., Any] | None = None) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "6celue-dashboard-btc-tape"})
    open_fn = opener or urllib.request.urlopen
    with open_fn(req, timeout=timeout) as resp:
        body = resp.read()
    return json.loads(body.decode("utf-8"))


_btc_tape_cache: tuple[float, dict[str, Any]] = (0.0, {})


def load_btc_tape(
    *,
    ttl_sec: float = 15.0,
    interval: str = "1m",
    limit: int = 180,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Public USDT-M klines + 24h ticker. Cached so the dashboard refresh stays light."""
    global _btc_tape_cache
    now = time.time()
    cached_at, payload = _btc_tape_cache
    if payload.get("klines") and now - cached_at < float(ttl_sec):
        return payload
    klines: list[dict[str, Any]] = []
    ticker: dict[str, float] = {}
    err = ""
    try:
        raw_k = _http_json(
            f"{BTC_FAPI_BASE}/fapi/v1/klines?symbol=BTCUSDT&interval={interval}&limit={int(limit)}",
            opener=opener,
        )
        klines = parse_btc_klines(raw_k)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError) as e:
        err = str(e)[:160]
    try:
        raw_t = _http_json(
            f"{BTC_FAPI_BASE}/fapi/v1/ticker/24hr?symbol=BTCUSDT",
            opener=opener,
        )
        ticker = parse_btc_ticker_24h(raw_t)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError):
        pass
    if not ticker and klines:
        last = float(klines[-1]["close"])
        first = float(klines[0]["close"])
        chg = ((last / first) - 1.0) * 100.0 if first > 0 else 0.0
        ticker = {"last": last, "change_pct": chg}
    out = {"klines": klines, "ticker": ticker, "error": err, "interval": interval}
    if klines:
        _btc_tape_cache = (now, out)
        return out
    if payload.get("klines"):
        return payload
    return out


def render_btc_tape_header_html(tape: dict[str, Any]) -> str:
    ticker = tape.get("ticker") if isinstance(tape.get("ticker"), dict) else {}
    last = float(ticker.get("last") or 0.0)
    chg = float(ticker.get("change_pct") or 0.0)
    if last > 0:
        if chg > 0:
            chg_s = f"▲ {chg:+.2f}%"
            color = "#34d399"
        elif chg < 0:
            chg_s = f"▼ {chg:.2f}%"
            color = "#fb7185"
        else:
            chg_s = "—"
            color = "#8a8580"
        price_s = f"{last:,.1f}" if last >= 1000 else f"{last:,.2f}"
        meta = (
            f'<span class="btc-tape-price" style="color:{color}">{_esc(price_s)} {_esc(chg_s)}</span>'
        )
    else:
        meta = '<span class="kpi-card__meta">暂无报价</span>'
    iv = str(tape.get("interval") or "1m")
    return (
        '<div class="kpi-card btc-tape-card">'
        '<div class="kpi-card__head">'
        "<span>BTC 永续</span>"
        f'<span class="kpi-card__meta">{_esc(iv)} · 币安 U 本位</span>'
        "</div>"
        f'<div class="btc-tape-last">{meta}</div>'
        "</div>"
    )


def render_btc_tape() -> None:
    """Full-width BTC perpetual tape. Engine status lives in the top bar chip."""
    import streamlit as st

    tape = load_btc_tape()
    st.markdown(render_btc_tape_header_html(tape), unsafe_allow_html=True)
    klines = list(tape.get("klines") or [])
    if len(klines) < 2:
        msg = str(tape.get("error") or "BTC K 线暂不可用")
        st.markdown(f'<div class="eng-hint">{_esc(msg)}</div>', unsafe_allow_html=True)
        return
    try:
        fig = build_btc_candles_figure(klines, height=236)
        st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})
    except Exception as e:
        st.markdown(
            f'<div class="eng-hint">BTC 图渲染失败：{_esc(str(e)[:120])}</div>',
            unsafe_allow_html=True,
        )


def render_engine_status(state_dir: Path | None = None) -> None:
    import streamlit as st
    st.markdown(render_p0_j1_pair_html(state_dir), unsafe_allow_html=True)
    _ = state_dir
    render_btc_tape()


def build_btc_candles_figure(klines: list[dict[str, Any]], *, height: int = 236):
    import plotly.graph_objects as go
    from dashboard.theme import StarGold, SYMBOL_COLORS

    xs = [datetime.fromtimestamp(int(r["ts"]) / 1000.0, tz=CN_TZ) for r in klines]
    fig = go.Figure(
        data=[
            go.Candlestick(
                x=xs,
                open=[r["open"] for r in klines],
                high=[r["high"] for r in klines],
                low=[r["low"] for r in klines],
                close=[r["close"] for r in klines],
                increasing_line_color=StarGold.GREEN,
                increasing_fillcolor=StarGold.GREEN,
                decreasing_line_color=StarGold.RED,
                decreasing_fillcolor=StarGold.RED,
                whiskerwidth=0.8,
                name="BTC",
            )
        ]
    )
    accent = SYMBOL_COLORS.get("BTCUSDT", StarGold.GOLD)
    fig.update_layout(
        height=int(height),
        paper_bgcolor=StarGold.BG,
        plot_bgcolor=StarGold.PLOT,
        font=dict(color=StarGold.TEXT, size=10, family="JetBrains Mono, Consolas, monospace"),
        margin=dict(l=8, r=8, t=6, b=8),
        hovermode="x unified",
        showlegend=False,
        xaxis_rangeslider_visible=False,
        xaxis=dict(
            gridcolor="#1A1F26",
            showgrid=False,
            tickfont=dict(size=9, color=StarGold.MUTED),
            nticks=8,
        ),
        yaxis=dict(
            gridcolor="#1A1F26",
            tickfont=dict(size=9, color=StarGold.MUTED),
            side="right",
            tickformat=",.0f",
        ),
    )
    fig.update_traces(line=dict(width=1), selector=dict(type="candlestick"))
    last_close = float(klines[-1]["close"])
    fig.add_hline(y=last_close, line_dash="dot", line_color=accent, line_width=1, opacity=0.55)
    return fig

