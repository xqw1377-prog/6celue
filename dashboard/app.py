"""
6celue Trading Dashboard — Streamlit Real-time Dashboard

Run: streamlit run dashboard/app.py

Features:
- 6 Agent real-time status cards (Price/Omega/Position/PnL)
- Overview panel (Total PnL/Win Rate/Trade Count/Open Positions)
- Omega real-time line chart (Plotly)
- Price trend with signal annotations
- Signal history table
- Trade records (PnL distribution)
- Risk management status (Cooldown/Consecutive Losses)
"""

from __future__ import annotations

import sys
import os
import json
import time
import uuid
import logging
import subprocess
import math
import html
import tempfile
import traceback
import unicodedata
from datetime import datetime, timedelta, timezone
from collections import Counter
from pathlib import Path
from typing import Any, Callable

import streamlit as st

_ROOT = Path(__file__).absolute().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
try:
    from dotenv import load_dotenv

    load_dotenv(_ROOT / ".env")
except Exception:
    pass
# .env 里的 HTTP_PROXY 不能劫持本机 Streamlit websocket（否则看板会显示掉线/崩溃）
for _nk in ("NO_PROXY", "no_proxy"):
    _cur = str(os.environ.get(_nk) or "").strip()
    if "127.0.0.1" not in _cur or "localhost" not in _cur:
        os.environ[_nk] = ((_cur + "," if _cur else "") + "127.0.0.1,localhost")
for _p in list(sys.path):
    try:
        if not _p:
            continue
        ap = str(Path(_p).absolute()).lower()
        if "\\6celue_v5" in ap and str(Path(_p).absolute()) != str(_ROOT):
            sys.path.remove(_p)
    except Exception:
        pass

from dashboard.state import (
    AccountBalance,
    AgentSnapshot,
    CoinReviewStats,
    DailyReview,
    DashboardState,
    EventState,
    FactorSuggestion,
    FundAllocation,
    SignalRecord,
    STATE_DIR,
    StateReader,
    TradeRecord,
    trade_pnl_known,
    write_event_state,
)
from dashboard.theme import GLOBAL_CSS, SYMBOL_COLORS, StarGold
from dashboard.engine_status import (
    header_book_spine_chip_html,
    header_btc_reversal_chip_html,
    header_btc_shock_chip_html,
    header_engine_handover_chip_html,
    header_cn_breadth_chip_html,
    header_engine_chip_html,
    header_p0_guard_chip_html,
    header_j1_chip_html,
    render_engine_status,
)
from dashboard.health_alerts import hermes_parity_warnings
from dashboard.trade_view import (
    closed_trades_for_history,
    history_roi_pct,
    merge_history_trades,
    realized_rows_from_income_book,
    scan_order_fills_from_jsonl,
    ui_open_position_qty_side,
    ui_symbols_for_open_book,
    agent_position_view,
    wallet_by_symbol_pnl,
    wallet_close_win_stats,
    wallet_realized_rows,
)
import importlib
import dashboard.strategy_chain_page as _strategy_chain_page_mod

if not hasattr(_strategy_chain_page_mod, "render_strategy_chain_page"):
    importlib.reload(_strategy_chain_page_mod)
if not hasattr(_strategy_chain_page_mod, "render_strategy_chain_page"):
    raise ImportError(
        "dashboard.strategy_chain_page 缺少 render_strategy_chain_page；"
        "请确认 strategy_chain_page.py 已保存完整并重启看板。"
    )
render_strategy_chain_page = _strategy_chain_page_mod.render_strategy_chain_page

try:
    from streamlit_autorefresh import st_autorefresh
    HAS_AUTOREFRESH = True
except Exception:
    HAS_AUTOREFRESH = False

try:
    from engine.global_risk_manager import COIN_GRADE_MAP as _COIN_GRADE_MAP
except Exception:
    _COIN_GRADE_MAP = {}

try:
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots
    HAS_PLOTLY = True
except ImportError:
    HAS_PLOTLY = False

try:
    import pandas as pd
    HAS_PANDAS = True
except ImportError:
    HAS_PANDAS = False

# ---------------------------------------------------------------------------
# Page config
# ---------------------------------------------------------------------------
st.set_page_config(
    page_title="MealKey · Hermes Terminal",
    page_icon="⚡",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Add custom CSS for top navigation bar
custom_css = """
<style>
    /* Reserve space for fixed top nav */
    .stApp {
        padding-top: 36px !important;
    }
    /* Sticky left panel used in 20/80 layout */
    .left-panel {
        position: sticky;
        top: 70px;
        background: #101010;
        border: 1px solid #3d3528;
        border-radius: 12px;
        padding: 12px;
    }
    .left-card {
        background: #101010;
        border: 1px solid #3d3528;
        border-radius: 12px;
        padding: 12px;
        margin-bottom: 12px;
    }
    .left-card__title {
        font-weight: 700;
        color: #d4af37;
        margin-bottom: 10px;
        font-family: 'Microsoft YaHei', 'Courier New', monospace;
    }
    [data-baseweb="input"] > div,
    [data-baseweb="select"] > div,
    [data-baseweb="textarea"] > div {
        background: #101010 !important;
        border: 1px solid #3d3528 !important;
        box-shadow: none !important;
    }
    [data-baseweb="input"] input,
    [data-baseweb="textarea"] textarea {
        background: rgba(255, 255, 255, 0.05) !important;
        color: #e8e4dc !important;
        -webkit-text-fill-color: #e8e4dc !important;
        caret-color: #e8e4dc !important;
        border: none !important;
        border-bottom: 1px solid #C5A059 !important;
        border-radius: 0 !important;
        box-shadow: none !important;
    }
    [data-baseweb="input"] input:focus,
    [data-baseweb="textarea"] textarea:focus {
        box-shadow: 0 0 0 2px rgba(197, 160, 89, 0.22) !important;
    }
    [data-baseweb="select"] * {
        color: #e8e4dc !important;
    }
    .stButton > button {
        background: #101010 !important;
        color: #e8e4dc !important;
        border: 1px solid #3d3528 !important;
        box-shadow: none !important;
    }
    .stButton > button:hover {
        border-color: #C5A059 !important;
        background: #141414 !important;
        box-shadow: 0 0 0 2px rgba(197, 160, 89, 0.14), 0 10px 24px rgba(197, 160, 89, 0.10) !important;
    }
    [data-testid="stExpander"] {
        background: #101010 !important;
        border: 1px solid #3d3528 !important;
        border-radius: 12px !important;
    }
    [data-testid="stExpander"] summary {
        background: #101010 !important;
    }
    [data-testid="stExpander"] * {
        color: #e8e4dc !important;
    }
    [data-testid="stHorizontalBlock"] [data-testid="stMarkdownContainer"] {
        color: #e8e4dc !important;
    }
    /* Use wider page content since we aren't using Streamlit sidebar */
    .main .block-container {
        max-width: 100% !important;
        padding-top: 1.4rem !important;
        padding-bottom: 0.25rem !important;
        padding-left: 0.5rem !important;
        padding-right: 0.5rem !important;
    }
    /* Custom top navigation bar */
    .stApp {
        margin-top: 0 !important;
    }
    .main-header {
        display: flex;
        justify-content: space-between;
        align-items: center;
        background: #0B0E11;
        border-bottom: 1px solid rgba(197,160,89,0.35);
        padding: 3px 10px;
        position: fixed;
        top: 0;
        left: 0;
        right: 0;
        width: 100vw;
        z-index: 10000;
    }
    .main-header * {
        color: #e8e4dc;
    }
    /* Hide Streamlit's default header so it doesn't cover the custom top nav */
    [data-testid="stHeader"] {
        display: none !important;
    }
    .header-title {
        font-size: 13px;
        font-weight: bold;
        color: #C5A059;
        font-family: Inter, system-ui, -apple-system, 'Segoe UI', 'Microsoft YaHei', sans-serif;
    }
    .header-left {
        display: flex;
        align-items: center;
        gap: 12px;
        min-width: 220px;
    }
    .header-nav {
        display: flex;
        gap: 6px;
        align-items: center;
    }
    .header-nav-link {
        text-decoration: none;
        padding: 4px 10px;
        border-radius: 6px;
        border: 1px solid rgba(197,160,89,0.28);
        color: #8A8580;
        font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, 'Liberation Mono', 'Courier New', monospace;
        font-size: 11px;
        line-height: 1.1;
    }
    .header-nav-link.active {
        color: #E8E4DC;
        border-color: rgba(197,160,89,0.85);
        background: rgba(197,160,89,0.10);
        box-shadow: 0 0 0 2px rgba(197,160,89,0.12);
    }
    .header-ticker {
        flex: 1;
        margin: 0 20px;
        overflow: hidden;
        display: block;
    }
    .header-ticker-content {
        display: flex;
        animation: scroll 30s linear infinite;
    }
    .header-ticker-content:hover {
        animation-play-state: paused;
    }
    .header-ticker-item {
        display: flex;
        flex-direction: column;
        align-items: flex-start;
        justify-content: center;
        gap: 0;
        margin-right: 14px;
        min-width: 120px;
        padding: 2px 6px;
    }
    .header-ticker-symbol {
        font-weight: 600;
        font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, 'Liberation Mono', 'Courier New', monospace;
        letter-spacing: 0.2px;
        color: #8A8580;
        font-size: 11px;
    }
    .header-ticker-price {
        color: #e8e4dc;
        font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, 'Liberation Mono', 'Courier New', monospace;
        font-size: 11px;
    }
    .header-ticker-row {
        display: flex;
        align-items: baseline;
        gap: 10px;
    }
    .header-ticker-link {
        text-decoration: none;
        color: inherit;
        display: block;
    }
    .ticker-alert {
        position: relative;
        border-radius: 6px;
        background: rgba(197,160,89,0.05);
    }
    .ticker-alert::after {
        content: "";
        position: absolute;
        inset: 0;
        border-radius: 6px;
        box-shadow: 0 0 0 0 rgba(197,160,89,0.18);
        animation: ripple 1.8s ease-out infinite;
        pointer-events: none;
    }
    @keyframes ripple {
        0% { box-shadow: 0 0 0 0 rgba(197,160,89,0.18); }
        70% { box-shadow: 0 0 0 10px rgba(197,160,89,0.0); }
        100% { box-shadow: 0 0 0 10px rgba(197,160,89,0.0); }
    }
    .ticker-hermes {
        position: relative;
        border-radius: 6px;
        background: rgba(207, 102, 121, 0.12);
    }
    .ticker-hermes::after {
        content: "";
        position: absolute;
        inset: 0;
        border-radius: 6px;
        box-shadow: 0 0 0 0 rgba(207, 102, 121, 0.18);
        animation: ripple_red 1.8s ease-out infinite;
        pointer-events: none;
    }
    @keyframes ripple_red {
        0% { box-shadow: 0 0 0 0 rgba(207, 102, 121, 0.18); }
        70% { box-shadow: 0 0 0 10px rgba(207, 102, 121, 0.0); }
        100% { box-shadow: 0 0 0 10px rgba(207, 102, 121, 0.0); }
    }
    @keyframes scroll {
        0% {
            transform: translateX(0);
        }
        100% {
            transform: translateX(-50%);
        }
    }
    /* Sidebar stays enabled in Streamlit, but we do not rely on it for layout */
    section[data-testid="stSidebar"] {
        display: none !important;
    }
    /* Hermes 策略链对话区：流式气泡，避免 dataframe 表格格子感 */
    .hermes-chat-scroll {
        scrollbar-width: thin;
        scrollbar-color: rgba(197, 160, 89, 0.35) transparent;
    }
    .hermes-chat-scroll::-webkit-scrollbar {
        width: 6px;
    }
    .hermes-chat-scroll::-webkit-scrollbar-thumb {
        background: rgba(197, 160, 89, 0.28);
        border-radius: 6px;
    }
    /* 策略链 Hermes：消息区限高，避免把附图/输入框顶出视口 */
    .hermes-chat-scroll.hermes-strategy-hub-panel {
        max-height: min(520px, calc(100dvh - 300px)) !important;
        min-height: 0 !important;
        overscroll-behavior: contain;
    }
    #hermes-hub-composer-anchor {
        scroll-margin-bottom: 120px;
    }
</style>
"""
st.markdown(custom_css, unsafe_allow_html=True)
st.markdown(GLOBAL_CSS, unsafe_allow_html=True)

# ---------------------------------------------------------------------------
# Top Price Ticker
# ---------------------------------------------------------------------------
def render_price_ticker(state: DashboardState, symbols: list[str] | None = None) -> None:
    """Render Asia/Shanghai midnight→now change in the header ticker."""
    top_symbols = symbols or DEFAULT_SYMBOLS
    ticker_items = []
    for symbol in top_symbols:
        snap = state.agents.get(symbol)
        if not snap:
            continue

        symbol_short = symbol.replace("USDT", "")
        price = f"{snap.price:,.2f}" if snap.price > 0 else "--"
        change = snap.price_change_pct if abs(snap.price_change_pct) > 0 else snap.price_change_percent
        if change > 0:
            arrow = "▲"
            change_color = StarGold.GREEN
            change_str = f"+{change:.2f}%"
        elif change < 0:
            arrow = "▼"
            change_color = StarGold.RED
            change_str = f"{change:.2f}%"
        else:
            arrow = "—"
            change_color = "#8a8580"
            change_str = "--"

        pos0 = snap.v5_state.get("position") if isinstance(snap.v5_state, dict) else None
        pos = pos0 if isinstance(pos0, dict) else {}
        lev = _safe_float(pos.get("actual_leverage"), 0.0)
        if lev <= 0:
            lev = _safe_float(getattr(snap, "leverage", 0), 0.0)
        roi = _price_gain_to_roi_pct(_safe_float(pos.get("current_gain_pct"), 0.0), lev) if lev > 0 else 0.0
        hermes_cls = " ticker-hermes" if (snap.position_open and roi <= -10.0) else ""
        alert_cls = " ticker-alert" if abs(change) >= 2.0 else ""
        q_ts = int(time.time())
        ticker_items.append(
            f"<a class='header-ticker-link' href='/?focus={symbol}&_ts={q_ts}'>"
            f"<div class='header-ticker-item{alert_cls}{hermes_cls}' title='点击将 {symbol_short} 注入 Hermes 指令区'>"
            f"<div class='header-ticker-row'>"
            f"<span class='header-ticker-symbol'>{symbol_short}</span>"
            f"<span class='header-ticker-price'>{price}</span>"
            f"</div>"
            f"<div class='header-ticker-row'>"
            f"<span title='亚洲0点起' style=\"color:{change_color}; font-size:11px; font-family:'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, 'Liberation Mono', 'Courier New', monospace\">{arrow} {change_str}</span>"
            f"</div>"
            f"</div>"
            f"</a>"
        )

    now_ts = time.time()
    last_upd = float(state.last_update or 0.0) if state else 0.0
    age_state = (now_ts - last_upd) if last_upd > 0 else 1e9
    file_age = 1e9
    state_path = STATE_DIR / "state.json"
    try:
        if state_path.exists():
            file_age = now_ts - float(state_path.stat().st_mtime)
    except Exception:
        file_age = 1e9
    age = min(age_state, file_age)
    startup_pending = False
    try:
        ag = state.agents or {}
        if ag:
            ready_n = sum(1 for s in ag.values() if getattr(s, "ready", False))
            startup_pending = ready_n < max(1, len(ag) // 2)
    except Exception:
        startup_pending = False
    if startup_pending and age <= 180:
        status_txt = "启动中"
        status_color = StarGold.ORANGE
    elif age <= 15:
        status_txt = "在线"
        status_color = StarGold.GREEN
    elif age <= 45:
        status_txt = "延迟"
        status_color = StarGold.ORANGE
    else:
        status_txt = "掉线"
        status_color = StarGold.RED
    hs = str(st.session_state.get("v8_hermes_state") or "SAFE")
    current_event = state.event_state if state else EventState()
    ev_status = str(getattr(current_event, "status", "") or "")
    src = str(st.session_state.get("ui_symbols_source") or "")
    cnt = int(st.session_state.get("ui_symbols_count") or 0)
    run_cnt = int(st.session_state.get("ui_symbols_run_count") or 0)
    allow_cnt = int(st.session_state.get("ui_symbols_allow_count") or 0)
    drift_cnt = int(st.session_state.get("ui_symbols_allow_extra_count") or 0)
    sym_meta = f"{cnt}{('('+src+')') if src else ''}"
    if allow_cnt > 0 and run_cnt > 0 and drift_cnt > 0:
        sym_meta = f"{sym_meta} run={run_cnt} allow={allow_cnt} drift={drift_cnt}"
    status_line = f"状态:{status_txt} · 模式:{current_event.mode} · 事件:{ev_status or '—'} · Hermes:{hs} · 币种:{sym_meta}"
    bal_age_txt = "—"
    try:
        bal_ts = float(getattr(getattr(state, "balance", None), "timestamp", 0.0) or 0.0) if state else 0.0
        if bal_ts > 0:
            bal_age = max(0.0, now_ts - bal_ts)
            bal_age_txt = f"{int(bal_age)}s"
    except Exception:
        bal_age_txt = "—"
    ws_ok_cnt = 0
    ws_total = 0
    try:
        for _sym, snap in (state.agents or {}).items():
            if not getattr(snap, "ready", False):
                continue
            ws_total += 1
            v5s = getattr(snap, "v5_state", None) or {}
            ws = v5s.get("ws_diag") or {}
            ct_ms = int(ws.get("last_close_time_ms") or 0)
            age_sec = ws.get("last_msg_age_sec", None)
            if age_sec is None:
                try:
                    last_msg_ts = float(ws.get("last_msg_ts") or 0.0)
                    age_sec = (float(now_ts) - last_msg_ts) if last_msg_ts > 0 else None
                except Exception:
                    age_sec = None

            ok = False
            if isinstance(age_sec, (int, float)) and float(age_sec) <= 40.0:
                ok = True
            elif ct_ms > 0 and (now_ts * 1000.0 - float(ct_ms)) <= 6 * 60 * 1000:
                ok = True
            if ok:
                ws_ok_cnt += 1
    except Exception:
        ws_ok_cnt = 0
        ws_total = 0
    backend_ts_short = _short_ts(last_upd)
    age_short = f"{int(age)}s" if age < 1e8 else "—"
    mode_short = str(getattr(current_event, "mode", "") or "NORMAL")
    if ticker_items:
        ticker_html = "".join(ticker_items + ticker_items)
    else:
        ticker_html = "<div class='header-ticker-item'><span class='header-ticker-price'>--</span><span style='margin-left: 10px; color:#8a8580; font-size: 0.9em;'>无实时行情数据</span></div>"
    
    selected = str(st.session_state.get("top_area_selected", "交易链") or "交易链")
    if selected == "资金链":
        selected = "交易链"
    q_ts2 = int(time.time())
    nav_funds_cls = "header-nav-link active" if selected == "交易链" else "header-nav-link"
    nav_strat_cls = "header-nav-link active" if selected == "策略链" else "header-nav-link"
    header_html = (
        f"<div class='main-header'>"
        f"<div class='header-left'>"
        f"<div class='header-title'>MealKey</div>"
        f"<div class='header-nav'>"
        f"<a class='{nav_funds_cls}' href='/?area=trade&_ts={q_ts2}'>交易链</a>"
        f"<a class='{nav_strat_cls}' href='/?area=strategy&_ts={q_ts2}'>策略链</a>"
        f"</div>"
        f"</div>"
        f"<div class='header-ticker ticker-marquee'><div class='header-ticker-content ticker-track'>{ticker_html}</div></div>"
        f"<div style=\"min-width: 380px; text-align: right; white-space: nowrap; font-size: 0.9em; color:#8a8580; font-family:'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, 'Liberation Mono', 'Courier New', monospace\">"
        f"<span title='{html.escape(status_line)}'>"
        f"<span style='color:{status_color}; font-weight:700;'>●</span>"
        f"<span style='margin-left:6px;'>后端:{html.escape(backend_ts_short)}</span>"
        f"<span style='margin-left:8px;'>({html.escape(status_txt)} {html.escape(age_short)})</span>"
        f"<span style='margin-left:8px;'>Bal:{html.escape(bal_age_txt)}</span>"
        f"<span style='margin-left:8px;'>WS:{ws_ok_cnt}/{ws_total}</span>"
        f"<span style='margin-left:8px;'>Mode:{html.escape(mode_short)}</span>"
        f"{header_p0_guard_chip_html()}"
        f"{header_j1_chip_html()}"
        f"{header_cn_breadth_chip_html()}"
        f"{header_engine_handover_chip_html()}"
        f"{header_btc_shock_chip_html()}"
        f"{header_btc_reversal_chip_html()}"
        f"{header_book_spine_chip_html()}"
        f"{header_engine_chip_html()}"
        f"<span style='margin-left:8px;'>H:{html.escape(hs)}</span>"
        f"</span>"
        f"<a class='header-nav-link' title='{html.escape(status_line)}' href='/?area={('trade' if selected=='交易链' else 'strategy')}&_ts={q_ts2}' style='display:inline-block; padding:4px 10px; margin-left:6px;'>刷新</a>"
        f"</div>"
        f"</div>"
    )
    st.markdown(header_html, unsafe_allow_html=True)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
DEFAULT_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT", "DOTUSDT", "LINKUSDT", "LTCUSDT", "TAOUSDT", "AAVEUSDT", "ZECUSDT", "ENJUSDT", "AVAXUSDT", "WLDUSDT", "NEARUSDT", "SUIUSDT"]
OMEGA_THRESHOLD = 2.8
REFRESH_SECONDS = 8

RUN24_COINS = [
    "HYPE",
    "ENA",
    "NEAR",
    "TAO",
    "LINK",
    "AAVE",
    "DOGE",
    "ADA",
    "XMR",
    "SUI",
    "FET",
    "ORDI",
    "SOL",
    "ETH",
    "XRP",
    "LTC",
    "AVAX",
    "WLD",
    "BNB",
    "OP",
    "TIA",
    "RENDER",
    "BTC",
    "BCH",
]

# ---------------------------------------------------------------------------
# State reader
# ---------------------------------------------------------------------------
reader = StateReader()

def _dashboard_tz() -> timezone:
    """Day boundary for 今日收益率 / 今日盈亏: UTC+8 (Asia/Shanghai)."""
    v = str(os.environ.get("V5_DASHBOARD_TZ_OFFSET_HOURS") or "8").strip()
    try:
        return timezone(timedelta(hours=float(v)))
    except Exception:
        return timezone(timedelta(hours=8))


LOCAL_TZ = _dashboard_tz()


def _local_dt(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, tz=LOCAL_TZ)


def _ts_fmt(ts: float) -> str:
    if ts <= 0:
        return "—"
    try:
        return _local_dt(ts).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return "—"


def _short_ts(ts: float) -> str:
    if ts <= 0:
        return "—"
    try:
        return _local_dt(ts).strftime("%m-%d %H:%M")
    except Exception:
        return "—"


def _parse_iso_ts(s: Any) -> float:
    text = str(s or "").strip()
    if not text:
        return 0.0
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


def _trend_cn(s: str) -> str:
    s = str(s or "").upper().strip()
    if s in {"BULLISH", "LONG"}:
        return "多"
    if s in {"BEARISH", "SHORT"}:
        return "空"
    if s in {"RANGE", "CHOP", "NEUTRAL"}:
        return "震荡"
    if s in {"STRONG_BULLISH"}:
        return "强多"
    if s in {"STRONG_BEARISH"}:
        return "强空"
    if not s:
        return "—"
    return s


def _read_json_file(p: Path) -> dict[str, Any] | None:
    try:
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _write_json_file(p: Path, obj: dict[str, Any]) -> bool:
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(str(tmp), str(p))
        return True
    except Exception:
        return False


def _read_jsonl_tail(p: Path, *, limit: int = 200, tail_bytes: int = 2_000_000) -> list[dict[str, Any]]:
    try:
        with open(p, "rb") as fb:
            fb.seek(0, os.SEEK_END)
            size = fb.tell()
            start = max(0, size - int(tail_bytes))
            fb.seek(start, os.SEEK_SET)
            raw = fb.read()
        txt = raw.decode("utf-8", errors="ignore")
    except Exception:
        try:
            with open(p, "r", encoding="utf-8", errors="ignore") as f:
                txt = f.read()
        except Exception:
            return []

    items: list[dict[str, Any]] = []
    for line in reversed(txt.splitlines()):
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except Exception:
            continue
        if isinstance(obj, dict):
            items.append(obj)
        if len(items) >= int(limit):
            break
    items.reverse()
    return items


def _append_jsonl(p: Path, rec: dict[str, Any]) -> bool:
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(rec, ensure_ascii=False)
        with open(p, "a", encoding="utf-8") as f:
            f.write(line + "\n")
            f.flush()
            os.fsync(f.fileno())
        return True
    except Exception:
        return False


def _run24_symbols() -> list[str]:
    return [f"{c}USDT" for c in RUN24_COINS if c and c != "BTC"] + ["BTCUSDT"]


def _launch_bg_job(*, job: str, cmd: list[str], env_extra: dict[str, str] | None = None) -> dict[str, Any]:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if env_extra:
        env.update({str(k): str(v) for k, v in env_extra.items()})
    if isinstance(cmd, list) and len(cmd) >= 2:
        script = Path(str(cmd[1] or ""))
        if not script.is_absolute():
            script = _ROOT / script
        if script.suffix.lower() == ".py" and not script.exists():
            return {"ok": False, "error": f"script_missing:{script.as_posix()}", "cmd": cmd}
    try:
        p = subprocess.Popen(cmd, cwd=str(_ROOT), env=env)
    except Exception as e:
        return {"ok": False, "error": str(e), "cmd": cmd}
    try:
        p.wait(timeout=0.4)
    except subprocess.TimeoutExpired:
        return {"ok": True, "pid": int(p.pid), "cmd": cmd}
    rc = int(p.returncode or 0)
    if rc != 0:
        return {"ok": False, "error": f"exited:{rc}", "pid": int(p.pid), "cmd": cmd}
    return {"ok": True, "pid": int(p.pid), "cmd": cmd}


def _hub_state_path() -> Path:
    return STATE_DIR / "hermes_strategy_hub.json"


def _load_hub_state() -> dict[str, Any]:
    p = _hub_state_path()
    obj = _read_json_file(p) if p.exists() else None
    return obj if isinstance(obj, dict) else {}


def _save_hub_state(obj: dict[str, Any]) -> None:
    _write_json_file(_hub_state_path(), obj)


def _hub_launch_one_line(label: str, launch: Any, ts_val: Any = None) -> str:
    if not isinstance(launch, dict):
        return ""
    ok = bool(launch.get("ok"))
    pid = launch.get("pid")
    err = str(launch.get("error") or "").strip()
    cmd = launch.get("cmd")
    cmd0 = str((cmd or [""])[0]) if isinstance(cmd, list) and cmd else ""
    tail = Path(cmd0).name if cmd0 else ""
    try:
        tv = float(ts_val) if ts_val is not None and str(ts_val).strip() != "" else 0.0
    except Exception:
        tv = 0.0
    st_part = _short_ts(tv) if tv > 1e-6 else ""
    if ok:
        if st_part:
            return f"{label}:{st_part}"
        return f"{label}:ok pid={pid}（{tail}）"
    if st_part:
        return f"{label} 上次下发：失败 @本地{st_part} — {err or 'unknown'}（{tail}）"
    return f"{label} 上次下发：失败 — {err or 'unknown'}（{tail}）"


def _maybe_autolaunch_hermes_midnight_review() -> None:
    now_local = datetime.now(LOCAL_TZ)
    auto_enable = str(os.environ.get("V5_HERMES_MIDNIGHT_AUTO", "1") or "1").strip().lower() in {"1", "true", "yes", "y", "on"}
    if not auto_enable:
        return
    try:
        trigger_hour = int(str(os.environ.get("V5_HERMES_MIDNIGHT_HOUR", "0") or "0").strip() or "0")
    except Exception:
        trigger_hour = 0
    try:
        trigger_minute = int(str(os.environ.get("V5_HERMES_MIDNIGHT_MINUTE", "5") or "5").strip() or "5")
    except Exception:
        trigger_minute = 5
    if (now_local.hour, now_local.minute) < (trigger_hour, trigger_minute):
        return

    hub_state = _load_hub_state()
    today_key = now_local.strftime("%Y-%m-%d")
    if str(hub_state.get("hermes_midnight_review_auto_date") or "") == today_key:
        return

    cmd = [sys.executable, "scripts/hermes_midnight_review.py", "--auto-sync"]
    use_llm = str(os.environ.get("V5_HERMES_MIDNIGHT_USE_LLM", "1") or "1").strip().lower() in {"1", "true", "yes", "y", "on"}
    if use_llm:
        cmd.append("--use-llm")
    launched = _launch_bg_job(job="hermes_midnight_review_auto", cmd=cmd)
    hub_state["hermes_midnight_review_launch"] = launched
    hub_state["hermes_midnight_review_launch_ts"] = time.time()
    hub_state["hermes_midnight_review_auto_date"] = today_key
    _save_hub_state(hub_state)


def _maybe_autolaunch_strategy_chain_daily_pipeline() -> None:
    """策略链三大自动化：24h回放 / 亏损复盘 / (默认不含)30d优化。"""
    now_local = datetime.now(LOCAL_TZ)
    auto_enable = str(os.environ.get("V5_STRATEGY_CHAIN_PIPELINE_AUTO", "1") or "1").strip().lower() in {
        "1", "true", "yes", "y", "on",
    }
    if not auto_enable:
        return
    try:
        trigger_hour = int(str(os.environ.get("V5_STRATEGY_CHAIN_PIPELINE_HOUR", "0") or "0").strip() or "0")
    except Exception:
        trigger_hour = 0
    try:
        trigger_minute = int(str(os.environ.get("V5_STRATEGY_CHAIN_PIPELINE_MINUTE", "35") or "35").strip() or "35")
    except Exception:
        trigger_minute = 35
    if (now_local.hour, now_local.minute) < (trigger_hour, trigger_minute):
        return

    hub_state = _load_hub_state()
    today_key = now_local.strftime("%Y-%m-%d")
    if str(hub_state.get("strategy_chain_pipeline_auto_date") or "") == today_key:
        return

    cmd = [sys.executable, "scripts/run_strategy_chain_daily_pipeline.py"]
    use_llm = str(os.environ.get("V5_HERMES_DASHBOARD_LLM", "1") or "1").strip().lower() in {"1", "true", "yes", "y", "on"}
    if use_llm:
        cmd.append("--use-llm")
    run_opt = str(os.environ.get("V5_STRATEGY_CHAIN_PIPELINE_RUN_OPTIMIZE", "0") or "0").strip().lower() in {
        "1", "true", "yes", "y", "on",
    }
    if run_opt:
        cmd.extend(["--run-optimize", "--optimize-scope", str(os.environ.get("V5_STRATEGY_CHAIN_PIPELINE_OPT_SCOPE", "chain") or "chain")])
        try:
            iters = int(str(os.environ.get("V5_STRATEGY_CHAIN_PIPELINE_OPT_ITERS", "200") or "200"))
        except Exception:
            iters = 200
        cmd.extend(["--optimize-iters", str(iters)])

    launched = _launch_bg_job(job="strategy_chain_pipeline_auto", cmd=cmd)
    hub_state["strategy_chain_pipeline_launch"] = launched
    hub_state["strategy_chain_pipeline_launch_ts"] = float(time.time())
    hub_state["strategy_chain_pipeline_auto_date"] = today_key
    _save_hub_state(hub_state)


# ─── 今日结论卡（Gate 流水线产物） ────────────────────────────────


def _render_daily_conclusion_card() -> None:
    """渲染「今日结论卡」：从 daily_universe.json 读取 Gate 流水线结果。

    展示每个币种的 PASS/BLOCK/WAIT 状态、原因和建议动作。
    如果 daily_universe.json 不存在，显示提示信息。
    """
    universe_path = STATE_DIR / "daily_universe.json"
    if not universe_path.exists():
        st.info(
            "📋 今日结论卡：尚无 `daily_universe.json`。"
            " 运行策略链日流水线后自动生成。"
        )
        return

    try:
        data = json.loads(universe_path.read_text(encoding="utf-8"))
    except Exception:
        st.warning("⚠️ daily_universe.json 读取失败")
        return

    entries = data.get("entries") if isinstance(data.get("entries"), list) else []
    summary = data.get("summary", {}) if isinstance(data.get("summary"), dict) else {}
    day_key = str(data.get("day_key") or "—")
    gen_at = str(data.get("generated_at_utc") or "—")

    if not entries:
        st.caption(f"📋 今日结论卡 · {day_key} · 无币种数据")
        return

    # 摘要横幅
    active = int(summary.get("active", 0))
    blocked = int(summary.get("blocked", 0))
    wait = int(summary.get("wait", 0))
    total = int(summary.get("total", 0))

    summary_color = StarGold.GREEN if active == total else (StarGold.ORANGE if wait > 0 else StarGold.RED)
    st.markdown(
        f"<div style='border:1px solid {summary_color}40; border-radius:10px; "
        f"padding:10px 14px; margin-bottom:10px; "
        f"background:linear-gradient(135deg, rgba(22,20,16,.92), rgba(10,9,7,.85))'>"
        f"<div style='display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:6px'>"
        f"<div style='color:{StarGold.GOLD}; font-weight:700; font-size:1.05em'>📋 今日结论卡</div>"
        f"<div style='color:{StarGold.MUTED}; font-size:0.78em'>"
        f"{day_key} · 更新 {gen_at[:16] if len(gen_at) > 16 else gen_at}</div>"
        f"</div>"
        f"<div style='display:flex; gap:12px; margin-top:8px; flex-wrap:wrap'>"
        f"<span style='color:{StarGold.GREEN}'>✅ 可交易 {active}</span>"
        f"<span style='color:{StarGold.RED}'>🚫 阻塞 {blocked}</span>"
        f"<span style='color:{StarGold.ORANGE}'>⏳ 等待区 {wait}</span>"
        f"<span style='color:{StarGold.MUTED}'>📊 总计 {total}</span>"
        f"</div></div>",
        unsafe_allow_html=True,
    )

    # 按状态分组
    active_entries = [e for e in entries if e.get("status") == "active"]
    blocked_entries = [e for e in entries if e.get("status") == "blocked"]
    wait_entries = [e for e in entries if e.get("status") == "wait"]

    # 等待区（最需要关注）
    if wait_entries:
        st.markdown(
            f"<div style='color:{StarGold.ORANGE}; font-weight:600; margin:6px 0 4px; font-size:0.92em'>"
            f"⏳ 等待区（需关注）</div>",
            unsafe_allow_html=True,
        )
        for e in sorted(wait_entries, key=lambda x: str(x.get("coin", x.get("symbol", "")))):
            sym = str(e.get("symbol", "") or "").replace("USDT", "")
            coin = str(e.get("coin", sym) or "")
            reason = str(e.get("wait_reason", e.get("block_reason", "")) or "")
            tier = str(e.get("tier", "") or "")
            omega = float(e.get("omega", 0.0) or 0.0)
            st.markdown(
                f"<div style='border-left:3px solid {StarGold.ORANGE}; "
                f"padding:6px 10px; margin:4px 0; background:rgba(212,175,55,.06); border-radius:0 6px 6px 0'>"
                f"<span style='font-weight:600; color:{StarGold.TEXT}'>{html.escape(coin)}</span>"
                f"{f' <span style=\"color:{StarGold.MUTED};font-size:0.82em\">Tier {html.escape(tier)} Ω={omega:.2f}</span>' if tier else ''}"
                f"<br><span style='color:{StarGold.MUTED}; font-size:0.82em'>{html.escape(reason[:200])}</span>"
                f"</div>",
                unsafe_allow_html=True,
            )

    # 阻塞区
    if blocked_entries:
        st.markdown(
            f"<div style='color:{StarGold.RED}; font-weight:600; margin:6px 0 4px; font-size:0.92em'>"
            f"🚫 阻塞（禁止开仓）</div>",
            unsafe_allow_html=True,
        )
        for e in sorted(blocked_entries, key=lambda x: str(x.get("coin", x.get("symbol", "")))):
            sym = str(e.get("symbol", "") or "").replace("USDT", "")
            coin = str(e.get("coin", sym) or "")
            reason = str(e.get("block_reason", "") or "")
            st.markdown(
                f"<div style='border-left:3px solid {StarGold.RED}; "
                f"padding:6px 10px; margin:4px 0; background:rgba(200,50,50,.06); border-radius:0 6px 6px 0'>"
                f"<span style='font-weight:600; color:{StarGold.TEXT}'>{html.escape(coin)}</span>"
                f"<br><span style='color:{StarGold.MUTED}; font-size:0.82em'>{html.escape(reason[:200])}</span>"
                f"</div>",
                unsafe_allow_html=True,
            )

    # 活跃区（可交易）
    if active_entries:
        st.markdown(
            f"<div style='color:{StarGold.GREEN}; font-weight:600; margin:6px 0 4px; font-size:0.92em'>"
            f"✅ 可交易</div>",
            unsafe_allow_html=True,
        )
        chips = []
        for e in sorted(active_entries, key=lambda x: str(x.get("coin", x.get("symbol", "")))):
            sym = str(e.get("symbol", "") or "").replace("USDT", "")
            coin = str(e.get("coin", sym) or "")
            tier = str(e.get("tier", "") or "")
            omega = float(e.get("omega", 0.0) or 0.0)
            label = f"{coin}"
            if tier:
                label += f" ({tier})"
            chips.append(
                f"<span style='border:1px solid {StarGold.GREEN}40; border-radius:12px; "
                f"padding:2px 10px; font-size:0.82em; color:{StarGold.TEXT}; "
                f"background:rgba(0,200,0,.06)'>{html.escape(label)}</span>"
            )
        st.markdown(
            f"<div style='display:flex; flex-wrap:wrap; gap:6px; margin:4px 0'>{''.join(chips)}</div>",
            unsafe_allow_html=True,
        )

    # 展开原始 JSON
    with st.expander("查看原始 daily_universe.json", expanded=False):
        st.json(data)


def _hub_caption_daily_verify(v: Any) -> None:
    """与 `scripts/run_daily_strategy_chain_verification.py` 写入的 latest.json 字段对齐。"""
    if not isinstance(v, dict) or not v:
        st.caption(
            "对齐回放：尚无 `docs/baselines/daily_verify/latest.json`。"
            "可点上方「对齐回放」或运行 `python scripts/run_daily_strategy_chain_verification.py`。"
        )
        return
    track = str(v.get("track") or "—")
    date0 = str(v.get("date") or "—")
    passed = v.get("passed") is True
    exit_code = v.get("exit_code")
    reason = str(v.get("reason") or "").strip()
    tag = "PASS" if passed else "FAIL"
    parts = [f"对齐回放：{tag}", f"Track {track}", f"UTC日 {date0}"]
    if exit_code is not None and str(exit_code) != "":
        parts.append(f"exit_code={exit_code}")
    if reason:
        parts.append(f"原因: {reason[:200]}")
    elif (not passed) and track == "A":
        parts.append(
            "摘要: "
            f"mismatch_outcome={int(v.get('mismatch_outcome_total') or 0)}, "
            f"unmatched_ex={int(v.get('strict_unmatched_exchange_total') or 0)}, "
            f"unmatched_off={int(v.get('strict_unmatched_offline_total') or 0)}, "
            f"missing_strict_link={int(v.get('exchange_trades_missing_strict_link_total') or 0)}, "
            f"input_hash_match%={v.get('input_hash_match_rate_pct')!s}"
        )
    if track == "B" and passed:
        parts.append("（Track B 为诊断轨，不做 strict 验收）")
    cp = str(v.get("compare_path") or "").replace("\\", "/")
    if cp:
        parts.append(f"compare: `{Path(cp).name}`")
    st.caption(" | ".join(parts))


def _hub_caption_data_sync(v: Any) -> None:
    """与 `scripts/sync_backtest_data_daily.py` 写入的 data_sync_latest.json 对齐（无顶层 ok/status）。"""
    if not isinstance(v, dict) or not v:
        st.caption(
            "K线补齐：尚无 `docs/baselines/data_sync_latest.json`。"
            "可点「补齐K线」或运行 `python scripts/sync_backtest_data_daily.py`。"
        )
        return
    gen_raw = str(v.get("generated_at_utc") or "").strip()
    gen = gen_raw[:19].replace("T", " ") if gen_raw else "—"
    rows = int(v.get("rows_added_total") or 0)
    skipped = int(v.get("skipped_total") or 0)
    pool = int(v.get("pool_size") or len(v.get("symbols") or []) or 0)
    trimmed = bool(v.get("trimmed_any"))
    st.caption(
        f"K线补齐：UTC {gen} | 池 {pool} 币 | rows_added={rows} | skipped={skipped} | trimmed_any={trimmed}"
    )


def _collect_system_health_alerts(latest_data_sync: Any, latest_hermes_review: Any) -> list[tuple[str, str]]:
    alerts: list[tuple[str, str]] = []
    now_ts = time.time()

    if not isinstance(latest_data_sync, dict) or not latest_data_sync:
        alerts.append(("error", "RUN24 K线日更状态缺失：未找到 `docs/baselines/data_sync_latest.json`。"))
    else:
        gen_ts = _parse_iso_ts(latest_data_sync.get("generated_at_utc"))
        age_hours = ((now_ts - gen_ts) / 3600.0) if gen_ts > 0 else -1.0
        pool_size = int(latest_data_sync.get("pool_size") or len(latest_data_sync.get("symbols") or []) or 0)
        if gen_ts <= 0:
            alerts.append(("error", "RUN24 K线日更状态异常：generated_at_utc 缺失或不可解析。"))
        elif age_hours >= 36.0:
            alerts.append(("error", f"RUN24 K线已过期：距今约 {age_hours:.1f}h，最近池大小 {pool_size}。"))
        elif age_hours >= 24.0:
            alerts.append(("warning", f"RUN24 K线偏旧：距今约 {age_hours:.1f}h，建议检查日更任务。"))

    if not isinstance(latest_hermes_review, dict) or not latest_hermes_review:
        alerts.append(("warning", "Hermes 0点复盘状态缺失：未找到 `outputs/hermes_midnight_review/latest.json`。"))
    else:
        hermes_ts = _parse_iso_ts(latest_hermes_review.get("generated_at_utc"))
        hermes_age_hours = ((now_ts - hermes_ts) / 3600.0) if hermes_ts > 0 else -1.0
        if hermes_ts <= 0:
            alerts.append(("error", "Hermes 0点复盘状态异常：generated_at_utc 缺失或不可解析。"))
        elif hermes_age_hours >= 36.0:
            alerts.append(("error", f"Hermes 0点复盘已过期：距今约 {hermes_age_hours:.1f}h。"))
        elif hermes_age_hours >= 24.0:
            alerts.append(("warning", f"Hermes 0点复盘偏旧：距今约 {hermes_age_hours:.1f}h。"))

        alerts.extend(hermes_parity_warnings(latest_hermes_review))

    for rel, label in (
        ("scripts/hermes_midnight_review.py", "Hermes 0点复盘"),
        ("scripts/run_strategy_chain_daily_pipeline.py", "策略链日编排"),
        ("scripts/hermes_nightly_trading_review.py", "Hermes 夜间复盘"),
    ):
        if not (_ROOT / rel).exists():
            alerts.append(("error", f"{label}脚本缺失：`{rel}`。看板点运行/自动任务会静默失败。"))

    hub = _load_hub_state()
    for key, label in (
        ("hermes_midnight_review_launch", "Hermes 0点复盘"),
        ("strategy_chain_pipeline_launch", "策略链日编排"),
        ("hermes_nightly_trading_review_launch", "Hermes 夜间复盘"),
    ):
        launch = hub.get(key)
        if isinstance(launch, dict) and not bool(launch.get("ok")):
            err = str(launch.get("error") or "unknown")
            alerts.append(("error", f"{label}最近一次启动失败：{err}"))
    return alerts


def _get_windows_scheduled_task_state(task_name: str) -> str:
    name = str(task_name or "").strip()
    if not name:
        return "missing"
    try:
        cp = subprocess.run(
            [
                "schtasks",
                "/Query",
                "/TN",
                name,
                "/FO",
                "LIST",
                "/V",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=8,
            cwd=str(_ROOT),
        )
    except Exception:
        return "unknown"
    if cp.returncode != 0:
        return "missing"
    raw = str(cp.stdout or "")
    for line in raw.splitlines():
        s = str(line or "").strip()
        if not s:
            continue
        if s.lower().startswith("status:"):
            return s.split(":", 1)[1].strip() or "unknown"
    return "unknown"


def _render_scheduler_health() -> None:
    data_sync_state = _get_windows_scheduled_task_state("Run24DataSync")
    hermes_state = _get_windows_scheduled_task_state("HermesMidnightReview")
    pipeline_state = _get_windows_scheduled_task_state("StrategyChainDailyPipeline")
    state_map = {
        "missing": ("error", "未注册"),
        "unknown": ("warning", "未知"),
        "ready": ("success", "Ready"),
        "running": ("success", "Running"),
        "queued": ("warning", "Queued"),
        "disabled": ("error", "Disabled"),
    }

    def _emit(label: str, raw_state: str) -> None:
        key = str(raw_state or "unknown").strip().lower()
        level, show = state_map.get(key, ("warning", raw_state or "未知"))
        msg = f"计划任务 {label}: {show}"
        if level == "error":
            st.error(msg)
        elif level == "success":
            st.success(msg)
        else:
            st.warning(msg)

    _emit("Run24DataSync", data_sync_state)
    _emit("HermesMidnightReview", hermes_state)
    _emit("StrategyChainDailyPipeline", pipeline_state)


def _render_system_health_alerts(latest_data_sync: Any, latest_hermes_review: Any) -> None:
    alerts = _collect_system_health_alerts(latest_data_sync, latest_hermes_review)
    if not alerts:
        st.success("系统健康：RUN24 K线日更与 Hermes 0点复盘状态正常。")
        return
    for level, msg in alerts:
        if level == "error":
            st.error(msg)
        elif level == "warning":
            st.warning(msg)
        else:
            st.info(msg)


def _hub_caption_grid_daily(v: Any) -> None:
    """与 `scripts/run_daily_grid_labeling.py` 写入的 grid_daily/latest.json 对齐。"""
    if not isinstance(v, dict) or not v:
        st.caption(
            "网格化：尚无 `docs/baselines/grid_daily/latest.json`。"
            "需存在 baseline（默认 `docs/baselines/run24_baseline_latest.json`）；可点「网格化」或运行 "
            "`python scripts/run_daily_grid_labeling.py`。"
        )
        return
    ok = bool(v.get("ok"))
    date0 = str(v.get("date") or "—")
    bl = str(v.get("baseline_json") or "")
    rows = v.get("rows") if isinstance(v.get("rows"), list) else []
    n_bad = sum(
        1
        for r in rows
        if not (isinstance(r, dict) and r.get("signal_grid_ok") and r.get("exit_grid_ok"))
    )
    tag = "OK" if ok else "FAIL"
    st.caption(f"网格化：{tag} | 日期 {date0} | baseline `{bl}` | 币数 {len(rows)} | 未全绿 {n_bad}")


def _hub_caption_backrun_2y(v: Any) -> None:
    """与 `scripts/run_strategy_chain_4y.py` 写入的 outputs/2y_portfolio/latest.json 对齐。"""
    if not isinstance(v, dict) or not v:
        st.caption(
            "2年回跑：尚无 `outputs/2y_portfolio/latest.json`。"
            "可点「2年回跑」或运行 `python scripts/run_strategy_chain_4y.py ...`（与本按钮同参）。"
        )
        return
    gen = str(v.get("generated_at_utc") or "")[:19].replace("T", " ")
    w0 = str(v.get("window_start_utc") or "")[:10]
    w1 = str(v.get("window_end_utc") or "")[:10]
    metrics = v.get("metrics") if isinstance(v.get("metrics"), dict) else {}
    p = metrics.get("portfolio") if isinstance(metrics.get("portfolio"), dict) else {}
    trades = int(p.get("trades") or 0)
    pnl = p.get("total_pnl_usd")
    ret = p.get("total_return_pct")
    elapsed = v.get("elapsed_seconds")
    st.caption(
        f"2年回跑快照：UTC {gen} | 窗口 {w0}→{w1} | trades={trades} | "
        f"total_pnl={pnl} | return%={ret} | elapsed_s={elapsed}"
    )


def _hermes_today_executed_sl_tp_counts(state: DashboardState | None) -> tuple[int, int]:
    """与「交易链」Hermes 管理台顶栏一致：当日 execution_events 里已落地的止损/止盈动作次数。"""
    if not state or not getattr(state, "execution_events", None):
        return (0, 0)
    today0 = datetime.now(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    day_start = float(today0.timestamp())
    evs = list(state.execution_events)[-4000:]
    sl_act = 0
    tp_act = 0
    for ev in evs:
        if not isinstance(ev, dict):
            continue
        ts0 = _safe_float(ev.get("ts"), 0.0)
        e0 = str(ev.get("event") or "")
        rs = str(ev.get("reason") or "")
        if "src=hermes_stoploss" in rs:
            if e0 in {"TRAIL_UPDATE", "STOP_EXIT", "POSITION_CLOSED"} and ts0 >= day_start:
                sl_act += 1
        elif "src=hermes_takeprofit" in rs:
            if e0 in {"TP_EXIT", "POSITION_CLOSED"} and ts0 >= day_start:
                tp_act += 1
    return (sl_act, tp_act)


def _trade_close_ts_unix(t: Any) -> float:
    ca = _safe_float(getattr(t, "closed_at", 0.0), 0.0)
    if ca > 1_000_000_000_000:
        ca = ca / 1000.0
    return float(ca)


def _hermes_last_n_signal_type_attribution(state: DashboardState | None, n: int = 28) -> str:
    """最近 N 笔已平仓：按 signal_type 聚合计数与已实现盈亏，供 Hermes 贴 PnL 说话。"""
    trades = list((state.trades or []) if state else [])
    if not trades:
        return "RECENT_TRADES_BY_SIGNAL_TYPE n=0 (no closed trades in state)"
    n = max(3, min(int(n), 80))
    sorted_trades = sorted(trades, key=_trade_close_ts_unix, reverse=True)[:n]
    buckets: dict[str, list[float]] = {}
    for t in sorted_trades:
        stype = str(getattr(t, "signal_type", "") or "").strip() or "(empty_signal_type)"
        buckets.setdefault(stype, []).append(_safe_float(getattr(t, "pnl_usd", 0.0), 0.0))
    parts: list[str] = []
    for st in sorted(buckets.keys(), key=lambda k: (-len(buckets[k]), k)):
        pnls = buckets[st]
        parts.append(f"{st}:n={len(pnls)} sum={sum(pnls):+.2f}U")
        if len(parts) >= 14:
            break
    return f"RECENT_TRADES_BY_SIGNAL_TYPE last={len(sorted_trades)} " + "; ".join(parts)


def _hermes_today_closed_realized_drawdown_line(state: DashboardState | None) -> str:
    """本地日已平仓笔数的路径：累计已实现相对峰值的最大回落（非全账户权益回撤）。"""
    if not state:
        return "TODAY_CLOSED_REALIZED_PATH n=0 sum=0U max_drop_from_cum_peak=0U"
    today = datetime.now(LOCAL_TZ).strftime("%Y-%m-%d")
    rows: list[tuple[float, float]] = []
    for t in state.trades or []:
        ca = _trade_close_ts_unix(t)
        if ca <= 0:
            continue
        if _local_dt(ca).strftime("%Y-%m-%d") != today:
            continue
        rows.append((ca, _safe_float(getattr(t, "pnl_usd", 0.0), 0.0)))
    rows.sort(key=lambda x: x[0])
    if not rows:
        return "TODAY_CLOSED_REALIZED_PATH n=0 sum=0U max_drop_from_cum_peak=0U (no closes today)"
    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    for _, p in rows:
        cum += p
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)
    total = sum(p for _, p in rows)
    return (
        f"TODAY_CLOSED_REALIZED_PATH n={len(rows)} sum_pnl={total:+.2f}U "
        f"max_drop_from_cum_peak={max_dd:.2f}U (intraday_closed_only_not_account_equity)"
    )


def _hermes_cost_model_line(state: DashboardState | None, run_env: Any) -> str:
    fr = _safe_float(getattr(state, "fee_rate", 0.0), 0.0) if state else 0.0
    sl = _safe_float(getattr(state, "slippage", 0.0), 0.0) if state else 0.0
    if isinstance(run_env, dict) and run_env.get("fee_rate") is not None:
        try:
            fr = float(run_env.get("fee_rate") or fr)
        except Exception:
            pass
    return (
        f"COST_MODEL_SNAPSHOT fee_rate_per_side={fr:.6g} slippage_assumption={sl:.6g} "
        f"(from_state/run_env; offline replay may differ)"
    )


def _hermes_today_signals_exec_reject_line(state: DashboardState | None) -> str:
    if not state:
        return "TODAY_SIGNALS executed=0 rejected=0 cooldown=0"
    today = datetime.now(LOCAL_TZ).strftime("%Y-%m-%d")
    ex = rej = cd = 0
    for s in (state.signals or [])[-8000:]:
        ts = _safe_float(getattr(s, "timestamp", 0.0), 0.0)
        if ts <= 0:
            continue
        if _local_dt(ts).strftime("%Y-%m-%d") != today:
            continue
        a = str(getattr(s, "action", "") or "").lower()
        if a == "executed":
            ex += 1
        elif a == "rejected":
            rej += 1
        elif a == "cooldown":
            cd += 1
    return f"TODAY_SIGNALS executed={ex} rejected={rej} cooldown={cd} (local_day_tail8000)"


def _hermes_today_exec_events_top_line(state: DashboardState | None, *, top: int = 8) -> str:
    """当日 execution_events 事件名频次（尾部窗口），用于在线运维类闭环。"""
    if not state or not getattr(state, "execution_events", None):
        return "TODAY_EXEC_EVENTS_TOP (none)"
    today0 = datetime.now(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    day_start = float(today0.timestamp())
    c = Counter()
    for ev in list(state.execution_events)[-6000:]:
        if not isinstance(ev, dict):
            continue
        if _safe_float(ev.get("ts"), 0.0) < day_start:
            continue
        e = str(ev.get("event") or "").strip()
        if e:
            c[e] += 1
    if not c:
        return "TODAY_EXEC_EVENTS_TOP (no events today in tail6000)"
    parts = [f"{k}={v}" for k, v in c.most_common(max(1, int(top)))]
    return "TODAY_EXEC_EVENTS_TOP " + ",".join(parts)


def _hermes_balance_hint_line(state: DashboardState | None) -> str:
    if not state:
        return "BALANCE_HINT (no state)"
    b = getattr(state, "balance", None)
    if b is None:
        return "BALANCE_HINT (no balance)"
    tot = _safe_float(getattr(b, "total_balance", 0.0), 0.0)
    up = _safe_float(getattr(b, "unrealized_pnl", 0.0), 0.0)
    ini = _safe_float(getattr(b, "initial_balance", 0.0), 0.0)
    return f"BALANCE_HINT total≈{tot:.2f}U uPnL≈{up:.2f}U equity≈{tot + up:.2f}U initial≈{ini:.2f}U"


def _parse_hermes_chat_command(text: str) -> tuple[str, str] | None:
    t = (text or "").strip()
    if not t:
        return None

    def _norm(s: str) -> str:
        s1 = "".join(ch for ch in str(s).strip().lower() if not ch.isspace())
        for p in ("，", "。", "？", "！", ",", ".", "?", "!", "；", ";", "：", ":", "、", "（", "）", "(", ")", "【", "】", "[", "]", "{", "}"):
            s1 = s1.replace(p, "")
        return s1

    n = _norm(t)
    if n in {"紧急平仓", "panicexit", "panic_exit"}:
        return ("PANIC_EXIT", t)
    if n in {"监控", "监控模式", "eventmonitoring", "monitor", "monitormode"}:
        return ("EVENT_MONITORING", t)
    if n in {"恢复正常", "正常", "恢复", "normal", "resume"}:
        return ("NORMAL", t)
    if n in {"强制做多", "forcelong", "force_long"}:
        return ("FORCE_LONG", t)
    if n in {"强制做空", "forceshort", "force_short"}:
        return ("FORCE_SHORT", t)
    return None


def _hermes_chat_bubbles_body_html(chunks: list[tuple[str, str, str]]) -> str:
    """Hermes 气泡区 HTML（无外层滚动盒）；chunks 为 (时间, 角色名, 正文)。"""
    if not chunks:
        return ""
    jump = (
        "<div style='position:sticky;top:0;z-index:2;margin:-4px -4px 8px;padding:6px 8px 8px;"
        "background:linear-gradient(180deg,rgba(14,17,23,0.96) 70%,transparent);border-radius:6px 6px 0 0;'>"
        "<a href='#hermes-hub-composer-anchor' style='color:#b8a88c;font-size:0.82em;text-decoration:none;"
        "border-bottom:1px dashed rgba(197,160,89,0.35);'>↓ 跳到下方输入区</a></div>"
    )
    parts: list[str] = [jump]
    for ts, who, txt in chunks:
        is_user = who == "你"
        align = "flex-end" if is_user else "flex-start"
        bubble_bg = "rgba(197, 160, 89, 0.12)" if is_user else "rgba(255, 255, 255, 0.05)"
        border = "rgba(197, 160, 89, 0.32)" if is_user else "rgba(138, 133, 128, 0.22)"
        label_color = StarGold.GOLD if is_user else StarGold.MUTED
        who_esc = html.escape(who)
        ts_esc = html.escape(ts)
        body_esc = html.escape(txt)
        parts.append(
            "<div style='display:flex; flex-direction:column; align-items:"
            f"{align}; margin-bottom:14px;'>"
            "<div style='font-size:0.75em; color:"
            f"{StarGold.MUTED}; margin:0 4px 5px; max-width:min(92%, 640px); text-align:"
            f"{'right' if is_user else 'left'};'>"
            f"<span style='color:{label_color}; font-weight:600'>{who_esc}</span>"
            f"<span style='margin-left:8px; opacity:0.88'>{ts_esc}</span></div>"
            "<div style='max-width:min(92%, 640px); padding:10px 14px; border-radius:16px; border:1px solid "
            f"{border}; background:{bubble_bg}; color:{StarGold.TEXT}; line-height:1.5; font-size:0.95em; "
            "white-space:pre-wrap; word-break:break-word;'>"
            f"{body_esc}</div></div>"
        )
    return "".join(parts)


def _hermes_chat_transcript_html(chunks: list[tuple[str, str, str]], *, wrap_scroll: bool = True) -> str:
    """流式对话 HTML；wrap_scroll=False 时仅气泡（配合 st.container(height=…) 原生滚动）。"""
    body = _hermes_chat_bubbles_body_html(chunks)
    if not body:
        return ""
    if not wrap_scroll:
        return "<div style='padding:4px 2px 8px;'>" + body + "</div>"
    return (
        "<div class='hermes-chat-scroll hermes-strategy-hub-panel' style='"
        "max-height:min(520px,calc(100dvh - 300px));"
        "overflow-y:auto; overflow-x:hidden; padding:8px 4px 12px; border-radius:8px; "
        "border:1px solid rgba(138,133,128,0.14); background:rgba(0,0,0,0.12);'>"
        f"{body}</div>"
    )


def _hermes_strategy_hub_render_transcript(chunks: list[tuple[str, str, str]], *, viewport_px: int = 440) -> None:
    """策略链专用：优先用 Streamlit 固定高度容器滚动，避免整页找不到输入框。"""
    inner = _hermes_chat_transcript_html(chunks, wrap_scroll=False)
    try:
        with st.container(height=int(viewport_px)):
            st.markdown(inner, unsafe_allow_html=True)
    except Exception:
        st.markdown(_hermes_chat_transcript_html(chunks, wrap_scroll=True), unsafe_allow_html=True)


def _dashboard_hermes_llm_enabled() -> bool:
    """策略链 Hermes 是否调用 Claude（复盘 + 通用问答共用）。可用 V5_HERMES_DASHBOARD_LLM 或旧名 V5_HERMES_DASHBOARD_REVIEW_USE_LLM。"""
    v = str(
        os.environ.get("V5_HERMES_DASHBOARD_LLM")
        or os.environ.get("V5_HERMES_DASHBOARD_REVIEW_USE_LLM")
        or "1"
    ).strip().lower()
    return v not in {"0", "false", "no", "off", "n"}


def _persist_hermes_uploaded_images(files: Any, *, max_n: int = 6, max_bytes: int = 4 * 1024 * 1024) -> list[Path]:
    """将 Streamlit UploadedFile 落盘为临时图片，供多模态 API 读取。"""
    out: list[Path] = []
    if not files:
        return out
    seq: list[Any] = list(files) if isinstance(files, (list, tuple)) else [files]
    base = Path(tempfile.gettempdir()) / "hermes_hub_uploads"
    try:
        base.mkdir(parents=True, exist_ok=True)
    except Exception:
        return out
    allowed = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
    for uf in seq[: int(max_n)]:
        try:
            name = str(getattr(uf, "name", "") or "image.png")
            suf = Path(name).suffix.lower()
            if suf not in allowed:
                suf = ".png"
            try:
                sz = int(getattr(uf, "size", 0) or 0)
            except Exception:
                sz = 0
            if sz and sz > int(max_bytes):
                continue
            raw = uf.read()
            if len(raw) > int(max_bytes):
                continue
            p = base / f"{uuid.uuid4().hex}{suf}"
            p.write_bytes(raw)
            out.append(p)
        except Exception:
            continue
    return out


def _cleanup_hermes_temp_paths(paths: list[Path]) -> None:
    for p in paths or []:
        try:
            pp = Path(p)
            if pp.is_file():
                pp.unlink()
        except Exception:
            pass


def _hermes_llm_invoke(
    *,
    user_prompt: str,
    system_prompt: str,
    timeout_sec: int = 75,
    image_paths: list[Path] | None = None,
) -> str:
    """Claude：有本地图片路径则走多模态，否则纯文本。"""
    try:
        from engine.hermes_auditor import hermes_chat_completion, hermes_chat_completion_multimodal
    except Exception:
        try:
            st.session_state["hermes_last_llm_error"] = "import_error:engine.hermes_auditor"
        except Exception:
            pass
        return ""
    ok_paths = [Path(p) for p in (image_paths or []) if p and Path(p).is_file()]
    ok_paths = ok_paths[:6]
    try:
        if ok_paths:
            res = hermes_chat_completion_multimodal(
                user_prompt=user_prompt,
                image_paths=ok_paths,
                system_prompt=system_prompt,
                timeout_sec=int(timeout_sec),
            )
        else:
            res = hermes_chat_completion(
                user_prompt=user_prompt,
                system_prompt=system_prompt,
                timeout_sec=int(timeout_sec),
            )
    except Exception:
        try:
            st.session_state["hermes_last_llm_error"] = "invoke_exception"
        except Exception:
            pass
        return ""
    if not res.get("ok"):
        try:
            err = str(res.get("error") or "").strip()
            detail = str(res.get("http_detail") or "").strip()
            if detail and len(detail) > 900:
                detail = detail[:900].rstrip() + "…"
            model_used = str(res.get("model_used") or "").strip()
            backend = str(res.get("backend") or "").strip()
            bits = [b for b in [err, f"backend={backend}" if backend else "", f"model={model_used}" if model_used else "", detail] if b]
            st.session_state["hermes_last_llm_error"] = "\n".join(bits).strip()
        except Exception:
            pass
        return ""
    try:
        st.session_state["hermes_last_llm_error"] = ""
    except Exception:
        pass
    return str(res.get("content") or "").strip()


def _hermes_llm_review_narrative(
    *,
    user_msg: str,
    coin: str,
    fact_sheet: str,
    prior_transcript: str = "",
    timeout_sec: int = 75,
    image_paths: list[Path] | None = None,
) -> str:
    """调用 Claude 将事实表改写成口语化复盘；失败返回空串（由上层回退到事实表）。"""
    system = (
        "你是 Hermes，资深 USDT 永续交易助理。用户要做单币「当日/近期」复盘。\n"
        "下面的【事实表】全部来自本地成交与 Hermes 止盈止损审计日志，数字以事实表为准；不得编造，也不得假装见过链上/图表外信息。\n"
        "若提供了【最近多轮对话】，用户原话里若出现「刚才/上面/之前/你说过」等指代，要结合对话与事实表作答。\n"
        "若用户另附截图，请结合截图中与交易相关的可见信息（如图表、订单列表）做补充，不要编造截图里看不清的数字。\n"
        "若用户抱怨「天天亏」，先把问题拆到：信号/成本与滑点假设/杠杆与仓位相对 edge/行情 regime；你只能基于事实表做归类与下一步验证建议，不替策略改 alpha。\n"
        "输出：口语化、像当面聊；先结论再展开；不要机械复读表格字段；不要用 Markdown 一级标题；篇幅随问题伸缩。"
    )
    pt = str(prior_transcript or "").strip()
    head = (pt + "\n\n") if pt else ""
    user = (
        head
        + f"用户原话：{user_msg}\n复盘币种：{coin}\n\n{_hermes_strategy_hub_contract_one_line()}\n\n【事实表】\n{fact_sheet}"
    )
    return _hermes_llm_invoke(
        user_prompt=user,
        system_prompt=system,
        timeout_sec=int(timeout_sec),
        image_paths=image_paths,
    )


def _hermes_open_position_coins_for_audit_skim(state: DashboardState) -> list[str]:
    """交易所持仓 + agent 标记持仓，用于自动审计条数速览（去重、上限）。"""
    coins: set[str] = set()
    for sym, p in (state.exchange_positions or {}).items():
        try:
            qty = float(getattr(p, "quantity", 0.0) or 0.0)
        except Exception:
            qty = 0.0
        if abs(qty) <= 1e-12:
            continue
        s = str(sym or "").upper().replace("USDT", "").strip()
        if s:
            coins.add(s)
    for sym, snap in (state.agents or {}).items():
        try:
            if not bool(getattr(snap, "position_open", False)):
                continue
        except Exception:
            continue
        s = str(sym or "").upper().replace("USDT", "").strip()
        if s:
            coins.add(s)
    return sorted(coins)[:12]


def _hermes_audit_today_skim_autoline(state: DashboardState) -> str:
    """自动：持仓币种在当日 entry/sl/tp 审计 jsonl 中的条数（尾读，供通用 Hermes 先事实后观点）。"""
    v = str(os.environ.get("V5_HERMES_CONTEXT_AUDIT_SKIM", "1") or "1").strip().lower()
    if v in {"0", "false", "no", "off"}:
        return ""
    coins = _hermes_open_position_coins_for_audit_skim(state)
    if not coins:
        return "HERMES_AUDIT_TODAY_SKIM positions=empty"
    today0 = datetime.now(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    day_start = float(today0.timestamp())
    entry_path = STATE_DIR / "hermes_audit" / "entry_audit.jsonl"
    sl_path = STATE_DIR / "hermes_audit" / "stoploss_audit.jsonl"
    tp_path = STATE_DIR / "hermes_audit" / "takeprofit_audit.jsonl"
    ent = _read_jsonl_tail(entry_path, limit=2200) if entry_path.exists() else []
    sl_items = _read_jsonl_tail(sl_path, limit=2200) if sl_path.exists() else []
    tp_items = _read_jsonl_tail(tp_path, limit=2200) if tp_path.exists() else []

    def _n_today(items: list[dict[str, Any]], coin_u: str) -> int:
        n = 0
        for it in items:
            if not isinstance(it, dict):
                continue
            if str(it.get("coin") or "").upper().strip() != coin_u:
                continue
            if _safe_float(it.get("ts"), 0.0) < day_start:
                continue
            n += 1
        return n

    parts: list[str] = []
    for c in coins:
        cu = str(c).upper().strip()
        e = _n_today(ent, cu)
        s = _n_today(sl_items, cu)
        t = _n_today(tp_items, cu)
        if e + s + t > 0:
            parts.append(f"{cu}:E{e}S{s}T{t}")
    if not parts:
        return "HERMES_AUDIT_TODAY_SKIM " + ",".join(coins) + " E0S0T0 (当日审计条数为0或未写入)"
    return "HERMES_AUDIT_TODAY_SKIM " + " ".join(parts) + " (E=开仓 S=止损 T=止盈 当日jsonl条数)"


def _hermes_strategy_hub_contract_one_line() -> str:
    """策略链页与 Hermes 对话共享的「分工契约」，注入 LLM 上下文避免口径漂移。"""
    return (
        "STRATEGY_HUB_CONTRACT: "
        "闭环=输入质量(上下文事实)驱动输出可核对,不靠堆模型参数; "
        "建议权=Hermes只输出若…则…与定位,执行权=事件按钮/引擎; "
        "建议自动生效须影子回放+限额+人工确认防与主策略打架; "
        "离线=粗粒度有/无Hermes审计或建议强度对照尾部/退出质量; "
        "在线=度量执行事件/拒单/延迟/断线先把非交易性亏损压下去; "
        "持续亏损优先查信号过拟合/成本/杠杆与edge/行情regime,Hermes协助归类不替alpha; "
        "对齐口径=V5_HERMES_*为审计开关非当日执行笔数、TODAY_HERMES_EXECUTED=当日Hermes落地事件计数、断线同步=补记账; "
        "统计优势=须对齐回放/两年回测/baseline验证; "
        "减少误操作=高后果事件须理解后再点."
    )


def _hermes_hub_context_lines(state: DashboardState, run_env: Any) -> str:
    """给通用对话 LLM 的短上下文（不含密钥）。"""
    lines: list[str] = []
    lines.append(f"DASH_HERMES_STATE={str(st.session_state.get('v8_hermes_state') or 'SAFE')}")
    try:
        ev = getattr(state, "event_state", None)
        if ev is not None:
            lines.append(
                "EVENT "
                f"mode={getattr(ev, 'mode', '')} status={getattr(ev, 'status', '')} "
                f"exec_mode={getattr(ev, 'execution_mode', '')} "
                f"msg={str(getattr(ev, 'message', '') or '')[:160]}"
            )
    except Exception:
        pass
    if isinstance(run_env, dict):
        for k in ("runtime_version", "catalog_id", "param_hash", "margin_mode"):
            v = run_env.get(k)
            if v:
                lines.append(f"{k}={str(v)[:200]}")
        for hk in (
            "V5_HERMES_STOPLOSS_ENABLE",
            "V5_HERMES_TAKEPROFIT_ENABLE",
            "V5_HERMES_TP_MIN_BEST_ROI_PCT",
            "V5_HERMES_STOPLOSS_USE_LLM",
            "V5_HERMES_TAKEPROFIT_USE_LLM",
        ):
            v2 = run_env.get(hk)
            if v2 is None or not str(v2).strip():
                v2 = os.environ.get(hk)
            if v2 is not None and str(v2).strip():
                lines.append(f"{hk}={str(v2).strip()[:80]}")
    sl_n, tp_n = _hermes_today_executed_sl_tp_counts(state)
    lines.append(
        f"TODAY_HERMES_EXECUTED sl_actions={sl_n} (src=hermes_stoploss, TRAIL_UPDATE/STOP_EXIT/POSITION_CLOSED) "
        f"tp_actions={tp_n} (src=hermes_takeprofit, TP_EXIT/POSITION_CLOSED) (local_day)"
    )
    pos_bits: list[str] = []
    for sym, p in (state.exchange_positions or {}).items():
        try:
            qty = float(getattr(p, "quantity", 0.0) or 0.0)
        except Exception:
            qty = 0.0
        if abs(qty) <= 1e-12:
            continue
        coin = str(sym or "").replace("USDT", "").upper()
        upnl = float(_safe_float(getattr(p, "unrealized_pnl", 0.0), 0.0))
        pos_bits.append(f"{coin} qty={qty:.4g} uPnL≈{upnl:.2f}U")
    lines.append("POSITIONS " + ("; ".join(pos_bits[:14]) if pos_bits else "empty"))
    lines.append(f"execution_events_count={len(state.execution_events or [])}")
    lines.append(f"dry_run={bool(getattr(state, 'dry_run', True))}")
    lines.append(_hermes_balance_hint_line(state))
    lines.append(_hermes_cost_model_line(state, run_env))
    lines.append(_hermes_last_n_signal_type_attribution(state, n=28))
    lines.append(_hermes_today_closed_realized_drawdown_line(state))
    lines.append(_hermes_today_signals_exec_reject_line(state))
    lines.append(_hermes_today_exec_events_top_line(state, top=8))
    lines.append(_hermes_strategy_hub_contract_one_line())
    _skim = _hermes_audit_today_skim_autoline(state)
    if _skim:
        lines.append(_skim)
    if str(os.environ.get("V5_HERMES_CONTEXT_SHOW_STATE_DIR", "") or "").strip().lower() in {"1", "true", "yes", "on"}:
        sd = str(STATE_DIR)
        lines.append("STATE_DIR=" + (sd if len(sd) <= 200 else sd[:197] + "…"))
    return "\n".join(lines)


def _hermes_hub_prior_conversation_block(history: list[dict[str, Any]] | None, *, max_turns: int = 22, max_chars: int = 14_000) -> str:
    """从策略链 jsonl 历史截取最近若干轮对话，供模型承接指代与话题（旧→新，超长时保留更近的尾部）。"""
    if not history:
        return ""
    try:
        mt = int(max_turns)
    except Exception:
        mt = 22
    mt = max(4, min(mt, 80))
    try:
        mc = int(max_chars)
    except Exception:
        mc = 14_000
    mc = max(2000, min(mc, 60_000))
    chunk = list(history)[-mt:]
    lines_rev: list[str] = []
    total = 0
    for m in reversed(chunk):
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or m.get("from") or "assistant")
        who = "用户" if role in {"user", "human"} else "Hermes"
        raw = str(m.get("text") or m.get("content") or "").strip()
        if not raw:
            continue
        if len(raw) > 1600:
            raw = raw[:1597].rstrip() + "…"
        line = f"{who}: {raw}"
        if total + len(line) + 1 > mc:
            break
        lines_rev.append(line)
        total += len(line) + 1
    if not lines_rev:
        return ""
    lines_rev.reverse()
    return "【最近多轮对话（按时间顺序；用于理解「刚才/上面/之前」等指代）】\n" + "\n".join(lines_rev)


def _hermes_hub_prior_for_llm(history: list[dict[str, Any]] | None) -> str:
    """读取 V5_HERMES_CHAT_MEMORY_* 并生成通用 Hermes / 复盘共用的多轮摘要块。"""
    try:
        mem_n = int(str(os.environ.get("V5_HERMES_CHAT_MEMORY_TURNS", "") or "22").strip() or "22")
    except Exception:
        mem_n = 22
    try:
        mem_c = int(str(os.environ.get("V5_HERMES_CHAT_MEMORY_CHARS", "") or "14000").strip() or "14000")
    except Exception:
        mem_c = 14_000
    return _hermes_hub_prior_conversation_block(
        history,
        max_turns=max(4, min(mem_n, 80)),
        max_chars=max(2000, min(mem_c, 60_000)),
    )


def _hermes_fallback_without_llm(user_msg: str, cmd_help: str) -> str:
    return (
        "大模型未启用或调用失败。你可：① 配好 `BAI_API_KEY` 并保持 `V5_HERMES_DASHBOARD_LLM=1`；"
        f"② 用事件指令：{cmd_help}；③ 发「复盘 币种」；④ 右侧「策略任务」跑脚本。\n"
        f"原话摘要：{user_msg[:200]}"
    )


def _hermes_llm_general_reply(
    *,
    user_msg: str,
    context_text: str,
    cmd_help: str,
    prior_transcript: str = "",
    timeout_sec: int = 60,
    image_paths: list[Path] | None = None,
) -> str:
    system = (
        "你是 Hermes：实盘 USDT 永续中台助理。目标：**直接帮用户解决问题**，自由组织语言，不要套固定模板。\n"
        "你会收到【运行上下文】与可选的【最近多轮对话】。若上下文含「HERMES_AUDIT_TODAY_SKIM」，E/S/T 为当日开仓/止损/止盈审计 jsonl 条数（仅所列持仓币），请用数字作答并与「开仓审计无记录」区分；"
        "若用户用「刚才/上面/之前/你说过」等指代，**必须**结合最近对话与事实上下文作答，不要假装没上文；若仍缺关键信息，**最多用一句**向用户澄清。\n"
        "先用一两句话正面回答用户问题（若上下文里有 TODAY_HERMES_EXECUTED、持仓、EVENT、"
        "RECENT_TRADES_BY_SIGNAL_TYPE、TODAY_CLOSED_REALIZED_PATH、费率/滑点假设、当日信号拒单计数、执行事件频次等，要引用数字，不要改口径）。\n"
        "你的边界：**建议权**（若…则…、风险与验证路径）在对话内；**执行权**在事件按钮与引擎；不要暗示你已代用户下单或改参数。\n"
        "若用户要把「建议」变成系统自动动作：必须说明需要影子回放、限额与人工确认，否则会与主策略冲突。\n"
        "再按需补充：可执行下一步、风险点、需要用户补充的一条信息（最多一个问句）。\n"
        "禁止：空泛鸡汤、「记录任务/已登记」式敷衍、编造上下文没有的数据、假装已下单。\n"
        "篇幅随问题伸缩：简单计数/是否类问题短答即可；复杂诊断再展开。简体中文。"
    )
    pt = str(prior_transcript or "").strip()
    mid = ""
    if pt:
        mid = "\n\n" + pt + "\n"
    user = (
        "【运行上下文】\n"
        + str(context_text or "").strip()
        + mid
        + "\n【用户问题】\n"
        + str(user_msg or "").strip()
        + "\n\n【事件指令关键词参考】\n"
        + cmd_help
    )
    return _hermes_llm_invoke(
        user_prompt=user,
        system_prompt=system,
        timeout_sec=int(timeout_sec),
        image_paths=image_paths,
    )


def _text_has_review_intent(t: str) -> bool:
    """识别「复盘」意图（兼容全角/兼容字形）。"""
    s = str(t or "")
    if "复盘" in s or "復盤" in s:
        return True
    try:
        n = unicodedata.normalize("NFKC", s)
        return "复盘" in n
    except Exception:
        return False


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        if v is None:
            return float(default)
        return float(v)
    except Exception:
        return float(default)


def _safe_int(v: Any, default: int = 0) -> int:
    try:
        if v is None:
            return int(default)
        return int(v)
    except Exception:
        return int(default)


def _price_gain_to_roi_pct(price_gain_pct: Any, leverage: Any) -> float:
    pg = _safe_float(price_gain_pct, 0.0)
    lev = _safe_float(leverage, 0.0)
    if lev <= 0:
        lev = 1.0
    return pg * lev


def _load_strategy_cfg_rows(
    *,
    symbols: list[str],
    cfg_dir: Path,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    rows_cfg: list[dict[str, Any]] = []
    cfg_by_sym: dict[str, dict[str, Any]] = {}
    for sym in symbols:
        coin = sym.replace("USDT", "").lower()
        cfg_path = cfg_dir / f"{coin}02_golden.json"
        cfg = _read_json_file(cfg_path) if cfg_path.exists() else None
        if not isinstance(cfg, dict):
            rows_cfg.append({"symbol": sym.replace("USDT", ""), "config": str(cfg_path), "status": "missing"})
            continue
        cfg_by_sym[sym] = cfg
        exit_rules = cfg.get("exit_rules") if isinstance(cfg.get("exit_rules"), dict) else {}
        pp = exit_rules.get("profit_protect") if isinstance(exit_rules.get("profit_protect"), dict) else {}
        sig = cfg.get("signal") if isinstance(cfg.get("signal"), dict) else {}
        rows_cfg.append(
            {
                "symbol": sym.replace("USDT", ""),
                "strategy_id": cfg.get("strategy_id"),
                "ver": cfg.get("version"),
                "pp_mode": pp.get("mode") if isinstance(pp, dict) else "",
                "pp_iso": pp.get("iso_gain_pct") if isinstance(pp, dict) else None,
                "pp_start": pp.get("start_lock_gain_pct") if isinstance(pp, dict) else None,
                "pp_step_gain": pp.get("step_gain_pct") if isinstance(pp, dict) else None,
                "pp_step_lock": pp.get("step_lock_pct") if isinstance(pp, dict) else None,
                "pp_timeout_hold": pp.get("timeout_hold_bars") if isinstance(pp, dict) else None,
                "pp_timeout_step_gain": pp.get("timeout_step_gain_pct") if isinstance(pp, dict) else None,
                "pp_deadzone_shrink_h": pp.get("deadzone_shrink_per_hour_pct") if isinstance(pp, dict) else None,
                "omega_range": sig.get("omega_range") if isinstance(sig, dict) else None,
                "vol_max": sig.get("volume_ratio_max") if isinstance(sig, dict) else None,
                "edge": sig.get("edge_threshold") if isinstance(sig, dict) else None,
                "atr": exit_rules.get("atr_sl_multiplier") if isinstance(exit_rules, dict) else None,
                "trail": exit_rules.get("trailing_step") if isinstance(exit_rules, dict) else None,
                "max_hold": exit_rules.get("max_hold_bars") if isinstance(exit_rules, dict) else None,
                "config": str(cfg_path),
            }
        )
    return rows_cfg, cfg_by_sym


def _list_latest_output_dirs(base: Path, *, prefix: str, limit: int = 6) -> list[Path]:
    if not base.is_dir():
        return []
    items: list[Path] = []
    try:
        for p in base.iterdir():
            if not p.is_dir():
                continue
            if not p.name.startswith(prefix):
                continue
            items.append(p)
    except Exception:
        return []
    items.sort(key=lambda x: x.stat().st_mtime if x.exists() else 0.0, reverse=True)
    return items[: max(0, int(limit))]


def _ui_trade_symbols(*, include_btc: bool = True) -> list[str]:
    run_env_path = STATE_DIR / "run_env.json"
    run_env = _read_json_file(run_env_path) if run_env_path.exists() else None
    run_syms: list[str] = []
    if run_env and isinstance(run_env.get("symbols"), list) and run_env.get("symbols"):
        run_syms = [str(s).upper().strip() for s in (run_env.get("symbols") or []) if s]

    allow_path = STATE_DIR / "open_allow_symbols.json"
    allow_obj = _read_json_file(allow_path) if allow_path.exists() else None
    allow_syms: list[str] = []
    source = ""
    if allow_obj and isinstance(allow_obj.get("symbols"), list) and allow_obj.get("symbols"):
        allow_syms = [str(s).upper().strip() for s in (allow_obj.get("symbols") or []) if s]

    env_syms = str(os.environ.get("V5_ACTIVE_SYMBOLS", "") or "").strip()
    env_list: list[str] = []
    if env_syms:
        env_list = [s.strip().upper() for s in env_syms.replace(",", " ").split() if s.strip()]

    base_syms: list[str] = []
    if run_syms:
        base_syms = run_syms
        source = "run_env.json"
    elif env_list:
        base_syms = env_list
        source = "V5_ACTIVE_SYMBOLS"
    elif allow_syms:
        base_syms = allow_syms
        source = "open_allow_symbols.json"

    base_syms = [s for s in base_syms if s and s.endswith("USDT")]
    allow_set = {s for s in allow_syms if s and s.endswith("USDT")}
    if base_syms and allow_set:
        syms = [s for s in base_syms if s in allow_set]
        if source:
            source = source + "∩open_allow"
    else:
        syms = base_syms

    if include_btc and "BTCUSDT" not in syms:
        syms = ["BTCUSDT"] + syms
    if not syms:
        syms = list(DEFAULT_SYMBOLS)
        source = "DEFAULT_SYMBOLS"
    try:
        st.session_state["ui_symbols_source"] = source
        st.session_state["ui_symbols_count"] = int(len(syms))
        st.session_state["ui_symbols_run_count"] = int(len([s for s in run_syms if s and s.endswith("USDT")])) if run_syms else 0
        st.session_state["ui_symbols_allow_count"] = int(len(allow_set)) if allow_set else 0
        st.session_state["ui_symbols_allow_extra_count"] = int(len(allow_set - set([s for s in run_syms if s and s.endswith('USDT')])) if (run_syms and allow_set) else 0)
    except Exception:
        pass
    return syms


def _ui_monitor_symbols(state: DashboardState | None) -> list[str]:
    run_env_path = STATE_DIR / "run_env.json"
    run_env = _read_json_file(run_env_path) if run_env_path.exists() else None
    syms: list[str] = []
    if run_env and isinstance(run_env.get("symbols"), list) and run_env.get("symbols"):
        syms = [str(s).upper().strip() for s in (run_env.get("symbols") or []) if s]
    if (not syms) and state and isinstance(getattr(state, "agents", None), dict) and state.agents:
        syms = [str(s).upper().strip() for s in state.agents.keys() if s]
    syms = [s for s in syms if s and s.endswith("USDT")]
    seen: set[str] = set()
    out: list[str] = []
    for s in syms:
        if s in seen:
            continue
        seen.add(s)
        out.append(s)
    return out


def _read_text_tail(p: Path, *, tail_bytes: int = 120_000) -> str:
    try:
        with open(p, "rb") as fb:
            fb.seek(0, os.SEEK_END)
            size = fb.tell()
            start = max(0, size - int(tail_bytes))
            fb.seek(start, os.SEEK_SET)
            raw = fb.read()
        return raw.decode("utf-8", errors="ignore")
    except Exception:
        try:
            return p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            return ""


def _pnl_class(pnl: float) -> str:
    if pnl > 0:
        return "positive"
    elif pnl < 0:
        return "negative"
    return ""


def _request_event_mode(mode: str, current: EventState | None, reason: str) -> EventState:
    next_state = EventState(
        mode=mode,
        execution_mode=(current.execution_mode if current else "manual"),
        requested_by="dashboard",
        reason=reason.strip(),
        updated_at=time.time(),
        last_applied_at=(current.last_applied_at if current else 0.0),
        status="requested",
        message=(current.message if current else ""),
    )
    try:
        write_event_state(next_state)
        return next_state
    except Exception as e:
        st.error(f"写入事件状态失败（无法下发紧急指令）：{e}")
        return current or next_state


def _set_event_execution_mode(current: EventState | None, execution_mode: str) -> EventState:
    next_state = EventState(
        mode=(current.mode if current else "NORMAL"),
        execution_mode=execution_mode,
        requested_by=(current.requested_by if current else "dashboard"),
        reason=(current.reason if current else ""),
        bias=(current.bias if current else "WAIT"),
        confidence=(current.confidence if current else 0.0),
        bias_reason=(current.bias_reason if current else ""),
        ready_to_execute=(current.ready_to_execute if current else False),
        candidate_symbols=(list(current.candidate_symbols) if current else []),
        execute_hint=(current.execute_hint if current else ""),
        updated_at=time.time(),
        last_applied_at=(current.last_applied_at if current else 0.0),
        status=(current.status if current else "idle"),
        message=(current.message if current else ""),
    )
    try:
        write_event_state(next_state)
        return next_state
    except Exception as e:
        st.error(f"写入事件状态失败：{e}")
        return current or next_state


def _pnl_sign(pnl: float) -> str:
    if pnl > 0:
        return f"+${pnl:,.2f}"
    elif pnl < 0:
        return f"-${abs(pnl):,.2f}"
    return "$0.00"


def _trade_fee_usd(t: Any) -> float:
    try:
        return float(getattr(t, "fee_usd", 0.0) or 0.0)
    except Exception:
        return 0.0


def _trade_pnl_net(t: Any) -> float:
    try:
        pnl0 = float(getattr(t, "pnl_usd", 0.0) or 0.0)
    except Exception:
        pnl0 = 0.0
    return pnl0 - _trade_fee_usd(t)


def _is_hist_or_sync_trade(t: Any) -> bool:
    """Bookkeeping rows that must not enter strategy PnL / 当日按币汇总."""
    try:
        st = str(getattr(t, "signal_type", "") or "").upper()
    except Exception:
        st = ""
    if "SYNC" in st or "HIST" in st:
        return True
    if bool(getattr(t, "invalid_for_parity", False)):
        return True
    reason = str(getattr(t, "exit_reason_cn", "") or "")
    if reason in {"断线同步", "交易所侧平仓同步", "历史补账"}:
        return True
    return False


def _equity_day_deltas() -> tuple[float | None, float | None]:
    """Return (wallet_delta, equity_delta) since local midnight from equity_snapshots.jsonl."""
    w = _equity_day_window()
    if not w:
        return None, None
    return w.get("wallet_delta"), w.get("equity_delta")


def _equity_day_window() -> dict[str, float | None] | None:
    """Midnight→now equity snapshot window (Asia/Shanghai)."""
    try:
        snap_path = STATE_DIR / "equity_snapshots.jsonl"
        if not snap_path.exists():
            return None
        day_start = float(
            datetime.now(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        )
        rows = _read_jsonl_tail(snap_path, limit=8000, tail_bytes=4_000_000)
        first = None
        last = None
        for obj in rows:
            try:
                ts = float(obj.get("ts") or 0.0)
            except Exception:
                continue
            if ts < day_start:
                continue
            if first is None:
                first = obj
            last = obj
        if first is None or last is None:
            return None
        w0 = float(first.get("wallet") or 0.0)
        w1 = float(last.get("wallet") or 0.0)
        e0 = float(first.get("equity") or 0.0)
        e1 = float(last.get("equity") or 0.0)
        u0 = float(first.get("upnl") or 0.0)
        u1 = float(last.get("upnl") or 0.0)
        return {
            "wallet0": w0,
            "wallet1": w1,
            "equity0": e0,
            "equity1": e1,
            "upnl0": u0,
            "upnl1": u1,
            "wallet_delta": w1 - w0,
            "equity_delta": e1 - e0,
            "upnl_delta": u1 - u0,
            "first_ts": float(first.get("ts") or 0.0),
            "last_ts": float(last.get("ts") or 0.0),
        }
    except Exception:
        return None


def _baseline_looks_stale(initial: float, current_wallet: float, day_wallet0: float | None) -> bool:
    """Detect sticky initial_balance that no longer matches live wallet scale."""
    try:
        ini = float(initial or 0.0)
        cur = float(current_wallet or 0.0)
    except Exception:
        return True
    if ini <= 0 or cur <= 0:
        return True
    # Classic bug: initial frozen at old small account while wallet is ~3x+
    if cur >= ini * 1.8 or ini <= cur * 0.55:
        if day_wallet0 is not None and float(day_wallet0) > 0:
            # day-open wallet agrees with current scale → initial is the odd one
            if abs(float(day_wallet0) - cur) / max(cur, 1.0) < 0.35:
                return True
        elif cur >= ini * 2.0:
            return True
    return False


def _load_wallet_day_ledger() -> dict[str, Any] | None:
    """Load wallet-aligned day ledger written by heartbeat / reconcile_wallet_daily."""
    try:
        path = STATE_DIR / "wallet_day_ledger.json"
        obj = _read_json_file(path) if path.exists() else None
        if not isinstance(obj, dict):
            return None
        today = datetime.now(LOCAL_TZ).strftime("%Y-%m-%d")
        if str(obj.get("day") or "") != today:
            return None
        return obj
    except Exception:
        return None


def _wallet_today_pnl_from_ledger(ledger: dict[str, Any] | None) -> tuple[float | None, dict[str, Any]]:
    """Prefer Σ(income) for wallet-true day PnL; fall back to wallet snapshot delta."""
    meta: dict[str, Any] = {}
    if not isinstance(ledger, dict):
        return None, meta
    inc = ledger.get("exchange_income") if isinstance(ledger.get("exchange_income"), dict) else {}
    recon = ledger.get("recon") if isinstance(ledger.get("recon"), dict) else {}
    try:
        income_total = float(inc.get("total_income")) if inc.get("total_income") is not None else None
    except Exception:
        income_total = None
    try:
        wallet_delta = float(recon.get("wallet_delta")) if recon.get("wallet_delta") is not None else None
    except Exception:
        wallet_delta = None
    try:
        residual = (
            float(recon.get("residual_wallet_minus_income"))
            if recon.get("residual_wallet_minus_income") is not None
            else None
        )
    except Exception:
        residual = None
    meta = {
        "income_total": income_total,
        "wallet_delta": wallet_delta,
        "residual": residual,
        "aligned": bool(recon.get("aligned")),
        "realized": float(inc.get("realized_pnl") or 0.0) if inc else None,
        "commission": float(inc.get("commission") or 0.0) if inc else None,
        "funding": float(inc.get("funding") or 0.0) if inc else None,
        "transfer": float(inc.get("transfer") or 0.0) if inc else None,
        "by_symbol_pnl": (inc.get("by_symbol_pnl") if isinstance(inc.get("by_symbol_pnl"), dict) else {}),
        "generated_at": ledger.get("generated_at"),
        "trade_match": ledger.get("trade_match") if isinstance(ledger.get("trade_match"), dict) else {},
    }
    # Banner KPI uses wallet snapshot delta (true day change). Σ income stays in meta for recon line.
    if wallet_delta is not None:
        return wallet_delta, meta
    if income_total is not None:
        return income_total, meta
    return None, meta


def _omega_gauge_html(omega: float) -> str:
    try:
        omega0 = float(omega)
    except Exception:
        omega0 = float("nan")
    if not math.isfinite(omega0):
        omega0 = 0.0
    pct = min(omega0 / 5.0 * 100, 100)
    if omega0 >= OMEGA_THRESHOLD:
        cls = "omega-trigger"
        color = "#ff00ff"  # Magenta
    elif omega0 >= 2.0:
        cls = "omega-warmup"
        color = "#3498db"  # Blue
    elif omega0 >= 1.0:
        cls = "omega-normal"
        color = "#f39c12"  # Orange
    else:
        cls = "omega-silent"
        color = "#8a8580"  # Gray
    return '<div class="omega-gauge"><div class="omega-gauge__fill ' + cls + '" style="width:' + str(int(pct)) + '%; background: linear-gradient(90deg, ' + color + ' 0%, ' + color + '80 100%); transition: width 0.5s ease;"></div></div>'

def _omega_signal_label(omega: float) -> tuple[str, str]:
    try:
        omega0 = float(omega)
    except Exception:
        omega0 = float("nan")
    if not math.isfinite(omega0):
        return "—", "#8a8580"
    if omega0 >= OMEGA_THRESHOLD:
        return "🔴 Ω触发", "#ff00ff"
    elif omega0 >= 2.0:
        return "🟡 Ω预热", "#3498db"
    elif omega0 >= 1.0:
        return "⚪ Ω正常", "#f39c12"
    else:
        return "— 静默", "#8a8580"

def _agent_status_class(snap: AgentSnapshot, *, view: str = "") -> tuple[str, str]:
    if snap.cooldown_active:
        return "status-cooldown", "冷静期"
    kind = str(view or "")
    if kind == "UNKNOWN":
        return "status-idle", "未知"
    if kind == "HISTORICAL":
        return "status-idle", "历史"
    if kind == "CURRENT" or (not kind and snap.position_open):
        return "status-active", "持仓中"
    if snap.ready:
        return "status-waiting", "待机"
    return "status-idle", "加载中"


# ---------------------------------------------------------------------------
# Render: Summary Banner
# ---------------------------------------------------------------------------
def render_summary(state: DashboardState) -> None:
    agents = list(state.agents.values())
    def _has_qty_or_order(t: Any) -> bool:
        try:
            oid = int(getattr(t, "order_id", 0) or 0)
        except Exception:
            oid = 0
        coid = str(getattr(t, "client_order_id", "") or "").strip()
        try:
            qty = float(getattr(t, "quantity", 0.0) or 0.0)
        except Exception:
            qty = 0.0
        if qty <= 0.0:
            try:
                qty = float(getattr(t, "open_fill_qty", 0.0) or 0.0)
            except Exception:
                qty = 0.0
        if qty <= 0.0:
            try:
                qty = float(getattr(t, "close_fill_qty", 0.0) or 0.0)
            except Exception:
                qty = 0.0
        if qty <= 0.0:
            return False
        if oid <= 0 and not coid:
            return False
        return True

    def _is_strategy_trade(t: Any) -> bool:
        if _is_hist_or_sync_trade(t):
            return False
        if not _has_qty_or_order(t):
            return False
        return True

    def _is_truth_trade(t: Any) -> bool:
        if not _has_qty_or_order(t):
            return False
        # Keep wallet-like economics, but drop pure sync bookkeeping pollution
        if _is_hist_or_sync_trade(t):
            return False
        return True

    truth_trades = [t for t in (state.trades or []) if _is_truth_trade(t)]
    strategy_trades = [t for t in (state.trades or []) if _is_strategy_trade(t)]
    wr_trades = [t for t in truth_trades if trade_pnl_known(t)]
    wr_strat = [t for t in strategy_trades if trade_pnl_known(t)]

    realized_pnl_gross = sum(float(getattr(t, "pnl_usd", 0.0) or 0.0) for t in truth_trades)
    realized_fee = sum(_trade_fee_usd(t) for t in truth_trades)
    realized_pnl = realized_pnl_gross - realized_fee
    open_count = 0
    try:
        for p in (state.exchange_positions or {}).values():
            try:
                if abs(float(getattr(p, "quantity", 0.0) or 0.0)) > 1e-12:
                    open_count += 1
            except Exception:
                continue
    except Exception:
        open_count = 0
    total_trades = len(truth_trades)
    strat_total_trades = len(strategy_trades)
    uptime = time.time() - state.system_start_time if state.system_start_time > 0 else 0
    uptime_str = f"{int(uptime // 3600)}h {int((uptime % 3600) // 60)}m"

    # Calculate today's data
    today = datetime.now(LOCAL_TZ).strftime("%Y-%m-%d")
    today_trades = [t for t in truth_trades if _local_dt(t.closed_at).strftime("%Y-%m-%d") == today]
    today_wr = [t for t in today_trades if trade_pnl_known(t)]
    today_pnl_gross = sum(float(getattr(t, "pnl_usd", 0.0) or 0.0) for t in today_trades)
    today_fee = sum(_trade_fee_usd(t) for t in today_trades)
    today_pnl_local = today_pnl_gross - today_fee
    today_fee_missing = bool(today_trades) and today_fee <= 1e-9
    wallet_ledger = _load_wallet_day_ledger()
    today_pnl_wallet, wallet_meta = _wallet_today_pnl_from_ledger(wallet_ledger)
    # Banner "今日盈亏(钱包)" = wallet0→wallet1 delta; Σ income is in the recon subtitle.
    today_pnl = float(today_pnl_wallet) if today_pnl_wallet is not None else float(today_pnl_local)
    today_wins = sum(1 for t in today_wr if _trade_pnl_net(t) > 0.0)
    today_win_rate = (today_wins / len(today_wr) * 100) if len(today_wr) > 0 else 0.0
    today_truth_n = len(today_trades)
    # 「真」= 钱包平仓（同一秒同一币合成一笔），不再丢掉历史补账。
    book_path = STATE_DIR / "exchange_trade_book.jsonl"
    book_rows = realized_rows_from_income_book(book_path)
    today_wallet_rows = wallet_realized_rows(wallet_ledger)
    if not today_wallet_rows:
        today_wallet_rows = realized_rows_from_income_book(book_path, today)
    today_wallet_stats = wallet_close_win_stats(today_wallet_rows)
    if int(today_wallet_stats.get("n") or 0) > 0:
        today_win_rate = float(today_wallet_stats.get("wr") or 0.0)
        today_truth_n = int(today_wallet_stats.get("n") or 0)
    life_wallet_stats = wallet_close_win_stats(book_rows)
    today_strat_trades = [t for t in strategy_trades if _local_dt(t.closed_at).strftime("%Y-%m-%d") == today]
    today_strat_wr = [t for t in today_strat_trades if trade_pnl_known(t)]
    today_strat_wins = sum(1 for t in today_strat_wr if _trade_pnl_net(t) > 0.0)
    today_strat_win_rate = (today_strat_wins / len(today_strat_wr) * 100) if len(today_strat_wr) > 0 else 0.0

    # Baselines
    initial_balance = float(state.balance.initial_balance or 0.0)
    try:
        from engine.live.perf_epoch import epoch_initial_balance, load_perf_epoch

        _ep_ini = epoch_initial_balance(load_perf_epoch(STATE_DIR))
        if _ep_ini > 0:
            initial_balance = _ep_ini
    except Exception:
        pass
    current_balance = float(state.balance.total_balance or 0.0)
    current_equity = current_balance + float(state.balance.unrealized_pnl or 0.0)
    day_win = _equity_day_window() or {}
    day_w0 = day_win.get("wallet0")
    day_e0 = day_win.get("equity0")
    _e_day = day_win.get("equity_delta")
    stale_init = _baseline_looks_stale(initial_balance, current_balance, day_w0 if isinstance(day_w0, (int, float)) else None)

    # 今日收益率：分子必须与「今日盈亏」同一口径；分母用今日开盘钱包/权益
    today_return_rate = 0.0
    today_ret_label = "今日收益率"
    day_den = None
    if isinstance(day_w0, (int, float)) and float(day_w0) > 0 and today_pnl_wallet is not None:
        day_den = float(day_w0)
        today_return_rate = (float(today_pnl) / day_den) * 100.0
        today_ret_label = "今日收益率(钱包)"
    elif isinstance(day_e0, (int, float)) and float(day_e0) > 0 and _e_day is not None:
        day_den = float(day_e0)
        today_return_rate = (float(_e_day) / day_den) * 100.0
        today_ret_label = "今日收益率(权益)"
    elif initial_balance > 0 and not stale_init:
        today_return_rate = (float(today_pnl) / initial_balance) * 100.0

    # 累计：业绩起点生效时只用该基准，不再回落到今晨快照。
    _epoch_active = False
    try:
        from engine.live.perf_epoch import epoch_since_ts, load_perf_epoch

        _epoch_active = epoch_since_ts(load_perf_epoch(STATE_DIR)) > 0 and initial_balance > 0
    except Exception:
        _epoch_active = False
    if (not _epoch_active) and stale_init and isinstance(day_e0, (int, float)) and float(day_e0) > 0:
        total_return_rate = ((current_equity - float(day_e0)) / float(day_e0)) * 100.0
        equity_pnl = current_equity - float(day_e0)
        cum_ret_label = "今晨以来收益率"
        cum_pnl_label = "今晨以来盈亏"
    elif initial_balance > 0:
        total_return_rate = ((current_equity - initial_balance) / initial_balance) * 100.0
        equity_pnl = current_equity - initial_balance
        cum_ret_label = "累计收益率"
        cum_pnl_label = "累计盈亏"
    else:
        total_return_rate = 0.0
        equity_pnl = realized_pnl
        cum_ret_label = "累计收益率"
        cum_pnl_label = "累计盈亏"

    wallet_pnl = (current_balance - initial_balance) if initial_balance > 0 else 0.0
    pnl_residual = wallet_pnl - realized_pnl

    # Win rates on net PnL when fees exist; UNKNOWN pnl is not a sample
    wins = sum(1 for t in wr_trades if _trade_pnl_net(t) > 0.0)
    win_rate = (wins / len(wr_trades) * 100) if wr_trades else 0.0
    if int(life_wallet_stats.get("n") or 0) > 0:
        win_rate = float(life_wallet_stats.get("wr") or 0.0)
        total_trades = int(life_wallet_stats.get("n") or 0)
    strat_wins = sum(1 for t in wr_strat if _trade_pnl_net(t) > 0.0)
    strat_win_rate = (strat_wins / len(wr_strat) * 100) if wr_strat else 0.0

    mode_label = "Demo" if state.dry_run else "Live"
    mode_color = StarGold.BLUE if state.dry_run else StarGold.RED

    if wallet_meta:
        local_txt = f"本地策略毛利: {_pnl_sign(today_pnl_local)}"
        if today_fee_missing:
            local_txt += "（fee未记账≠净利）"
        elif today_fee > 0:
            local_txt = f"本地策略净: {_pnl_sign(today_pnl_local)}（已扣fee {_pnl_sign(-today_fee)}）"
        bits = [
            f"钱包真账 Σincome: {_pnl_sign(wallet_meta.get('income_total'))}"
            if wallet_meta.get("income_total") is not None
            else "",
            f"已实现: {_pnl_sign(wallet_meta.get('realized'))}" if wallet_meta.get("realized") is not None else "",
            f"手续费: {_pnl_sign(wallet_meta.get('commission'))}" if wallet_meta.get("commission") is not None else "",
            f"资金费: {_pnl_sign(wallet_meta.get('funding'))}" if wallet_meta.get("funding") is not None else "",
            f"快照Δ钱包: {_pnl_sign(wallet_meta.get('wallet_delta'))}"
            if wallet_meta.get("wallet_delta") is not None
            else "",
            f"残差: {_pnl_sign(wallet_meta.get('residual'))}" if wallet_meta.get("residual") is not None else "",
            "对齐✓" if wallet_meta.get("aligned") else ("对齐中…" if wallet_meta.get("income_total") is not None else ""),
            local_txt,
            f"基准已校正(弃用initial={initial_balance:.0f})" if stale_init else "",
        ]
        recon_txt = " | ".join([b for b in bits if b])
    else:
        recon_txt = (
            f"交易净PnL(扣手续费): {_pnl_sign(realized_pnl)} | 手续费: {_pnl_sign(-realized_fee)} | 钱包差: {_pnl_sign(wallet_pnl)} | 残差(资金费等): {_pnl_sign(pnl_residual)}"
            if initial_balance > 0
            else ""
        )

    def _kpi_stat(val_html: str, label: str) -> str:
        return (
            f'<div class="summary-stat">'
            f'<div class="summary-stat__value">{val_html}</div>'
            f'<div class="summary-stat__label">{label}</div>'
            f"</div>"
        )

    today_label = "今日盈亏(钱包)" if today_pnl_wallet is not None else "今日盈亏"
    perf_html = (
        '<div class="kpi-card">'
        '<div class="kpi-card__head">'
        f'<span>⚡ 业绩总览'
        f'<span style="font-size:0.72em;color:{mode_color};border:1px solid {mode_color};'
        f'padding:1px 7px;border-radius:8px;margin-left:8px;vertical-align:middle">{mode_label}</span></span>'
        f'<span class="kpi-card__meta">策略 {strat_win_rate:.1f}%/{strat_total_trades} · '
        f'今日策略 {today_strat_win_rate:.1f}%/{len(today_strat_trades)} · Up {uptime_str}</span>'
        '</div>'
        + (f'<div class="kpi-card__note">{recon_txt}</div>' if recon_txt else '')
        + '<div class="kpi-card__grid cols-7">'
        + _kpi_stat(
            f'<span style="color:{StarGold.GREEN if total_return_rate >= 0 else StarGold.RED}">{total_return_rate:+.2f}%</span>',
            cum_ret_label,
        )
        + _kpi_stat(
            f'<span style="color:{StarGold.GREEN if today_return_rate >= 0 else StarGold.RED}">{today_return_rate:+.2f}%</span>',
            today_ret_label,
        )
        + _kpi_stat(
            f'<span style="color:{StarGold.GREEN if equity_pnl >= 0 else StarGold.RED}">{_pnl_sign(equity_pnl)}</span>',
            cum_pnl_label,
        )
        + _kpi_stat(
            f'<span style="color:{StarGold.GREEN if today_pnl >= 0 else StarGold.RED}">{_pnl_sign(today_pnl)}</span>',
            today_label,
        )
        + _kpi_stat(f"{open_count}", "当前持仓")
        + _kpi_stat(
            f'<span style="color:{StarGold.GREEN if win_rate >= 55 else StarGold.ORANGE}">{win_rate:.1f}%/{total_trades}</span>',
            "真实胜率/交易",
        )
        + _kpi_stat(
            f'<span style="color:{StarGold.GREEN if today_win_rate >= 55 else StarGold.ORANGE}">{today_win_rate:.1f}%/{today_truth_n}</span>',
            "今日胜率/交易(真)",
        )
        + "</div></div>"
    )
    st.markdown(perf_html, unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Render: Agent Cards (6 cards in 3x2 grid)
# ---------------------------------------------------------------------------
def render_agent_cards(
    state: DashboardState,
    symbols: list[str] | None = None,
    cols_per_row: int = 3,
    compact: bool = False,
) -> None:
    st.markdown('<div class="section-header">📡 交易状态</div>', unsafe_allow_html=True)

    # Display agents with attention-first ordering:
    # open positions first, then ready symbols, while preserving default symbol order.
    symbols = symbols or DEFAULT_SYMBOLS
    default_order = {symbol: idx for idx, symbol in enumerate(symbols)}
    agents: list[AgentSnapshot] = []
    for symbol in symbols:
        if symbol in (state.agents or {}):
            agents.append(state.agents[symbol])
        else:
            agents.append(AgentSnapshot(symbol=str(symbol)))
    agents.sort(
        key=lambda snap: (
            0 if snap.position_open else 1,
            0 if snap.ready else 1,
            default_order.get(snap.symbol, len(symbols)),
        )
    )

    if not agents:
        st.info("暂无交易状态数据，请检查后端是否运行。")
        return

    matrix_doc = _read_json_file(STATE_DIR / "relative_btc_matrix_1m_latest.json") or {}
    from dashboard.relative_btc_view import fresh_rows_by_symbol
    relative_by_symbol = fresh_rows_by_symbol(matrix_doc)
    book_status = str(getattr(state, "positions_book_status", "") or "")
    book_ts = float(getattr(state, "positions_book_ts", 0.0) or 0.0)
    now_ts = time.time()
    exch = getattr(state, "exchange_positions", {}) or {}
    
    # Display agents in a grid
    for row_start in range(0, len(agents), cols_per_row):
        cols = st.columns(cols_per_row)
        for i, col in enumerate(cols):
            idx = row_start + i
            if idx >= len(agents):
                break
            snap = agents[idx]
            with col:
                ep = exch.get(snap.symbol)
                try:
                    eqty = float(getattr(ep, "quantity", 0.0) or 0.0) if ep is not None else None
                except Exception:
                    eqty = 0.0 if ep is not None else None
                view, _label = agent_position_view(
                    position_open=bool(getattr(snap, "position_open", False)),
                    snap_ts=float(getattr(snap, "timestamp", 0.0) or 0.0),
                    now=now_ts,
                    exchange_qty=eqty,
                    book_status=book_status,
                    book_ts=book_ts,
                )
                pos0 = snap.v5_state.get("position") if isinstance(snap.v5_state, dict) else None
                pos = pos0 if isinstance(pos0, dict) else {}
                lev = _safe_float(pos.get("actual_leverage"), 0.0)
                if lev <= 0:
                    lev = _safe_float(getattr(snap, "leverage", 0), 0.0)
                roi = _price_gain_to_roi_pct(_safe_float(pos.get("current_gain_pct"), 0.0), lev) if lev > 0 else 0.0
                pin = bool(view == "CURRENT" and lev >= 60 and roi <= -30.0)
                if pin:
                    if st.button("平仓（置顶）", use_container_width=True, key=f"pin_exit_card_{snap.symbol}"):
                        _request_event_mode("PANIC_EXIT", state.event_state if state else None, f"pin_exit_{snap.symbol}")
                        st.rerun()
                _render_single_card(
                    snap,
                    compact=compact,
                    position_view=view,
                    book_ts=book_ts,
                    relative_btc=relative_by_symbol.get(str(snap.symbol or "").upper()),
                )


def render_agent_table_simple(state: DashboardState, symbols: list[str] | None = None) -> None:
    st.markdown('<div class="section-header">📡 交易状态</div>', unsafe_allow_html=True)

    symbols = symbols or DEFAULT_SYMBOLS
    book_status = str(getattr(state, "positions_book_status", "") or "")
    book_ts = float(getattr(state, "positions_book_ts", 0.0) or 0.0)
    now_ts = time.time()
    exch = getattr(state, "exchange_positions", {}) or {}
    rows = []
    for sym in symbols:
        snap = state.agents.get(sym)
        if not snap:
            continue
        ep = exch.get(sym)
        try:
            eqty = float(getattr(ep, "quantity", 0.0) or 0.0) if ep is not None else None
        except Exception:
            eqty = 0.0 if ep is not None else None
        view, _label = agent_position_view(
            position_open=bool(getattr(snap, "position_open", False)),
            snap_ts=float(getattr(snap, "timestamp", 0.0) or 0.0),
            now=now_ts,
            exchange_qty=eqty,
            book_status=book_status,
            book_ts=book_ts,
        )
        _, status_text = _agent_status_class(snap, view=view)
        pos = "—"
        pnl = 0.0
        if view == "CURRENT":
            side = "多" if str(snap.position_side or "").upper() in {"BUY", "LONG"} else "空"
            pos = f"{side}@{snap.position_entry:,.2f}"
            pnl = float(snap.position_pnl or 0.0)
        rows.append({
            "币种": sym.replace("USDT", ""),
            "状态": status_text,
            "价格": round(float(snap.price or 0.0), 2),
            "Ω": round(float(snap.omega or 0.0), 3),
            "持仓": pos,
            "PnL": round(pnl, 2),
            "连亏": int(snap.consecutive_sl or 0),
        })

    if not rows:
        st.info("暂无交易状态数据，请检查后端是否运行。")
        return

    if HAS_PANDAS:
        import pandas as pd
        df = pd.DataFrame(rows)
        st.dataframe(df, width="stretch", hide_index=True)
    else:
        st.json(rows)


def _render_single_card(
    snap: AgentSnapshot,
    compact: bool = False,
    *,
    position_view: str = "",
    book_ts: float = 0.0,
    relative_btc: dict[str, Any] | None = None,
) -> None:
    sym_color = SYMBOL_COLORS.get(snap.symbol, StarGold.GOLD)
    signal_label, signal_color = _omega_signal_label(snap.omega)
    pos0 = snap.v5_state.get("position") if isinstance(snap.v5_state, dict) else None
    pos = pos0 if isinstance(pos0, dict) else {}
    lev = _safe_float(pos.get("actual_leverage"), 0.0)
    if lev <= 0:
        lev = _safe_float(getattr(snap, "leverage", 0), 0.0)
    show_live = position_view == "CURRENT" or (not position_view and snap.position_open)
    roi = _price_gain_to_roi_pct(_safe_float(pos.get("current_gain_pct"), 0.0), lev) if (show_live and lev > 0) else 0.0
    loss_mag = max(0.0, -roi) if show_live else 0.0
    
    # Border style based on omega level
    if snap.omega >= OMEGA_THRESHOLD:
        border_style = "border: 2px solid #ff00ff; box-shadow: 0 0 12px rgba(255, 0, 255, 0.5);"
    elif snap.omega >= 2.0:
        border_style = "border: 1px solid #3498db;"
    else:
        border_style = ""

    bg_style = ""
    if show_live:
        if loss_mag >= 70.0:
            bg_style = "background: linear-gradient(135deg, rgba(207,102,121,0.22) 0%, rgba(11,14,17,0.0) 70%);"
        elif loss_mag >= 50.0:
            bg_style = "background: linear-gradient(135deg, rgba(207,102,121,0.16) 0%, rgba(11,14,17,0.0) 70%);"
        elif loss_mag >= 35.0:
            bg_style = "background: linear-gradient(135deg, rgba(207,102,121,0.10) 0%, rgba(11,14,17,0.0) 70%);"
        elif loss_mag >= 20.0:
            bg_style = "background: linear-gradient(135deg, rgba(197,160,89,0.10) 0%, rgba(11,14,17,0.0) 70%);"
        elif loss_mag >= 10.0:
            bg_style = "background: linear-gradient(135deg, rgba(251,191,36,0.08) 0%, rgba(11,14,17,0.0) 70%);"

    if show_live and loss_mag >= 49.0:
        border_style = "border: 1px solid #CF6679; box-shadow: 0 0 0 2px rgba(207, 102, 121, 0.20);"
    
    # Row 3: Position status
    snap_ts = float(getattr(snap, "timestamp", 0.0) or 0.0)
    src_ts = float(book_ts or 0.0) or snap_ts
    age_txt = ""
    if src_ts > 0:
        age_s = max(0, int(time.time() - src_ts))
        age_txt = f" · 快照{age_s}s前"
    if snap.cooldown_active:
        pos_label = "冷静期"
        pos_color = "#f39c12"
    elif position_view == "UNKNOWN":
        pos_label = "未知" + age_txt
        pos_color = "#f39c12"
    elif position_view == "HISTORICAL":
        pos_label = "历史" + age_txt
        pos_color = "#8a8580"
    elif show_live:
        is_long = str(snap.position_side or "").upper() in {"BUY", "LONG"}
        pos_label = ("多" if is_long else "空") + " @ " + str(round(snap.position_entry, 2)) + age_txt
        pos_color = "#2ecc71" if is_long else "#e74c3c"
    else:
        pos_label = "无持仓" + age_txt
        pos_color = "#8a8580"
    
    # PnL display
    pnl_display = ""
    if show_live and snap.position_pnl is not None:
        pnl_display = " ← → " + _pnl_sign(snap.position_pnl)

    relative_btc = relative_btc if isinstance(relative_btc, dict) else {}
    rel_values = relative_btc.get("relative_pp") or {}
    rel_15m = _safe_float(rel_values.get("15m"), float("nan"))
    selection = relative_btc.get("selection") or {}
    long_rank = selection.get("long_priority_rank")
    short_rank = selection.get("short_priority_rank")
    if math.isfinite(rel_15m):
        rs_color = StarGold.GREEN if rel_15m > 0 else StarGold.RED if rel_15m < 0 else StarGold.MUTED
        priority_text = f"L#{int(long_rank)}" if long_rank else (f"S#{int(short_rank)}" if short_rank else "观察")
        relative_label = f"BTC15 {rel_15m:+.2f}pp · {priority_text}"
    else:
        rs_color = StarGold.MUTED
        relative_label = "BTC15 --"
    rel_title = " | ".join(
        f"{name} {_safe_float(rel_values.get(name), float('nan')):+.2f}pp"
        if math.isfinite(_safe_float(rel_values.get(name), float("nan")))
        else f"{name} --"
        for name in ("1m", "3m", "15m", "1h", "4h")
    )
    
    # Create HTML content - 3 rows layout (slot padding = gap between row cards)
    html_content = '<div class="agent-card-slot"><div class="agent-card" style="' + border_style + bg_style + '">'
    
    # Row 1: Symbol + Signal
    coin0 = snap.symbol.replace("USDT", "").upper()
    grade = str(_COIN_GRADE_MAP.get(coin0, "") or "")
    sym_disp = (coin0 + "/USDT" + (f" · {grade}" if grade else ""))
    html_content += '<div class="agent-card__header">'
    html_content += '<span class="agent-card__symbol" style="color:' + sym_color + '">' + sym_disp + '</span>'
    html_content += '<span class="agent-card__signal" style="color:' + signal_color + ';">' + signal_label + '</span>'
    html_content += '</div>'
    
    # Row 2: Omega gauge + value
    html_content += '<div class="agent-card__omega">'
    html_content += '<span style="color:#8a8580; white-space:nowrap;">Ω</span>'
    html_content += _omega_gauge_html(snap.omega)
    html_content += '<span class="agent-card__omega-val">' + f"{_safe_float(snap.omega, 0.0):.2f}" + '</span>'
    html_content += '</div>'
    
    # Row 3: Position status
    _pnl_html = (
        f'<span>{pnl_display}</span>' if pnl_display else ""
    )
    html_content += (
        '<div class="agent-card__pos" style="color:' + pos_color + ';">'
        + pos_label + _pnl_html + '</div>'
    )

    if show_live:
        cap = 70.0
        p = min(cap, loss_mag)
        w = (p / cap * 100.0) if cap > 0 else 0.0
        if loss_mag < 10.0:
            life_color = "#03DAC6"
            stage_code = "SAFE"
            stage = "SAFE"
        elif loss_mag < 20.0:
            life_color = "#fbbf24"
            stage_code = "AUDIT_L1"
            stage = "AUDIT_L1"
        elif loss_mag < 35.0:
            life_color = "#C5A059"
            stage_code = "AUDIT_L2"
            stage = "AUDIT_L2"
        elif loss_mag < 50.0:
            life_color = "#CF6679"
            stage_code = "CRITICAL"
            stage = "CRITICAL"
        else:
            life_color = "#8A8580"
            stage_code = "MELTDOWN"
            stage = "MELTDOWN"
        tick_color = "#2a2a2a"
        tick_on = "#E1E1E1"
        t10 = tick_on if loss_mag >= 10.0 else tick_color
        t20 = tick_on if loss_mag >= 20.0 else tick_color
        t35 = tick_on if loss_mag >= 35.0 else tick_color
        t50 = tick_on if loss_mag >= 50.0 else tick_color
        t70 = tick_on if loss_mag >= 70.0 else tick_color
        mono = "font-family:'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, 'Liberation Mono', 'Courier New', monospace"

        html_content += "<div style='margin-top:2px; flex-shrink:0;'>"
        html_content += f"<div class='agent-card__hermes'>"
        html_content += (
            f"<span>Hermes {stage_code} | {roi:+.1f}%</span>"
            f"<span title='{html.escape(rel_title)}' style='color:{rs_color}'>"
            f"{html.escape(relative_label)}</span></div>"
        )
        html_content += "<div style='position:relative; height:4px; border-radius:2px; background: rgba(255,255,255,0.06); overflow:hidden; margin-top:3px;'>"
        html_content += f"<div style='height:100%; width:{w:.1f}%; background:{life_color};'></div>"
        html_content += f"<div style='position:absolute; top:0; left:{(10.0/70.0)*100.0:.2f}%; width:1px; height:4px; background:{t10};'></div>"
        html_content += f"<div style='position:absolute; top:0; left:{(20.0/70.0)*100.0:.2f}%; width:1px; height:4px; background:{t20};'></div>"
        html_content += f"<div style='position:absolute; top:0; left:{(35.0/70.0)*100.0:.2f}%; width:1px; height:4px; background:{t35};'></div>"
        html_content += f"<div style='position:absolute; top:0; left:{(50.0/70.0)*100.0:.2f}%; width:1px; height:4px; background:{t50};'></div>"
        html_content += f"<div style='position:absolute; top:0; left:99.2%; width:1px; height:4px; background:{t70};'></div>"
        html_content += "</div>"
        html_content += "</div>"
    else:
        cap = 70.0
        w = 0.0
        life_color = "rgba(255,255,255,0.06)"
        stage_code = "SAFE"
        tick_color = "#2a2a2a"
        mono = "font-family:'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, 'Liberation Mono', 'Courier New', monospace"
        html_content += "<div style='margin-top:2px; flex-shrink:0;'>"
        html_content += "<div class='agent-card__hermes'>"
        html_content += (
            f"<span>Hermes {stage_code} | {roi:+.1f}%</span>"
            f"<span title='{html.escape(rel_title)}' style='color:{rs_color}'>"
            f"{html.escape(relative_label)}</span></div>"
        )
        html_content += "<div style='position:relative; height:4px; border-radius:2px; background: rgba(255,255,255,0.06); overflow:hidden; margin-top:3px;'>"
        html_content += f"<div style='height:100%; width:{w:.1f}%; background:{life_color};'></div>"
        html_content += f"<div style='position:absolute; top:0; left:{(10.0/70.0)*100.0:.2f}%; width:1px; height:4px; background:{tick_color};'></div>"
        html_content += f"<div style='position:absolute; top:0; left:{(20.0/70.0)*100.0:.2f}%; width:1px; height:4px; background:{tick_color};'></div>"
        html_content += f"<div style='position:absolute; top:0; left:{(35.0/70.0)*100.0:.2f}%; width:1px; height:4px; background:{tick_color};'></div>"
        html_content += f"<div style='position:absolute; top:0; left:{(50.0/70.0)*100.0:.2f}%; width:1px; height:4px; background:{tick_color};'></div>"
        html_content += f"<div style='position:absolute; top:0; left:99.2%; width:1px; height:4px; background:{tick_color};'></div>"
        html_content += "</div>"
        html_content += "</div>"
    
    html_content += '</div></div>'
    
    st.markdown(html_content, unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Render: Omega Charts (Plotly)
# ---------------------------------------------------------------------------
def render_omega_charts(state: DashboardState, symbols: list[str] | None = None) -> None:
    if not HAS_PLOTLY:
        st.warning("Plotly not installed, cannot display charts")
        return

    st.markdown('<div class="section-header">🔬 Omega (Ω) 监控</div>', unsafe_allow_html=True)

    # Display agents in the correct order
    symbols = symbols or DEFAULT_SYMBOLS
    agents = []
    for symbol in symbols:
        if symbol in state.agents:
            agents.append(state.agents[symbol])
    
    if not agents:
        st.info("暂无交易状态数据，请检查后端是否运行。")
        return

    # Calculate rows and columns based on number of agents
    num_agents = len(agents)
    cols = 3
    rows = (num_agents + cols - 1) // cols

    fig = make_subplots(
        rows=rows, cols=cols,
        subplot_titles=[s.symbol.replace("USDT", "") for s in agents],
        vertical_spacing=0.12,
        horizontal_spacing=0.05
    )

    for i, agent in enumerate(agents):
        sym = agent.symbol
        row = i // cols + 1
        col_idx = i % cols + 1
        history = state.omega_history.get(sym, [])
        if history:
            times = [_local_dt(t[0]) for t in history]
            omegas = [t[1] for t in history]
        else:
            times = [datetime.now(LOCAL_TZ)]
            omegas = [0.0]

        color = SYMBOL_COLORS.get(sym, StarGold.GOLD)

        fig.add_trace(
            go.Scatter(
                x=times, y=omegas,
                mode="lines",
                line=dict(color=color, width=1.5),
                name=sym.replace("USDT", ""),
                showlegend=False
            ),
            row=row, col=col_idx
        )

        # Threshold line (Omega = 2.8) - 交易机会线
        fig.add_hline(
            y=OMEGA_THRESHOLD,
            line_dash="dash",
            line_color=StarGold.RED,
            opacity=0.8,
            row=row, col=col_idx
        )
        
        # Omega Low threshold (1.5) - 最低可交易线
        fig.add_hline(
            y=1.5,
            line_dash="dot",
            line_color=StarGold.ORANGE,
            opacity=0.5,
            row=row, col=col_idx
        )
        
        # Add annotation for the current Omega value
        if omegas and len(omegas) > 0:
            current_omega = omegas[-1]
            color_status = StarGold.GREEN if current_omega >= OMEGA_THRESHOLD else (StarGold.ORANGE if current_omega >= 1.5 else StarGold.RED)
            fig.add_annotation(
                x=times[-1],
                y=current_omega,
                text=f"Ω: {current_omega:.2f}",
                showarrow=True,
                arrowhead=1,
                arrowsize=1,
                arrowwidth=1,
                arrowcolor=color_status,
                font=dict(color=color_status, size=10),
                row=row,
                col=col_idx
            )

    fig.update_layout(
        height=250 * rows,
        paper_bgcolor=StarGold.BG,
        plot_bgcolor=StarGold.PLOT,
        font=dict(color=StarGold.TEXT, family="Courier New"),
        margin=dict(l=40, r=20, t=40, b=30),
        hovermode="x unified"
    )

    fig.update_xaxes(gridcolor="#1e1e1e", showticklabels=False)
    fig.update_yaxes(gridcolor="#1e1e1e")

    st.plotly_chart(fig, width="stretch")


def render_today_trade_pnl_charts(
    state: DashboardState,
    *,
    symbols: list[str] | None = None,
    open_only_current_positions: bool = False,
) -> None:
    if not HAS_PLOTLY:
        return
    section_title = "持仓币种收益K线" if open_only_current_positions else "当日开仓收益K线"
    st.markdown(f'<div class="section-header">📊 {section_title}</div>', unsafe_allow_html=True)

    now_ts = time.time()
    today0 = datetime.now(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    day_start = float(today0.timestamp())

    run_env_lev = 0.0
    try:
        run_env_path = STATE_DIR / "run_env.json"
        run_env = _read_json_file(run_env_path) if run_env_path.exists() else None
        if run_env and run_env.get("leverage") is not None:
            run_env_lev = float(run_env.get("leverage") or 0.0)
    except Exception:
        run_env_lev = 0.0
    if run_env_lev <= 0:
        run_env_lev = 1.0

    sym_filter: set[str] | None = None
    if symbols:
        sym_filter = {str(s).upper() for s in symbols if s}

    trade_cnt_today: dict[str, int] = {}
    seg_by_sym: dict[str, dict[str, Any]] = {}

    if not open_only_current_positions:
        for t in (state.trades or []):
            sym = str(getattr(t, "symbol", "") or "").upper()
            if not sym.endswith("USDT"):
                continue
            opened_at = float(getattr(t, "opened_at", 0.0) or 0.0)
            if opened_at <= 0 or opened_at < day_start:
                continue
            if sym_filter is not None and sym not in sym_filter:
                continue
            trade_cnt_today[sym] = int(trade_cnt_today.get(sym, 0) or 0) + 1

        for t in (state.trades or []):
            sym = str(getattr(t, "symbol", "") or "").upper()
            if not sym.endswith("USDT"):
                continue
            opened_at = float(getattr(t, "opened_at", 0.0) or 0.0)
            closed_at = float(getattr(t, "closed_at", 0.0) or 0.0)
            if opened_at <= 0 or closed_at <= 0:
                continue
            if opened_at < day_start:
                continue
            if sym_filter is not None and sym not in sym_filter:
                continue
            prev = seg_by_sym.get(sym)
            if prev is not None and float(prev.get("open_ts") or 0.0) >= opened_at:
                continue
            seg_by_sym[sym] = {
                "symbol": sym,
                "side": str(getattr(t, "side", "") or ""),
                "qty": float(getattr(t, "quantity", 0.0) or 0.0),
                "entry": float(getattr(t, "entry_price", 0.0) or 0.0),
                "open_ts": opened_at,
                "end_ts": closed_at,
            }

    for sym, p in (state.exchange_positions or {}).items():
        sym2 = str(sym or "").upper()
        if not sym2.endswith("USDT"):
            continue
        if sym_filter is not None and sym2 not in sym_filter:
            continue
        try:
            qty = float(getattr(p, "quantity", 0.0) or 0.0)
        except Exception:
            qty = 0.0
        if abs(qty) <= 1e-12:
            continue
        open_ts = _opened_at_ts(state, sym2, p)
        if open_only_current_positions:
            # Show all live exchange positions (not only those opened today).
            if open_ts <= 0:
                hist0 = state.price_history.get(sym2, []) if state else []
                for t0, p0 in hist0:
                    if float(p0 or 0.0) > 0 and float(t0 or 0.0) > 0:
                        open_ts = float(t0)
                        break
                if open_ts <= 0:
                    open_ts = max(day_start, now_ts - 6.0 * 3600.0)
        elif open_ts <= 0 or open_ts < day_start:
            continue
        prev = seg_by_sym.get(sym2)
        if prev is not None and float(prev.get("open_ts") or 0.0) >= open_ts:
            continue
        if sym2 not in trade_cnt_today:
            trade_cnt_today[sym2] = 1
        seg_by_sym[sym2] = {
            "symbol": sym2,
            "side": str(getattr(p, "side", "") or ""),
            "qty": float(getattr(p, "quantity", 0.0) or 0.0),
            "entry": float(getattr(p, "entry_price", 0.0) or 0.0),
            "open_ts": open_ts,
            "end_ts": now_ts,
            "lev": float(getattr(p, "leverage", 0.0) or 0.0),
        }

    segs = list(seg_by_sym.values())
    segs.sort(key=lambda x: float(x.get("open_ts") or 0.0), reverse=True)
    if not segs:
        st.info("当前暂无持仓币种" if open_only_current_positions else "今日暂无开仓中的币种")
        return

    cols = min(3, max(1, len(segs)))
    rows = (len(segs) + cols - 1) // cols
    titles_base = []
    for seg in segs:
        sym = str(seg.get("symbol") or "")
        coin0 = sym.replace("USDT", "").upper()
        titles_base.append(coin0)
    fig = make_subplots(
        rows=rows, cols=cols,
        subplot_titles=(titles_base + [""] * max(0, rows * cols - len(titles_base))),
        vertical_spacing=0.12,
        horizontal_spacing=0.05,
        specs=[[{"secondary_y": True} for _ in range(cols)] for _ in range(rows)],
    )

    bucket_sec = 180
    summary_rows: list[dict[str, Any]] = []
    def _fmt_trim(x: float, digits: int = 2) -> str:
        try:
            s = f"{float(x):,.{int(digits)}f}"
            if "." in s:
                s = s.rstrip("0").rstrip(".")
            return s
        except Exception:
            return "—"
    for i, seg in enumerate(segs):
        sym = str(seg.get("symbol") or "")
        open_ts = float(seg.get("open_ts") or 0.0)
        end_ts = float(seg.get("end_ts") or 0.0)
        if open_ts <= 0 or end_ts <= 0 or end_ts <= open_ts:
            continue
        history = state.price_history.get(sym, [])
        hist2 = [(float(t0), float(p0)) for (t0, p0) in history if float(p0 or 0.0) > 0 and open_ts <= float(t0 or 0.0) <= end_ts]
        # Adopted / overnight positions may open before local price_history window.
        if len(hist2) < 2 and open_only_current_positions:
            hist2 = [(float(t0), float(p0)) for (t0, p0) in history if float(p0 or 0.0) > 0 and float(t0 or 0.0) <= end_ts]
            if hist2:
                open_ts = float(hist2[0][0])
        if len(hist2) < 2:
            continue

        side = str(seg.get("side") or "").upper()
        qty0 = abs(float(seg.get("qty") or 0.0))
        entry0 = float(seg.get("entry") or 0.0)
        if qty0 <= 0 or entry0 <= 0:
            continue
        lev0 = float(seg.get("lev") or 0.0)
        if lev0 <= 0:
            snap = state.agents.get(sym) if state and state.agents else None
            if snap is not None:
                v5 = snap.v5_state if isinstance(getattr(snap, "v5_state", None), dict) else {}
                pos = v5.get("position") if isinstance(v5.get("position"), dict) else {}
                lev0 = _safe_float(pos.get("actual_leverage"), 0.0)
                if lev0 <= 0:
                    lev0 = float(getattr(snap, "leverage", 0.0) or 0.0)
        if lev0 <= 0:
            lev0 = float(run_env_lev)
        if lev0 <= 0:
            lev0 = 1.0
        notional = qty0 * entry0
        margin_est = (qty0 * entry0) / lev0
        if margin_est <= 0:
            margin_est = 1.0

        pts: list[tuple[float, float, float]] = []
        for ts, px in hist2:
            if side in {"SHORT", "SELL"}:
                pnl = (entry0 - px) * qty0
            else:
                pnl = (px - entry0) * qty0
            roi = (pnl / margin_est) * 100.0
            pts.append((ts, float(pnl), float(roi)))

        buckets: dict[int, list[tuple[float, float, float]]] = {}
        for ts, pnl, roi in pts:
            b = int(ts // bucket_sec) * bucket_sec
            buckets.setdefault(b, []).append((ts, pnl, roi))

        x = []
        pnl_close = []
        roi_close = []
        for b in sorted(buckets.keys()):
            x.append(_local_dt(float(b)))
            pnl_close.append(float(buckets[b][-1][1]))
            roi_close.append(float(buckets[b][-1][2]))
        if len(x) < 2:
            continue

        row = i // cols + 1
        col_idx = i % cols + 1
        annot_idx = (row - 1) * cols + (col_idx - 1)
        coin0 = sym.replace("USDT", "").upper()
        pnl_end = float(pnl_close[-1])
        roi_end = float(roi_close[-1])
        tspan = f"{_short_ts(open_ts)}→{_short_ts(end_ts)}"
        open_ts_disp = _short_ts(open_ts)
        title = f"{coin0}  {pnl_end:+.2f}U  {roi_end:+.2f}%  {open_ts_disp}"
        title_color = StarGold.GREEN if pnl_end > 0 else (StarGold.RED if pnl_end < 0 else StarGold.MUTED)
        try:
            if annot_idx < len(fig.layout.annotations):
                fig.layout.annotations[annot_idx].update(
                    text=title,
                    font=dict(color=title_color, size=12, family="Courier New"),
                )
        except Exception:
            pass
        cnt0 = int(trade_cnt_today.get(sym, 0) or 0)
        summary_rows.append(
            {
                "币种": coin0,
                "笔数": cnt0 if cnt0 > 0 else "—",
                "收益(USDT)": float(pnl_end),
                "收益率(%)": float(roi_end),
                "区间": tspan,
            }
        )

        fig.add_trace(
            go.Scatter(
                x=x, y=pnl_close,
                mode="lines",
                line=dict(color=StarGold.TEXT, width=1.6),
                showlegend=False,
                hovertemplate="收益金额 %{y:.2f} USDT<extra></extra>",
            ),
            row=row, col=col_idx, secondary_y=False
        )
        fig.add_trace(
            go.Scatter(
                x=x, y=roi_close,
                mode="lines",
                line=dict(color=StarGold.GOLD, width=1),
                showlegend=False,
                hovertemplate="收益率 %{y:.2f}%<extra></extra>",
            ),
            row=row, col=col_idx, secondary_y=True
        )

    fig.update_layout(
        height=260 * rows,
        paper_bgcolor=StarGold.BG,
        plot_bgcolor=StarGold.PLOT,
        font=dict(color=StarGold.TEXT, family="Courier New"),
        margin=dict(l=40, r=20, t=70, b=30),
        hovermode="x unified",
    )
    try:
        # 子图标题已在循环中按盈亏单独着色，此处只统一样式位移
        fig.update_annotations(font=dict(size=12, family="Courier New"), yshift=8)
    except Exception:
        pass
    fig.update_xaxes(gridcolor="#1e1e1e", showticklabels=False)
    fig.update_yaxes(gridcolor="#1e1e1e", secondary_y=False)
    fig.update_yaxes(gridcolor="#1e1e1e", secondary_y=True, showticklabels=False)
    st.plotly_chart(fig, width="stretch")
    return


def render_trade_replay_panel(state: DashboardState, *, symbols: list[str] | None = None) -> None:
    st.markdown('<div class="section-header">🕘 历史复盘</div>', unsafe_allow_html=True)
    trades_all = [t for t in (state.trades or []) if str(getattr(t, "symbol", "") or "").upper().endswith("USDT")]
    if not trades_all:
        st.info("暂无历史交易记录")
        return

    coins: list[str] = []
    if symbols:
        coins = [str(s).upper().replace("USDT", "") for s in symbols if s and str(s).upper().endswith("USDT") and str(s).upper() != "BTCUSDT"]
    if not coins:
        coins = sorted({str(getattr(t, "symbol", "") or "").upper().replace("USDT", "") for t in trades_all if str(getattr(t, "symbol", "") or "").upper() != "BTCUSDT"})

    if not coins:
        st.info("暂无可复盘币种")
        return

    coin = st.selectbox("币种", coins, key="replay_coin")
    sym = f"{str(coin).upper()}USDT"

    run_env_lev = 0.0
    try:
        run_env_path = STATE_DIR / "run_env.json"
        run_env = _read_json_file(run_env_path) if run_env_path.exists() else None
        if run_env and run_env.get("leverage") is not None:
            run_env_lev = float(run_env.get("leverage") or 0.0)
    except Exception:
        run_env_lev = 0.0
    if run_env_lev <= 0:
        run_env_lev = 1.0

    ts_rows: list[dict[str, Any]] = []
    trade_items: list[dict[str, Any]] = []
    for idx, t in enumerate(trades_all):
        if str(getattr(t, "symbol", "") or "").upper() != sym:
            continue
        opened_at = float(getattr(t, "opened_at", 0.0) or 0.0)
        closed_at = float(getattr(t, "closed_at", 0.0) or 0.0)
        if opened_at <= 0 or closed_at <= 0 or closed_at <= opened_at:
            continue
        qty0 = abs(float(getattr(t, "quantity", 0.0) or 0.0))
        entry0 = float(getattr(t, "entry_price", 0.0) or 0.0)
        pnl0 = float(getattr(t, "pnl_usd", 0.0) or 0.0)
        side0 = str(getattr(t, "side", "") or "").upper().strip()
        lev0 = run_env_lev
        if lev0 <= 0:
            lev0 = 1.0
        notional = (qty0 * entry0) if qty0 > 0 and entry0 > 0 else 0.0
        margin_est = (qty0 * entry0) / lev0 if qty0 > 0 and entry0 > 0 else 1.0
        if margin_est <= 0:
            margin_est = 1.0
        roi0 = (pnl0 / margin_est) * 100.0
        label = f"{_short_ts(opened_at)}→{_short_ts(closed_at)}  {side0}  开仓{notional:,.2f}U  {pnl0:+.2f}U  {roi0:+.2f}%"
        trade_items.append(
            {
                "label": label,
                "opened_at": opened_at,
                "closed_at": closed_at,
                "qty": float(getattr(t, "quantity", 0.0) or 0.0),
                "entry": entry0,
                "pnl": pnl0,
                "roi": roi0,
                "side": side0,
                "notional": notional,
            }
        )
        ts_rows.append(
            {
                "时间": f"{_ts_fmt(opened_at)} → {_ts_fmt(closed_at)}",
                "方向": ("空" if side0 in {"SHORT", "SELL"} else "多"),
                "开仓金额(U)": f"{notional:,.2f}",
                "收益率": f"{roi0:+.2f}%",
            }
        )

    if not trade_items:
        st.info("该币暂无可复盘的历史交易")
        return

    if HAS_PANDAS:
        try:
            import pandas as pd
            st.dataframe(pd.DataFrame(ts_rows), width="stretch", hide_index=True)
        except Exception:
            st.json(ts_rows)
    else:
        st.json(ts_rows)

    idx_sel = st.selectbox("选择时间", list(range(len(trade_items))), format_func=lambda i: trade_items[int(i)]["label"], key="replay_trade_pick")
    pick = trade_items[int(idx_sel)]

    if not HAS_PLOTLY:
        return

    open_ts = float(pick.get("opened_at") or 0.0)
    end_ts = float(pick.get("closed_at") or 0.0)
    if open_ts <= 0 or end_ts <= 0 or end_ts <= open_ts:
        st.info("该时间段无效，无法复盘")
        return

    coin_u = str(coin or "").upper().strip()
    try:
        import polars as pl
        import run_v5
        data_file = run_v5.ROOT / "data" / run_v5.COIN_MAP[coin_u][1]
        start_ms = int(open_ts * 1000)
        end_ms = int(end_ts * 1000) + 1
        df = (
            pl.scan_parquet(data_file)
            .filter((pl.col("timestamp") >= start_ms) & (pl.col("timestamp") < end_ms))
            .select(["timestamp", "close"])
            .collect()
        )
        ts_ms_list = df.get_column("timestamp").to_list() if df.height > 0 else []
        close_list = df.get_column("close").to_list() if df.height > 0 else []
    except Exception:
        ts_ms_list = []
        close_list = []

    if len(ts_ms_list) < 2 or len(close_list) < 2:
        try:
            import asyncio
            from exchange.binance_client import BinanceClient

            @st.cache_data(show_spinner=False, ttl=600)
            def _fetch_klines(symbol: str, start_ms: int, end_ms: int) -> list[dict[str, Any]]:
                async def _run() -> list[dict[str, Any]]:
                    async with BinanceClient(testnet=False) as c:
                        return await c.get_klines(
                            symbol,
                            interval="3m",
                            startTime=int(start_ms),
                            endTime=int(end_ms),
                            limit=1500,
                        )

                try:
                    loop = asyncio.new_event_loop()
                    try:
                        return loop.run_until_complete(_run())
                    finally:
                        loop.close()
                except Exception:
                    return asyncio.run(_run())

            kl = _fetch_klines(sym, start_ms, end_ms)
            ts_ms_list = [int(k.get("timestamp") or 0) for k in kl if float(k.get("close") or 0.0) > 0]
            close_list = [float(k.get("close") or 0.0) for k in kl if float(k.get("close") or 0.0) > 0]
        except Exception:
            ts_ms_list = []
            close_list = []

    if len(ts_ms_list) < 2 or len(close_list) < 2:
        st.info("该时间段K线数据不足（本地与在线均不可用）")
        return

    side = str(pick.get("side") or "").upper()
    qty0 = abs(float(pick.get("qty") or 0.0))
    entry0 = float(pick.get("entry") or 0.0)
    lev0 = run_env_lev
    if lev0 <= 0:
        lev0 = 1.0
    margin_est = (qty0 * entry0) / lev0 if qty0 > 0 and entry0 > 0 else 1.0
    if margin_est <= 0:
        margin_est = 1.0

    bucket_sec = 180
    x = []
    pnl_close = []
    roi_close = []
    buckets: dict[int, list[tuple[float, float]]] = {}
    for ts_ms, px in zip(ts_ms_list, close_list):
        ts_s = float(ts_ms) / 1000.0
        pnl = (entry0 - float(px)) * qty0 if side in {"SHORT", "SELL"} else (float(px) - entry0) * qty0
        roi = (pnl / margin_est) * 100.0
        b = int(ts_s // bucket_sec) * bucket_sec
        buckets.setdefault(b, []).append((float(pnl), float(roi)))

    for b in sorted(buckets.keys()):
        x.append(_local_dt(float(b)))
        pnl_close.append(float(buckets[b][-1][0]))
        roi_close.append(float(buckets[b][-1][1]))
    if len(x) < 2:
        st.info("该时间段暂无足够的收益K线点")
        return

    fig = go.Figure()
    fig.update_layout(title=f"{coin_u} {('空' if side in {'SHORT','SELL'} else '多')}  开仓{float(pick.get('notional') or 0.0):,.2f}U")
    fig.add_trace(
        go.Scatter(
            x=x,
            y=pnl_close,
            mode="lines",
            line=dict(color=StarGold.TEXT, width=1.8),
            showlegend=False,
            hovertemplate="收益金额 %{y:.2f} USDT<extra></extra>",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=x,
            y=roi_close,
            mode="lines",
            line=dict(color=StarGold.GOLD, width=1.2),
            showlegend=False,
            yaxis="y2",
            hovertemplate="收益率 %{y:.2f}%<extra></extra>",
        )
    )
    fig.update_layout(
        height=360,
        paper_bgcolor=StarGold.BG,
        plot_bgcolor=StarGold.PLOT,
        font=dict(color=StarGold.TEXT, family="Courier New"),
        margin=dict(l=50, r=20, t=20, b=40),
        xaxis=dict(gridcolor="#1e1e1e"),
        yaxis=dict(gridcolor="#1e1e1e"),
        yaxis2=dict(overlaying="y", side="right", showgrid=False, showticklabels=False),
        hovermode="x unified",
    )
    st.plotly_chart(fig, width="stretch")


# ---------------------------------------------------------------------------
# Render: Price Charts with signals
# ---------------------------------------------------------------------------
def render_price_charts(state: DashboardState, symbols: list[str] | None = None) -> None:
    if not HAS_PLOTLY:
        return

    st.markdown('<div class="section-header">📈 价格趋势 & 信号</div>', unsafe_allow_html=True)

    symbols = symbols or list(state.agents.keys())
    agents = [state.agents[s] for s in symbols if s in state.agents]
    if not agents:
        st.info("暂无交易状态数据")
        return

    selected = st.selectbox(
        "Select Symbol",
        [a.symbol for a in agents],
        format_func=lambda x: x.replace("USDT", "/USDT"),
        key="price_chart_symbol"
    )

    history = state.price_history.get(selected, [])
    if not history:
        st.info(f"{selected} 暂无价格数据")
        return

    # Filter out invalid price points (price <= 0)
    valid_history = [t for t in history if t[1] > 0]
    if not valid_history:
        st.info(f"{selected} 暂无有效价格数据")
        return

    times = [_local_dt(t[0]) for t in valid_history]
    prices = [t[1] for t in valid_history]
    color = SYMBOL_COLORS.get(selected, StarGold.GOLD)

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=times, y=prices,
        mode="lines",
        line=dict(color=color, width=2),
        name="Price"
    ))

    # Overlay signals
    sym_signals = [s for s in state.signals if s.symbol == selected]
    for sig in sym_signals[-50:]:  # Last 50 signals
        if sig.action == "executed":
            marker_color = StarGold.GREEN if sig.side == "LONG" else StarGold.RED
            marker_sym = "triangle-up" if sig.side == "LONG" else "triangle-down"
            fig.add_trace(go.Scatter(
                x=[_local_dt(sig.timestamp)],
                y=[sig.entry_price],
                mode="markers",
                marker=dict(color=marker_color, size=12, symbol=marker_sym),
                name=f"{sig.side} {sig.signal_type}",
                showlegend=False,
                hovertext=f"{sig.signal_type} Ω={sig.omega:.2f}"
            ))

    fig.update_layout(
        height=400,
        paper_bgcolor=StarGold.BG,
        plot_bgcolor=StarGold.PLOT,
        font=dict(color=StarGold.TEXT, family="Courier New"),
        margin=dict(l=50, r=20, t=20, b=40),
        xaxis=dict(gridcolor="#1e1e1e"),
        yaxis=dict(gridcolor="#1e1e1e", title="Price (USDT)", autorange=True),
        legend=dict(bgcolor="rgba(0,0,0,0)")
    )

    st.plotly_chart(fig, width="stretch")


# ---------------------------------------------------------------------------
# Render: Signal History Table
# ---------------------------------------------------------------------------
def render_signal_history(state: DashboardState) -> None:
    st.markdown('<div class="section-header">📋 信号历史</div>', unsafe_allow_html=True)

    signals = list(reversed(state.signals[-100:]))  # Latest 100
    if not signals:
        st.info("暂无信号记录")
        return

    rows_html = []
    for sig in signals:
        action_color = StarGold.GREEN if sig.action == "executed" else (
            StarGold.RED if sig.action == "rejected" else StarGold.ORANGE
        )
        side_color = StarGold.GREEN if sig.side == "LONG" else StarGold.RED
        
        # Highlight Alpha_Override signals
        is_alpha_override = "Alpha_Override" in (sig.reject_reason or "") or "ALPHA_OVERRIDE" in (sig.reject_reason or "")
        if is_alpha_override:
            row_style = "background: rgba(255, 215, 0, 0.15); border-left: 3px solid #ffd700;"
            action_color = "#FFD700"  # Gold for Alpha Override
        else:
            row_style = ""
        
        rows_html.append(
            f"<tr style='{row_style}'>"
            f"<td>{_short_ts(sig.timestamp)}</td>"
            f"<td style='color:{SYMBOL_COLORS.get(sig.symbol, StarGold.TEXT)}'>{sig.symbol.replace('USDT','')}</td>"
            f"<td>{sig.signal_type}</td>"
            f"<td style='color:{side_color}'>{sig.side}</td>"
            f"<td style='color:{StarGold.GOLD}'>{sig.omega:.3f}</td>"
            f"<td>{sig.entry_price:,.2f}</td>"
            f"<td style='color:{action_color}'>{sig.action}</td>"
            f"<td style='color:{StarGold.MUTED}'>{sig.reject_reason[:40] if sig.reject_reason else '—'}</td>"
            f"</tr>"
        )

    st.markdown(f"""
    <table class="signal-table">
        <thead>
            <tr>
                <th>时间</th><th>币种</th><th>信号</th><th>方向</th>
                <th>Omega</th><th>入场价</th><th>操作</th><th>原因</th>
            </tr>
        </thead>
        <tbody>
            {"".join(rows_html)}
        </tbody>
    </table>
    """, unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Render: Trade History
# ---------------------------------------------------------------------------
def render_trade_history(state: DashboardState) -> None:
    st.markdown('<div class="section-header">💰 交易记录</div>', unsafe_allow_html=True)

    evs0 = list(state.execution_events)[-8000:] if getattr(state, "execution_events", None) else []
    close_src_by_coid: dict[str, str] = {}
    close_src_fallback: list[tuple[float, str, str, str]] = []

    def _parse_src_from_reason(reason: str) -> str:
        s = str(reason or "")
        if not s:
            return ""
        for part in s.split("|"):
            p = part.strip()
            if p.startswith("src="):
                return p[len("src="):].strip()
        return ""

    for e in reversed(evs0):
        if str(e.get("event", "") or "") != "POSITION_CLOSED":
            continue
        coid = str(e.get("client_order_id", "") or "").strip()
        src = _parse_src_from_reason(str(e.get("reason", "") or ""))
        sym = str(e.get("symbol", "") or "").upper().strip()
        side = str(e.get("side", "") or "").upper().strip()
        try:
            ts = float(e.get("ts", 0.0) or 0.0)
        except Exception:
            ts = 0.0
        if coid and coid not in close_src_by_coid:
            close_src_by_coid[coid] = src
        if ts > 0 and sym:
            close_src_fallback.append((ts, sym, side, src))

    def _exit_source_label(t: Any) -> str:
        coid = str(getattr(t, "close_client_order_id", "") or "").strip()
        src = close_src_by_coid.get(coid, "") if coid else ""
        if not src:
            try:
                sym = str(getattr(t, "symbol", "") or "").upper().strip()
                side = str(getattr(t, "side", "") or "").upper().strip()
                ts0 = float(getattr(t, "closed_at", 0.0) or 0.0)
            except Exception:
                sym, side, ts0 = "", "", 0.0
            if sym and ts0 > 0:
                best_src = ""
                best_dt = 1e18
                for ts, esym, eside, esrc in close_src_fallback:
                    if esym != sym:
                        continue
                    if side and eside and side != eside:
                        continue
                    dt = abs(float(ts) - float(ts0))
                    if dt < best_dt:
                        best_dt = dt
                        best_src = esrc
                if best_dt <= 10.0:
                    src = best_src

        s = str(src or "").strip().lower()
        if s == "hermes_stoploss":
            return "Hermes(SL)"
        if s == "hermes_takeprofit":
            return "Hermes(TP)"
        if s:
            return "策略"
        return "—"

    def _is_real_trade(t: Any) -> bool:
        try:
            oid = int(getattr(t, "order_id", 0) or 0)
        except Exception:
            oid = 0
        try:
            qty = float(getattr(t, "quantity", 0.0) or 0.0)
        except Exception:
            qty = 0.0
        if oid <= 0 or qty <= 0.0:
            return False
        st = str(getattr(t, "signal_type", "") or "").upper()
        if "SYNC" in st or "HIST" in st:
            return False
        if bool(getattr(t, "invalid_for_parity", False)):
            return False
        reason = str(getattr(t, "exit_reason_cn", "") or "")
        if reason in {"断线同步", "历史补账"}:
            return False
        return True

    visible_trades_all = [t for t in state.trades if _is_real_trade(t)]
    hidden_sync_like = [t for t in state.trades if not _is_real_trade(t)]
    trades = list(reversed(visible_trades_all[-50:]))
    if not trades:
        st.info("暂无真实交易记录（当前仅有同步/兜底记录）" if hidden_sync_like else "暂无交易记录")
        if hidden_sync_like:
            with st.expander(f"查看同步/兜底记录（不代表钱包成交） · {len(hidden_sync_like)}", expanded=False):
                for t in list(reversed(hidden_sync_like[-30:])):
                    st.write(
                        {
                            "time": _ts_fmt(getattr(t, "closed_at", 0.0) or 0.0),
                            "symbol": getattr(t, "symbol", ""),
                            "side": getattr(t, "side", ""),
                            "signal_type": getattr(t, "signal_type", ""),
                            "order_id": getattr(t, "order_id", 0),
                            "quantity": getattr(t, "quantity", 0.0),
                        }
                    )
        return

    # PnL distribution chart
    if HAS_PLOTLY and len(visible_trades_all) > 0:
        col1, col2 = st.columns([2, 1])

        with col1:
            pnls = [t.pnl_usd for t in visible_trades_all]
            colors = [StarGold.GREEN if p >= 0 else StarGold.RED for p in pnls]
            fig = go.Figure(go.Bar(
                x=list(range(len(pnls))),
                y=pnls,
                marker_color=colors
            ))
            fig.update_layout(
                title="PnL 分布",
                height=250,
                paper_bgcolor=StarGold.BG,
                plot_bgcolor=StarGold.PLOT,
                font=dict(color=StarGold.TEXT, family="Courier New", size=11),
                margin=dict(l=50, r=20, t=40, b=30),
                xaxis=dict(title="Trade #", gridcolor="#1e1e1e"),
                yaxis=dict(title="PnL (USD)", gridcolor="#1e1e1e")
            )
            st.plotly_chart(fig, width="stretch")

        with col2:
            # Cumulative PnL
            cum = []
            s = 0.0
            for t in visible_trades_all:
                s += t.pnl_usd
                cum.append(s)
            fig2 = go.Figure(go.Scatter(
                x=list(range(len(cum))),
                y=cum,
                mode="lines",
                line=dict(color=StarGold.GOLD, width=2),
                fill="tozeroy",
                fillcolor="rgba(212,175,55,0.08)"
            ))
            fig2.update_layout(
                title="累计 PnL",
                height=250,
                paper_bgcolor=StarGold.BG,
                plot_bgcolor=StarGold.PLOT,
                font=dict(color=StarGold.TEXT, family="Courier New", size=11),
                margin=dict(l=50, r=20, t=40, b=30),
                xaxis=dict(gridcolor="#1e1e1e"),
                yaxis=dict(gridcolor="#1e1e1e", title="USD")
            )
            st.plotly_chart(fig2, width="stretch")

    # Trade table
    rows_html = []
    for t in trades:
        pnl_cls = "trade-win" if _trade_pnl_net(t) >= 0 else "trade-loss"
        sym_color = SYMBOL_COLORS.get(t.symbol, StarGold.TEXT)
        exit_src_label = _exit_source_label(t)
        signal_type = str(t.signal_type or "")
        if signal_type == "V5_SYNC_TRADE_MATCH":
            source_label = "成交匹配"
            source_color = StarGold.GREEN
        elif signal_type == "V5_SYNC_ORDER_MATCH":
            source_label = "订单恢复"
            source_color = StarGold.BLUE
        elif signal_type == "V5_SYNC_PRICE_FALLBACK":
            source_label = "兜底恢复"
            source_color = StarGold.ORANGE
        elif signal_type == "V5_HIST_SYNC":
            source_label = "历史补账"
            source_color = StarGold.PURPLE
        else:
            source_label = "本地策略"
            source_color = StarGold.MUTED
        
        # Dynamic-Gearbox tier 标签
        sig = next((s for s in state.signals if s.symbol == t.symbol and abs(s.timestamp - t.closed_at) < 300), None)
        tier = sig.signal_tier if sig and sig.signal_tier else "-"
        tier_color = StarGold.GOLD if tier == "S" else (StarGold.GREEN if tier == "A" else (StarGold.BLUE if tier == "B" else StarGold.MUTED))
        
        rows_html.append(
            f"<tr>"
            f"<td>{_ts_fmt(t.closed_at)}</td>"
            f"<td style='color:{sym_color}'>{t.symbol.replace('USDT','')}</td>"
            f"<td>{t.side}</td>"
            f"<td>{t.entry_price:,.2f}</td>"
            f"<td>{t.exit_price:,.2f}</td>"
            f"<td>{t.quantity:.4f}</td>"
            f"<td class='{pnl_cls}'>{_pnl_sign(_trade_pnl_net(t))}</td>"
            f"<td style='color:{StarGold.MUTED};font-size:0.9em'>{_pnl_sign(-_trade_fee_usd(t)) if _trade_fee_usd(t) > 0 else '—'}</td>"
            f"<td>Ω {t.omega_at_entry:.2f}</td>"
            f"<td><span style='color:{tier_color}; font-weight:700'>[{tier}]</span></td>"
            f"<td>{(getattr(t, 'exit_reason_cn', '') or '').strip() or '—'}</td>"
            f"<td>{exit_src_label}</td>"
            f"<td><span style='color:{source_color}; font-weight:700'>{source_label}</span></td>"
            f"</tr>"
        )

    st.markdown(
        f"""
    <div style="overflow-x:auto; width:100%">
      <table class="signal-table compact">
          <thead>
              <tr>
                  <th>平仓时间</th><th>币种</th><th>方向</th><th>入场</th>
                  <th>出场</th><th>数量</th><th>净PnL</th><th>手续费</th><th>入场Ω</th><th>Tier</th><th>平仓原因</th><th>退出来源</th><th>成交来源</th>
              </tr>
          </thead>
          <tbody>
              {"".join(rows_html)}
          </tbody>
      </table>
    </div>
        """,
        unsafe_allow_html=True,
    )


# ---------------------------------------------------------------------------
# Render: Risk Management Panel
# ---------------------------------------------------------------------------
def render_risk_panel(state: DashboardState) -> None:
    st.markdown('<div class="section-header">🛡 风险管理</div>', unsafe_allow_html=True)

    agents = list(state.agents.values())
    if not agents:
        st.info("暂无交易状态数据")
        return

    # Calculate columns based on number of agents
    num_agents = len(agents)
    cols = st.columns(num_agents)
    for i, agent in enumerate(agents):
        snap = agent
        with cols[i]:
            sym = snap.symbol
            sym_short = sym.replace("USDT", "")
            sym_color = SYMBOL_COLORS.get(sym, StarGold.GOLD)

            # Cooldown status
            if snap.cooldown_active:
                cd_html = f'<span style="color:{StarGold.ORANGE}">冷静期中</span>'
            else:
                cd_html = f'<span style="color:{StarGold.GREEN}">正常</span>'

            # Streak bar
            max_streak = 4 if "BTC" in sym else 3
            streak_pct = min(snap.consecutive_sl / max_streak * 100, 100)
            streak_color = StarGold.GREEN if snap.consecutive_sl < max_streak - 1 else (
                StarGold.ORANGE if snap.consecutive_sl < max_streak else StarGold.RED
            )

            st.markdown(f"""
            <div class="agent-card" style="padding:12px">
                <div style="color:{sym_color}; font-weight:bold; font-family:Courier New; margin-bottom:8px">
                    {sym_short}
                </div>
                <div style="font-size:0.8em; color:{StarGold.MUTED}; margin-bottom:4px">连亏: {snap.consecutive_sl}/{max_streak}</div>
                <div class="omega-gauge">
                    <div style="height:100%; width:{streak_pct:.0f}%; background:{streak_color}; border-radius:3px"></div>
                </div>
                <div style="font-size:0.8em; margin-top:8px">{cd_html}</div>
                <div style="font-size:0.75em; color:{StarGold.MUTED}; margin-top:4px">
                    Bars: {snap.bar_count} | κ: {snap.kappa:.6f}
                </div>
            </div>
            """, unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Render: Per-Coin Detail Panel (收益详情 & 数据指标)
# ---------------------------------------------------------------------------
def render_coin_detail(state: DashboardState) -> None:
    st.markdown('<div class="section-header">📊 币种表现</div>', unsafe_allow_html=True)

    agents = list(state.agents.values())
    if not agents:
        st.info("暂无交易状态数据")
        return

    # Compute per-coin stats
    coin_stats: dict[str, dict] = {}
    for agent in agents:
        sym = agent.symbol
        wr_trades = [
            t for t in state.trades
            if t.symbol == sym and trade_pnl_known(t) and not _is_hist_or_sync_trade(t)
        ]
        sym_signals = [s for s in state.signals if s.symbol == sym]
        snap = agent
        total = len(wr_trades)
        wins = [t for t in wr_trades if _trade_pnl_net(t) > 0.0]
        losses = [t for t in wr_trades if _trade_pnl_net(t) < 0.0]
        win_count = len(wins)
        loss_count = len(losses)
        
        # Debug logging
        logger = logging.getLogger("dashboard")
        logger.info(f"[STATS_DEBUG] {sym}: total_trades={total}, wins={win_count}, losses={loss_count}")
        logger.info(f"[STATS_DEBUG] {sym}: trade_list={[(t.signal_id, t.outcome, t.pnl_usd) for t in wr_trades[:5]]}")
        
        win_rate = (win_count / total * 100) if total > 0 else 0.0

        realized_pnl = sum(t.pnl_usd for t in wr_trades)
        unrealized_pnl = snap.position_pnl if snap.position_open else 0.0
        total_pnl = realized_pnl + unrealized_pnl

        avg_win = (sum(t.pnl_usd for t in wins) / win_count) if win_count > 0 else 0.0
        avg_loss = (sum(t.pnl_usd for t in losses) / loss_count) if loss_count > 0 else 0.0
        max_win = max((t.pnl_usd for t in wins), default=0.0)
        max_loss = min((t.pnl_usd for t in losses), default=0.0)

        # Profit factor
        gross_profit = sum(t.pnl_usd for t in wins)
        gross_loss = abs(sum(t.pnl_usd for t in losses))
        profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else float("inf") if gross_profit > 0 else 0.0

        allocation = state.allocations.get(sym) if hasattr(state, "allocations") else None
        base_capital = 0.0
        if allocation and getattr(allocation, "allocated_usd", 0.0) > 0:
            base_capital = float(allocation.allocated_usd)
        elif getattr(snap, "margin_used", 0.0) > 0:
            base_capital = float(snap.margin_used)
        return_rate = (total_pnl / base_capital * 100.0) if base_capital > 0 else 0.0

        # Avg holding time
        hold_times = [(t.closed_at - t.opened_at) for t in wr_trades if t.closed_at > 0 and t.opened_at > 0]
        avg_hold = (sum(hold_times) / len(hold_times)) if hold_times else 0.0

        # Executed vs rejected signals
        executed = sum(1 for s in sym_signals if s.action == "executed")
        rejected = sum(1 for s in sym_signals if s.action == "rejected")
        cooldown_blocked = sum(1 for s in sym_signals if s.action == "cooldown")

        # Avg omega at entry
        entry_omegas = [t.omega_at_entry for t in wr_trades if t.omega_at_entry > 0]
        avg_omega = (sum(entry_omegas) / len(entry_omegas)) if entry_omegas else 0.0

        # Cumulative PnL series
        cum_pnl: list[float] = []
        cum = 0.0
        for t in wr_trades:
            cum += t.pnl_usd
            cum_pnl.append(cum)

        # Max drawdown
        peak = 0.0
        max_dd = 0.0
        for c in cum_pnl:
            if c > peak:
                peak = c
            dd = peak - c
            if dd > max_dd:
                max_dd = dd

        coin_stats[sym] = {
            "snap": snap,
            "total": total,
            "win_count": win_count,
            "loss_count": loss_count,
            "win_rate": win_rate,
            "realized_pnl": realized_pnl,
            "unrealized_pnl": unrealized_pnl,
            "total_pnl": total_pnl,
            "return_rate": return_rate,
            "avg_win": avg_win,
            "avg_loss": avg_loss,
            "max_win": max_win,
            "max_loss": max_loss,
            "profit_factor": profit_factor,
            "avg_hold": avg_hold,
            "executed": executed,
            "rejected": rejected,
            "cooldown_blocked": cooldown_blocked,
            "avg_omega": avg_omega,
            "cum_pnl": cum_pnl,
            "max_dd": max_dd,
            "trades": wr_trades,
            "signals": sym_signals,
        }

    # === Per-coin summary table ===
    _render_coin_summary_table(coin_stats)

    # === Detailed per-coin tabs ===
    symbols = [agent.symbol for agent in agents]
    tabs = st.tabs([f"{sym.replace('USDT', '')}" for sym in symbols])
    for i, sym in enumerate(symbols):
        with tabs[i]:
            _render_single_coin_detail(sym, coin_stats[sym], state)


def _render_coin_summary_table(coin_stats: dict[str, dict]) -> None:
    """Render a comparison table across all coins."""
    rows_html = []
    for sym in coin_stats:
        s = coin_stats[sym]
        sym_color = SYMBOL_COLORS.get(sym, StarGold.GOLD)
        pnl_color = StarGold.GREEN if s["total_pnl"] >= 0 else StarGold.RED
        rpnl_color = StarGold.GREEN if s["realized_pnl"] >= 0 else StarGold.RED
        wr_color = StarGold.GREEN if s["win_rate"] >= 55 else (StarGold.ORANGE if s["win_rate"] >= 40 else StarGold.RED)
        rr = float(s.get("return_rate", 0.0))
        rr_str = f"{rr:+.2f}%"
        rr_color = StarGold.GREEN if rr >= 0 else StarGold.RED

        snap = s["snap"]
        book = str(getattr(state, "positions_book_status", "") or "")
        ep = (state.exchange_positions or {}).get(str(getattr(snap, "symbol", "") or ""))
        try:
            exch_qty = float(getattr(ep, "quantity", 0.0) or 0.0) if ep is not None else 0.0
        except Exception:
            exch_qty = 0.0
        exch_open = abs(exch_qty) > 1e-12
        if book == "POSITIONS_UNKNOWN":
            status_text = "UNKNOWN"
            status_color = StarGold.ORANGE
        elif exch_open:
            status_text = "持仓中"
            status_color = StarGold.GREEN
        else:
            status_text = "冷静期" if snap.cooldown_active else "待机"
            status_color = StarGold.ORANGE if snap.cooldown_active else StarGold.BLUE

        direction_text = "—"
        direction_color = StarGold.MUTED
        if exch_open:
            side_u = str(getattr(ep, "side", "") or getattr(snap, "position_side", "") or "").upper()
            if side_u in {"BUY", "LONG"}:
                direction_text = "多"
                direction_color = StarGold.GREEN
            elif side_u in {"SELL", "SHORT"}:
                direction_text = "空"
                direction_color = StarGold.RED

        lev_val = int(getattr(snap, "leverage", 0) or 0)
        lev_text = f"{lev_val}x" if lev_val > 0 else "—"

        display_price = snap.position_entry if (exch_open and getattr(snap, "position_entry", 0) > 0) else snap.price

        # 开仓时间
        entry_time_str = "—"
        if snap.position_open and snap.v5_state:
            v5 = snap.v5_state
            pos_data = v5.get("position", {}) if isinstance(v5, dict) else {}
            entry_time = pos_data.get("entry_time", 0) if isinstance(pos_data, dict) else 0
            try:
                entry_time = float(entry_time) if entry_time else 0
            except (ValueError, TypeError):
                entry_time = 0
            if entry_time > 0:
                from datetime import datetime
                dt = datetime.fromtimestamp(entry_time / 1000) if entry_time > 1e12 else datetime.fromtimestamp(entry_time)
                entry_time_str = dt.strftime("%m-%d %H:%M")

        rows_html.append(
            f"<tr>"
            f"<td style='color:{sym_color}; font-weight:bold'>{sym.replace('USDT','')}/USDT</td>"
            f"<td style='color:{status_color}'>{status_text}</td>"
            f"<td style='color:{direction_color}; font-weight:700'>{direction_text}</td>"
            f"<td style='font-family:Courier New'>{lev_text}</td>"
            f"<td style='font-family:Courier New'>{display_price:,.2f}</td>"
            f"<td style='color:{rpnl_color}; font-family:Courier New'>{_pnl_sign(s['realized_pnl'])}</td>"
            f"<td style='color:{StarGold.GREEN if s['unrealized_pnl'] >= 0 else StarGold.RED}; font-family:Courier New'>{_pnl_sign(s['unrealized_pnl'])}</td>"
            f"<td style='color:{pnl_color}; font-family:Courier New'>{_pnl_sign(s['total_pnl'])}</td>"
            f"<td>{s['total']}</td>"
            f"<td style='color:{wr_color}'>{s['win_rate']:.1f}%</td>"
            f"<td style='color:{rr_color}; font-family:Courier New'>{rr_str}</td>"
            f"<td style='color:{StarGold.MUTED}; font-size:0.85em'>{entry_time_str}</td>"
            f"<td style='color:{StarGold.RED if s['max_dd'] > 0 else StarGold.MUTED}'>"
            f"-${s['max_dd']:,.2f}</td>"
            f"</tr>"
        )

    st.markdown(f"""
    <table class="signal-table">
        <thead>
            <tr>
                <th>币种</th><th>状态</th><th>方向</th><th>杠杆</th><th>买入价</th><th>已实现盈亏</th>
                <th>未实现盈亏</th><th>总盈亏</th><th>交易</th><th>胜率</th><th>收益率</th>
                <th>开仓时间</th><th>最大回撤</th>
            </tr>
        </thead>
        <tbody>
            {"".join(rows_html)}
        </tbody>
    </table>
    """, unsafe_allow_html=True)


def _render_single_coin_detail(sym: str, stats: dict, state: DashboardState) -> None:
    """Render detailed view for a single coin."""
    snap = stats["snap"]
    sym_color = SYMBOL_COLORS.get(sym, StarGold.GOLD)
    sym_short = sym.replace("USDT", "")

    # Header
    status_cls, status_text = _agent_status_class(snap)
    header_price = snap.position_entry if (snap.position_open and getattr(snap, "position_entry", 0) > 0) else snap.price
    st.markdown(f"""
    <div class="coin-detail-header">
        <span class="coin-detail-header__symbol" style="color:{sym_color}">{sym_short}/USDT</span>
        <span class="coin-detail-header__price">{header_price:,.2f}</span>
        <span class="agent-card__status {status_cls}">{status_text}</span>
    </div>
    """, unsafe_allow_html=True)

    # PnL row: 5 key metrics
    rpnl = stats["realized_pnl"]
    upnl = stats["unrealized_pnl"]
    tpnl = stats["total_pnl"]
    rr = float(stats.get("return_rate", 0.0))
    rpnl_color = StarGold.GREEN if rpnl >= 0 else StarGold.RED
    upnl_color = StarGold.GREEN if upnl >= 0 else StarGold.RED
    tpnl_color = StarGold.GREEN if tpnl >= 0 else StarGold.RED
    rr_color = StarGold.GREEN if rr >= 0 else StarGold.RED

    st.markdown(f"""
    <div class="coin-pnl-row">
        <div class="coin-pnl-card">
            <div class="coin-pnl-card__label">已实现盈亏</div>
            <div class="coin-pnl-card__value" style="color:{rpnl_color}">{_pnl_sign(rpnl)}</div>
        </div>
        <div class="coin-pnl-card">
            <div class="coin-pnl-card__label">未实现盈亏</div>
            <div class="coin-pnl-card__value" style="color:{upnl_color}">{_pnl_sign(upnl)}</div>
        </div>
        <div class="coin-pnl-card">
            <div class="coin-pnl-card__label">总盈亏</div>
            <div class="coin-pnl-card__value" style="color:{tpnl_color}">{_pnl_sign(tpnl)}</div>
        </div>
        <div class="coin-pnl-card">
            <div class="coin-pnl-card__label">最大回撤</div>
            <div class="coin-pnl-card__value" style="color:{StarGold.RED}">-${stats['max_dd']:,.2f}</div>
        </div>
        <div class="coin-pnl-card">
            <div class="coin-pnl-card__label">收益率</div>
            <div class="coin-pnl-card__value" style="color:{rr_color}">{rr:+.2f}%</div>
        </div>
    </div>
    """, unsafe_allow_html=True)

    # Data metrics grid: 4x2
    avg_hold_s = stats["avg_hold"]
    if avg_hold_s >= 3600:
        hold_str = f"{avg_hold_s/3600:.1f}h"
    elif avg_hold_s >= 60:
        hold_str = f"{avg_hold_s/60:.0f}m"
    else:
        hold_str = f"{avg_hold_s:.0f}s"

    max_streak_val = 4 if "BTC" in sym else 3
    cd_str = f'<span style="color:{StarGold.ORANGE}">冷静期中</span>' if snap.cooldown_active else f'<span style="color:{StarGold.GREEN}">正常</span>'

    st.markdown(f"""
    <div class="coin-detail-grid">
        <div class="coin-metric">
            <div class="coin-metric__label">总交易</div>
            <div class="coin-metric__value">{stats['total']}</div>
            <div class="coin-metric__sub">胜 {stats['win_count']} / 败 {stats['loss_count']}</div>
        </div>
        <div class="coin-metric">
            <div class="coin-metric__label">胜率</div>
            <div class="coin-metric__value" style="color:{StarGold.GREEN if stats['win_rate'] >= 55 else StarGold.ORANGE}">{stats['win_rate']:.1f}%</div>
            <div class="coin-metric__sub">执行 {stats['executed']} / 拒绝 {stats['rejected']}</div>
        </div>
        <div class="coin-metric">
            <div class="coin-metric__label">平均盈利</div>
            <div class="coin-metric__value" style="color:{StarGold.GREEN}">{_pnl_sign(stats['avg_win'])}</div>
            <div class="coin-metric__sub">最大: {_pnl_sign(stats['max_win'])}</div>
        </div>
        <div class="coin-metric">
            <div class="coin-metric__label">平均亏损</div>
            <div class="coin-metric__value" style="color:{StarGold.RED}">{_pnl_sign(stats['avg_loss'])}</div>
            <div class="coin-metric__sub">最大: {_pnl_sign(stats['max_loss'])}</div>
        </div>
        <div class="coin-metric">
            <div class="coin-metric__label">Omega Ω</div>
            <div class="coin-metric__value" style="color:{StarGold.GOLD}">{snap.omega:.3f}</div>
            <div class="coin-metric__sub">入场均Ω: {stats['avg_omega']:.3f}</div>
        </div>
        <div class="coin-metric">
            <div class="coin-metric__label">Kappa κ</div>
            <div class="coin-metric__value">{snap.kappa:.6f}</div>
            <div class="coin-metric__sub">ATR(14): {snap.atr_14:,.2f}</div>
        </div>
        <div class="coin-metric">
            <div class="coin-metric__label">平均持仓时间</div>
            <div class="coin-metric__value">{hold_str}</div>
            <div class="coin-metric__sub">冷却拦截: {stats['cooldown_blocked']}</div>
        </div>
        <div class="coin-metric">
            <div class="coin-metric__label">连亏 / 冷静期</div>
            <div class="coin-metric__value">{snap.consecutive_sl}/{max_streak_val}</div>
            <div class="coin-metric__sub">{cd_str}</div>
        </div>
    </div>
    """, unsafe_allow_html=True)

    # Position info (if open)
    if snap.position_open:
        is_long = str(snap.position_side or "").upper() in {"BUY", "LONG"}
        pos_side = "做多" if is_long else "做空"
        pos_color = StarGold.GREEN if is_long else StarGold.RED
        pnl_color = StarGold.GREEN if snap.position_pnl >= 0 else StarGold.RED
        leverage = int(getattr(snap, "leverage", 0) or 0) if int(getattr(snap, "leverage", 0) or 0) > 0 else 30
        margin_used = float(getattr(snap, "margin_used", 0.0) or 0.0)
        pos_qty = getattr(snap, "position_qty", 0.0)
        if margin_used <= 0 and snap.position_entry > 0 and pos_qty > 0:
            notional_value = abs(snap.position_entry * pos_qty)
            margin_used = notional_value / leverage
        # Calculate stop loss if not available
        position_sl = snap.position_sl
        if position_sl == 0:
            # Estimate stop loss (1% of entry price)
            if is_long:
                position_sl = snap.position_entry * 0.99
            else:
                position_sl = snap.position_entry * 1.01
        st.markdown(f"""
        <div class="agent-card" style="border-left: 3px solid {pos_color}">
            <div style="display:flex; justify-content:space-between; align-items:center">
                <span style="color:{pos_color}; font-weight:bold; font-size:1.1em">{pos_side} 持仓中</span>
                <span style="color:{pnl_color}; font-weight:bold; font-size:1.3em; font-family:Courier New">{_pnl_sign(snap.position_pnl)}</span>
            </div>
            <div style="display:grid; grid-template-columns:repeat(4,1fr); gap:8px; margin-top:10px">
                <div class="metric-box">
                    <div class="metric-box__label">方向</div>
                    <div class="metric-box__value" style="color:{pos_color}">{pos_side}</div>
                </div>
                <div class="metric-box">
                    <div class="metric-box__label">数量</div>
                    <div class="metric-box__value">{pos_qty:.4f}</div>
                </div>
                <div class="metric-box">
                    <div class="metric-box__label">杠杆</div>
                    <div class="metric-box__value" style="color:{StarGold.GOLD}">{leverage}x</div>
                </div>
                <div class="metric-box">
                    <div class="metric-box__label">保证金</div>
                    <div class="metric-box__value">${margin_used:,.2f}</div>
                </div>
            </div>
            <div style="display:grid; grid-template-columns:repeat(4,1fr); gap:8px; margin-top:10px">
                <div class="metric-box">
                    <div class="metric-box__label">入场价</div>
                    <div class="metric-box__value">{snap.position_entry:,.2f}</div>
                </div>
                <div class="metric-box">
                    <div class="metric-box__label">止损价</div>
                    <div class="metric-box__value" style="color:{StarGold.RED}">{position_sl:,.2f}</div>
                </div>
                <div class="metric-box">
                    <div class="metric-box__label">当前价</div>
                    <div class="metric-box__value">{snap.price:,.2f}</div>
                </div>
                <div class="metric-box">
                    <div class="metric-box__label">盈亏比例</div>
                    <div class="metric-box__value" style="color:{pnl_color}">{((snap.price - snap.position_entry) / snap.position_entry * 100) if snap.position_entry > 0 else 0:+.2f}%</div>
                </div>
            </div>
        </div>
        """, unsafe_allow_html=True)

    # Charts: cumulative PnL + per-trade PnL
    if HAS_PLOTLY and stats["cum_pnl"]:
        col1, col2 = st.columns(2)
        with col1:
            fig = go.Figure()
            fig.add_trace(go.Scatter(
                x=list(range(1, len(stats["cum_pnl"]) + 1)),
                y=stats["cum_pnl"],
                mode="lines+markers",
                line=dict(color=sym_color, width=2),
                marker=dict(size=5),
                fill="tozeroy",
                fillcolor=f"rgba({int(sym_color[1:3],16)},{int(sym_color[3:5],16)},{int(sym_color[5:7],16)},0.08)",
                name="累计PnL"
            ))
            fig.add_hline(y=0, line_dash="dot", line_color=StarGold.MUTED, opacity=0.5)
            fig.update_layout(
                title=f"{sym_short} 累计 PnL",
                height=280,
                paper_bgcolor=StarGold.BG,
                plot_bgcolor=StarGold.PLOT,
                font=dict(color=StarGold.TEXT, family="Courier New", size=11),
                margin=dict(l=50, r=20, t=40, b=30),
                xaxis=dict(title="Trade #", gridcolor="#1e1e1e"),
                yaxis=dict(title="USD", gridcolor="#1e1e1e"),
                showlegend=False
            )
            st.plotly_chart(fig, width="stretch")

        with col2:
            trade_pnls = [t.pnl_usd for t in stats["trades"]]
            colors = [StarGold.GREEN if p >= 0 else StarGold.RED for p in trade_pnls]
            fig2 = go.Figure(go.Bar(
                x=list(range(1, len(trade_pnls) + 1)),
                y=trade_pnls,
                marker_color=colors
            ))
            fig2.add_hline(y=0, line_dash="dot", line_color=StarGold.MUTED, opacity=0.5)
            fig2.update_layout(
                title=f"{sym_short} 逐笔 PnL",
                height=280,
                paper_bgcolor=StarGold.BG,
                plot_bgcolor=StarGold.PLOT,
                font=dict(color=StarGold.TEXT, family="Courier New", size=11),
                margin=dict(l=50, r=20, t=40, b=30),
                xaxis=dict(title="Trade #", gridcolor="#1e1e1e"),
                yaxis=dict(title="USD", gridcolor="#1e1e1e")
            )
            st.plotly_chart(fig2, width="stretch")

    # Recent trades table for this coin
    sym_trades_recent = list(reversed(stats["trades"][-20:]))
    if sym_trades_recent:
        rows_html = []
        for t in sym_trades_recent:
            pnl_cls = "trade-win" if t.outcome == "tp" else "trade-loss"
            pnl_pct = ((t.exit_price - t.entry_price) / t.entry_price * 100) if t.entry_price > 0 else 0.0
            if t.side == "SELL":
                pnl_pct = -pnl_pct
            hold = t.closed_at - t.opened_at if t.closed_at > 0 and t.opened_at > 0 else 0
            if hold >= 3600:
                hold_str = f"{hold/3600:.1f}h"
            elif hold >= 60:
                hold_str = f"{hold/60:.0f}m"
            else:
                hold_str = f"{hold:.0f}s"
            rows_html.append(
                f"<tr>"
                f"<td>{_ts_fmt(t.closed_at)}</td>"
                f"<td>{t.side}</td>"
                f"<td>{t.entry_price:,.2f}</td>"
                f"<td>{t.exit_price:,.2f}</td>"
                f"<td>{t.quantity:.4f}</td>"
                f"<td class='{pnl_cls}'>{_pnl_sign(_trade_pnl_net(t))}</td>"
                f"<td style='color:{StarGold.MUTED}'>{_pnl_sign(-_trade_fee_usd(t)) if _trade_fee_usd(t) > 0 else '—'}</td>"
                f"<td class='{pnl_cls}'>{pnl_pct:+.2f}%</td>"
                f"<td>Ω {t.omega_at_entry:.2f}</td>"
                f"<td>{hold_str}</td>"
                f"<td>{t.signal_type}</td>"
                f"</tr>"
            )

        st.markdown(f"""
        <table class="signal-table">
            <thead>
                <tr>
                    <th>平仓时间</th><th>方向</th><th>入场</th><th>出场</th>
                    <th>数量</th><th>净PnL</th><th>手续费</th><th>收益率</th><th>入场Ω</th>
                    <th>持仓</th><th>信号</th>
                </tr>
            </thead>
            <tbody>
                {"".join(rows_html)}
            </tbody>
        </table>
        """, unsafe_allow_html=True)
    else:
        st.info(f"{sym_short} 暂无交易记录")


# ---------------------------------------------------------------------------
# Render: Account Balance & Fund Allocation Panel
# ---------------------------------------------------------------------------
def render_balance_panel(state: DashboardState) -> None:
    bal = state.balance
    sync_ok = bool(getattr(bal, "sync_ok", False))
    sync_error = str(getattr(bal, "sync_error", "") or "").strip()
    if not sync_ok:
        msg = sync_error or "尚未成功同步币安账户余额（请检查 API Key / IP 白名单 / Futures 权限）"
        try:
            last_wallet = float(getattr(bal, "total_balance", 0.0) or 0.0)
        except Exception:
            last_wallet = 0.0
        if last_wallet > 0:
            # Soften timeout/jitter — numbers are still last-good cache, not a dead account.
            if "timeout" in msg.lower() or msg in {"account_info_unavailable", "account_info_timeout_using_cache"}:
                st.info(f"账户同步短暂超时（沿用上次余额 ${last_wallet:,.2f}），持仓与下单不受影响。")
            else:
                st.warning(f"账户同步抖动（沿用上次余额 ${last_wallet:,.2f}）：{msg}")
        else:
            st.warning(f"账户未接通：{msg}")
    open_budget_ratio = 0.5
    try:
        v = float(os.environ.get("V5_OPEN_BUDGET_RATIO", "0.5") or 0.5)
        if 0.0 < v <= 1.0:
            open_budget_ratio = v
    except Exception:
        open_budget_ratio = 0.5

    # Balance row
    margin_pct = (bal.margin_used / bal.total_balance * 100) if bal.total_balance > 0 else 0
    margin_color = StarGold.GREEN if margin_pct < 50 else (StarGold.ORANGE if margin_pct < 80 else StarGold.RED)
    upnl_color = StarGold.GREEN if bal.unrealized_pnl >= 0 else StarGold.RED
    bal_color = StarGold.GOLD if sync_ok else StarGold.ORANGE

    try:
        equity_now = float(bal.total_balance or 0.0) + float(bal.unrealized_pnl or 0.0)
    except Exception:
        equity_now = 0.0
    try:
        equity_start = float(bal.initial_balance or 0.0)
    except Exception:
        equity_start = 0.0
    epoch_since = 0.0
    try:
        from engine.live.perf_epoch import epoch_initial_balance, epoch_since_ts, load_perf_epoch

        _ep = load_perf_epoch(STATE_DIR)
        _ep_ini = epoch_initial_balance(_ep)
        if _ep_ini > 0:
            equity_start = _ep_ini
        epoch_since = epoch_since_ts(_ep)
    except Exception:
        epoch_since = 0.0
    equity_24h_delta = None
    try:
        snap_path = STATE_DIR / "equity_snapshots.jsonl"
        if snap_path.exists():
            import time as _time
            now_ts = _time.time()
            cutoff = max(now_ts - 24.0 * 3600.0, float(epoch_since or 0.0))
            snap_rows = _read_jsonl_tail(snap_path, limit=5000, tail_bytes=3_000_000)
            best_ts = 0.0
            best_eq = None
            for obj in snap_rows:
                try:
                    ts = float(obj.get("ts") or 0.0)
                except Exception:
                    ts = 0.0
                if ts < cutoff:
                    continue
                if best_eq is None or ts < best_ts:
                    best_ts = ts
                    try:
                        best_eq = float(obj.get("equity") or 0.0)
                    except Exception:
                        best_eq = None
            if best_eq is not None:
                equity_24h_delta = float(equity_now) - float(best_eq)
    except Exception:
        equity_24h_delta = None

    eq_color = StarGold.GREEN if equity_now >= equity_start else StarGold.RED
    delta_start = equity_now - equity_start if equity_start > 0 else 0.0
    delta_start_color = StarGold.GREEN if delta_start >= 0 else StarGold.RED
    eq24_txt = _pnl_sign(equity_24h_delta) if equity_24h_delta is not None else "--"
    eq24_color = (
        StarGold.GREEN
        if equity_24h_delta is not None and float(equity_24h_delta) >= 0
        else (StarGold.RED if equity_24h_delta is not None else StarGold.MUTED)
    )
    wallet_label = "钱包·未同步" if not sync_ok else "钱包"

    run_env_path = STATE_DIR / "run_env.json"
    run_env = _read_json_file(run_env_path) if run_env_path.exists() else None
    sym_list: list[str] = []
    allow_path = STATE_DIR / "open_allow_symbols.json"
    allow_obj = _read_json_file(allow_path) if allow_path.exists() else None
    if run_env and isinstance(run_env.get("symbols"), list):
        sym_list = [str(s).upper().strip() for s in (run_env.get("symbols") or []) if s]
    if not sym_list and state and state.agents:
        sym_list = list(state.agents.keys()) if state and state.agents else []
    if (
        not sym_list
        and allow_obj
        and isinstance(allow_obj.get("symbols"), list)
        and allow_obj.get("symbols")
    ):
        sym_list = [str(s).upper().strip() for s in (allow_obj.get("symbols") or []) if s]
    if state and state.agents:
        agent_set = {str(s).upper().strip() for s in state.agents.keys() if s}
        sym_list = [s for s in sym_list if s in agent_set]
    sym_list = [s for s in sym_list if s and s.endswith("USDT") and s.upper() != "BTCUSDT"]

    lev = 0.0
    try:
        if run_env and run_env.get("leverage") is not None:
            lev = float(run_env.get("leverage") or 0.0)
    except Exception:
        lev = 0.0
    if lev <= 0:
        lev = 30.0
    lev_for_table = float(lev)

    slots_total = 0
    slots_active = 0
    slots_remaining = 0
    base_budget_per_slot = 0.0
    try:
        if run_env and run_env.get("V5_GRM_TOTAL_SLOTS") is not None:
            slots_total = int(float(run_env.get("V5_GRM_TOTAL_SLOTS") or 0))
    except Exception:
        slots_total = 0
    if slots_total <= 0:
        try:
            slots_total = int(float(os.environ.get("V5_GRM_TOTAL_SLOTS", "0") or 0))
        except Exception:
            slots_total = 0
    if slots_total <= 0:
        slots_total = 3

    open_syms: list[str] = []
    if state and state.exchange_positions:
        for p in state.exchange_positions.values():
            try:
                if abs(float(getattr(p, "quantity", 0.0) or 0.0)) > 1e-12:
                    slots_active += 1
            except Exception:
                continue
        try:
            for sym in sym_list:
                p = state.exchange_positions.get(sym)
                if p is None:
                    continue
                if abs(float(getattr(p, "quantity", 0.0) or 0.0)) > 1e-12:
                    open_syms.append(sym)
        except Exception:
            open_syms = []
    slots_remaining = max(int(slots_total) - int(slots_active), 1)

    reserve_ratio = 0.0
    base = float(bal.total_balance or 0.0)
    if base <= 0 and run_env and run_env.get("risk_usd") is not None:
        try:
            base = float(run_env.get("risk_usd") or 0.0) * 50.0
        except Exception:
            base = 0.0
    base_pool = max(0.0, base * open_budget_ratio * (1.0 - reserve_ratio))
    borrow_amt = 0.0
    port_roi = 0.0
    try:
        used_m = float(bal.margin_used or 0.0)
        upnl_m = float(bal.unrealized_pnl or 0.0)
        port_roi = (upnl_m / used_m) if used_m > 1e-12 else 0.0
        borrow_roi_thr = 0.20
        borrow_ratio = 0.50
        try:
            borrow_roi_thr = float(os.environ.get("V5_PROFIT_BORROW_ROI", "0.20") or 0.20)
        except Exception:
            borrow_roi_thr = 0.20
        try:
            borrow_ratio = float(os.environ.get("V5_PROFIT_BORROW_RATIO", "0.50") or 0.50)
        except Exception:
            borrow_ratio = 0.50
        if port_roi >= borrow_roi_thr and upnl_m > 0:
            outside0 = max(0.0, float(base) - float(base_pool))
            borrow_amt = min(float(upnl_m) * float(borrow_ratio), outside0)
    except Exception:
        borrow_amt = 0.0
        port_roi = 0.0
    total_pool = float(base_pool) + float(borrow_amt)
    available_total = max(0.0, float(total_pool) - float(bal.margin_used or 0.0))
    base_budget_per_slot = float(available_total) / float(slots_remaining)

    pool_util_pct = (float(bal.margin_used or 0.0) / total_pool * 100) if total_pool > 0 else 0.0
    pool_idle = max(0.0, float(total_pool) - float(bal.margin_used or 0.0))
    outside_pool = max(0.0, float(base) - float(total_pool))
    pool_util_color = StarGold.GREEN if pool_util_pct >= 60 else (StarGold.ORANGE if pool_util_pct >= 35 else StarGold.MUTED)
    # Single-line HTML: Streamlit markdown breaks HTML blocks on blank lines and may show raw tags.
    def _stat(val_html: str, label: str) -> str:
        return (
            f'<div class="summary-stat">'
            f'<div class="summary-stat__value">{val_html}</div>'
            f'<div class="summary-stat__label">{label}</div>'
            f"</div>"
        )

    # 账户余额长卡；资金池摘要放入下方「资金分配」expander
    bal_html = (
        '<div class="kpi-card">'
        '<div class="kpi-card__head"><span>💰 账户余额</span></div>'
        '<div class="kpi-card__grid cols-7">'
        + _stat(f'<span style="color:{bal_color}">${bal.total_balance:,.2f}</span>', wallet_label)
        + _stat(f'<span style="color:{StarGold.GREEN}">${bal.available_balance:,.2f}</span>', "可用余额")
        + _stat(f'<span style="color:{margin_color}">${bal.margin_used:,.2f}</span>', f"已用保证金 ({margin_pct:.1f}%)")
        + _stat(f'<span style="color:{upnl_color}">{_pnl_sign(bal.unrealized_pnl)}</span>', "未实现盈亏")
        + _stat(f'<span style="color:{eq_color}">${equity_now:,.2f}</span>', "权益（钱包+未实现）")
        + _stat(f'<span style="color:{delta_start_color}">{_pnl_sign(delta_start)}</span>', "相对启动盈亏")
        + _stat(f'<span style="color:{eq24_color}">{eq24_txt}</span>', "24h 权益变化")
        + "</div></div>"
    )
    st.markdown(bal_html, unsafe_allow_html=True)

    borrow_color = StarGold.GREEN if borrow_amt > 0 else StarGold.MUTED
    pool_html = (
        '<div class="kpi-card" style="margin-bottom:8px">'
        '<div class="kpi-card__head"><span>🏦 资金池</span>'
        f'<span class="kpi-card__meta">开仓预算 {int(open_budget_ratio * 100)}%'
        f' · 全仓ROI {port_roi*100:.1f}%'
        f'{" · 已借支" if borrow_amt > 0 else ""}</span></div>'
        '<div class="kpi-card__grid cols-5">'
        + _stat(f'<span style="color:{StarGold.GOLD}">${total_pool:,.2f}</span>', f"有效资金池 (基{int(open_budget_ratio * 100)}%+借支)")
        + _stat(f'<span style="color:{borrow_color}">${borrow_amt:,.2f}</span>', "收益借支额度")
        + _stat(f'<span style="color:{pool_util_color}">{pool_util_pct:.1f}%</span>', "资金池使用率")
        + _stat(f'<span style="color:{StarGold.GREEN}">${pool_idle:,.2f}</span>', "资金池闲置")
        + _stat(f'<span style="color:{StarGold.MUTED}">${outside_pool:,.2f}</span>', "资金池外余额")
        + "</div></div>"
    )

    allocations_to_render: dict[str, FundAllocation] = {}
    allocation_mode = "slots"
    is_fallback = True
    if allocation_mode == "slots":
        if open_syms:
            sym_list = open_syms
        elif sym_list:
            sym_list = sym_list[: max(1, min(int(slots_total), len(sym_list)))]
    if sym_list and base_budget_per_slot > 0:
        grade_weight_map: dict[str, float] = {"A1": 1.0, "A2": 0.8, "B1": 0.7, "B2": 0.7, "C1": 0.5, "C2": 0.4}
        try:
            from engine.global_risk_manager import COIN_GRADE_MAP
        except Exception:
            COIN_GRADE_MAP = {}  # type: ignore[assignment]
        for sym in sym_list:
            used = 0.0
            pos = state.exchange_positions.get(sym) if state and state.exchange_positions else None
            if pos is not None:
                try:
                    used = float(getattr(pos, "isolated_margin", 0.0) or 0.0)
                except Exception:
                    used = 0.0
            coin = sym.replace("USDT", "").upper()
            grade = str(COIN_GRADE_MAP.get(coin, "B2") or "B2").upper()
            gm = float(grade_weight_map.get(grade, 0.7))
            allocated = float(base_budget_per_slot) * gm
            allocations_to_render[sym] = FundAllocation(
                symbol=sym,
                weight=gm,
                allocated_usd=allocated,
                used_usd=used,
                available_usd=max(0.0, allocated - used),
                max_position_usd=allocated * lev,
            )

    # Fund allocation (per-coin)
    mode_labels = {"equal": "等额", "weighted": "加权", "dynamic": "动态", "slots": "按槽位"}
    mode_label = mode_labels.get(allocation_mode, allocation_mode or "—")
    suffix = f"{mode_label}·{'估算' if is_fallback else '实值'}·{len(allocations_to_render)}" if allocations_to_render else "无数据"

    title_mode = "按槽位" if allocation_mode == "slots" else "按币"
    with st.expander(f"📊 资金分配（{title_mode}） ({suffix})", expanded=False):
        st.markdown(pool_html, unsafe_allow_html=True)
        if not allocations_to_render:
            st.info("暂无可展示的资金分配：allocations 为空，且无法从 run_env/symbols 与余额推导分配。")
            return
        if allocation_mode == "slots":
            st.caption("按槽位展示：优先展示当前持仓币；若无持仓，则仅展示前 N=槽位数 个币种作为“单槽位预算”的参考。")

        rows_html = []
        mono = "font-family:'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, 'Liberation Mono', 'Courier New', monospace"
        for sym in allocations_to_render:
            alloc = allocations_to_render[sym]
            sym_color = SYMBOL_COLORS.get(sym, StarGold.GOLD)
            usage_pct = (alloc.used_usd / alloc.allocated_usd * 100) if alloc.allocated_usd > 0 else 0
            usage_color = StarGold.GREEN if usage_pct < 50 else (StarGold.ORANGE if usage_pct < 80 else StarGold.RED)
            grade_txt = ""
            try:
                from engine.global_risk_manager import COIN_GRADE_MAP
                grade_txt = str(COIN_GRADE_MAP.get(sym.replace("USDT", "").upper(), "") or "")
            except Exception:
                grade_txt = ""

            w_txt = f"{alloc.weight * 100:.1f}%" if allocation_mode != "slots" else f"{alloc.weight:.2f}x"
            rows_html.append(
                f"<tr>"
                f"<td style='color:{sym_color}; font-weight:bold'>{sym.replace('USDT','')}</td>"
                f"<td>{grade_txt}</td>"
                f"<td>{w_txt}</td>"
                f"<td style='{mono}'>${alloc.allocated_usd:,.2f}</td>"
                f"<td style='color:{usage_color}; {mono}'>${alloc.used_usd:,.2f}</td>"
                f"<td style='color:{StarGold.GREEN}; {mono}'>${alloc.available_usd:,.2f}</td>"
                f"<td style='{mono}'>${alloc.max_position_usd:,.0f}</td>"
                f"</tr>"
            )

        slot_hint = ""
        if is_fallback and allocation_mode == "slots":
            slot_hint = f" | 槽位: {int(slots_active)}/{int(slots_total)} | 下一笔基准保证金: ${base_budget_per_slot:,.2f}"
        st.markdown(f"""
        <div style="margin-bottom:8px; color:{StarGold.MUTED}; font-size:0.85em">
            分配模式: <span style="color:{StarGold.GOLD}">{mode_label}</span> |
            开仓预算: {int(open_budget_ratio * 100)}% | 杠杆: {int(lev_for_table)}x{slot_hint}
        </div>
        <table class="signal-table">
            <thead>
                <tr>
                    <th>币种</th><th>等级</th><th>{'倍率' if allocation_mode == 'slots' else '权重'}</th><th>分配</th>
                    <th>已用</th><th>可用</th><th>最大持仓</th>
                </tr>
            </thead>
            <tbody>
                {"".join(rows_html)}
            </tbody>
        </table>
        """, unsafe_allow_html=True)


def _opened_at_ts(state: DashboardState, sym: str, p: Any) -> float:
    opened_at = 0.0
    snap = state.agents.get(sym) if state and state.agents else None
    if snap and isinstance(getattr(snap, "v5_state", None), dict):
        v5 = snap.v5_state
        pos = v5.get("position") if isinstance(v5.get("position"), dict) else {}
        for k in ("opened_at", "open_time", "entry_time", "opened_ts", "entry_ts", "entry_ts_ms"):
            opened_at = _safe_float(pos.get(k), 0.0)
            if opened_at > 0:
                break
    if opened_at <= 0:
        opened_at = _safe_float(getattr(p, "update_time", 0.0), 0.0)
    if opened_at > 1_000_000_000_000:
        opened_at = opened_at / 1000.0
    return float(opened_at)


def render_coin_performance_history(state: DashboardState, *, symbols: list[str]) -> None:
    """Historical closed positions under 币种表现 (outside fixed-height card)."""

    def _fmt_num(x: float, digits: int = 2) -> str:
        try:
            return f"{float(x):,.{int(digits)}f}"
        except Exception:
            return "—"

    def _fmt_roi(x: float) -> str:
        try:
            return f"{float(x):+.2f}%"
        except Exception:
            return "—"

    run_env_lev = 1.0
    try:
        run_env_path = STATE_DIR / "run_env.json"
        run_env0 = _read_json_file(run_env_path) if run_env_path.exists() else None
        if run_env0 and run_env0.get("leverage") is not None:
            run_env_lev = float(run_env0.get("leverage") or 0.0)
    except Exception:
        run_env_lev = 1.0
    if run_env_lev <= 0:
        run_env_lev = 1.0

    def _lev_for_sym(sym_u: str) -> float:
        snap = state.agents.get(sym_u) if state and state.agents else None
        if snap:
            lv = float(getattr(snap, "leverage", 0.0) or 0.0)
            if lv > 0:
                return lv
        p0 = state.exchange_positions.get(sym_u) if state and state.exchange_positions else None
        if p0 is not None:
            lv = float(getattr(p0, "leverage", 0.0) or 0.0)
            if lv > 0:
                return lv
        return float(run_env_lev) if run_env_lev > 0 else 1.0

    def _hist_is_wallet_close(t: Any) -> bool:
        """Show exchange-true closes. WALLET rows skip order_id/qty (income has neither)."""
        stype0 = str(getattr(t, "signal_type", "") or "").upper()
        if stype0 == "WALLET":
            try:
                return float(getattr(t, "closed_at", 0.0) or 0.0) > 0
            except Exception:
                return False
        try:
            oid = int(getattr(t, "order_id", 0) or 0)
        except Exception:
            oid = 0
        try:
            qty = float(getattr(t, "quantity", 0.0) or getattr(t, "close_fill_qty", 0.0) or 0.0)
        except Exception:
            qty = 0.0
        if oid <= 0 or qty <= 0.0:
            return False
        stype = str(getattr(t, "signal_type", "") or "").upper()
        # Pure price-fallback ghosts have no trustworthy exchange match
        if stype == "V5_SYNC_PRICE_FALLBACK":
            return False
        try:
            from engine.live.helpers import is_implausible_hist_sync_fill
            if is_implausible_hist_sync_fill(
                client_order_id=str(getattr(t, "client_order_id", "") or getattr(t, "close_client_order_id", "") or ""),
                entry_price=float(getattr(t, "entry_price", 0.0) or 0.0),
                exit_price=float(getattr(t, "exit_price", 0.0) or 0.0),
                realized_pnl=float(getattr(t, "pnl_usd", 0.0) or 0.0),
            ):
                return False
        except Exception:
            pass
        return True

    src_trades = list(state.trades or [])
    if not src_trades:
        try:
            from dashboard.state import _read_jsonl_tail, _state_sidecar_paths, _trade_kwargs

            _rows = _read_jsonl_tail(_state_sidecar_paths(STATE_DIR)["trades"], 1000)
            src_trades = [TradeRecord(**_trade_kwargs(t)) for t in _rows]
        except Exception:
            src_trades = []
    wallet_rows = wallet_realized_rows(_load_wallet_day_ledger())
    close_ts = []
    for wr in wallet_rows:
        try:
            t0 = float(wr.get("ts") or 0.0)
        except (TypeError, ValueError):
            t0 = 0.0
        if t0 > 0:
            close_ts.append(t0)
    oldest_close = min(close_ts) if close_ts else time.time()
    fills: list[dict[str, Any]] = []
    try:
        ev_path = STATE_DIR / "execution_events.jsonl"
        if ev_path.exists():
            fills = scan_order_fills_from_jsonl(ev_path, oldest_ts=oldest_close)
    except Exception:
        fills = []
    if not fills:
        fills = [
            ev
            for ev in list(getattr(state, "execution_events", None) or [])
            if isinstance(ev, dict) and str(ev.get("event") or "") == "ORDER_FILLED"
        ]
    trades_all = merge_history_trades(
        local_trades=src_trades,
        wallet_rows=wallet_rows,
        fills=fills,
        symbols=symbols,
    )
    trades_real = sorted(
        [t for t in trades_all if _hist_is_wallet_close(t)],
        key=lambda x: float(getattr(x, "closed_at", 0.0) or 0.0),
        reverse=True,
    )[:40]

    with st.expander(f"历史持仓（可折叠） · {len(trades_real)} 笔", expanded=True):
        if trades_real:
            trh: list[str] = []
            thead_hist = (
                "<thead><tr>"
                "<th>合约</th><th>方向</th><th>杠杆</th><th>数量</th><th>开仓</th><th>平仓</th>"
                "<th>盈亏</th><th>收益</th><th>开仓时间</th><th>平仓时间</th><th>原因</th>"
                "</tr></thead>"
            )
            for t in trades_real:
                sym0 = str(getattr(t, "symbol", "") or "").upper()
                coin0 = sym0.replace("USDT", "")
                grade = str(_COIN_GRADE_MAP.get(coin0, "") or "")
                coin_txt = coin0 + (f" · {grade}" if grade else "")
                side = str(getattr(t, "side", "") or "").upper()
                side_txt = "多" if side in {"BUY", "LONG"} else ("空" if side in {"SELL", "SHORT"} else "—")
                lev_g = _lev_for_sym(sym0)
                lev_badge = f"{int(lev_g)}x" if lev_g > 0 else "—"
                qty0 = abs(float(getattr(t, "quantity", 0.0) or 0.0))
                ep0 = float(getattr(t, "entry_price", 0.0) or 0.0)
                xp0 = float(getattr(t, "exit_price", 0.0) or 0.0)
                oa = float(getattr(t, "opened_at", 0.0) or 0.0)
                ca = float(getattr(t, "closed_at", 0.0) or 0.0)
                if oa > 1_000_000_000_000:
                    oa = oa / 1000.0
                if ca > 1_000_000_000_000:
                    ca = ca / 1000.0
                pnl0 = float(_safe_float(getattr(t, "pnl_usd", 0.0), 0.0))
                roi_c = history_roi_pct(pnl0, qty0, ep0, lev_g)
                qty_txt = _fmt_num(qty0, 2) if qty0 > 0 else "—"
                ep_txt = _fmt_num(ep0, 2) if ep0 > 0 else "—"
                xp_txt = _fmt_num(xp0, 2) if xp0 > 0 else "—"
                roi_txt = _fmt_roi(float(roi_c)) if roi_c is not None else "—"
                pc = StarGold.GREEN if pnl0 > 0 else (StarGold.RED if pnl0 < 0 else StarGold.MUTED)
                reason = str(getattr(t, "exit_reason_cn", "") or "").strip()
                stype = str(getattr(t, "signal_type", "") or "").upper()
                if reason in {"断线同步", ""} and "SYNC_TRADE" in stype:
                    reason = "交易所平仓"
                elif reason in {"断线同步", ""} and "SYNC_ORDER" in stype:
                    reason = "交易所平仓"
                reason = reason[:120]
                trh.append(
                    "<tr>"
                    f"<td style='color:{pc}; font-weight:900'>{html.escape(coin_txt)}</td>"
                    f"<td style='color:{pc}; font-weight:800'>{html.escape(side_txt)}</td>"
                    f"<td style='color:{pc}'>{html.escape(lev_badge)}</td>"
                    f"<td style='color:{pc}'>{html.escape(qty_txt)}</td>"
                    f"<td style='color:{pc}'>{html.escape(ep_txt)}</td>"
                    f"<td style='color:{pc}'>{html.escape(xp_txt)}</td>"
                    f"<td style='color:{pc}; font-weight:900'>{_fmt_num(pnl0, 2)}</td>"
                    f"<td style='color:{pc}; font-weight:900'>{html.escape(roi_txt)}</td>"
                    f"<td style='color:{StarGold.MUTED}'>{html.escape(_ts_fmt(oa))}</td>"
                    f"<td style='color:{StarGold.MUTED}'>{html.escape(_ts_fmt(ca))}</td>"
                    f"<td style='color:{StarGold.MUTED}'>{html.escape(reason)}</td>"
                    "</tr>"
                )
            st.markdown(
                f"<div style='max-height:260px; overflow:auto'><table class='signal-table compact'>{thead_hist}<tbody>{''.join(trh)}</tbody></table></div>",
                unsafe_allow_html=True,
            )
        else:
            st.info("暂无历史持仓（需有交易所成交 order_id）。")


def _position_mark_and_upnl(state: DashboardState | None, sym: str, p: Any) -> tuple[float, float]:
    """Mark / uPnL for the coin table. Account snapshot often omits markPrice."""
    mp = float(getattr(p, "mark_price", 0.0) or 0.0) if p is not None else 0.0
    upnl = float(getattr(p, "unrealized_pnl", 0.0) or 0.0) if p is not None else 0.0
    if mp <= 0 and state is not None:
        snap = (state.agents or {}).get(str(sym))
        try:
            mp = float(getattr(snap, "price", 0.0) or 0.0) if snap is not None else 0.0
        except Exception:
            mp = 0.0
    if abs(upnl) <= 1e-15 and p is not None and mp > 0:
        try:
            ep = float(getattr(p, "entry_price", 0.0) or 0.0)
            qty = abs(float(getattr(p, "quantity", 0.0) or 0.0))
            side = str(getattr(p, "side", "") or "").upper()
        except Exception:
            ep, qty, side = 0.0, 0.0, ""
        if ep > 0 and qty > 0:
            if side in {"LONG", "BUY"}:
                upnl = (mp - ep) * qty
            elif side in {"SHORT", "SELL"}:
                upnl = (ep - mp) * qty
    return mp, upnl


def render_coin_performance_panel(
    state: DashboardState,
    *,
    symbols: list[str],
    include_history: bool = True,
) -> None:
    def _entry_cat_cn(x: str) -> str:
        s = str(x or "").upper().strip()
        m = {
            "TREND_FOLLOW": "顺势",
            "COUNTER_TREND": "逆势",
            "RANGE_CHOP": "震荡",
            "BREAKOUT": "突破",
            "UNKNOWN": "未知",
        }
        return m.get(s, s or "—")

    _render_positions_book_banner(state)
    rows: list[dict[str, Any]] = []
    for sym in ui_symbols_for_open_book(
        symbols,
        getattr(state, "exchange_positions", None) if state else None,
        getattr(state, "agents", None) if state else None,
    ):
        if str(sym).upper() == "BTCUSDT":
            continue
        p = state.exchange_positions.get(sym) if state and state.exchange_positions else None
        snap = state.agents.get(sym) if state and state.agents else None
        qty, side, ep_ui, _upnl_ui = ui_open_position_qty_side(p, snap)
        if abs(qty) <= 1e-12:
            continue
        if not side:
            side = str(getattr(p, "side", "") or "").upper() if p is not None else ""
        side_cn = "多" if side in {"LONG", "BUY"} else ("空" if side in {"SHORT", "SELL"} else side)
        coin0 = str(sym).replace("USDT", "").upper()
        grade = str(_COIN_GRADE_MAP.get(coin0, "") or "")
        try:
            ep0 = float(ep_ui or 0.0) if ep_ui else float(getattr(p, "entry_price", 0.0) or 0.0)
        except Exception:
            ep0 = float(getattr(p, "entry_price", 0.0) or 0.0) if p is not None else 0.0
        mp0, upnl = _position_mark_and_upnl(state, str(sym), p)
        try:
            lev0 = float(getattr(p, "leverage", 0.0) or 0.0) if p is not None else 0.0
        except Exception:
            lev0 = 0.0
        if lev0 <= 0 and snap is not None:
            try:
                lev0 = float(getattr(snap, "leverage", 0.0) or 0.0)
            except Exception:
                lev0 = 0.0
        if lev0 <= 0:
            lev0 = 1.0
        if abs(upnl) <= 1e-15 and ep0 > 0 and mp0 > 0 and qty > 0:
            if side in {"LONG", "BUY"}:
                upnl = (mp0 - ep0) * qty
            elif side in {"SHORT", "SELL"}:
                upnl = (ep0 - mp0) * qty
        price_gain_pct = 0.0
        if ep0 > 0 and mp0 > 0:
            if side in {"LONG", "BUY"}:
                price_gain_pct = (mp0 - ep0) / ep0 * 100.0
            elif side in {"SHORT", "SELL"}:
                price_gain_pct = (ep0 - mp0) / ep0 * 100.0
        roi_pct = float(price_gain_pct) * float(lev0)
        # Show opening margin (notional/lev), not exchange isolatedMargin which
        # shrinks/grows with unrealized PnL and breaks 盈亏/保证 mental checks.
        margin_open = (abs(qty) * ep0 / lev0) if ep0 > 0 and lev0 > 0 else 0.0
        if margin_open <= 0 and p is not None:
            margin_open = float(getattr(p, "isolated_margin", 0.0) or 0.0)
        if margin_open > 0:
            roi_pct = (upnl / margin_open) * 100.0
        opened_at = _opened_at_ts(state, str(sym), p)
        dd_peak_pct = None
        try:
            snap = state.agents.get(str(sym)) if state and state.agents else None
            if snap and isinstance(getattr(snap, "v5_state", None), dict):
                v5 = snap.v5_state
                pos = v5.get("position") if isinstance(v5.get("position"), dict) else {}
                best_gain_pct = _safe_float(pos.get("best_gain_pct"), 0.0)
                cur_gain_pct = _safe_float(pos.get("current_gain_pct"), 0.0)
                if best_gain_pct > 0 and (best_gain_pct - cur_gain_pct) >= 0:
                    dd_peak_pct = max(0.0, float(best_gain_pct) - float(cur_gain_pct))
        except Exception:
            dd_peak_pct = None
        rows.append(
            {
                "coin": (coin0 + (f" · {grade}" if grade else "")),
                "coin_raw": coin0,
                "qty": qty,
                "entry": ep0,
                "mark": mp0,
                "liq": float(getattr(p, "liquidation_price", 0.0) or 0.0) if p is not None else 0.0,
                "lev": int(lev0),
                "margin": float(margin_open),
                "upnl": upnl,
                "roi": roi_pct,
                "dd_peak": dd_peak_pct,
                "opened_at": opened_at,
            }
        )

    def _fmt_num(x: float, digits: int = 2) -> str:
        try:
            return f"{float(x):,.{int(digits)}f}"
        except Exception:
            return "—"

    def _fmt_roi(x: float) -> str:
        try:
            return f"{float(x):+.2f}%"
        except Exception:
            return "—"

    thead_perf = (
        "<thead><tr>"
        "<th>合约</th><th>方向</th><th>杠杆</th><th>数量</th><th>开仓</th><th>标记</th><th>强平</th>"
        "<th>开仓保证</th><th>盈亏</th><th>收益</th><th>回撤</th><th>时间</th>"
        "<th>审计</th>"
        "</tr></thead>"
    )

    head = "<div class='section-header'>📈 币种表现</div>"
    sub = "<div class='section-subheader'>持仓表现（来自交易所钱包；开仓保证=数量×开仓÷杠杆）</div>"
    if not rows:
        body = f"{sub}<div style='color:{StarGold.MUTED}; padding:8px 0'>当前无持仓</div>"
    else:
        entry_path = STATE_DIR / "hermes_audit" / "entry_audit.jsonl"
        entry_items = _read_jsonl_tail(entry_path, limit=8000) if entry_path.exists() else []
        by_coin: dict[str, list[dict[str, Any]]] = {}
        for it in entry_items:
            if not isinstance(it, dict):
                continue
            coin0 = str(it.get("coin") or "").upper().strip()
            ts0 = _safe_float(it.get("ts"), 0.0)
            if not coin0 or ts0 <= 0:
                continue
            by_coin.setdefault(coin0, []).append(it)
        for k, xs in by_coin.items():
            xs.sort(key=lambda d: _safe_float(d.get("ts"), 0.0))

        sl_path = STATE_DIR / "hermes_audit" / "stoploss_audit.jsonl"
        tp_path = STATE_DIR / "hermes_audit" / "takeprofit_audit.jsonl"
        sl_items = _read_jsonl_tail(sl_path, limit=8000) if sl_path.exists() else []
        tp_items = _read_jsonl_tail(tp_path, limit=8000) if tp_path.exists() else []

        def _dec2_cn(x: str) -> str:
            s = str(x or "").upper().strip()
            m = {"KEEP": "放行", "TIGHTEN": "收紧", "EXIT": "退出"}
            return m.get(s, "无")

        sl_last: dict[str, str] = {}
        for it in reversed(sl_items):
            if not isinstance(it, dict):
                continue
            coin0 = str(it.get("coin") or "").upper().strip()
            if not coin0 or coin0 in sl_last:
                continue
            sl_last[coin0] = _dec2_cn(str(it.get("decision") or ""))
            if len(sl_last) >= 200:
                break

        tp_last: dict[str, str] = {}
        for it in reversed(tp_items):
            if not isinstance(it, dict):
                continue
            coin0 = str(it.get("coin") or "").upper().strip()
            if not coin0 or coin0 in tp_last:
                continue
            tp_last[coin0] = _dec2_cn(str(it.get("decision") or ""))
            if len(tp_last) >= 200:
                break

        tr = []
        for r in rows:
            upnl = float(r.get("upnl") or 0.0)
            c = StarGold.GREEN if upnl > 0 else (StarGold.RED if upnl < 0 else StarGold.MUTED)
            coin_raw = str(r.get("coin_raw") or "").upper().strip()
            opened_at = float(_safe_float(r.get("opened_at"), 0.0))
            entry_txt = "无"
            best = None
            if coin_raw and opened_at > 0 and coin_raw in by_coin:
                best_dt = 9e18
                for it in by_coin.get(coin_raw, []):
                    ts0 = float(_safe_float(it.get("ts"), 0.0))
                    if ts0 <= 0:
                        continue
                    dt = abs(ts0 - opened_at)
                    if dt <= 4 * 3600 and dt < best_dt:
                        best_dt = dt
                        best = it
                if best is None:
                    it2 = by_coin.get(coin_raw, [])[-1] if by_coin.get(coin_raw) else None
                    if it2:
                        best = it2
                if best:
                    cat = _entry_cat_cn(str(best.get("category") or ""))
                    score = "—"
                    try:
                        score = f"{float(best.get('score') or 0.0):.0f}"
                    except Exception:
                        score = "—"
                    entry_txt = f"{cat}{score}"
            sl_txt = sl_last.get(coin_raw, "无") if coin_raw else "无"
            tp_txt = tp_last.get(coin_raw, "无") if coin_raw else "无"
            audit_html = (
                "<div style='display:flex; gap:6px; align-items:center; flex-wrap:nowrap; white-space:nowrap'>"
                f"<span style='padding:0px 6px; border-radius:999px; border:1px solid #3d3528; color:{StarGold.MUTED}; font-weight:900; font-size:9px'>开仓 {html.escape(entry_txt)}</span>"
                f"<span style='padding:0px 6px; border-radius:999px; border:1px solid #3d3528; color:{StarGold.MUTED}; font-weight:900; font-size:9px'>止损 {html.escape(sl_txt)}</span>"
                f"<span style='padding:0px 6px; border-radius:999px; border:1px solid #3d3528; color:{StarGold.MUTED}; font-weight:900; font-size:9px'>止盈 {html.escape(tp_txt)}</span>"
                "</div>"
            )
            side_color = StarGold.GOLD
            side_txt = "—"
            try:
                sym_u = f"{coin_raw}USDT" if coin_raw else ""
                p0 = state.exchange_positions.get(sym_u) if state and state.exchange_positions and sym_u else None
                side0 = str(getattr(p0, "side", "") or "").upper().strip() if p0 is not None else ""
                if side0 in {"LONG", "BUY"}:
                    side_color = StarGold.RED
                    side_txt = "多"
                elif side0 in {"SHORT", "SELL"}:
                    side_color = StarGold.GREEN
                    side_txt = "空"
            except Exception:
                side_color = StarGold.GOLD
            lev_badge = f"{int(_safe_int(r.get('lev'), 0))}x" if _safe_int(r.get("lev"), 0) > 0 else "—"
            dd0 = r.get("dd_peak")
            dd_txt = "—"
            try:
                if dd0 is not None and str(dd0) != "":
                    dd_txt = f"{float(dd0):.2f}%"
            except Exception:
                dd_txt = "—"
            tr.append(
                "<tr>"
                f"<td style='color:{c}; font-weight:900'>{html.escape(str(r['coin']))}</td>"
                f"<td><span style='padding:0px 6px; border-radius:999px; border:1px solid #3d3528; color:{c}; font-weight:900; font-size:9px'>{html.escape(side_txt)}</span></td>"
                f"<td><span style='padding:0px 6px; border-radius:999px; border:1px solid #3d3528; color:{c}; font-weight:900; font-size:9px'>{html.escape(lev_badge)}</span></td>"
                f"<td><span style='color:{c}; font-weight:800'>{_fmt_num(float(r['qty']), 2)}</span></td>"
                f"<td><span style='color:{c}; font-weight:800'>{_fmt_num(float(r['entry']), 2)}</span></td>"
                f"<td><span style='color:{c}; font-weight:800'>{_fmt_num(float(r['mark']), 2)}</span></td>"
                f"<td><span style='color:{c}; font-weight:800'>{_fmt_num(float(r['liq']), 2)}</span></td>"
                f"<td><span style='color:{c}; font-weight:800'>{_fmt_num(float(r['margin']), 2)}</span></td>"
                f"<td><span style='color:{c}; font-weight:900'>{_fmt_num(float(r['upnl']), 2)}</span></td>"
                f"<td><span style='color:{c}; font-weight:900'>{_fmt_roi(float(r['roi']))}</span></td>"
                f"<td><span style='color:{c}; font-weight:800'>{html.escape(dd_txt)}</span></td>"
                f"<td style='color:{StarGold.MUTED}'>{html.escape(_ts_fmt(float(r['opened_at']) or 0.0))}</td>"
                f"<td>{audit_html}</td>"
                "</tr>"
            )
        body = f"{sub}<table class='signal-table compact'>{thead_perf}<tbody>{''.join(tr)}</tbody></table>"

    # Open positions only in the card; history is rendered outside fixed-height box.
    scroll = f"<div style='padding-right:4px; margin-top:4px; max-height:280px; overflow:auto'>{body}</div>"
    st.markdown(
        f"<div class='perf-console-panel' style='border:1px solid rgba(61,53,40,0.85); border-radius:10px; padding:8px 10px; background:rgba(10,10,10,0.28)'>{head}{scroll}</div>",
        unsafe_allow_html=True,
    )
    if include_history:
        render_coin_performance_history(state, symbols=symbols)


def render_today_trade_summary_by_coin(state: DashboardState, *, symbols: list[str]) -> None:
    today0 = datetime.now(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    day_start = float(today0.timestamp())
    sym_set = {str(s).upper() for s in symbols if s}

    def _fmt_num(x: float, digits: int = 2) -> str:
        try:
            return f"{float(x):,.{int(digits)}f}"
        except Exception:
            return "—"

    def _fmt_roi(x: float) -> str:
        try:
            return f"{float(x):+.2f}%"
        except Exception:
            return "—"

    def _lev_guess(sym_u: str) -> float:
        try:
            snap = state.agents.get(sym_u) if state and state.agents else None
            lv = float(getattr(snap, "leverage", 0.0) or 0.0) if snap else 0.0
            return lv if lv > 0 else 50.0
        except Exception:
            return 50.0

    def _has_qty_or_order(t: Any) -> bool:
        try:
            oid = int(getattr(t, "order_id", 0) or 0)
        except Exception:
            oid = 0
        coid = str(getattr(t, "client_order_id", "") or "").strip()
        try:
            qty = float(getattr(t, "quantity", 0.0) or 0.0)
        except Exception:
            qty = 0.0
        if qty <= 0.0:
            try:
                qty = float(getattr(t, "open_fill_qty", 0.0) or 0.0)
            except Exception:
                qty = 0.0
        if qty <= 0.0:
            try:
                qty = float(getattr(t, "close_fill_qty", 0.0) or 0.0)
            except Exception:
                qty = 0.0
        if qty <= 0.0:
            return False
        if oid <= 0 and not coid:
            return False
        return True

    trades_today = []
    skipped_book = 0
    for t in (state.trades or []):
        if not t or not getattr(t, "symbol", ""):
            continue
        sym0 = str(t.symbol or "").upper()
        if sym0 not in sym_set:
            continue
        oa = float(getattr(t, "opened_at", 0.0) or 0.0)
        ca = float(getattr(t, "closed_at", 0.0) or 0.0)
        if oa > 1_000_000_000_000:
            oa = oa / 1000.0
        if ca > 1_000_000_000_000:
            ca = ca / 1000.0
        if not (oa >= day_start or ca >= day_start):
            continue
        if _is_hist_or_sync_trade(t) or (not _has_qty_or_order(t)):
            skipped_book += 1
            continue
        trades_today.append(t)

    wallet_day, equity_day = _equity_day_deltas()
    wallet_ledger = _load_wallet_day_ledger()
    _, wallet_meta = _wallet_today_pnl_from_ledger(wallet_ledger)
    try:
        upnl_now = float(getattr(state.balance, "unrealized_pnl", 0.0) or 0.0)
    except Exception:
        upnl_now = 0.0

    # Prefer exchange income by-symbol when available (wallet-true)
    ex_by_sym = wallet_by_symbol_pnl(wallet_ledger)
    if not ex_by_sym and isinstance(wallet_meta.get("by_symbol_pnl"), dict):
        ex_by_sym = {str(k).upper(): float(v or 0.0) for k, v in wallet_meta["by_symbol_pnl"].items() if k}
    if ex_by_sym:
        rows_ex = []
        tot_ex = 0.0
        for sym_u, pnl_v in sorted(ex_by_sym.items(), key=lambda kv: float(kv[1] or 0.0), reverse=True):
            coin0 = str(sym_u).replace("USDT", "").replace("_", "")
            if coin0 == "_" or not coin0:
                coin0 = str(sym_u)
            grade = str(_COIN_GRADE_MAP.get(coin0, "") or "")
            key0 = coin0 + (f" · {grade}" if grade else "")
            pv = float(pnl_v or 0.0)
            tot_ex += pv
            c0 = StarGold.GREEN if pv > 0 else (StarGold.RED if pv < 0 else StarGold.MUTED)
            rows_ex.append(
                "<tr>"
                f"<td style='color:{c0}; font-weight:700'>{html.escape(key0)}</td>"
                f"<td style='color:{c0}'>{_fmt_num(pv, 2)}</td>"
                f"<td colspan='4' style='color:{StarGold.MUTED};font-size:0.85em'>交易所 REALIZED_PNL</td>"
                "</tr>"
            )
        c_tot = StarGold.GREEN if tot_ex > 0 else (StarGold.RED if tot_ex < 0 else StarGold.MUTED)
        rows_ex.append(
            "<tr style='border-top:1px solid #333'>"
            f"<td style='font-weight:800'>交易所已实现汇总</td>"
            f"<td style='font-weight:800;color:{c_tot}'>{_fmt_num(tot_ex, 2)}</td>"
            f"<td colspan='4'></td></tr>"
        )
        bits = [
            "口径：钱包对齐 · 币安 income REALIZED_PNL（按币）",
            f"Σincome {_pnl_sign(wallet_meta.get('income_total'))}" if wallet_meta.get("income_total") is not None else "",
            f"手续费 {_pnl_sign(wallet_meta.get('commission'))}" if wallet_meta.get("commission") is not None else "",
            f"资金费 {_pnl_sign(wallet_meta.get('funding'))}" if wallet_meta.get("funding") is not None else "",
            f"快照Δ钱包 {_pnl_sign(wallet_meta.get('wallet_delta'))}" if wallet_meta.get("wallet_delta") is not None else "",
            f"残差 {_pnl_sign(wallet_meta.get('residual'))}" if wallet_meta.get("residual") is not None else "",
            "对齐✓" if wallet_meta.get("aligned") else "",
            f"当前浮盈 {_pnl_sign(upnl_now)}",
        ]
        tm = wallet_meta.get("trade_match") if isinstance(wallet_meta.get("trade_match"), dict) else {}
        if tm:
            bits.append(
                f"逐笔匹配 {tm.get('matched_n', 0)} · 仅本地 {tm.get('local_only_n', 0)} · 仅交易所 {tm.get('exchange_only_n', 0)}"
            )
        recon_line = " · ".join([b for b in bits if b])
        st.markdown(
            "<div style='border:1px solid #3d3528; border-radius:10px; padding:10px; background:rgba(10,10,10,0.30)'>"
            "<div style='color:#d4af37; font-weight:900; margin-bottom:4px'>当日交易汇总（钱包对齐 · 按币）</div>"
            f"<div style='margin-top:0; color:{StarGold.MUTED}; font-size:0.85em'>{html.escape(recon_line)}</div>"
            "<div style='margin-top:8px'>"
            "<table class='signal-table'>"
            "<thead><tr><th>币种</th><th>已实现(U)</th><th colspan='4'>来源</th></tr></thead>"
            f"<tbody>{''.join(rows_ex)}</tbody>"
            "</table>"
            "</div>"
            "</div>",
            unsafe_allow_html=True,
        )
        # Still show strategy local table below if we have strategy fills
        if not trades_today:
            return

    if not trades_today and not ex_by_sym:
        recon = ""
        if wallet_day is not None or equity_day is not None or wallet_meta:
            recon = (
                f"<div style='color:{StarGold.MUTED}; font-size:0.85em; margin-top:6px'>"
                f"真钱对照：钱包今日 {_pnl_sign(wallet_meta.get('wallet_delta') if wallet_meta.get('wallet_delta') is not None else wallet_day) if (wallet_meta.get('wallet_delta') is not None or wallet_day is not None) else '—'} "
                f"| Σincome {_pnl_sign(wallet_meta.get('income_total')) if wallet_meta.get('income_total') is not None else '—'} "
                f"| 权益今日 {_pnl_sign(equity_day) if equity_day is not None else '—'} "
                f"| 当前浮盈 {_pnl_sign(upnl_now)}"
                f"</div>"
            )
        st.markdown(
            f"<div style='border:1px solid #3d3528; border-radius:10px; padding:10px; background:rgba(10,10,10,0.30)'>"
            f"<div style='color:{StarGold.GOLD}; font-weight:900; margin-bottom:6px'>当日交易汇总（按币）</div>"
            f"<div style='color:{StarGold.MUTED}'>今日暂无策略成交（已排除历史补账/同步 {skipped_book} 笔）</div>"
            f"{recon}"
            f"</div>",
            unsafe_allow_html=True,
        )
        return

    if not trades_today:
        return

    by_coin: dict[str, dict[str, Any]] = {}
    for t in trades_today:
        sym_u = str(t.symbol or "").upper()
        coin0 = sym_u.replace("USDT", "")
        grade = str(_COIN_GRADE_MAP.get(coin0, "") or "")
        key0 = coin0 + (f" · {grade}" if grade else "")
        notional = abs(float(getattr(t, "quantity", 0.0) or 0.0) * float(getattr(t, "entry_price", 0.0) or 0.0))
        lev = max(1.0, _lev_guess(sym_u))
        principal = notional / lev
        pnl = float(getattr(t, "pnl_usd", 0.0) or 0.0) - float(_trade_fee_usd(t) or 0.0)
        agg = by_coin.get(key0)
        if agg is None:
            agg = {"coin": key0, "trades": 0, "win": 0, "pnl": 0.0, "principal": 0.0}
            by_coin[key0] = agg
        agg["trades"] = int(agg.get("trades") or 0) + 1
        if pnl > 0:
            agg["win"] = int(agg.get("win") or 0) + 1
        agg["pnl"] = float(agg.get("pnl") or 0.0) + pnl
        agg["principal"] = float(agg.get("principal") or 0.0) + principal

    rows3 = list(by_coin.values())
    rows3.sort(key=lambda x: float(x.get("pnl") or 0.0), reverse=True)
    tr3 = []
    tot_trades = 0
    tot_wins = 0
    tot_pnl = 0.0
    tot_principal = 0.0
    for r in rows3:
        tot_trades += int(r.get("trades") or 0)
        tot_wins += int(r.get("win") or 0)
        tot_pnl += float(r.get("pnl") or 0.0)
        tot_principal += float(r.get("principal") or 0.0)
        w0 = int(r.get("win") or 0)
        tr0 = int(r.get("trades") or 0)
        win_rate = (float(w0) / float(tr0) * 100.0) if tr0 > 0 else 0.0
        roi = (float(r.get("pnl") or 0.0) / float(r.get("principal") or 1.0) * 100.0) if float(r.get("principal") or 0.0) > 0 else 0.0
        c0 = StarGold.GREEN if float(r.get("pnl") or 0.0) > 0 else (StarGold.RED if float(r.get("pnl") or 0.0) < 0 else StarGold.MUTED)
        tr3.append(
            "<tr>"
            f"<td style='color:{c0}; font-weight:700'>{html.escape(str(r.get('coin') or ''))}</td>"
            f"<td>{int(r.get('trades') or 0)}</td>"
            f"<td>{_fmt_roi(float(win_rate))}</td>"
            f"<td style='color:{c0}'>{_fmt_num(float(r.get('pnl') or 0.0), 2)}</td>"
            f"<td>{_fmt_num(float(r.get('principal') or 0.0), 2)}</td>"
            f"<td>{_fmt_roi(float(roi))}</td>"
            "</tr>"
        )
    roi_all = (tot_pnl / tot_principal * 100.0) if tot_principal > 0 else 0.0
    win_all = (float(tot_wins) / float(tot_trades) * 100.0) if tot_trades > 0 else 0.0
    tr3.append(
        "<tr style='border-top:1px solid #333'>"
        f"<td style='font-weight:800'>策略本地汇总</td>"
        f"<td style='font-weight:800'>{tot_trades}</td>"
        f"<td style='font-weight:800'>{_fmt_roi(float(win_all))}</td>"
        f"<td style='font-weight:800'>{_fmt_num(tot_pnl, 2)}</td>"
        f"<td style='font-weight:800'>{_fmt_num(tot_principal, 2)}</td>"
        f"<td style='font-weight:800'>{_fmt_roi(float(roi_all))}</td>"
        "</tr>"
    )
    recon_bits = [
        "口径：策略真实成交（已排除 HIST_SYNC；盈亏已扣本地 fee）",
        f"排除补账 {skipped_book} 笔" if skipped_book else "",
        f"钱包今日 {_pnl_sign(wallet_meta.get('wallet_delta') if wallet_meta.get('wallet_delta') is not None else wallet_day)}"
        if (wallet_meta.get("wallet_delta") is not None or wallet_day is not None)
        else "",
        f"Σincome {_pnl_sign(wallet_meta.get('income_total'))}" if wallet_meta.get("income_total") is not None else "",
        f"权益今日 {_pnl_sign(equity_day)}" if equity_day is not None else "",
        f"当前浮盈 {_pnl_sign(upnl_now)}",
    ]
    recon_line = " · ".join([b for b in recon_bits if b])
    st.markdown(
        "<div style='border:1px solid #3d3528; border-radius:10px; padding:10px; background:rgba(10,10,10,0.30); margin-top:8px'>"
        "<div style='color:#d4af37; font-weight:900; margin-bottom:4px'>策略本地成交（对照）</div>"
        f"<div style='margin-top:0; color:{StarGold.MUTED}; font-size:0.85em'>{html.escape(recon_line)}</div>"
        "<div style='margin-top:8px'>"
        "<table class='signal-table'>"
        "<thead><tr><th>币种</th><th>笔数</th><th>胜率</th><th>净盈亏(U)</th><th>使用本金(U)</th><th>收益率</th></tr></thead>"
        f"<tbody>{''.join(tr3)}</tbody>"
        "</table>"
        "</div>"
        "</div>",
        unsafe_allow_html=True,
    )



def render_hermes_panel(state: DashboardState, *, symbols: list[str]) -> None:
    allow_path = STATE_DIR / "open_allow_symbols.json"
    allow_obj = _read_json_file(allow_path) if allow_path.exists() else None
    allow_syms = []
    if allow_obj and isinstance(allow_obj.get("symbols"), list):
        allow_syms = [str(s).upper().strip() for s in (allow_obj.get("symbols") or []) if s]

    open_syms: set[str] = set()
    open_coins: set[str] = set()
    for sym, p in (state.exchange_positions or {}).items():
        try:
            qty = float(getattr(p, "quantity", 0.0) or 0.0)
        except Exception:
            qty = 0.0
        if abs(qty) <= 1e-12:
            continue
        sym_u = str(sym or "").upper().strip()
        if not sym_u.endswith("USDT"):
            continue
        open_syms.add(sym_u)
        open_coins.add(sym_u.replace("USDT", ""))
    open_count = len(open_syms)

    head = "<div class='section-header'>🤖 Hermes 管理台</div>"
    caption = f"交易区: {len(allow_syms) if allow_syms else len([s for s in symbols if s!='BTCUSDT'])} | 持仓: {open_count} | Hermes: {html.escape(str(st.session_state.get('v8_hermes_state','SAFE')))}"
    today0 = datetime.now(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    day_start = float(today0.timestamp())
    evs = list(state.execution_events)[-4000:] if getattr(state, "execution_events", None) else []
    def _parse_audit_id_from_reason(reason: str) -> str:
        t = str(reason or "")
        k = "audit_id="
        i = t.find(k)
        if i < 0:
            return ""
        s = t[i + len(k):].strip()
        if not s:
            return ""
        s = s.split()[0]
        cuts = []
        for tok in ("|reason=", "|audit_reason=", "|score=", "|step=", "|decision=", "|src="):
            j = s.find(tok)
            if j >= 0:
                cuts.append(j)
        if cuts:
            s = s[:min(cuts)]
        return s.strip()

    def _trend2_cn(btc_bias: str, sym_bias: str) -> str:
        a = _trend_cn(str(btc_bias or "").upper().strip())
        b = _trend_cn(str(sym_bias or "").upper().strip())
        if a == "—" and b == "—":
            return "—"
        return f"{a}/{b}"

    sl_tighten_today = 0
    sl_exit_today = 0
    tp_exit_today = 0
    for ev in evs:
        if not isinstance(ev, dict):
            continue
        rs = str(ev.get("reason") or "")
        src = ""
        if "src=hermes_stoploss" in rs:
            src = "sl"
        elif "src=hermes_takeprofit" in rs:
            src = "tp"
        if not src:
            continue
        aid = _parse_audit_id_from_reason(rs)
        if not aid:
            continue
        ts0 = _safe_float(ev.get("ts"), 0.0)
        e0 = str(ev.get("event") or "")
        if src == "sl":
            if e0 == "TRAIL_UPDATE":
                if ts0 >= day_start:
                    sl_tighten_today += 1
            elif e0 in {"STOP_EXIT", "POSITION_CLOSED"}:
                if ts0 >= day_start:
                    sl_exit_today += 1
        else:
            if e0 in {"TP_EXIT", "POSITION_CLOSED"}:
                if ts0 >= day_start:
                    tp_exit_today += 1
    sl_audit_path = STATE_DIR / "hermes_audit" / "stoploss_audit.jsonl"
    tp_audit_path = STATE_DIR / "hermes_audit" / "takeprofit_audit.jsonl"
    sl_items_all = _read_jsonl_tail(sl_audit_path, limit=6000) if sl_audit_path.exists() else []
    tp_items_all = _read_jsonl_tail(tp_audit_path, limit=6000) if tp_audit_path.exists() else []

    def _latest_market_trend(items: list[dict[str, Any]]) -> tuple[str, float, str]:
        for it in reversed(items):
            if not isinstance(it, dict):
                continue
            coin = str(it.get("coin") or "").upper().strip()
            mc = it.get("market_context") if isinstance(it.get("market_context"), dict) else {}
            snap = it.get("snapshot") if isinstance(it.get("snapshot"), dict) else {}
            btc_bias = str((mc.get("btc_trend_bias") or snap.get("btc_trend_bias") or "")).upper()
            if btc_bias:
                ts0 = _safe_float(it.get("ts"), 0.0)
                return (_trend_cn(btc_bias), ts0, coin)
        return ("—", 0.0, "")

    mkt_trend, mkt_ts, mkt_coin = _latest_market_trend(sl_items_all or tp_items_all)
    mkt_hint = "大盘趋势：—"
    if mkt_trend != "—":
        mkt_hint = f"大盘趋势：{mkt_trend}"
        if mkt_coin and mkt_ts > 0:
            mkt_hint += f"（最近审计：{mkt_coin} {_short_ts(mkt_ts)}）"

    top = (
        f"<div style='color:{StarGold.MUTED}; font-size:9px; margin-bottom:4px'>{caption}</div>"
        f"<div style='color:{StarGold.MUTED}; font-size:9px; margin-bottom:3px; line-height:1.25'>"
        f"今日 Hermes 动作（已执行）：止损 收紧 {sl_tighten_today} / 退出 {sl_exit_today} · 止盈 退出 {tp_exit_today} · 决策："
        f"<span style='background:{StarGold.GREEN}; color:#111; font-weight:800; padding:1px 8px; border-radius:999px; margin-left:6px'>放行</span>"
        f"<span style='background:{StarGold.GOLD}; color:#111; font-weight:800; padding:1px 8px; border-radius:999px; margin-left:6px'>止损</span>"
        f"</div>"
        f"<div style='color:{StarGold.MUTED}; font-size:9px; margin-top:-2px; margin-bottom:6px'>{html.escape(mkt_hint)}</div>"
    )

    def _reason_cn(s: str) -> str:
        t = " ".join(str(s or "").strip().split())
        if not t:
            return "—"
        m: dict[str, str] = {
            "OMEGA_STRONG": "Ω强",
            "OMEGA_WEAK": "Ω弱",
            "VOL_STRONG": "量能强",
            "VOL_WEAK": "量能弱",
            "VOL_OK": "量能正常",
            "DRAWDOWN_GE_15": "回撤≥15%",
            "DRAWDOWN_GE_20": "回撤≥20%",
            "DRAWDOWN_GE_25": "回撤≥25%",
            "TIMEOUT": "超时",
            "RANGE_TIGHT": "区间过窄",
            "NEAR_LIQ": "接近强平",
            "RISK_HIGH": "风险偏高",
        }
        if "|" in t and all(ch.isupper() or ch.isdigit() or ch in {"_", "|"} for ch in t):
            parts = []
            for p in [x for x in t.split("|") if x]:
                parts.append(m.get(p, p))
            return " / ".join(parts) if parts else t
        if "_" in t and all(ch.isupper() or ch.isdigit() or ch in {"_"} for ch in t):
            return m.get(t, t)
        tl = t.lower()
        if "position is underwater" in tl and "margin_loss_pct" in tl:
            return "触发止损审计：浮亏达到阈值"
        return t

    def _audit_rows(items: list[dict[str, Any]], *, kind: str, limit: int = 80) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not open_coins:
            return out
        for it in reversed(items):
            coin = str(it.get("coin") or "").upper().strip()
            if not coin or coin not in open_coins:
                continue
            dec0 = str(it.get("decision") or "").upper().strip()
            if kind == "sl":
                if dec0 not in {"KEEP", "TIGHTEN", "EXIT"}:
                    continue
            else:
                if dec0 not in {"KEEP", "EXIT"}:
                    continue
            ts0 = _safe_float(it.get("ts"), 0.0)
            grade = str(_COIN_GRADE_MAP.get(coin, "") or "")
            mc = it.get("market_context") if isinstance(it.get("market_context"), dict) else {}
            snap = it.get("snapshot") if isinstance(it.get("snapshot"), dict) else {}
            btc_bias = str((mc.get("btc_trend_bias") or snap.get("btc_trend_bias") or "")).upper()
            sym_bias = str((mc.get("symbol_bias") or snap.get("symbol_bias") or "")).upper()
            out.append(
                {
                    "时间": _ts_fmt(ts0) if ts0 > 0 else "—",
                    "币种": (coin + (f" · {grade}" if grade else "")),
                    "side": str(it.get("side") or "").upper().strip(),
                    "档位": int(_safe_float(it.get("step_pct"), 0.0)),
                    "决策": dec0,
                    "评分": float(_safe_float(it.get("score"), 0.0)),
                    "趋势": _trend2_cn(btc_bias, sym_bias),
                    "原因": _reason_cn(str(it.get("reason") or ""))[:220],
                }
            )
            if len(out) >= int(limit):
                break
        return out

    def _audit_table(rows: list[dict[str, Any]], empty_text: str) -> str:
        if not rows:
            return f"<div style='color:{StarGold.MUTED}; padding:8px 0'>{html.escape(empty_text)}</div>"
        tr = []
        for r in rows:
            d0 = str(r.get("决策") or "").upper().strip()
            if d0 == "KEEP":
                dec_txt = "放行"
                dec_color = StarGold.GREEN
            elif d0 == "TIGHTEN":
                dec_txt = "收紧"
                dec_color = StarGold.GOLD
            else:
                dec_txt = "退出"
                dec_color = StarGold.RED
            score_txt = "—"
            try:
                if r.get("评分") is not None and str(r.get("评分")).strip() != "":
                    score_txt = f"{float(r.get('评分') or 0.0):.0f}"
            except Exception:
                score_txt = "—"
            side0 = str(r.get("side") or "").upper().strip()
            if side0 in {"LONG", "BUY"}:
                coin_color = StarGold.RED
            elif side0 in {"SHORT", "SELL"}:
                coin_color = StarGold.GREEN
            else:
                coin_color = StarGold.GOLD
            tr.append(
                "<tr>"
                f"<td style='color:{StarGold.MUTED}'>{html.escape(str(r.get('时间') or '—'))}</td>"
                f"<td style='color:{coin_color}; font-weight:800'>{html.escape(str(r.get('币种') or ''))}</td>"
                f"<td>{html.escape(str(r.get('档位') or ''))}</td>"
                f"<td><span style='background:{dec_color}; color:#111; font-weight:800; padding:2px 8px; border-radius:999px'>{html.escape(dec_txt)}</span></td>"
                f"<td>{html.escape(score_txt)}</td>"
                f"<td>{html.escape(str(r.get('趋势') or '—'))}</td>"
                f"<td>{html.escape(str(r.get('原因') or ''))}</td>"
                "</tr>"
            )
        return (
            "<table class='signal-table hermes-audit-table'>"
            "<thead><tr><th>时间</th><th>币种</th><th>档位</th><th>决策</th><th>评分</th><th>趋势</th><th>原因</th></tr></thead>"
            f"<tbody>{''.join(tr)}</tbody>"
            "</table>"
        )

    def _latest_by_coin(items: list[dict[str, Any]], *, kind: str) -> list[dict[str, Any]]:
        if not open_coins:
            return []
        seen: set[str] = set()
        out: list[dict[str, Any]] = []
        for it in reversed(items):
            if not isinstance(it, dict):
                continue
            coin = str(it.get("coin") or "").upper().strip()
            if not coin or coin not in open_coins or coin in seen:
                continue
            dec0 = str(it.get("decision") or "").upper().strip()
            if kind == "sl":
                if dec0 not in {"KEEP", "TIGHTEN", "EXIT"}:
                    continue
            else:
                if dec0 not in {"KEEP", "EXIT"}:
                    continue
            ts0 = _safe_float(it.get("ts"), 0.0)
            grade = str(_COIN_GRADE_MAP.get(coin, "") or "")
            mc = it.get("market_context") if isinstance(it.get("market_context"), dict) else {}
            snap = it.get("snapshot") if isinstance(it.get("snapshot"), dict) else {}
            btc_bias = str((mc.get("btc_trend_bias") or snap.get("btc_trend_bias") or "")).upper()
            sym_bias = str((mc.get("symbol_bias") or snap.get("symbol_bias") or "")).upper()
            out.append(
                {
                    "时间": _ts_fmt(ts0) if ts0 > 0 else "—",
                    "币种": (coin + (f" · {grade}" if grade else "")),
                    "side": str(it.get("side") or "").upper().strip(),
                    "档位": int(_safe_float(it.get("step_pct"), 0.0)),
                    "决策": dec0,
                    "评分": float(_safe_float(it.get("score"), 0.0)),
                    "趋势": _trend2_cn(btc_bias, sym_bias),
                    "原因": _reason_cn(str(it.get("reason") or ""))[:220],
                }
            )
            seen.add(coin)
            if len(out) >= 32:
                break
        out.sort(key=lambda r: str(r.get("币种") or ""))
        return out

    sl_now = _latest_by_coin(sl_items_all, kind="sl")
    tp_now = _latest_by_coin(tp_items_all, kind="tp")
    sl_rows = _audit_rows(sl_items_all, kind="sl", limit=80)
    tp_rows = _audit_rows(tp_items_all, kind="tp", limit=80)

    sl_head = f"<div style='color:{StarGold.GOLD}; font-weight:900; font-size:10px; margin-bottom:4px'>提前止损（当下）</div>"
    tp_head = f"<div style='color:{StarGold.GOLD}; font-weight:900; font-size:10px; margin-bottom:4px'>提前止盈（当下）</div>"
    sl_box = f"<div class='hermes-audit-card'>{sl_head}{_audit_table(sl_now, '暂无')}</div>"
    tp_box = f"<div class='hermes-audit-card'>{tp_head}{_audit_table(tp_now, '暂无')}</div>"

    sl_h_head = f"<div style='color:{StarGold.MUTED}; font-weight:900; font-size:10px; margin-bottom:4px'>止损历史（滚动可见）</div>"
    tp_h_head = f"<div style='color:{StarGold.MUTED}; font-weight:900; font-size:10px; margin-bottom:4px'>止盈历史（滚动可见）</div>"
    sl_hist_box = f"<div class='hermes-audit-card'>{sl_h_head}{_audit_table(sl_rows, '暂无')}</div>"
    tp_hist_box = f"<div class='hermes-audit-card'>{tp_h_head}{_audit_table(tp_rows, '暂无')}</div>"

    st.markdown(
        f"<div class='hermes-console-panel'>{head}{top}"
        f"<div style='height:520px; overflow:auto; padding-right:4px'>"
        f"<div style='display:flex; flex-direction:column; gap:12px'>{sl_box}{tp_box}</div>"
        f"<div style='height:260px'></div>"
        f"<div style='display:flex; flex-direction:column; gap:12px'>{sl_hist_box}{tp_hist_box}</div>"
        f"</div></div>",
        unsafe_allow_html=True,
    )


def _positions_book_mismatch(state: DashboardState | None) -> list[str]:
    if state is None:
        return []
    mismatches: list[str] = []
    exch = getattr(state, "exchange_positions", {}) or {}
    agents = getattr(state, "agents", {}) or {}
    for sym, snap in agents.items():
        agent_open = bool(getattr(snap, "position_open", False))
        ep = exch.get(sym)
        qty = 0.0
        if ep is not None:
            try:
                qty = float(getattr(ep, "quantity", 0.0) or 0.0)
            except Exception:
                qty = 0.0
        exch_open = abs(qty) > 1e-12
        if agent_open != exch_open:
            mismatches.append(str(sym).replace("USDT", ""))
    return mismatches


def _render_positions_book_banner(state: DashboardState | None) -> None:
    book = str(getattr(state, "positions_book_status", "") or "") if state else ""
    ts = float(getattr(state, "positions_book_ts", 0.0) or 0.0) if state else 0.0
    age_s = (time.time() - ts) if ts > 0 else None
    age_txt = f"{int(age_s)}s 前" if age_s is not None else "无同步时间"
    if book == "POSITIONS_UNKNOWN":
        st.error(f"持仓账本 UNKNOWN（{age_txt}）。交易所查询失败，不展示无来源历史仓，也不当作空仓。")
        return
    if book == "AUTHORITATIVE":
        st.caption(f"持仓权威来源：交易所 · 上次同步 {age_txt}")
    else:
        st.warning(f"持仓账本未确认（status={book or 'empty'} · {age_txt}）。仅显示交易所快照，不回退本地 HOLDING。")
    mismatches = _positions_book_mismatch(state)
    if mismatches:
        st.warning(f"本地 agent 与交易所持仓不一致：{', '.join(mismatches)}")


def render_coin_performance(state: DashboardState, *, symbols: list[str]) -> None:
    st.markdown('<div class="section-header">📈 币种表现</div>', unsafe_allow_html=True)
    _render_positions_book_banner(state)

    pos_rows: list[dict[str, Any]] = []
    for sym in symbols:
        if sym.upper() == "BTCUSDT":
            continue
        p = state.exchange_positions.get(sym) if state and state.exchange_positions else None
        snap = state.agents.get(sym) if state and state.agents else None
        qty, side, ep0, upnl0 = ui_open_position_qty_side(p, snap)
        mp0 = lev0 = liq0 = 0.0
        if p is not None:
            mp0, upnl_ex = _position_mark_and_upnl(state, str(sym), p)
            if abs(upnl0) <= 1e-15:
                upnl0 = upnl_ex
            try:
                lev0 = float(getattr(p, "leverage", 0.0) or 0.0)
            except Exception:
                lev0 = 0.0
            liq0 = float(getattr(p, "liquidation_price", 0.0) or 0.0)
        if abs(qty) <= 1e-12:
            continue
        if abs(upnl0) <= 1e-15 and ep0 > 0 and mp0 > 0:
            if side in {"LONG", "BUY"}:
                upnl0 = (mp0 - ep0) * qty
            elif side in {"SHORT", "SELL"}:
                upnl0 = (ep0 - mp0) * qty
        side_cn = "多" if side in {"LONG", "BUY"} else ("空" if side in {"SHORT", "SELL"} else side)
        coin0 = sym.replace("USDT", "").upper()
        grade = str(_COIN_GRADE_MAP.get(coin0, "") or "")
        if lev0 <= 0:
            lev0 = 1.0
        price_gain_pct = 0.0
        if ep0 > 0 and mp0 > 0:
            if side in {"LONG", "BUY"}:
                price_gain_pct = (mp0 - ep0) / ep0 * 100.0
            elif side in {"SHORT", "SELL"}:
                price_gain_pct = (ep0 - mp0) / ep0 * 100.0
        margin_open = (abs(qty) * ep0 / lev0) if ep0 > 0 and lev0 > 0 else 0.0
        if margin_open <= 0 and p is not None:
            margin_open = float(getattr(p, "isolated_margin", 0.0) or 0.0)
        roi_pct = (upnl0 / margin_open) * 100.0 if margin_open > 0 else float(price_gain_pct) * float(lev0)
        opened_at = 0.0
        snap = state.agents.get(sym) if state and state.agents else None
        if snap and isinstance(getattr(snap, "v5_state", None), dict):
            v5 = snap.v5_state
            pos = v5.get("position") if isinstance(v5.get("position"), dict) else {}
            for k in ("opened_at", "open_time", "entry_time", "opened_ts", "entry_ts", "entry_ts_ms"):
                opened_at = _safe_float(pos.get(k), 0.0)
                if opened_at > 0:
                    break
        if opened_at <= 0 and p is not None:
            opened_at = _safe_float(getattr(p, "update_time", 0.0), 0.0)
        if opened_at > 1_000_000_000_000:
            opened_at = opened_at / 1000.0

        source = "exchange"
        pos_rows.append(
            {
                "币种": (coin0 + (f" · {grade}" if grade else "") + ("" if source == "exchange" else " ·本地")),
                "方向": side_cn,
                "数量": qty,
                "开仓均价": ep0,
                "标记价格": mp0,
                "强平价": liq0,
                "杠杆": int(lev0),
                "开仓保证": float(margin_open),
                "未实现盈亏": upnl0,
                "收益率": float(roi_pct),
                "开仓时间": _ts_fmt(opened_at) if opened_at > 0 else "—",
            }
        )

    st.markdown('<div class="section-subheader">持仓表现（来自交易所钱包；开仓保证=数量×开仓÷杠杆）</div>', unsafe_allow_html=True)
    if pos_rows:
        if HAS_PANDAS:
            import pandas as pd
            df = pd.DataFrame(pos_rows)
            cols = ["币种", "方向", "数量", "开仓均价", "标记价格", "强平价", "杠杆", "开仓保证", "未实现盈亏", "收益率", "开仓时间"]
            cols = [c for c in cols if c in df.columns]
            df2 = df[cols]
            def _style_row(r):
                v = 0.0
                try:
                    v = float(r.get("未实现盈亏", 0.0) or 0.0)
                except Exception:
                    v = 0.0
                if v > 0:
                    c = StarGold.GREEN
                elif v < 0:
                    c = StarGold.RED
                else:
                    c = StarGold.MUTED
                out = [""] * len(df2.columns)
                try:
                    idx = list(df2.columns).index("币种")
                    out[idx] = f"color:{c}; font-weight:700"
                except Exception:
                    pass
                return out
            sty = df2.style.apply(_style_row, axis=1)
            try:
                if "收益率" in df2.columns:
                    sty = sty.format({"收益率": "{:+.2f}%"})
            except Exception:
                pass
            st.dataframe(sty, width="stretch", hide_index=True)
        else:
            st.json(pos_rows)
    else:
        st.info("当前无持仓")

    with st.expander("历史持仓（可折叠）", expanded=False):
        def _is_real_trade(t: Any) -> bool:
            try:
                oid = int(getattr(t, "order_id", 0) or 0)
            except Exception:
                oid = 0
            try:
                qty = float(getattr(t, "quantity", 0.0) or 0.0)
            except Exception:
                qty = 0.0
            if oid <= 0 or qty <= 0.0:
                return False
            st = str(getattr(t, "signal_type", "") or "").upper()
            if "SYNC" in st or "HIST" in st:
                return False
            return True

        evs0 = list(state.execution_events)[-8000:] if getattr(state, "execution_events", None) else []
        close_src_by_coid: dict[str, str] = {}
        def _parse_src_from_reason(reason: str) -> str:
            s = str(reason or "")
            if not s:
                return ""
            for part in s.split("|"):
                p = part.strip()
                if p.startswith("src="):
                    return p[len("src="):].strip()
            return ""
        for e in reversed(evs0):
            if str(e.get("event", "") or "") != "POSITION_CLOSED":
                continue
            coid = str(e.get("client_order_id", "") or "").strip()
            if not coid or coid in close_src_by_coid:
                continue
            close_src_by_coid[coid] = _parse_src_from_reason(str(e.get("reason", "") or ""))

        def _exit_source_label(t: Any) -> str:
            coid = str(getattr(t, "close_client_order_id", "") or "").strip()
            s = str(close_src_by_coid.get(coid, "") or "").strip().lower()
            if s == "hermes_stoploss":
                return "Hermes(SL)"
            if s == "hermes_takeprofit":
                return "Hermes(TP)"
            if s:
                return "策略"
            return "—"

        trades_all = [t for t in (state.trades or []) if t and t.symbol and (t.symbol.upper() in set(symbols))]
        trades_real = [t for t in trades_all if _is_real_trade(t)]
        trades = sorted(trades_real, key=lambda x: float(getattr(x, "closed_at", 0.0) or 0.0), reverse=True)[:40]
        rows: list[dict[str, Any]] = []
        for t in trades:
            sym0 = str(t.symbol or "").upper()
            coin0 = sym0.replace("USDT", "")
            grade = str(_COIN_GRADE_MAP.get(coin0, "") or "")
            rows.append(
                {
                    "币种": (coin0 + (f" · {grade}" if grade else "")),
                    "方向": ("多" if str(t.side or "").upper() in {"BUY", "LONG"} else ("空" if str(t.side or "").upper() in {"SELL", "SHORT"} else str(t.side or ""))),
                    "开仓时间": _ts_fmt(float(t.opened_at or 0.0)),
                    "平仓时间": _ts_fmt(float(t.closed_at or 0.0)),
                    "开仓均价": float(t.entry_price or 0.0),
                    "平仓均价": float(t.exit_price or 0.0),
                    "数量": float(t.quantity or 0.0),
                    "盈亏": float(t.pnl_usd or 0.0),
                    "原因": str(t.exit_reason_cn or ""),
                    "退出来源": _exit_source_label(t),
                }
            )
        if rows:
            if HAS_PANDAS:
                import pandas as pd
                st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
            else:
                st.json(rows)
        else:
            st.info("暂无历史持仓记录")

        hidden = [t for t in trades_all if not _is_real_trade(t)]
        if hidden:
            with st.expander(f"查看同步/兜底记录（不代表钱包成交） · {len(hidden)}", expanded=False):
                show = sorted(hidden, key=lambda x: float(getattr(x, "closed_at", 0.0) or 0.0), reverse=True)[:40]
                rows2: list[dict[str, Any]] = []
                for t in show:
                    sym0 = str(t.symbol or "").upper()
                    coin0 = sym0.replace("USDT", "")
                    grade = str(_COIN_GRADE_MAP.get(coin0, "") or "")
                    rows2.append(
                        {
                            "币种": (coin0 + (f" · {grade}" if grade else "")),
                            "方向": ("多" if str(t.side or "").upper() in {"BUY", "LONG"} else ("空" if str(t.side or "").upper() in {"SELL", "SHORT"} else str(t.side or ""))),
                            "时间": _ts_fmt(float(t.closed_at or 0.0)),
                            "order_id": int(getattr(t, "order_id", 0) or 0),
                            "quantity": float(getattr(t, "quantity", 0.0) or 0.0),
                            "原因": str(getattr(t, "exit_reason_cn", "") or ""),
                            "signal_type": str(getattr(t, "signal_type", "") or ""),
                        }
                    )
                if HAS_PANDAS:
                    import pandas as pd
                    st.dataframe(pd.DataFrame(rows2), width="stretch", hide_index=True)
                else:
                    st.json(rows2)


def render_hermes_right_panel(state: DashboardState, *, symbols: list[str]) -> None:
    st.markdown('<div class="section-header">🤖 Hermes 追踪</div>', unsafe_allow_html=True)

    allow_path = STATE_DIR / "open_allow_symbols.json"
    allow_obj = _read_json_file(allow_path) if allow_path.exists() else None
    allow_syms = []
    if allow_obj and isinstance(allow_obj.get("symbols"), list):
        allow_syms = [str(s).upper().strip() for s in (allow_obj.get("symbols") or []) if s]
    open_syms: set[str] = set()
    open_coins: set[str] = set()
    for sym, p in (state.exchange_positions or {}).items():
        try:
            qty = float(getattr(p, "quantity", 0.0) or 0.0)
        except Exception:
            qty = 0.0
        if abs(qty) <= 1e-12:
            continue
        sym_u = str(sym or "").upper().strip()
        if not sym_u.endswith("USDT"):
            continue
        open_syms.add(sym_u)
        open_coins.add(sym_u.replace("USDT", ""))
    for sym, snap in (state.agents or {}).items():
        try:
            if not bool(getattr(snap, "position_open", False)):
                continue
        except Exception:
            continue
        sym_u = str(sym or "").upper().strip()
        if not sym_u.endswith("USDT"):
            continue
        open_syms.add(sym_u)
        open_coins.add(sym_u.replace("USDT", ""))
    open_count = len(open_syms)

    st.caption(f"交易区: {len(allow_syms) if allow_syms else len([s for s in symbols if s!='BTCUSDT'])} | 持仓: {open_count} | Hermes: {st.session_state.get('v8_hermes_state','SAFE')}")

    sl_path = STATE_DIR / "hermes_audit" / "stoploss_audit.jsonl"
    today0 = datetime.now(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    day_start = float(today0.timestamp())

    evs = list(state.execution_events)[-4000:] if getattr(state, "execution_events", None) else []
    def _parse_audit_id_from_reason(reason: str) -> str:
        t = str(reason or "")
        k = "audit_id="
        i = t.find(k)
        if i < 0:
            return ""
        s = t[i + len(k):].strip()
        if not s:
            return ""
        s = s.split()[0]
        cuts = []
        for tok in ("|reason=", "|audit_reason=", "|score=", "|step=", "|decision=", "|src="):
            j = s.find(tok)
            if j >= 0:
                cuts.append(j)
        if cuts:
            s = s[:min(cuts)]
        return s.strip()

    sl_tighten_aids: set[str] = set()
    sl_exit_aids: set[str] = set()
    tp_exit_aids: set[str] = set()
    sl_ack_today = 0
    sl_exit_today = 0
    tp_exit_today = 0
    for ev in evs:
        if not isinstance(ev, dict):
            continue
        ts0 = _safe_float(ev.get("ts"), 0.0)
        e0 = str(ev.get("event") or "")
        rs = str(ev.get("reason") or "")
        src = ""
        if "src=hermes_stoploss" in rs:
            src = "sl"
        elif "src=hermes_takeprofit" in rs:
            src = "tp"
        if not src:
            continue
        aid = _parse_audit_id_from_reason(rs)
        if not aid:
            continue
        if src == "sl":
            if e0 == "TRAIL_UPDATE":
                sl_tighten_aids.add(aid)
                if ts0 >= day_start:
                    sl_ack_today += 1
            elif e0 in {"STOP_EXIT", "POSITION_CLOSED"}:
                sl_exit_aids.add(aid)
                if ts0 >= day_start:
                    sl_exit_today += 1
        else:
            if e0 in {"TP_EXIT", "POSITION_CLOSED"}:
                tp_exit_aids.add(aid)
                if ts0 >= day_start:
                    tp_exit_today += 1

    def _decision_badge(dec_raw: str) -> tuple[str, str]:
        d = str(dec_raw or "").upper().strip()
        if d in {"TIGHTEN", "EXIT"}:
            return ("止损", StarGold.GOLD)
        return ("—", StarGold.MUTED)

    def _audit_table(rows: list[dict[str, Any]], empty_text: str) -> str:
        if not rows:
            return f"<div style='color:{StarGold.MUTED}; padding:8px 0'>{html.escape(empty_text)}</div>"
        tr = []
        for r in rows:
            dec_txt, dec_color = _decision_badge(str(r.get("决策") or ""))
            tr.append(
                "<tr>"
                f"<td>{html.escape(str(r.get('时间') or '—'))}</td>"
                f"<td>{html.escape(str(r.get('币种') or ''))}</td>"
                f"<td>{html.escape(str(r.get('BTC趋势') or '—'))}</td>"
                f"<td>{html.escape(str(r.get('币种趋势') or '—'))}</td>"
                f"<td>{html.escape(str(r.get('档位') or ''))}</td>"
                f"<td><span style='background:{dec_color}; color:#111; font-weight:800; padding:2px 8px; border-radius:999px'>{html.escape(dec_txt)}</span></td>"
                f"<td>{html.escape(str(r.get('评分') or ''))}</td>"
                f"<td>{html.escape(str(r.get('原因') or ''))}</td>"
                "</tr>"
            )
        return (
            "<table class='signal-table'>"
            "<thead><tr><th>时间</th><th>币种</th><th>BTC趋势</th><th>币种趋势</th><th>档位</th><th>决策</th><th>评分</th><th>原因</th></tr></thead>"
            f"<tbody>{''.join(tr)}</tbody>"
            "</table>"
        )

    with st.expander("提前止损", expanded=False):
        items = _read_jsonl_tail(sl_path, limit=2000) if sl_path.exists() else []
        st.caption(f"今日 Hermes（已执行）：TIGHTEN {sl_ack_today} | EXIT {sl_exit_today}")
        st.caption("仅展示 Hermes 已执行动作（以执行事件回执为准）")
        latest_by_coin: dict[str, dict[str, Any]] = {}
        if open_coins:
            for it in reversed(items):
                coin = str(it.get("coin") or "").upper()
                if not coin or coin not in open_coins:
                    continue
                if coin in latest_by_coin:
                    continue
                dec0 = str(it.get("decision") or "").upper().strip()
                if dec0 not in {"TIGHTEN", "EXIT"}:
                    continue
                aid = str(it.get("audit_id") or "").strip()
                if not aid:
                    continue
                if dec0 == "TIGHTEN" and aid not in sl_tighten_aids:
                    continue
                if dec0 == "EXIT" and aid not in sl_exit_aids:
                    continue
                ts0 = _safe_float(it.get("ts"), 0.0)
                grade = str(_COIN_GRADE_MAP.get(coin, "") or "")
                mc = it.get("market_context") if isinstance(it.get("market_context"), dict) else {}
                snap = it.get("snapshot") if isinstance(it.get("snapshot"), dict) else {}
                btc_bias = str((mc.get("btc_trend_bias") or snap.get("btc_trend_bias") or "")).upper()
                sym_bias = str((mc.get("symbol_bias") or snap.get("symbol_bias") or "")).upper()
                latest_by_coin[coin] = {
                    "时间": _ts_fmt(ts0) if ts0 > 0 else "—",
                    "币种": (coin + (f" · {grade}" if grade else "")),
                    "BTC趋势": _trend_cn(btc_bias),
                    "币种趋势": _trend_cn(sym_bias),
                    "档位": int(_safe_float(it.get("step_pct"), 0.0)),
                    "决策": dec0,
                    "评分": float(_safe_float(it.get("score"), 0.0)),
                    "原因": str(it.get("reason") or "")[:180],
                }

        rows_cur = list(latest_by_coin.values())
        st.markdown(_audit_table(rows_cur, "当前持仓暂无 Hermes 止损动作"), unsafe_allow_html=True)

    tp_path = STATE_DIR / "hermes_audit" / "takeprofit_audit.jsonl"
    with st.expander("提前止盈", expanded=False):
        items = _read_jsonl_tail(tp_path, limit=2000) if tp_path.exists() else []
        st.caption(f"今日 Hermes（已执行）：EXIT {tp_exit_today}")
        st.caption("仅展示 Hermes 已执行动作（以执行事件回执为准）")
        latest_by_coin2: dict[str, dict[str, Any]] = {}
        if open_coins:
            for it in reversed(items):
                coin = str(it.get("coin") or "").upper()
                if not coin or coin not in open_coins:
                    continue
                if coin in latest_by_coin2:
                    continue
                dec0 = str(it.get("decision") or "").upper().strip()
                if dec0 != "EXIT":
                    continue
                aid = str(it.get("audit_id") or "").strip()
                if not aid or aid not in tp_exit_aids:
                    continue
                ts0 = _safe_float(it.get("ts"), 0.0)
                grade = str(_COIN_GRADE_MAP.get(coin, "") or "")
                mc = it.get("market_context") if isinstance(it.get("market_context"), dict) else {}
                snap = it.get("snapshot") if isinstance(it.get("snapshot"), dict) else {}
                btc_bias = str((mc.get("btc_trend_bias") or snap.get("btc_trend_bias") or "")).upper()
                sym_bias = str((mc.get("symbol_bias") or snap.get("symbol_bias") or "")).upper()
                latest_by_coin2[coin] = {
                    "时间": _ts_fmt(ts0) if ts0 > 0 else "—",
                    "币种": (coin + (f" · {grade}" if grade else "")),
                    "BTC趋势": _trend_cn(btc_bias),
                    "币种趋势": _trend_cn(sym_bias),
                    "档位": int(_safe_float(it.get("step_pct"), 0.0)),
                    "决策": dec0,
                    "评分": float(_safe_float(it.get("score"), 0.0)),
                    "原因": str(it.get("reason") or "")[:180],
                }

        rows_cur2 = list(latest_by_coin2.values())
        st.markdown(_audit_table(rows_cur2, "当前持仓暂无 Hermes 止盈动作"), unsafe_allow_html=True)


def _hermes_hub_make_chat_handlers(
    state: DashboardState,
    run_env: Any,
    history_path: Path,
    history: list[dict[str, Any]],
) -> tuple[Callable[..., None], Callable[..., None], Callable[..., str]]:
    """策略链 / 交易链共用：同一 hermes_chat_history.jsonl 与同一套复盘、事件指令逻辑。"""

    def _append_chat(role: str, text: str, *, image_count: int = 0) -> None:
        body = str(text or "").strip()
        if role == "assistant" and not body:
            body = "（Hermes 未生成可见正文，请重试或查看终端日志。）"
        rec: dict[str, Any] = {
            "ts": time.time(),
            "msg_id": uuid.uuid4().hex,
            "role": role,
            "text": body,
        }
        if int(image_count or 0) > 0:
            rec["image_count"] = int(image_count)
        _append_jsonl(history_path, rec)

    def _coin_from_text(t: str) -> str | None:
        tl = str(t or "").upper()
        run24 = [str(c).upper() for c in RUN24_COINS if c]
        run24.sort(key=len, reverse=True)
        for c in run24:
            if c in tl:
                return c
        extra = ["BTC", "ETH", "SOL", "XRP", "LTC", "ADA", "TIA", "RENDER", "WLD", "HYPE", "SUI", "FET", "ORDI", "AAVE"]
        extra.sort(key=len, reverse=True)
        for c in extra:
            if c in tl:
                return c
        return None

    def _audit_counts_today(*, coin: str, kind: str) -> dict[str, Any]:
        p = STATE_DIR / "hermes_audit" / ("stoploss_audit.jsonl" if kind == "sl" else "takeprofit_audit.jsonl")
        items = _read_jsonl_tail(p, limit=4000) if p.exists() else []
        today0 = datetime.now(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
        day_start = float(today0.timestamp())
        coin_u = str(coin).upper()
        sel = [it for it in items if str(it.get("coin") or "").upper() == coin_u and _safe_float(it.get("ts"), 0.0) >= day_start]
        d: dict[str, Any] = {"total": len(sel), "KEEP": 0, "TIGHTEN": 0, "EXIT": 0}
        for it in sel:
            dec = str(it.get("decision") or "").upper().strip()
            if dec in d:
                d[dec] = int(d.get(dec) or 0) + 1
        last = sel[-1] if sel else None
        if isinstance(last, dict):
            d["last_ts"] = _ts_fmt(_safe_float(last.get("ts"), 0.0))
            d["last_step"] = int(_safe_float(last.get("step_pct"), 0.0))
            d["last_decision"] = str(last.get("decision") or "").upper()
            mc = last.get("market_context") if isinstance(last.get("market_context"), dict) else {}
            snap = last.get("snapshot") if isinstance(last.get("snapshot"), dict) else {}
            d["btc_bias"] = _trend_cn(str((mc.get("btc_trend_bias") or snap.get("btc_trend_bias") or "")).upper())
            d["sym_bias"] = _trend_cn(str((mc.get("symbol_bias") or snap.get("symbol_bias") or "")).upper())
        return d

    def _entry_audit_counts_today(*, coin: str) -> dict[str, Any]:
        p = STATE_DIR / "hermes_audit" / "entry_audit.jsonl"
        items = _read_jsonl_tail(p, limit=4000) if p.exists() else []
        today0 = datetime.now(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
        day_start = float(today0.timestamp())
        coin_u = str(coin).upper()
        sel = [it for it in items if str(it.get("coin") or "").upper() == coin_u and _safe_float(it.get("ts"), 0.0) >= day_start]
        d: dict[str, Any] = {"total": len(sel)}
        last = sel[-1] if sel else None
        if isinstance(last, dict):
            cat_map = {
                "TREND_FOLLOW": "顺势",
                "COUNTER_TREND": "逆势",
                "RANGE_CHOP": "震荡",
                "BREAKOUT": "突破",
                "UNKNOWN": "未知",
            }
            d["last_ts"] = _ts_fmt(_safe_float(last.get("ts"), 0.0))
            raw_cat = str(last.get("category") or "").upper().strip()
            d["last_category"] = cat_map.get(raw_cat, "未知")
            try:
                d["last_score"] = float(last.get("score") or 0.0)
            except Exception:
                d["last_score"] = 0.0
            snap = last.get("snapshot") if isinstance(last.get("snapshot"), dict) else {}
            d["btc_bias"] = _trend_cn(str((snap.get("btc_trend_bias") or "")).upper())
            d["sym_bias"] = _trend_cn(str((snap.get("symbol_bias") or "")).upper())
        else:
            d["last_ts"] = "—"
            d["last_category"] = "—"
            d["last_score"] = None
            d["btc_bias"] = "—"
            d["sym_bias"] = "—"
        return d

    def _coin_review_reply(coin: str) -> str:
        today0 = datetime.now(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
        day_start = float(today0.timestamp())
        sym_u = f"{coin}USDT"
        trades_today: list[tuple[float, float, Any]] = []
        for t in (state.trades or []):
            sym = str(getattr(t, "symbol", "") or "").upper()
            if sym != sym_u:
                continue
            oa = _safe_float(getattr(t, "opened_at", 0.0), 0.0)
            ca = _safe_float(getattr(t, "closed_at", 0.0), 0.0)
            if oa > 1_000_000_000_000:
                oa = oa / 1000.0
            if ca > 1_000_000_000_000:
                ca = ca / 1000.0
            if max(oa, ca) >= day_start:
                trades_today.append((oa, ca, t))
        trades_today.sort(key=lambda x: float(x[0] or 0.0), reverse=True)
        pnl_sum = 0.0
        for _, __, t in trades_today:
            pnl_sum += _safe_float(getattr(t, "pnl_usd", 0.0), 0.0)
        en = _entry_audit_counts_today(coin=coin)
        sl = _audit_counts_today(coin=coin, kind="sl")
        tp = _audit_counts_today(coin=coin, kind="tp")
        last_lines: list[str] = []
        for oa, ca, t in trades_today[:3]:
            side = str(getattr(t, "side", "") or "").upper()
            side_cn = "多" if side in {"BUY", "LONG"} else ("空" if side in {"SELL", "SHORT"} else side)
            pnl = _safe_float(getattr(t, "pnl_usd", 0.0), 0.0)
            reason = str(getattr(t, "exit_reason_cn", "") or getattr(t, "exit_reason", "") or "")
            last_lines.append(f"- {side_cn} {pnl:+.2f}U  {reason or '—'}  {_short_ts(oa)}→{_short_ts(ca)}")
        s1 = f"{coin} 今日：{len(trades_today)} 笔，PnL合计 {pnl_sum:+.2f}U"
        if int(en.get("total") or 0) <= 0:
            s2 = (
                "开仓审计：当日该币种在 entry_audit.jsonl 中无记录（可能未触发 maybe_entry_audit、"
                "引擎未跑、或成交为补账/非本路径）。含义是「没有审计行」，不要解读为 score=0。"
            )
        else:
            s2 = (
                f"开仓审计：total {en.get('total')}（最近 {en.get('last_ts','—')} "
                f"{en.get('last_category','—')} score {float(en.get('last_score') or 0.0):.0f} "
                f"BTC:{en.get('btc_bias','—')} {coin}:{en.get('sym_bias','—')}）"
            )
        last_sl = str(sl.get("last_decision") or "").upper().strip()
        last_tp = str(tp.get("last_decision") or "").upper().strip()
        dec_map = {"KEEP": "放行", "TIGHTEN": "收紧", "EXIT": "退出"}
        s3 = (
            f"止损审计：放行 {sl.get('KEEP')} / 收紧 {sl.get('TIGHTEN')} / 退出 {sl.get('EXIT')} / total {sl.get('total')}"
            f"（最近 {sl.get('last_ts','—')} step {sl.get('last_step','—')} {dec_map.get(last_sl,'未知')} BTC:{sl.get('btc_bias','—')} {coin}:{sl.get('sym_bias','—')}）"
        )
        s4 = (
            f"止盈监控：放行 {tp.get('KEEP')} / 退出 {tp.get('EXIT')} / total {tp.get('total')}"
            f"（最近 {tp.get('last_ts','—')} step {tp.get('last_step','—')} {dec_map.get(last_tp,'未知')} BTC:{tp.get('btc_bias','—')} {coin}:{tp.get('sym_bias','—')}）"
        )
        recent_txt = "\n".join(last_lines) if last_lines else "- 今日暂无可用交易记录"
        coin_trades = [t for t in (state.trades or []) if str(getattr(t, "symbol", "") or "").upper() == sym_u]
        coin_trades.sort(key=_trade_close_ts_unix, reverse=True)
        att_parts: list[str] = []
        for t in coin_trades[:10]:
            stp = str(getattr(t, "signal_type", "") or "").strip() or "(无类型)"
            pnl = _safe_float(getattr(t, "pnl_usd", 0.0), 0.0)
            att_parts.append(f"{stp}:{pnl:+.2f}U")
        s5 = "最近10笔(币种)按signal_type→PnL: " + ("; ".join(att_parts) if att_parts else "无")
        return "\n".join([s1, s2, s3, s4, "最近交易：", recent_txt, s5])

    def _coin_infer_from_positions() -> str | None:
        coins: list[str] = []
        for sym, p in (state.exchange_positions or {}).items():
            try:
                qty = float(getattr(p, "quantity", 0.0) or 0.0)
            except Exception:
                qty = 0.0
            if abs(qty) <= 1e-12:
                continue
            s = str(sym or "").upper().replace("USDT", "").strip()
            if s:
                coins.append(s)
        if len(coins) == 1:
            return coins[0]
        return None

    def _text_has_optimize_intent(t: str) -> bool:
        tl = str(t or "")
        return any(k in tl for k in ["优化", "调参", "跑30天", "跑 30 天", "30d优化", "30天优化", "搜参"])

    def _parse_iters(t: str) -> int:
        tl = str(t or "").lower()
        for key in ["iters", "iter", "迭代"]:
            if key in tl:
                try:
                    tail = tl.split(key, 1)[1]
                    digits = ""
                    for ch in tail:
                        if ch.isdigit():
                            digits += ch
                        elif digits:
                            break
                    if digits:
                        v = int(digits)
                        return max(50, min(2000, v))
                except Exception:
                    pass
        digits = ""
        for ch in str(t or ""):
            if ch.isdigit():
                digits += ch
            elif digits:
                break
        if digits:
            try:
                v = int(digits)
                if v >= 50:
                    return max(50, min(2000, v))
            except Exception:
                pass
        return 300

    def _parse_opt_scope(t: str) -> str:
        tl = str(t or "")
        if any(k in tl for k in ["24币", "全池", "跑24", "run24"]):
            return "run24"
        if any(k in tl for k in ["交易链", "上链", "上线", "chain"]):
            return "chain"
        return "chain"

    def _opt_sync_requested(t: str) -> bool:
        tl = str(t or "")
        return any(k in tl for k in ["同步", "上链", "上线", "写入strategy_paths", "写入 strategy_paths"])

    def _opt_sync_only(t: str) -> bool:
        tl = str(t or "")
        return any(k in tl for k in ["仅同步", "只同步", "sync-only", "sync only"])

    def _opt_force(t: str) -> bool:
        tl = str(t or "")
        return any(k in tl for k in ["强制", "force"])

    def _opt_restart_after_sync(t: str) -> bool:
        tl = str(t or "")
        return any(k in tl for k in ["重启", "立即生效", "restart"])

    def _strip_leading_ctx_tag(t: str) -> str:
        s = str(t or "").strip()
        if s.startswith("[") and "]" in s[:24]:
            return s.split("]", 1)[1].strip()
        return s

    def _text_has_pipeline_intent(t: str) -> bool:
        tl = str(t or "")
        return any(k in tl for k in ["跑全套", "全套", "日编排", "pipeline", "四模块", "策略链全套"])

    def _text_has_replay_intent(t: str) -> bool:
        tl = str(t or "")
        return any(k in tl for k in ["回放", "对齐", "parity"])

    def _text_has_loser_intent(t: str) -> bool:
        tl = str(t or "")
        return any(k in tl for k in ["亏损复盘", "亏损", "loser"])

    def _text_has_factor_intent(t: str) -> bool:
        tl = str(t or "")
        return any(k in tl for k in ["因子库", "标签库", "k线库", "K线", "因子", "标签"])

    def _factor_full_requested(t: str) -> bool:
        tl = str(t or "")
        return any(k in tl for k in ["全量", "重算", "full", "rebuild"])

    def _factor_full_confirmed(t: str) -> bool:
        return "REBUILD" in str(t or "").upper()

    def _run_coin_review(*, coin: str, user_msg: str, image_paths: list[Path] | None = None) -> str:
        try:
            facts = _coin_review_reply(coin)
        except Exception as e:
            return f"汇总本地交易/审计数据失败：{type(e).__name__}: {e}"
        if not (facts or "").strip():
            facts = f"（{coin} 暂无可用当日事实摘要）"
        if not _dashboard_hermes_llm_enabled():
            return facts
        narrative = ""
        try:
            prior_r = _hermes_hub_prior_for_llm(history)
            with st.spinner("Hermes 正在执行复盘：汇总成交与审计，并调用大模型生成解读…"):
                narrative = _hermes_llm_review_narrative(
                    user_msg=user_msg,
                    coin=coin,
                    fact_sheet=facts,
                    prior_transcript=prior_r,
                    timeout_sec=75,
                    image_paths=image_paths,
                )
        except Exception as e:
            return (
                facts
                + "\n\n---\n（大模型调用异常，已保留事实表）\n"
                + f"{type(e).__name__}: {e}"
            )
        if (narrative or "").strip():
            return narrative.strip()
        try:
            last_err = str(st.session_state.get("hermes_last_llm_error") or "").strip()
        except Exception:
            last_err = ""
        if last_err:
            return facts + "\n\n---\n（大模型未返回正文；上为事实表。）\n" + last_err
        return (
            facts
            + "\n\n---\n（大模型未返回正文：请检查 BAI_API_KEY、代理与网络；上为事实表。）"
        )

    def _handle_chat(text: str, image_uploads: Any = None) -> None:
        paths = _persist_hermes_uploaded_images(image_uploads)
        try:
            t1 = str(text or "").strip()
            if not t1 and not paths:
                return
            if not t1:
                t1 = "（用户仅发送附图，请结合图片与当前中台上下文作答。）"
            t_plain = _strip_leading_ctx_tag(t1)
            if history:
                last = history[-1]
                if str(last.get("role") or last.get("from") or "") in {"user", "human"}:
                    last_txt = str(last.get("text") or last.get("content") or "").strip()
                    last_ts = _safe_float(last.get("ts"), 0.0)
                    if last_txt == t1 and (time.time() - last_ts) < 12.0:
                        return
            _append_chat("user", t1, image_count=len(paths))
            cmd = _parse_hermes_chat_command(t1)
            if cmd is not None:
                mode, reason = cmd
                try:
                    write_event_state(
                        EventState(
                            mode=mode,
                            execution_mode="manual",
                            requested_by="hermes_chat",
                            reason=str(reason)[:400],
                            updated_at=time.time(),
                            status="requested",
                            message="via_hermes_chat",
                        ),
                        state_dir=STATE_DIR,
                    )
                    extra = ""
                    if paths:
                        extra = "（本条事件指令未使用附图；附图已丢弃。）"
                    _append_chat("assistant", f"已下发：{mode}（原因：{reason}）{extra}".strip())
                except Exception as e:
                    _append_chat("assistant", f"下发失败：{e}")
            elif _text_has_pipeline_intent(t_plain):
                cmd2 = [sys.executable, "scripts/run_strategy_chain_daily_pipeline.py"]
                if _dashboard_hermes_llm_enabled():
                    cmd2.append("--use-llm")
                launched = _launch_bg_job(job="strategy_chain_pipeline_chat", cmd=cmd2)
                if launched.get("ok"):
                    _append_chat("assistant", "已启动：策略链日编排（因子库+回放对齐+亏损复盘）。30d优化默认不包含；如需请明确说“跑30d优化”。")
                else:
                    _append_chat("assistant", f"启动失败：{launched.get('error') or 'unknown'}")
            elif _text_has_factor_intent(t_plain) and any(k in t_plain for k in ["运行", "日更", "更新", "跑"]):
                if _factor_full_requested(t_plain) and (not _factor_full_confirmed(t_plain)):
                    _append_chat("assistant", "收到“全量重算”请求。为避免误触发：请在对话里追加 REBUILD 作为二次确认。")
                    return
                cmd2 = [sys.executable, "scripts/run_daily_kline_factor_library.py"]
                if _factor_full_requested(t_plain) and _factor_full_confirmed(t_plain):
                    cmd2.append("--full-rebuild")
                launched = _launch_bg_job(job="kline_factor_library_chat", cmd=cmd2)
                if launched.get("ok"):
                    _append_chat("assistant", "已启动：K线因子库日更。结果将写入 outputs/kline_factor_library/latest.json")
                else:
                    _append_chat("assistant", f"启动失败：{launched.get('error') or 'unknown'}")
            elif _text_has_replay_intent(t_plain) and any(k in t_plain for k in ["运行", "跑", "执行", "开始"]):
                cmd2 = [sys.executable, "scripts/strategy_chain_replay_24h_hermes.py"]
                if _dashboard_hermes_llm_enabled():
                    cmd2.append("--use-llm")
                launched = _launch_bg_job(job="replay_24h_chat", cmd=cmd2)
                if launched.get("ok"):
                    _append_chat("assistant", "已启动：24h 回放对齐。结果将写入 outputs/strategy_chain_replay_24h/latest.json")
                else:
                    _append_chat("assistant", f"启动失败：{launched.get('error') or 'unknown'}")
            elif _text_has_loser_intent(t_plain) and any(k in t_plain for k in ["运行", "跑", "执行", "开始"]):
                cmd2 = [sys.executable, "scripts/hermes_daily_loser_review.py"]
                if _dashboard_hermes_llm_enabled():
                    cmd2.append("--use-llm")
                launched = _launch_bg_job(job="loser_review_chat", cmd=cmd2)
                if launched.get("ok"):
                    _append_chat("assistant", "已启动：每日亏损复盘。结果将写入 outputs/hermes_daily_loser_review/latest.json")
                else:
                    _append_chat("assistant", f"启动失败：{launched.get('error') or 'unknown'}")
            elif _text_has_optimize_intent(t1):
                coin = _coin_from_text(t1)
                scope = _parse_opt_scope(t1)
                iters = _parse_iters(t1)
                sync_only = _opt_sync_only(t1)
                sync = _opt_sync_requested(t1)
                if sync_only:
                    _append_chat(
                        "assistant",
                        "收到「仅同步」请求。为避免误上链：对话入口不会直接写入 strategy_paths.json。"
                        "请到「策略链 → MODULE 03」勾选确认并点击「仅同步」。",
                    )
                    return
                cmd2 = [sys.executable, "scripts/run_coin_optimize_30d.py"]
                cmd2 += ["--scope", scope, "--iters", str(int(iters))]
                if coin:
                    cmd2 += ["--coin", coin]
                if _dashboard_hermes_llm_enabled():
                    cmd2.append("--use-llm")
                launched = _launch_bg_job(job="coin_optimize_chat", cmd=cmd2)
                try:
                    hub_state = _load_hub_state()
                    hub_state["coin_opt_chat_launch"] = launched
                    hub_state["coin_opt_chat_launch_ts"] = time.time()
                    _save_hub_state(hub_state)
                except Exception:
                    pass
                if launched.get("ok"):
                    who = coin or ("24币" if scope == "run24" else "交易链币种")
                    extra = "（未同步上链）"
                    if sync:
                        extra = "（已生成报告但未同步上链：请到「策略链 → MODULE 03」手工确认后再同步）"
                    _append_chat("assistant", f"已启动：{who} 30d优化（iters={iters}）{extra}。结果将写入 outputs/coin_optimize_30d/latest.json")
                else:
                    _append_chat("assistant", f"启动失败：{launched.get('error') or 'unknown'}")
            elif _text_has_review_intent(t1):
                c = _coin_from_text(t1) or _coin_infer_from_positions()
                if not c:
                    _append_chat(
                        "assistant",
                        "无法执行复盘：请直接在话里写明币种（例如「复盘 TIA」）。"
                        "若当前交易所侧有且仅有一个持仓，也会自动对该币复盘；多仓并存时请点名币种。",
                    )
                else:
                    _append_chat(
                        "assistant",
                        _run_coin_review(coin=c, user_msg=t1, image_paths=paths or None),
                    )
            else:
                if _dashboard_hermes_llm_enabled():
                    ctx = _hermes_hub_context_lines(state, run_env)
                    prior = _hermes_hub_prior_for_llm(history)
                    with st.spinner("Hermes 正在推理…"):
                        ans = _hermes_llm_general_reply(
                            user_msg=t1,
                            context_text=ctx,
                            cmd_help="恢复正常 / 监控模式 / 强制做多 / 强制做空 / 紧急平仓",
                            prior_transcript=prior,
                            timeout_sec=60,
                            image_paths=paths or None,
                        )
                    if ans.strip():
                        _append_chat("assistant", ans.strip())
                    else:
                        last_err = ""
                        try:
                            last_err = str(st.session_state.get("hermes_last_llm_error") or "").strip()
                        except Exception:
                            last_err = ""
                        extra = ("\n\n---\n" + last_err) if last_err else ""
                        _append_chat(
                            "assistant",
                            f"模型未返回正文（网络/代理/Key 或限流）。可稍后重试。\n\n"
                            + _hermes_fallback_without_llm(
                                t1,
                                "恢复正常 / 监控模式 / 强制做多 / 强制做空 / 紧急平仓",
                            ),
                        )
                        if extra:
                            _append_chat("assistant", extra.strip())
                else:
                    _append_chat(
                        "assistant",
                        _hermes_fallback_without_llm(
                            t1,
                            "恢复正常 / 监控模式 / 强制做多 / 强制做空 / 紧急平仓",
                        ),
                    )
        except Exception as e:
            tb = traceback.format_exc()
            _append_chat(
                "assistant",
                "Hermes 处理这条消息时内部出错（不是「不回复」，而是被打断了）。\n\n"
                f"{type(e).__name__}: {e}\n\n```\n{tb[-2200:]}\n```",
            )
        finally:
            _cleanup_hermes_temp_paths(paths)
        st.rerun()

    return _append_chat, _handle_chat, _run_coin_review


def render_hermes_shared_chat_column(
    *,
    history: list[dict[str, Any]],
    handle_chat: Callable[..., None],
    widget_prefix: str,
    viewport_px: int,
    compact_captions: bool = False,
) -> None:
    """气泡 + 输入区；widget_prefix 区分策略链(hub)与交易链(trade_tc) 等，避免 Streamlit key 冲突。"""
    st.markdown('<div class="section-header">Hermes 对话</div>', unsafe_allow_html=True)
    if compact_captions:
        st.caption("与策略链共用 `hermes_chat_history.jsonl`；事件指令与复盘逻辑一致。")
    else:
        st.caption(
            "布局 rev:native440 — 消息区为固定高度内滚动，附图与输入框在其下方。"
            "若看不到本行说明，请**完全停止**当前 Streamlit 进程后，在本仓库执行 "
            "`streamlit run dashboard/app.py`（勿指向其它目录的同名文件）。"
        )
        st.caption(
            "上下文已注入归因摘要、当日已平仓路径回落、成本假设与拒单/执行事件频次；先对照「分工」口径再提问。统计 edge 用右侧回测；持续亏损优先查信号/成本/杠杆/regime。"
        )
    if history:
        chunks: list[tuple[str, str, str]] = []
        for m in history[-120:]:
            role = str(m.get("role") or m.get("from") or "assistant")
            who = "你" if role in {"user", "human"} else "Hermes"
            ic = int(_safe_int(m.get("image_count"), 0))
            if ic > 0 and who == "你":
                who = f"你 · {ic}图"
            ts = _short_ts(_safe_float(m.get("ts"), 0.0))
            raw = str(m.get("text") or m.get("content") or "")
            txt = raw.strip()
            if txt:
                chunks.append((ts, who, txt))
        if chunks:
            _hermes_strategy_hub_render_transcript(chunks, viewport_px=int(viewport_px))
        else:
            st.caption("暂无有效消息（记录为空或仅空白）。")
    else:
        st.info("暂无对话记录。")

    st.markdown(
        '<div id="hermes-hub-composer-anchor" style="height:1px;margin:0;padding:0;"></div>',
        unsafe_allow_html=True,
    )
    hub_image_files = st.file_uploader(
        "附图（可选，≤6 张，单张 ≤4MB）",
        type=["png", "jpg", "jpeg", "webp", "gif"],
        accept_multiple_files=True,
        key=f"{widget_prefix}_hermes_image_upload",
        help="与下方文字一并发送；大模型将尽量结合截图分析。",
        label_visibility="visible",
    )
    with st.form(f"{widget_prefix}_chat_form", clear_on_submit=True):
        fin, fbtn = st.columns([5, 1], gap="small")
        with fin:
            t0 = st.text_input(
                "输入",
                key=f"{widget_prefix}_chat_input",
                placeholder="文字说明 + 可选上方附图；支持「复盘 币种」与自然语言问答。",
                label_visibility="collapsed",
            )
        with fbtn:
            submitted = st.form_submit_button("发送", use_container_width=True)
    if submitted:
        handle_chat(t0, image_uploads=hub_image_files)


def render_trade_chain_hermes_chat_expander(state: DashboardState) -> None:
    """交易链 K 线/回放之上：折叠块内 Hermes，与策略链共用 jsonl 与处理逻辑。"""
    run_env_path = STATE_DIR / "run_env.json"
    run_env_tc = _read_json_file(run_env_path) if run_env_path.exists() else None
    history_path = STATE_DIR / "hermes_chat_history.jsonl"
    legacy_path = STATE_DIR / "hermes_chat_history.json"
    hist: list[dict[str, Any]] = []
    if history_path.exists():
        hist = _read_jsonl_tail(history_path, limit=400)
    elif legacy_path.exists():
        raw = _read_json_file(legacy_path)
        if isinstance(raw, list):
            hist = [x for x in raw if isinstance(x, dict)][-400:]
    _append_tc, _handle_tc, _ = _hermes_hub_make_chat_handlers(state, run_env_tc, history_path, hist)
    with st.expander("Hermes 对话（与策略链共用 hermes_chat_history.jsonl）", expanded=False):
        render_hermes_shared_chat_column(
            history=hist,
            handle_chat=_handle_tc,
            widget_prefix="trade_tc",
            viewport_px=360,
            compact_captions=True,
        )


def render_chain_panels(state: DashboardState) -> None:
    selected = st.session_state.get("top_area_selected", "交易链")
    if selected == "资金链":
        selected = "交易链"

    run_env_path = STATE_DIR / "run_env.json"
    run_env = _read_json_file(run_env_path) if run_env_path.exists() else None

    sym_list: list[str] = []
    if run_env and isinstance(run_env.get("symbols"), list):
        sym_list = [str(s).upper().strip() for s in (run_env.get("symbols") or []) if s]
    if not sym_list:
        sym_list = list(state.agents.keys()) if state and state.agents else []
    sym_list = [s for s in sym_list if s and s.endswith("USDT")]

    cfg_dir = _ROOT / "config" / "strategies"
    rows_cfg: list[dict[str, Any]] = []
    cfg_by_sym: dict[str, dict[str, Any]] = {}
    if cfg_dir.is_dir() and sym_list:
        rows_cfg, cfg_by_sym = _load_strategy_cfg_rows(symbols=sym_list, cfg_dir=cfg_dir)

    if selected == "交易链":
        _render_positions_book_banner(state)
        try:
            ext = []
            agent_set = set((state.agents or {}).keys())
            for sym, p in (state.exchange_positions or {}).items():
                try:
                    qty = float(getattr(p, "quantity", 0.0) or 0.0)
                except Exception:
                    qty = 0.0
                if abs(qty) <= 1e-12:
                    continue
                if sym not in agent_set:
                    ext.append(sym)
            if ext:
                st.warning(f"检测到交易所持仓未被系统接管（可能是手工单/断线回填/漏加币种）：{', '.join([s.replace('USDT','') for s in ext])}")
        except Exception:
            pass
        if state.exchange_positions:
            rows: list[dict[str, Any]] = []
            for sym, p in state.exchange_positions.items():
                try:
                    qty = float(getattr(p, "quantity", 0.0) or 0.0)
                except Exception:
                    qty = 0.0
                if abs(qty) <= 1e-12:
                    continue
                rows.append(
                    {
                        "symbol": sym.replace("USDT", ""),
                        "side": str(getattr(p, "side", "") or ""),
                        "qty": qty,
                        "entry": float(getattr(p, "entry_price", 0.0) or 0.0),
                        "mark": float(getattr(p, "mark_price", 0.0) or 0.0),
                        "liq": float(getattr(p, "liquidation_price", 0.0) or 0.0),
                        "lev": int(getattr(p, "leverage", 0) or 0),
                        "uPnL": float(getattr(p, "unrealized_pnl", 0.0) or 0.0),
                        "isolated_margin": float(getattr(p, "isolated_margin", 0.0) or 0.0),
                        "updated": _short_ts(float(getattr(p, "update_time", 0.0) or 0.0)),
                    }
                )
            if rows:
                if HAS_PANDAS:
                    import pandas as pd
                    st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
                else:
                    st.json(rows)
            else:
                st.info("交易所侧无持仓（exchange_positions 为空或数量为 0）")
        else:
            st.info("暂无交易所侧持仓快照（exchange_positions 为空）")

        # ── 今日结论卡（Gate 流水线产物） ──
        _render_daily_conclusion_card()

        with st.expander("交易区/允许开仓", expanded=False):
            allow_path = STATE_DIR / "open_allow_symbols.json"
            shelved_path = STATE_DIR / "shelved_symbols.json"
            allow = _read_json_file(allow_path) if allow_path.exists() else None
            shelved = _read_json_file(shelved_path) if shelved_path.exists() else None
            st.markdown(f"STATE_DIR: `{str(STATE_DIR)}`")
            if allow is None:
                st.info("未找到 open_allow_symbols.json")
            else:
                st.json(allow)
            if shelved is not None:
                st.json(shelved)
            if isinstance(getattr(state, "daily_universe", None), dict) and state.daily_universe:
                with st.expander("每日评分（daily_universe）", expanded=False):
                    st.json(state.daily_universe)

        if state.execution_events:
            with st.expander("执行事件（最近）", expanded=False):
                latest = list(state.execution_events)[-80:]
                rows2: list[dict[str, Any]] = []
                for ev in reversed(latest):
                    if not isinstance(ev, dict):
                        continue
                    rows2.append(
                        {
                            "ts": _short_ts(float(ev.get("ts") or 0.0)),
                            "stage": str(ev.get("stage") or ""),
                            "event": str(ev.get("event") or ""),
                            "symbol": str(ev.get("symbol") or "").replace("USDT", ""),
                            "side": str(ev.get("side") or ""),
                            "reason": str(ev.get("reason") or "")[:200],
                            "coid": str(ev.get("client_order_id") or ""),
                            "oid": int(ev.get("order_id") or 0),
                        }
                    )
                rows2.reverse()
                if HAS_PANDAS:
                    import pandas as pd
                    st.dataframe(pd.DataFrame(rows2), width="stretch", hide_index=True)
                else:
                    st.json(rows2)

            with st.expander("Hermes/止盈止损相关回执（从执行事件过滤）", expanded=False):
                keys = {"STOP_ACK_SUCCESS", "STOP_ACK_FAILED", "TP_STOP_ACK_SUCCESS", "TP_STOP_ACK_FAILED", "STOP_EXIT", "TP_EXIT"}
                filtered = []
                for ev in reversed(list(state.execution_events)[-2000:]):
                    if not isinstance(ev, dict):
                        continue
                    if str(ev.get("event") or "") in keys:
                        filtered.append(ev)
                    if len(filtered) >= 120:
                        break
                filtered.reverse()
                rows4: list[dict[str, Any]] = []
                for ev in filtered:
                    rows4.append(
                        {
                            "ts": _short_ts(_safe_float(ev.get("ts"), 0.0)),
                            "stage": str(ev.get("stage") or ""),
                            "event": str(ev.get("event") or ""),
                            "symbol": str(ev.get("symbol") or "").replace("USDT", ""),
                            "side": str(ev.get("side") or ""),
                            "reason": str(ev.get("reason") or "")[:260],
                            "coid": str(ev.get("client_order_id") or ""),
                            "oid": _safe_int(ev.get("order_id"), 0),
                        }
                    )
                if HAS_PANDAS:
                    import pandas as pd
                    st.dataframe(pd.DataFrame(rows4), width="stretch", hide_index=True)
                else:
                    st.json(rows4)

    else:
        run_env_sc = run_env if isinstance(run_env, dict) else {}
        history_path = STATE_DIR / "hermes_chat_history.jsonl"
        legacy_path = STATE_DIR / "hermes_chat_history.json"
        history: list[dict[str, Any]] = []
        if history_path.exists():
            history = _read_jsonl_tail(history_path, limit=400)
        elif legacy_path.exists():
            raw = _read_json_file(legacy_path)
            if isinstance(raw, list):
                history = [x for x in raw if isinstance(x, dict)][-400:]
        _append_chat, _handle_chat, _run_coin_review = _hermes_hub_make_chat_handlers(
            state, run_env_sc, history_path, history
        )
        render_strategy_chain_page(
            state,
            run_env_sc,
            state_dir=STATE_DIR,
            local_tz=LOCAL_TZ,
            launch_bg_job=_launch_bg_job,
            load_hub_state=_load_hub_state,
            save_hub_state=_save_hub_state,
            hermes_llm_enabled=_dashboard_hermes_llm_enabled,
            handle_chat=_handle_chat,
            append_chat=_append_chat,
            run_coin_review=_run_coin_review,
        )


# ---------------------------------------------------------------------------
# Render: Daily Review Panel (复盘)
# ---------------------------------------------------------------------------
def render_daily_review(state: DashboardState) -> None:
    st.markdown('<div class="section-header">📋 每日复盘</div>', unsafe_allow_html=True)

    reviews = state.reviews
    if not reviews:
        st.info("暂无复盘报告。引擎启动后，每天00:05 UTC自动生成。")
        return

    # Show latest review
    latest = reviews[-1]
    st.markdown(f"""
    <div style="color:{StarGold.GOLD}; font-size:1.1em; margin-bottom:12px">
        Review Date: {latest.review_date} &nbsp;|&nbsp;
        Trades: {latest.total_trades} &nbsp;|&nbsp;
        PnL: <span style="color:{StarGold.GREEN if latest.total_pnl >= 0 else StarGold.RED}">{_pnl_sign(latest.total_pnl)}</span> &nbsp;|&nbsp;
        Win Rate: {latest.overall_win_rate:.0%}
    </div>
    """, unsafe_allow_html=True)

    # Per-coin review table
    if latest.coin_stats:
        rows_html = []
        for cs in latest.coin_stats:
            sym_color = SYMBOL_COLORS.get(cs.symbol, StarGold.GOLD)
            pnl_color = StarGold.GREEN if cs.total_pnl >= 0 else StarGold.RED
            wr_color = StarGold.GREEN if cs.win_rate >= 0.55 else (StarGold.ORANGE if cs.win_rate >= 0.4 else StarGold.RED)
            pf_str = f'{cs.profit_factor:.2f}' if cs.profit_factor != float("inf") else "---"

            rows_html.append(
                f"<tr>"
                f"<td style='color:{sym_color}'>{cs.symbol.replace('USDT','')}</td>"
                f"<td>{cs.trade_count}</td>"
                f"<td>{cs.win_count}/{cs.loss_count}</td>"
                f"<td style='color:{wr_color}'>{cs.win_rate:.0%}</td>"
                f"<td style='color:{pnl_color}; font-family:Courier New'>{_pnl_sign(cs.total_pnl)}</td>"
                f"<td style='font-family:Courier New'>{_pnl_sign(cs.avg_win)}</td>"
                f"<td style='font-family:Courier New'>{_pnl_sign(cs.avg_loss)}</td>"
                f"<td>{pf_str}</td>"
                f"<td>{cs.signal_count}</td>"
                f"<td>{cs.signal_hit_rate:.0%}</td>"
                f"<td style='color:{StarGold.GOLD}'>{cs.avg_omega_at_entry:.2f}</td>"
                f"<td>{cs.avg_hold_time_min:.0f}m</td>"
                f"</tr>"
            )

        st.markdown(f"""
        <table class="signal-table">
            <thead>
                <tr>
                    <th>Symbol</th><th>Trades</th><th>Wins/Losses</th><th>Win Rate</th>
                    <th>PnL</th><th>Avg Win</th><th>Avg Loss</th><th>Profit Factor</th>
                    <th>Signals</th><th>Hit Rate</th><th>Entry Ω</th><th>Hold Time</th>
                </tr>
            </thead>
            <tbody>
                {"".join(rows_html)}
            </tbody>
        </table>
        """, unsafe_allow_html=True)

    # Suggestions (need manual confirmation)
    suggestions = latest.suggestions or state.pending_suggestions
    if suggestions:
        st.markdown(f"""
        <div style="margin-top:20px; padding:12px; background:{StarGold.PANEL};
                    border:1px solid {StarGold.GOLD}; border-radius:8px">
            <div style="color:{StarGold.GOLD}; font-weight:bold; margin-bottom:10px">
                🔧 Parameter Adjustment Suggestions ({len(suggestions)} items) — Requires manual confirmation
            </div>
        </div>
        """, unsafe_allow_html=True)

        for i, sug in enumerate(suggestions):
            conf_color = StarGold.GREEN if sug.confidence >= 0.6 else (StarGold.ORANGE if sug.confidence >= 0.3 else StarGold.RED)
            st.markdown(f"""
            <div class="agent-card" style="border-left:3px solid {StarGold.GOLD}; margin-bottom:8px; padding:10px">
                <div style="display:flex; justify-content:space-between; align-items:center">
                    <span style="color:{StarGold.GOLD}; font-weight:bold">{sug.factor_name}</span>
                    <span style="color:{conf_color}; font-size:0.8em">置信度: {sug.confidence:.0%}</span>
                </div>
                <div style="display:flex; gap:16px; margin:6px 0; font-family:Courier New; font-size:0.9em">
                    <span style="color:{StarGold.RED}">当前: {sug.current_value}</span>
                    <span style="color:{StarGold.TEXT}">→</span>
                    <span style="color:{StarGold.GREEN}">建议: {sug.suggested_value}</span>
                </div>
                <div style="color:{StarGold.MUTED}; font-size:0.85em">{sug.reason}</div>
                <div style="color:{StarGold.BLUE}; font-size:0.8em; margin-top:4px">{sug.impact_estimate}</div>
            </div>
            """, unsafe_allow_html=True)

        if latest.applied:
            st.success(f"已于 {_ts_fmt(latest.applied_at)} 由 {latest.applied_by} 确认应用")
        else:
            st.warning("上述建议尚未应用。在实盘模式下可通过API确认应用。")

    # Historical reviews selector
    if len(reviews) > 1:
        st.markdown(f"---")
        st.markdown(f'<div style="color:{StarGold.MUTED}; font-size:0.85em">历史复盘 ({len(reviews)} 份)</div>', unsafe_allow_html=True)
        dates = [r.review_date for r in reversed(reviews)]
        selected_date = st.selectbox("选择日期", dates, key="review_date_select")
        selected_review = next((r for r in reviews if r.review_date == selected_date), None)
        if selected_review:
            st.markdown(f"""
            <div style="color:{StarGold.GOLD}; font-size:1.1em; margin-bottom:12px">
                Review Date: {selected_review.review_date} &nbsp;|&nbsp;
                Trades: {selected_review.total_trades} &nbsp;|&nbsp;
                PnL: <span style="color:{StarGold.GREEN if selected_review.total_pnl >= 0 else StarGold.RED}">{_pnl_sign(selected_review.total_pnl)}</span> &nbsp;|&nbsp;
                Win Rate: {selected_review.overall_win_rate:.0%}
            </div>
            """, unsafe_allow_html=True)
            
            # Per-coin review table for selected review
            if selected_review.coin_stats:
                rows_html = []
                for cs in selected_review.coin_stats:
                    sym_color = SYMBOL_COLORS.get(cs.symbol, StarGold.GOLD)
                    pnl_color = StarGold.GREEN if cs.total_pnl >= 0 else StarGold.RED
                    wr_color = StarGold.GREEN if cs.win_rate >= 0.55 else (StarGold.ORANGE if cs.win_rate >= 0.4 else StarGold.RED)
                    pf_str = f'{cs.profit_factor:.2f}' if cs.profit_factor != float("inf") else "---"

                    rows_html.append(
                        f"<tr>"
                        f"<td style='color:{sym_color}'>{cs.symbol.replace('USDT','')}</td>"
                        f"<td>{cs.trade_count}</td>"
                        f"<td>{cs.win_count}/{cs.loss_count}</td>"
                        f"<td style='color:{wr_color}'>{cs.win_rate:.0%}</td>"
                        f"<td style='color:{pnl_color}; font-family:Courier New'>{_pnl_sign(cs.total_pnl)}</td>"
                        f"<td style='font-family:Courier New'>{_pnl_sign(cs.avg_win)}</td>"
                        f"<td style='font-family:Courier New'>{_pnl_sign(cs.avg_loss)}</td>"
                        f"<td>{pf_str}</td>"
                        f"<td>{cs.signal_count}</td>"
                        f"<td>{cs.signal_hit_rate:.0%}</td>"
                        f"<td style='color:{StarGold.GOLD}'>{cs.avg_omega_at_entry:.2f}</td>"
                        f"<td>{cs.avg_hold_time_min:.0f}m</td>"
                        f"</tr>"
                    )

                st.markdown(f"""
                <table class="signal-table">
                    <thead>
                        <tr>
                            <th>Symbol</th><th>Trades</th><th>Wins/Losses</th><th>Win Rate</th>
                            <th>PnL</th><th>Avg Win</th><th>Avg Loss</th><th>Profit Factor</th>
                            <th>Signals</th><th>Hit Rate</th><th>Entry Ω</th><th>Hold Time</th>
                        </tr>
                    </thead>
                    <tbody>
                        {"".join(rows_html)}
                    </tbody>
                </table>
                """, unsafe_allow_html=True)
            
            # Suggestions for selected review
            suggestions = selected_review.suggestions
            if suggestions:
                st.markdown(f"""
                <div style="margin-top:20px; padding:12px; background:{StarGold.PANEL};
                            border:1px solid {StarGold.GOLD}; border-radius:8px">
                    <div style="color:{StarGold.GOLD}; font-weight:bold; margin-bottom:10px">
                        🔧 Parameter Adjustment Suggestions ({len(suggestions)} items)
                    </div>
                </div>
                """, unsafe_allow_html=True)

                for i, sug in enumerate(suggestions):
                    conf_color = StarGold.GREEN if sug.confidence >= 0.6 else (StarGold.ORANGE if sug.confidence >= 0.3 else StarGold.RED)
                    st.markdown(f"""
                    <div class="agent-card" style="border-left:3px solid {StarGold.GOLD}; margin-bottom:8px; padding:10px">
                        <div style="display:flex; justify-content:space-between; align-items:center">
                            <span style="color:{StarGold.GOLD}; font-weight:bold">{sug.factor_name}</span>
                            <span style="color:{conf_color}; font-size:0.8em">置信度: {sug.confidence:.0%}</span>
                        </div>
                        <div style="display:flex; gap:16px; margin:6px 0; font-family:Courier New; font-size:0.9em">
                            <span style="color:{StarGold.RED}">当前: {sug.current_value}</span>
                            <span style="color:{StarGold.TEXT}">→</span>
                            <span style="color:{StarGold.GREEN}">建议: {sug.suggested_value}</span>
                        </div>
                        <div style="color:{StarGold.MUTED}; font-size:0.85em">{sug.reason}</div>
                        <div style="color:{StarGold.BLUE}; font-size:0.8em; margin-top:4px">{sug.impact_estimate}</div>
                    </div>
                    """, unsafe_allow_html=True)

                if selected_review.applied:
                    st.success(f"已于 {_ts_fmt(selected_review.applied_at)} 由 {selected_review.applied_by} 确认应用")


def render_hermes_midnight_review_panel() -> None:
    st.markdown('<div class="section-header">🌙 Hermes 0点复盘</div>', unsafe_allow_html=True)

    latest_path = _ROOT / "outputs" / "hermes_midnight_review" / "latest.json"
    audit_path = STATE_DIR / "hermes_audit" / "hermes_midnight_review.jsonl"
    hub_state = _load_hub_state()

    opt1, opt2, opt3 = st.columns([1, 1, 1.2], gap="small")
    with opt1:
        auto_sync = bool(st.checkbox("自动同步", value=False, key="hermes_midnight_auto_sync"))
    with opt2:
        use_llm = bool(st.checkbox("LLM建议", value=True, key="hermes_midnight_use_llm"))
    with opt3:
        if st.button("运行 Hermes 0点复盘", use_container_width=True, key="btn_run_hermes_midnight_review"):
            cmd = [sys.executable, "scripts/hermes_midnight_review.py"]
            fast = bool(st.session_state.get("hermes_midnight_fast", True))
            if auto_sync:
                cmd.append("--auto-sync")
            if use_llm:
                cmd.append("--use-llm")
            if fast:
                cmd.append("--fast")
            launched = _launch_bg_job(job="hermes_midnight_review", cmd=cmd)
            hub_state["hermes_midnight_review_launch"] = launched
            hub_state["hermes_midnight_review_launch_ts"] = time.time()
            _save_hub_state(hub_state)
            st.rerun()

    st.checkbox("快速模式", value=True, key="hermes_midnight_fast")

    launch_line = _hub_launch_one_line(
        "0点复盘",
        hub_state.get("hermes_midnight_review_launch"),
        hub_state.get("hermes_midnight_review_launch_ts"),
    )
    if launch_line:
        last_launch = hub_state.get("hermes_midnight_review_launch")
        if isinstance(last_launch, dict) and not bool(last_launch.get("ok")):
            st.error("最近触发失败：" + launch_line)
        else:
            st.caption("最近触发：" + launch_line)
    if not (_ROOT / "scripts" / "hermes_midnight_review.py").exists():
        st.error("脚本缺失：`scripts/hermes_midnight_review.py`，0点复盘无法启动。")

    latest = _read_json_file(latest_path) if latest_path.exists() else None
    history = _read_jsonl_tail(audit_path, limit=60) if audit_path.exists() else []

    if not latest:
        st.info("暂无 Hermes 0点复盘记录。先运行 `python scripts/hermes_midnight_review.py` 生成记录。")
        return

    synced = list(latest.get("synced") or [])
    blocked = list(latest.get("blocked") or [])
    reviews = list(latest.get("reviews") or [])
    drift_rows = list(latest.get("drift_rows") or [])
    gen_at = str(latest.get("generated_at_utc") or "")
    meeting = latest.get("meeting_review") if isinstance(latest.get("meeting_review"), dict) else None

    st.markdown(
        f"""
        <div style="color:{StarGold.GOLD}; font-size:1.05em; margin-bottom:10px">
            生成时间: {html.escape(gen_at or '—')} &nbsp;|&nbsp;
            Review: {len(reviews)} &nbsp;|&nbsp;
            Auto Sync: <span style="color:{StarGold.GREEN}">{len(synced)}</span> &nbsp;|&nbsp;
            Blocked: <span style="color:{StarGold.RED}">{len(blocked)}</span>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if meeting:
        review_obj = meeting.get("review") if isinstance(meeting.get("review"), dict) else None
        llm0 = meeting.get("llm") if isinstance(meeting.get("llm"), dict) else {}
        st.markdown(f"<div style='color:{StarGold.GOLD}; font-weight:700; margin:10px 0 6px'>会议式复盘（含方案）</div>", unsafe_allow_html=True)
        if isinstance(review_obj, dict) and review_obj:
            st.json(review_obj)
        else:
            st.text_area("LLM 原始输出", value=str(llm0.get("content") or ""), height=220, key="midnight_meeting_llm_raw")

    drifted = [r for r in drift_rows if bool(r.get("needs_review"))]
    if drifted:
        st.markdown(f"<div style='color:{StarGold.GOLD}; font-weight:700; margin-bottom:6px'>趋势偏离 / 需复盘币种</div>", unsafe_allow_html=True)
        rows_html = []
        for row in drifted[:24]:
            rows_html.append(
                f"<tr>"
                f"<td>{html.escape(str(row.get('symbol') or ''))}</td>"
                f"<td>{html.escape(', '.join([str(x) for x in (row.get('drift_flags') or [])]) or '—')}</td>"
                f"<td>{int((row.get('match_stats') or {}).get('strict_linked_matched') or 0)}</td>"
                f"<td>{html.escape(str((row.get('top_filter_reasons') or [])[:3]))}</td>"
                f"</tr>"
            )
        st.markdown(
            "<table class='signal-table'>"
            "<thead><tr><th>Symbol</th><th>偏离标记</th><th>Strict Match</th><th>Top Filters</th></tr></thead>"
            f"<tbody>{''.join(rows_html)}</tbody></table>",
            unsafe_allow_html=True,
        )
    else:
        st.success("当前最新复盘中暂无趋势偏离币种。")

    if reviews:
        st.markdown(f"<div style='color:{StarGold.GOLD}; font-weight:700; margin:12px 0 6px'>优化建议与30d验证</div>", unsafe_allow_html=True)
        for row in reviews[:12]:
            sym = str(row.get("symbol") or "")
            active = (row.get("active") or {}).get("metrics") or {}
            cand = (row.get("candidate") or {}).get("metrics") or {}
            better = bool(row.get("candidate_better"))
            badge = "可同步" if better else "待观察"
            badge_color = StarGold.GREEN if better else StarGold.ORANGE
            llm = row.get("llm_analysis") if isinstance(row.get("llm_analysis"), dict) else {}
            llm_txt = str(llm.get("content") or "").strip()
            st.markdown(
                f"""
                <div class="agent-card" style="border-left:3px solid {badge_color}; margin-bottom:8px; padding:10px">
                    <div style="display:flex; justify-content:space-between; align-items:center">
                        <span style="color:{StarGold.GOLD}; font-weight:700">{html.escape(sym)}</span>
                        <span style="background:{badge_color}; color:#111; font-weight:800; padding:2px 8px; border-radius:999px">{badge}</span>
                    </div>
                    <div style="color:{StarGold.MUTED}; font-size:0.85em; margin-top:6px">
                        偏离标记: {html.escape(', '.join([str(x) for x in (row.get('drift_flags') or [])]) or '—')}
                    </div>
                    <div style="font-family:Courier New; font-size:0.88em; margin-top:6px">
                        Active → WR {float(active.get('wr_pct', 0.0) or 0.0):.2f} / PF {float(active.get('pf', 0.0) or 0.0):.2f} / CL {int(active.get('max_cl', 0) or 0)} / DD {float(active.get('dd_pct', 0.0) or 0.0):.2f}
                        <br/>
                        Candidate → WR {float(cand.get('wr_pct', 0.0) or 0.0):.2f} / PF {float(cand.get('pf', 0.0) or 0.0):.2f} / CL {int(cand.get('max_cl', 0) or 0)} / DD {float(cand.get('dd_pct', 0.0) or 0.0):.2f}
                    </div>
                    <div style="color:{StarGold.MUTED}; font-size:0.82em; margin-top:6px">
                        判定: {html.escape(', '.join([str(x) for x in (row.get('candidate_better_reasons') or [])]) or 'better')}
                    </div>
                    {f"<div style='color:{StarGold.TEXT}; font-size:0.83em; margin-top:6px; white-space:pre-wrap'>{html.escape(llm_txt[:500])}</div>" if llm_txt else ""}
                </div>
                """,
                unsafe_allow_html=True,
            )

    c1, c2 = st.columns(2)
    with c1:
        st.markdown(f"<div style='color:{StarGold.GOLD}; font-weight:700; margin-bottom:6px'>自动同步记录</div>", unsafe_allow_html=True)
        if synced:
            st.json(synced)
        else:
            st.caption("本次无自动同步。")
    with c2:
        st.markdown(f"<div style='color:{StarGold.GOLD}; font-weight:700; margin-bottom:6px'>阻断记录</div>", unsafe_allow_html=True)
        if blocked:
            st.json(blocked)
        else:
            st.caption("本次无阻断记录。")

    if history:
        with st.expander("Hermes 0点复盘历史留痕", expanded=False):
            hist_rows = []
            for item in reversed(history[-20:]):
                hist_rows.append(
                    {
                        "时间": str(item.get("generated_at_utc") or "—"),
                        "review_count": int(item.get("review_count") or 0),
                        "synced_count": int(item.get("synced_count") or 0),
                        "blocked_count": int(item.get("blocked_count") or 0),
                        "synced_symbols": item.get("synced_symbols") or [],
                        "blocked_symbols": item.get("blocked_symbols") or [],
                    }
                )
            if HAS_PANDAS:
                import pandas as pd
                st.dataframe(pd.DataFrame(hist_rows), width="stretch", hide_index=True)
            else:
                st.json(hist_rows)


# ---------------------------------------------------------------------------
# Render: Demo mode (when no live state)
# ---------------------------------------------------------------------------
def render_demo_state() -> DashboardState:
    """Generate demo data for display when trading engine is not running."""
    import random
    random.seed(42)

    state = DashboardState(
        system_start_time=time.time() - 7200,
        last_update=time.time(),
        dry_run=True
    )

    demo_prices = {
        "BTCUSDT": 84500.0,
        "ETHUSDT": 1820.0,
        "SOLUSDT": 130.0,
        "BNBUSDT": 610.0,
        "XRPUSDT": 2.15,
        "DOGEUSDT": 0.175,
        "ADAUSDT": 0.65,
        "DOTUSDT": 12.5,
        "LINKUSDT": 18.7,
        "LTCUSDT": 95.3,
        "TAOUSDT": 180.0,
        "AAVEUSDT": 145.0,
    }

    for sym in DEFAULT_SYMBOLS:
        base_price = demo_prices[sym]
        omega = random.uniform(0.5, 4.0)
        state.agents[sym] = AgentSnapshot(
            symbol=sym,
            ready=True,
            bar_count=random.randint(200, 500),
            price=base_price * (1 + random.uniform(-0.02, 0.02)),
            omega=omega,
            kappa=random.uniform(0.00001, 0.0005),
            entity=random.uniform(10, 200),
            atr_14=base_price * random.uniform(0.005, 0.02),
            volume=random.uniform(100, 10000),
            position_open=random.random() > 0.6,
            position_side=random.choice(["BUY", "SELL"]),
            position_entry=base_price * (1 + random.uniform(-0.01, 0.01)),
            position_qty=random.uniform(0.001, 0.1),
            position_pnl=random.uniform(-50, 150),
            position_sl=base_price * (1 - random.uniform(0.005, 0.02)),
            last_signal=random.choice(["NONE", "SELL_SINGULARITY", "BUY_SINGULARITY", "GRINDER_HIGH"]),
            cooldown_active=random.random() > 0.85,
            consecutive_sl=random.randint(0, 3),
            total_trades=random.randint(5, 40),
            winning_trades=random.randint(3, 25)
        )

        # Generate omega/price history
        now = time.time()
        omega_hist = []
        price_hist = []
        for j in range(200):
            t = now - (200 - j) * 180
            o = random.uniform(0.3, 4.5)
            p = base_price * (1 + random.uniform(-0.03, 0.03))
            omega_hist.append((t, o))
            price_hist.append((t, p))
        state.omega_history[sym] = omega_hist
        state.price_history[sym] = price_hist

    # Demo signals
    signal_types = ["SELL_SINGULARITY", "BUY_SINGULARITY", "GRINDER_HIGH", "GRINDER_LOW"]
    actions = ["executed", "rejected", "cooldown"]
    for i in range(30):
        sym = random.choice(DEFAULT_SYMBOLS)
        state.signals.append(SignalRecord(
            timestamp=time.time() - random.randint(0, 7200),
            symbol=sym,
            signal_type=random.choice(signal_types),
            side=random.choice(["LONG", "SHORT"]),
            omega=random.uniform(1.5, 4.5),
            entry_price=demo_prices[sym] * (1 + random.uniform(-0.02, 0.02)),
            action=random.choice(actions),
            reject_reason=random.choice(["", "", "btc01_hour_filter", "year1_dow_filter", "interceptor_pressure"])
        ))

    # Demo trades
    for i in range(15):
        sym = random.choice(DEFAULT_SYMBOLS)
        side = random.choice(["BUY", "SELL"])
        entry = demo_prices[sym]
        pnl = random.uniform(-80, 200)
        state.trades.append(TradeRecord(
            signal_id=f"demo_{i}",
            symbol=sym,
            side=side,
            entry_price=entry,
            exit_price=entry * (1 + (0.005 if pnl > 0 else -0.003)),
            quantity=random.uniform(0.01, 0.5),
            pnl_usd=pnl,
            outcome="tp" if pnl > 0 else "sl",
            opened_at=time.time() - random.randint(1000, 7200),
            closed_at=time.time() - random.randint(0, 1000),
            omega_at_entry=random.uniform(2.5, 4.0),
            signal_type=random.choice(signal_types)
        ))

    # --- Real balance from backend ---










    # --- Demo: daily review ---
    from dashboard.state import CoinReviewStats, DailyReview, FactorSuggestion
    review_coin_stats = []
    for sym in DEFAULT_SYMBOLS:
        sym_trades_demo = [t for t in state.trades if t.symbol == sym]
        tc = len(sym_trades_demo)
        wc = sum(1 for t in sym_trades_demo if t.outcome == "tp")
        lc = tc - wc
        wr = wc / tc if tc > 0 else 0.0
        tpnl = sum(t.pnl_usd for t in sym_trades_demo)
        review_coin_stats.append(CoinReviewStats(
            symbol=sym,
            trade_count=tc,
            win_count=wc,
            loss_count=lc,
            win_rate=wr,
            total_pnl=tpnl,
            avg_win=random.uniform(30, 120),
            avg_loss=random.uniform(-80, -20),
            profit_factor=random.uniform(0.8, 2.5),
            signal_count=random.randint(3, 10),
            signal_hit_rate=random.uniform(0.3, 0.8),
            avg_omega_at_entry=random.uniform(2.5, 3.5),
            best_trade_pnl=random.uniform(50, 200),
            worst_trade_pnl=random.uniform(-100, -20),
            avg_hold_time_min=random.uniform(5, 60)
        ))

    demo_suggestions = [
        FactorSuggestion(
            factor_name="omega_vacuum_threshold",
            current_value=2.8,
            suggested_value=3.0,
            reason="高Omega交易胜率偏低(43%)，提高阈值可过滤弱信号",
            impact_estimate="预计胜率提升至 58%，但信号数减少 3 个",
            confidence=0.65
        ),
        FactorSuggestion(
            factor_name="SOLUSDT_risk_reduction",
            current_value=1.0,
            suggested_value=0.5,
            reason="SOL 胜率仅 33%（1/3），建议降低仓位倍数",
            impact_estimate="降低该币种仓位至50%可减少亏损暴露",
            confidence=0.55
        )
    ]

    from datetime import datetime, timezone as tz
    state.reviews.append(DailyReview(
        review_date=datetime.now(tz.utc).strftime("%Y-%m-%d"),
        generated_at=time.time() - 3600,
        coin_stats=review_coin_stats,
        total_pnl=sum(cs.total_pnl for cs in review_coin_stats),
        total_trades=sum(cs.trade_count for cs in review_coin_stats),
        overall_win_rate=sum(cs.win_count for cs in review_coin_stats) / max(1, sum(cs.trade_count for cs in review_coin_stats)),
        suggestions=demo_suggestions,
        applied=False
    ))
    state.pending_suggestions = list(demo_suggestions)

    return state


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> None:
    # Try to read live state
    state = reader.read()
    _maybe_autolaunch_hermes_midnight_review()
    _maybe_autolaunch_strategy_chain_daily_pipeline()

    last_good: DashboardState | None = st.session_state.get("last_good_state")
    now = time.time()
    state_age_sec = (now - state.last_update) if (state is not None and getattr(state, "last_update", 0.0) > 0) else None
    state_valid = bool(state is not None and getattr(state, "agents", None) and state.last_update > 0)
    state_fresh = bool(state_age_sec is not None and state_age_sec <= 30)

    if state is None or not state_valid:
        if last_good is not None:
            state = last_good
            st.warning("⚠️ 数据同步中：本次状态不可用，已展示上一份快照。", icon="⚠️")
        else:
            st.warning("🔌 Trading engine not running. Please start the trading engine to see real data.", icon="⚠️")
            from dashboard.state import DashboardState
            state = DashboardState()
            state.dry_run = True
    else:
        if state_fresh or last_good is None:
            # Never put the full sidecar tails into session_state — Streamlit
            # serializes it to the browser every rerun and the tab dies.
            from dataclasses import replace as _dc_replace

            st.session_state["last_good_state"] = _dc_replace(
                state,
                trades=list(state.trades or [])[-80:],
                signals=[],
                execution_events=[],
                omega_history={},
                price_history={},
                realtime_backtests={},
            )

    focus_sym: str | None = None
    try:
        qp = st.query_params
        v = qp.get("focus")
        if isinstance(v, str):
            focus_sym = v
        elif isinstance(v, list) and v:
            focus_sym = str(v[0] or "")
    except Exception:
        try:
            qp2 = st.experimental_get_query_params()
            v2 = qp2.get("focus", [])
            if isinstance(v2, list) and v2:
                focus_sym = str(v2[0] or "")
        except Exception:
            focus_sym = None

    if focus_sym:
        fs = focus_sym.strip().upper()
        if fs.endswith("USDT"):
            st.session_state["hermes_focus_symbol"] = fs
            coin = fs.replace("USDT", "")
            cur_txt = str(st.session_state.get("hermes_chat_input_focus") or "")
            if coin and (not cur_txt.strip() or coin not in cur_txt.upper()):
                st.session_state["hermes_chat_input_focus"] = (coin + " ").strip() + (" " if coin else "")
            st.session_state["top_area_selected"] = "策略链"

    area_q: str | None = None
    try:
        qp = st.query_params
        a0 = qp.get("area")
        if isinstance(a0, str):
            area_q = a0
        elif isinstance(a0, list) and a0:
            area_q = str(a0[0] or "")
    except Exception:
        try:
            qp2 = st.experimental_get_query_params()
            a2 = qp2.get("area", [])
            if isinstance(a2, list) and a2:
                area_q = str(a2[0] or "")
        except Exception:
            area_q = None
    if area_q:
        a = area_q.strip().lower()
        if a in {"funds", "fund", "cash", "money", "资金链", "trade", "trading", "交易链"}:
            st.session_state["top_area_selected"] = "交易链"
        elif a in {"strategy", "strat", "策略链"}:
            st.session_state["top_area_selected"] = "策略链"

    pin_exit = False
    disable_add = False
    worst_loss_mag = 0.0
    if state and state.agents:
        for snap in state.agents.values():
            if not getattr(snap, "position_open", False):
                continue
            pos0 = snap.v5_state.get("position") if isinstance(snap.v5_state, dict) else None
            pos = pos0 if isinstance(pos0, dict) else {}
            lev = _safe_float(pos.get("actual_leverage"), 0.0)
            if lev <= 0:
                lev = _safe_float(getattr(snap, "leverage", 0), 0.0)
            roi = _price_gain_to_roi_pct(_safe_float(pos.get("current_gain_pct"), 0.0), lev) if lev > 0 else 0.0
            worst_loss_mag = max(worst_loss_mag, max(0.0, -roi))
            if lev >= 60 and roi <= -30.0:
                pin_exit = True
            if roi <= -50.0:
                disable_add = True
    st.session_state["v8_pin_exit"] = bool(pin_exit)
    st.session_state["v8_disable_add"] = bool(disable_add)
    st.session_state["v8_worst_loss_mag"] = float(worst_loss_mag)
    if worst_loss_mag >= 50.0:
        st.session_state["v8_hermes_state"] = "MELTDOWN"
    elif worst_loss_mag >= 35.0:
        st.session_state["v8_hermes_state"] = "CRITICAL"
    elif worst_loss_mag >= 20.0:
        st.session_state["v8_hermes_state"] = "AUDIT_L2"
    elif worst_loss_mag >= 10.0:
        st.session_state["v8_hermes_state"] = "AUDIT_L1"
    else:
        st.session_state["v8_hermes_state"] = "SAFE"
    selected = st.session_state.get("top_area_selected", "交易链")
    if selected == "资金链":
        selected = "交易链"
        st.session_state["top_area_selected"] = "交易链"

    _auto_refresh = str(os.environ.get("DASHBOARD_AUTOREFRESH", "") or "").strip().lower() in {"1", "true", "yes", "y", "on"}
    if _auto_refresh and HAS_AUTOREFRESH and selected == "交易链":
        try:
            _refresh_ms = int(float(os.environ.get("DASHBOARD_AUTOREFRESH_SEC", "30") or 30) * 1000)
        except Exception:
            _refresh_ms = 30000
        _refresh_ms = max(15000, min(_refresh_ms, 120000))
        st_autorefresh(interval=_refresh_ms, key="autorefresh_trade_chain")

    ui_symbols = _ui_trade_symbols(include_btc=True)
    render_price_ticker(state, symbols=ui_symbols)
    _render_system_health_alerts(
        _read_json_file(_ROOT / "docs" / "baselines" / "data_sync_latest.json"),
        _read_json_file(_ROOT / "outputs" / "hermes_midnight_review" / "latest.json"),
    )

    if selected == "交易链":
        render_summary(state)
        render_balance_panel(state)
        render_engine_status()
        render_agent_cards(state, symbols=[s for s in ui_symbols if str(s).upper() != "BTCUSDT"], cols_per_row=4, compact=True)
        colL, colR = st.columns([6, 4], gap="small")
        try:
            _tc_h = int(str(os.environ.get("V5_TRADE_CHAIN_COL_HEIGHT", "") or "340").strip() or "340")
        except Exception:
            _tc_h = 340
        if _tc_h < 220:
            _tc_h = 340
        with colL:
            # Height box is only for the open-position card. History / summary
            # must be outside both the box AND the column — Streamlit clips
            # column siblings after st.container(height=...).
            try:
                with st.container(height=_tc_h, border=False):
                    render_coin_performance_panel(state, symbols=ui_symbols, include_history=False)
            except TypeError:
                render_coin_performance_panel(state, symbols=ui_symbols, include_history=False)
        with colR:
            try:
                with st.container(height=_tc_h, border=False):
                    render_hermes_panel(state, symbols=ui_symbols)
                    render_hermes_midnight_review_panel()
                    render_hermes_nightly_trading_review_panel()
            except TypeError:
                render_hermes_panel(state, symbols=ui_symbols)
                render_hermes_midnight_review_panel()
                render_hermes_nightly_trading_review_panel()
        render_coin_performance_history(state, symbols=ui_symbols)
        render_today_trade_summary_by_coin(state, symbols=ui_symbols)
        render_trade_chain_hermes_chat_expander(state)
    else:
        render_chain_panels(state)

    if selected == "交易链":
        render_today_trade_pnl_charts(state, symbols=ui_symbols, open_only_current_positions=True)
        render_trade_history(state)
        render_trade_replay_panel(state, symbols=ui_symbols)

    return


# ---------------------------------------------------------------------------
# Render: Hermes Nightly Trading Review
# ---------------------------------------------------------------------------
def render_hermes_nightly_trading_review_panel() -> None:
    st.markdown('<div class="section-header">🌃 Hermes 夜间交易复盘</div>', unsafe_allow_html=True)

    latest_path = _ROOT / "outputs" / "hermes_nightly_trading_review" / "latest.json"
    audit_path = STATE_DIR / "hermes_audit" / "hermes_nightly_trading_review.jsonl"
    hub_state = _load_hub_state()

    opt1, opt2 = st.columns([1, 1.2], gap="small")
    with opt1:
        use_llm = bool(st.checkbox("LLM复盘", value=True, key="hermes_nightly_use_llm"))
    with opt2:
        hours = float(st.slider("窗口(小时)", min_value=6, max_value=72, value=24, step=6, key="hermes_nightly_hours"))

    if st.button("运行夜间交易复盘", use_container_width=True, key="btn_run_hermes_nightly_trading_review"):
        cmd = [sys.executable, "scripts/hermes_nightly_trading_review.py", "--hours", str(hours)]
        if use_llm:
            cmd.append("--use-llm")
        else:
            cmd.append("--no-llm")
        launched = _launch_bg_job(job="hermes_nightly_trading_review", cmd=cmd)
        hub_state["hermes_nightly_trading_review_launch"] = launched
        hub_state["hermes_nightly_trading_review_launch_ts"] = time.time()
        _save_hub_state(hub_state)
        st.rerun()

    launch_line = _hub_launch_one_line(
        "夜间复盘",
        hub_state.get("hermes_nightly_trading_review_launch"),
        hub_state.get("hermes_nightly_trading_review_launch_ts"),
    )
    if launch_line:
        st.caption("最近触发：" + launch_line)

    latest = _read_json_file(latest_path) if latest_path.exists() else None
    history = _read_jsonl_tail(audit_path, limit=50) if audit_path.exists() else []

    if not latest:
        st.info("暂无夜间交易复盘记录。可先运行 `python scripts/hermes_nightly_trading_review.py --hours 24 --use-llm`。")
        return

    window = latest.get("window") or {}
    trade_stats = latest.get("trade_stats") or {}
    st.markdown(
        f"""
        <div style="color:{StarGold.GOLD}; font-size:1.05em; margin-bottom:8px">
            Window: {html.escape(str(window.get('start_utc') or '—'))} ~ {html.escape(str(window.get('end_utc') or '—'))}
            &nbsp;|&nbsp; Trades: {int(trade_stats.get('trades_total') or 0)}
            &nbsp;|&nbsp; PnL: {float(trade_stats.get('pnl_usd_total') or 0.0):.4f}
            &nbsp;|&nbsp; Unknown: {int(trade_stats.get('unknown') or 0)}
        </div>
        """,
        unsafe_allow_html=True,
    )

    review = latest.get("review")
    llm0 = latest.get("llm") if isinstance(latest.get("llm"), dict) else {}
    if isinstance(review, dict) and review:
        st.json(review)
    else:
        txt = str(llm0.get("content") or "").strip()
        if txt:
            st.text_area("LLM 原始输出", value=txt, height=220)

    if history:
        sel = st.selectbox(
            "历史记录",
            options=list(range(len(history))),
            format_func=lambda i: f"{history[i].get('generated_at_utc','')} | trades={history[i].get('trades_total',0)} | pnl={history[i].get('pnl_usd_total',0)}",
            index=0,
            key="hermes_nightly_history_sel",
        )
        row = history[int(sel)]
        out_path = str(row.get("out") or "").strip()
        if out_path and Path(out_path).exists():
            obj = _read_json_file(Path(out_path))
            if isinstance(obj, dict):
                rv = obj.get("review")
                if isinstance(rv, dict) and rv:
                    st.json(rv)
                else:
                    llm1 = obj.get("llm") if isinstance(obj.get("llm"), dict) else {}
                    st.text_area("历史 LLM 输出", value=str(llm1.get("content") or ""), height=220, key="hermes_nightly_hist_txt")


# ---------------------------------------------------------------------------
# Render: Diagnostic Terminal Panel (诊断终端)
# ---------------------------------------------------------------------------
def render_diagnostic_terminal() -> None:
    st.markdown('<div class="section-header">🔍 诊断终端</div>', unsafe_allow_html=True)
    
    # 读取诊断日志文件
    from dashboard.state import STATE_DIR
    candidates = []
    env_path = (os.environ.get("V5_DIAGNOSTICS_LOG") or os.environ.get("STARGOLD_DIAGNOSTICS_LOG") or "").strip()
    if env_path:
        candidates.append(Path(env_path))
    candidates.append(_ROOT / "shared" / "vault" / "stargold" / "diagnostics.log")
    candidates.append(STATE_DIR / "diagnostics.log")
    log_path = next((p for p in candidates if p.exists()), None)
    if log_path:
        def _read_tail_text(p: Path, *, tail_bytes: int = 2_000_000) -> str:
            try:
                with open(p, "rb") as fb:
                    fb.seek(0, os.SEEK_END)
                    size = fb.tell()
                    start = max(0, size - int(tail_bytes))
                    fb.seek(start, os.SEEK_SET)
                    raw = fb.read()
                return raw.decode("utf-8", errors="ignore")
            except Exception:
                try:
                    with open(p, "r", encoding="utf-8", errors="ignore") as f:
                        return f.read()
                except Exception:
                    return ""

        log_content = _read_tail_text(log_path)
        
        # 只显示最近1小时的日志
        lines = log_content.split("\n")
        recent_lines = []
        current_time = datetime.now()
        
        for line in reversed(lines):
            if line.strip():
                try:
                    # 解析日志时间
                    log_time_str = line.split(" - ")[0]
                    log_time = datetime.strptime(log_time_str, "%Y-%m-%d %H:%M:%S,%f")
                    # 检查是否在最近1小时内
                    if (current_time - log_time).total_seconds() <= 3600:
                        recent_lines.append(line)
                    else:
                        break
                except:
                    pass
        
        # 反转回来，使时间顺序正确
        recent_lines.reverse()
        
        # 统计信号和拒绝数量
        total_signals = 0
        total_rejections = 0
        
        for line in recent_lines:
            if "ENTRY_REJECTED" in line:
                total_rejections += 1
            elif "HOLDING" in line:
                total_signals += 1
        
        # 显示统计信息
        st.markdown(f"""
        <div style="background: rgba(255,215,0,0.1); padding: 12px; border-radius: 8px; margin-bottom: 16px;">
            <div style="font-size: 1.1em; font-weight: bold; color: {StarGold.GOLD};">过去1小时统计</div>
            <div style="margin-top: 8px;">
                <span style="color: {StarGold.GREEN};">📊 检测到信号: {total_signals}</span> &nbsp;|&nbsp;
                <span style="color: {StarGold.RED};">❌ 拒绝信号: {total_rejections}</span>
            </div>
        </div>
        """, unsafe_allow_html=True)
        
        # 显示日志内容
        if recent_lines:
            log_display = "\n".join(recent_lines)
            st.code(log_display, language="text")
        else:
            st.info("过去1小时内无诊断日志")
    else:
        st.info("诊断日志文件不存在，请先运行交易引擎")

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
main()
