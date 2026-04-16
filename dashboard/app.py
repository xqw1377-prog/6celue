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
import time
import logging
from datetime import datetime, timezone
from pathlib import Path

import streamlit as st

_ROOT = Path(__file__).absolute().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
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
    StateReader,
    TradeRecord,
    write_event_state,
)
from dashboard.theme import GLOBAL_CSS, SYMBOL_COLORS, StarGold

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
    page_title="6celue · Trading Dashboard",
    page_icon="⚡",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Add custom CSS for top navigation bar
custom_css = """
<style>
    /* Reserve space for fixed top nav */
    .stApp {
        padding-top: 58px !important;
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
        background: transparent !important;
        color: #e8e4dc !important;
        -webkit-text-fill-color: #e8e4dc !important;
        caret-color: #e8e4dc !important;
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
        border-color: #d4af37 !important;
        background: #141414 !important;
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
        padding-left: 1.5rem !important;
        padding-right: 1.5rem !important;
    }
    /* Custom top navigation bar */
    .stApp {
        margin-top: 0 !important;
    }
    .main-header {
        display: flex;
        justify-content: space-between;
        align-items: center;
        background: #080808;
        border-bottom: 1px solid #3d3528;
        padding: 10px 20px;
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
        font-size: 1.2em;
        font-weight: bold;
        color: #d4af37;
        font-family: 'Microsoft YaHei', 'Courier New', monospace;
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
        align-items: center;
        margin-right: 30px;
        min-width: 180px;
    }
    .header-ticker-symbol {
        font-weight: bold;
        font-family: 'Courier New', monospace;
        margin-right: 10px;
    }
    .header-ticker-price {
        color: #e8e4dc;
        font-family: 'Courier New', monospace;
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
</style>
"""
st.markdown(custom_css, unsafe_allow_html=True)
st.markdown(GLOBAL_CSS, unsafe_allow_html=True)

# ---------------------------------------------------------------------------
# Top Price Ticker
# ---------------------------------------------------------------------------
def render_price_ticker(state: DashboardState, symbols: list[str] | None = None) -> None:
    """Render a dynamic 24h ticker bar in the header."""
    top_symbols = symbols or DEFAULT_SYMBOLS
    ticker_items = []
    for symbol in top_symbols:
        snap = state.agents.get(symbol)
        if not snap:
            continue

        symbol_short = symbol.replace("USDT", "")
        color = SYMBOL_COLORS.get(symbol, StarGold.GOLD)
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

        ticker_items.append(
            f"<div class='header-ticker-item'>"
            f"<span class='header-ticker-symbol' style='color:{color};'>{symbol_short}</span>"
            f"<span class='header-ticker-price'>{price}</span>"
            f"<span style='margin-left: 10px; color:{change_color}; font-size: 0.9em;'>{arrow} {change_str}</span>"
            f"</div>"
        )

    uptime = time.time() - state.system_start_time if state.system_start_time > 0 else 0
    uptime_str = f"{int(uptime // 3600)}h {int((uptime % 3600) // 60)}m"
    if ticker_items:
        ticker_html = "".join(ticker_items + ticker_items)
    else:
        ticker_html = "<div class='header-ticker-item'><span class='header-ticker-price'>--</span><span style='margin-left: 10px; color:#8a8580; font-size: 0.9em;'>无实时行情数据</span></div>"
    
    header_html = (
        f"<div class='main-header'>"
        f"<div class='header-title'>6celue</div>"
        f"<div class='header-ticker ticker-marquee'><div class='header-ticker-content ticker-track'>{ticker_html}</div></div>"
        f"<div class='header-uptime' style='color:#8a8580; font-size: 0.8em; margin-left: 20px; white-space: nowrap;'>运行时间: {uptime_str}</div>"
        f"<div style='color:#d4af37; margin-left: 10px;'>⚡</div>"
        f"</div>"
    )
    st.markdown(header_html, unsafe_allow_html=True)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
DEFAULT_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT", "DOTUSDT", "LINKUSDT", "LTCUSDT", "TAOUSDT", "AAVEUSDT", "ZECUSDT", "ENJUSDT", "AVAXUSDT", "WLDUSDT", "NEARUSDT", "SUIUSDT"]
OMEGA_THRESHOLD = 2.8
REFRESH_SECONDS = 8

# ---------------------------------------------------------------------------
# State reader
# ---------------------------------------------------------------------------
reader = StateReader()

LOCAL_TZ = datetime.now().astimezone().tzinfo or timezone.utc


def _local_dt(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, tz=LOCAL_TZ)


def _ts_fmt(ts: float) -> str:
    if ts <= 0:
        return "—"
    return _local_dt(ts).strftime("%Y-%m-%d %H:%M:%S")


def _short_ts(ts: float) -> str:
    if ts <= 0:
        return "—"
    return _local_dt(ts).strftime("%H:%M:%S")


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


def _omega_gauge_html(omega: float) -> str:
    pct = min(omega / 5.0 * 100, 100)
    if omega >= OMEGA_THRESHOLD:
        cls = "omega-trigger"
        color = "#ff00ff"  # Magenta
    elif omega >= 2.0:
        cls = "omega-warmup"
        color = "#3498db"  # Blue
    elif omega >= 1.0:
        cls = "omega-normal"
        color = "#f39c12"  # Orange
    else:
        cls = "omega-silent"
        color = "#8a8580"  # Gray
    return '<div class="omega-gauge"><div class="omega-gauge__fill ' + cls + '" style="width:' + str(int(pct)) + '%; background: linear-gradient(90deg, ' + color + ' 0%, ' + color + '80 100%); transition: width 0.5s ease;"></div></div>'

def _omega_signal_label(omega: float) -> tuple[str, str]:
    if omega >= OMEGA_THRESHOLD:
        return "🔴 触发", "#ff00ff"
    elif omega >= 2.0:
        return "🟡 预热", "#3498db"
    elif omega >= 1.0:
        return "⚪ 正常", "#f39c12"
    else:
        return "— 静默", "#8a8580"

def _agent_status_class(snap: AgentSnapshot) -> tuple[str, str]:
    if snap.cooldown_active:
        return "status-cooldown", "冷静期"
    if snap.position_open:
        return "status-active", "持仓中"
    if snap.ready:
        return "status-waiting", "待机"
    return "status-idle", "加载中"


# ---------------------------------------------------------------------------
# Render: Summary Banner
# ---------------------------------------------------------------------------
def render_summary(state: DashboardState) -> None:
    agents = list(state.agents.values())
    realized_pnl = sum(t.pnl_usd for t in state.trades)
    open_count = sum(1 for a in agents if a.position_open)
    total_trades = len(state.trades)
    wins = sum(1 for t in state.trades if t.outcome == "tp")
    win_rate = (wins / total_trades * 100) if total_trades > 0 else 0.0
    uptime = time.time() - state.system_start_time if state.system_start_time > 0 else 0
    uptime_str = f"{int(uptime // 3600)}h {int((uptime % 3600) // 60)}m"

    # Calculate today's data
    today = datetime.now(LOCAL_TZ).strftime("%Y-%m-%d")
    today_trades = [t for t in state.trades if _local_dt(t.closed_at).strftime("%Y-%m-%d") == today]
    today_pnl = sum(t.pnl_usd for t in today_trades)
    today_wins = sum(1 for t in today_trades if t.outcome == "tp")
    today_win_rate = (today_wins / len(today_trades) * 100) if len(today_trades) > 0 else 0.0

    # Calculate return rates
    initial_balance = state.balance.initial_balance
    current_balance = state.balance.total_balance
    current_equity = current_balance + state.balance.unrealized_pnl
    
    # Calculate total return rate
    total_return_rate = 0.0
    if initial_balance > 0:
        total_return_rate = ((current_equity - initial_balance) / initial_balance) * 100
    
    # Calculate today's return rate (simplified: use today's PnL vs initial balance)
    today_return_rate = 0.0
    if initial_balance > 0:
        today_return_rate = (today_pnl / initial_balance) * 100

    equity_pnl = (current_equity - initial_balance) if initial_balance > 0 else realized_pnl

    mode_label = "Demo" if state.dry_run else "Live"
    mode_color = StarGold.BLUE if state.dry_run else StarGold.RED

    st.markdown(f"""
    <div class="summary-banner">
        <div class="summary-banner__title">
            ⚡ 6celue Trading Console
            <span style="font-size:0.5em; color:{mode_color}; border:1px solid {mode_color};
                         padding:2px 8px; border-radius:10px; margin-left:12px;">{mode_label}</span>
        </div>
        <div class="summary-banner__grid">
            <div class="summary-stat">
                <div class="summary-stat__value" style="color:{StarGold.GREEN if total_return_rate >= 0 else StarGold.RED}">
                    {total_return_rate:+.2f}%
                </div>
                <div class="summary-stat__label">累计收益率</div>
            </div>
            <div class="summary-stat">
                <div class="summary-stat__value" style="color:{StarGold.GREEN if today_return_rate >= 0 else StarGold.RED}">
                    {today_return_rate:+.2f}%
                </div>
                <div class="summary-stat__label">今日收益率</div>
            </div>
            <div class="summary-stat">
                <div class="summary-stat__value" style="color:{StarGold.GREEN if equity_pnl >= 0 else StarGold.RED}">
                    {_pnl_sign(equity_pnl)}
                </div>
                <div class="summary-stat__label">累计盈亏</div>
            </div>
            <div class="summary-stat">
                <div class="summary-stat__value" style="color:{StarGold.GREEN if today_pnl >= 0 else StarGold.RED}">
                    {_pnl_sign(today_pnl)}
                </div>
                <div class="summary-stat__label">今日盈亏</div>
            </div>
            <div class="summary-stat">
                <div class="summary-stat__value">{open_count}</div>
                <div class="summary-stat__label">当前持仓</div>
            </div>
            <div class="summary-stat">
                <div class="summary-stat__value" style="color:{StarGold.GREEN if win_rate >= 55 else StarGold.ORANGE}">
                    {win_rate:.1f}%/{total_trades}
                </div>
                <div class="summary-stat__label">累计胜率/交易</div>
            </div>
            <div class="summary-stat">
                <div class="summary-stat__value" style="color:{StarGold.GREEN if today_win_rate >= 55 else StarGold.ORANGE}">
                    {today_win_rate:.1f}%/{len(today_trades)}
                </div>
                <div class="summary-stat__label">今日胜率/交易</div>
            </div>
        </div>
    </div>
    """, unsafe_allow_html=True)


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
    agents = [state.agents[symbol] for symbol in symbols if symbol in state.agents]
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
    
    # Display agents in a grid
    for row_start in range(0, len(agents), cols_per_row):
        cols = st.columns(cols_per_row)
        for i, col in enumerate(cols):
            idx = row_start + i
            if idx >= len(agents):
                break
            snap = agents[idx]
            with col:
                _render_single_card(snap, compact=compact)


def render_agent_table_simple(state: DashboardState, symbols: list[str] | None = None) -> None:
    st.markdown('<div class="section-header">📡 交易状态</div>', unsafe_allow_html=True)

    symbols = symbols or DEFAULT_SYMBOLS
    rows = []
    for sym in symbols:
        snap = state.agents.get(sym)
        if not snap:
            continue
        _, status_text = _agent_status_class(snap)
        pos = "—"
        pnl = 0.0
        if snap.position_open:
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


def _render_single_card(snap: AgentSnapshot, compact: bool = False) -> None:
    sym_color = SYMBOL_COLORS.get(snap.symbol, StarGold.GOLD)
    signal_label, signal_color = _omega_signal_label(snap.omega)
    
    # Border style based on omega level
    if snap.omega >= OMEGA_THRESHOLD:
        border_style = "border: 2px solid #ff00ff; box-shadow: 0 0 12px rgba(255, 0, 255, 0.5);"
    elif snap.omega >= 2.0:
        border_style = "border: 1px solid #3498db;"
    else:
        border_style = ""
    
    # Row 3: Position status
    if snap.cooldown_active:
        pos_label = "冷静期"
        pos_color = "#f39c12"
    elif snap.position_open:
        is_long = str(snap.position_side or "").upper() in {"BUY", "LONG"}
        pos_label = ("多" if is_long else "空") + " @ " + str(round(snap.position_entry, 2))
        pos_color = "#2ecc71" if is_long else "#e74c3c"
    else:
        pos_label = "无持仓"
        pos_color = "#8a8580"
    
    # PnL display
    pnl_display = ""
    if snap.position_open and snap.position_pnl is not None:
        pnl_display = " ← → " + _pnl_sign(snap.position_pnl)
    
    # Create HTML content - 3 rows layout
    html_content = '<div class="agent-card" style="' + border_style + '">'
    
    # Row 1: Symbol + Signal
    html_content += '<div class="agent-card__header">'
    html_content += '<span class="agent-card__symbol" style="color:' + sym_color + '">' + snap.symbol.replace("USDT", "") + '/USDT</span>'
    html_content += '<span style="font-size:0.7em; color:' + signal_color + '; font-weight:bold;">' + signal_label + '</span>'
    html_content += '</div>'
    
    # Row 2: Omega gauge + value
    html_content += '<div style="display:flex; align-items:center; gap:8px; padding:4px 0;">'
    html_content += '<span style="font-size:0.7em; color:#8a8580; white-space:nowrap;">Ω</span>'
    html_content += _omega_gauge_html(snap.omega)
    html_content += '<span style="font-size:0.8em; font-weight:bold; color:' + StarGold.GOLD + ';">' + str(round(snap.omega, 2)) + '</span>'
    html_content += '</div>'
    
    # Row 3: Position status
    html_content += '<div style="font-size:0.75em; color:' + pos_color + '; padding:2px 0;">' + pos_label + pnl_display + '</div>'
    
    html_content += '</div>'
    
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

    trades = list(reversed(state.trades[-50:]))
    if not trades:
        st.info("暂无交易记录")
        return

    # PnL distribution chart
    if HAS_PLOTLY and len(state.trades) > 0:
        col1, col2 = st.columns([2, 1])

        with col1:
            pnls = [t.pnl_usd for t in state.trades]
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
            for t in state.trades:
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
        pnl_cls = "trade-win" if t.outcome == "tp" else "trade-loss"
        sym_color = SYMBOL_COLORS.get(t.symbol, StarGold.TEXT)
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
            f"<td class='{pnl_cls}'>{_pnl_sign(t.pnl_usd)}</td>"
            f"<td>Ω {t.omega_at_entry:.2f}</td>"
            f"<td><span style='color:{tier_color}; font-weight:700'>[{tier}]</span></td>"
            f"<td>{(getattr(t, 'exit_reason_cn', '') or '').strip() or '—'}</td>"
            f"<td><span style='color:{source_color}; font-weight:700'>{source_label}</span></td>"
            f"</tr>"
        )

    st.markdown(f"""
    <table class="signal-table">
        <thead>
            <tr>
                <th>平仓时间</th><th>币种</th><th>方向</th><th>入场</th>
                <th>出场</th><th>数量</th><th>PnL</th><th>入场Ω</th><th>Tier</th><th>平仓原因</th><th>来源</th>
            </tr>
        </thead>
        <tbody>
            {"".join(rows_html)}
        </tbody>
    </table>
    """, unsafe_allow_html=True)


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
        sym_trades = [t for t in state.trades if t.symbol == sym]
        sym_signals = [s for s in state.signals if s.symbol == sym]
        snap = agent

        total = len(sym_trades)
        wins = [t for t in sym_trades if t.outcome == "tp"]
        losses = [t for t in sym_trades if t.outcome == "sl"]
        win_count = len(wins)
        loss_count = len(losses)
        
        # Debug logging
        logger = logging.getLogger("dashboard")
        logger.info(f"[STATS_DEBUG] {sym}: total_trades={total}, wins={win_count}, losses={loss_count}")
        logger.info(f"[STATS_DEBUG] {sym}: trade_list={[(t.signal_id, t.outcome, t.pnl_usd) for t in sym_trades[:5]]}")
        
        win_rate = (win_count / total * 100) if total > 0 else 0.0

        realized_pnl = sum(t.pnl_usd for t in sym_trades)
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
        hold_times = [(t.closed_at - t.opened_at) for t in sym_trades if t.closed_at > 0 and t.opened_at > 0]
        avg_hold = (sum(hold_times) / len(hold_times)) if hold_times else 0.0

        # Executed vs rejected signals
        executed = sum(1 for s in sym_signals if s.action == "executed")
        rejected = sum(1 for s in sym_signals if s.action == "rejected")
        cooldown_blocked = sum(1 for s in sym_signals if s.action == "cooldown")

        # Avg omega at entry
        entry_omegas = [t.omega_at_entry for t in sym_trades if t.omega_at_entry > 0]
        avg_omega = (sum(entry_omegas) / len(entry_omegas)) if entry_omegas else 0.0

        # Cumulative PnL series
        cum_pnl: list[float] = []
        cum = 0.0
        for t in sym_trades:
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
            "trades": sym_trades,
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
        status_text = "持仓中" if snap.position_open else ("冷静期" if snap.cooldown_active else "待机")
        status_color = StarGold.GREEN if snap.position_open else (StarGold.ORANGE if snap.cooldown_active else StarGold.BLUE)

        direction_text = "—"
        direction_color = StarGold.MUTED
        if snap.position_open:
            if str(snap.position_side).upper() == "BUY":
                direction_text = "多"
                direction_color = StarGold.GREEN
            elif str(snap.position_side).upper() == "SELL":
                direction_text = "空"
                direction_color = StarGold.RED

        lev_val = int(getattr(snap, "leverage", 0) or 0)
        lev_text = f"{lev_val}x" if lev_val > 0 else "—"

        display_price = snap.position_entry if (snap.position_open and getattr(snap, "position_entry", 0) > 0) else snap.price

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
                f"<td class='{pnl_cls}'>{_pnl_sign(t.pnl_usd)}</td>"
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
                    <th>数量</th><th>PnL</th><th>收益率</th><th>入场Ω</th>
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
    if bal.total_balance <= 0 and not state.dry_run:
        return

    st.markdown('<div class="section-header">💰 账户余额</div>', unsafe_allow_html=True)

    # Balance row
    margin_pct = (bal.margin_used / bal.total_balance * 100) if bal.total_balance > 0 else 0
    margin_color = StarGold.GREEN if margin_pct < 50 else (StarGold.ORANGE if margin_pct < 80 else StarGold.RED)
    upnl_color = StarGold.GREEN if bal.unrealized_pnl >= 0 else StarGold.RED

    st.markdown(f"""
    <div class="summary-banner" style="margin-bottom:16px">
        <div class="summary-banner__grid">
            <div class="summary-stat">
                <div class="summary-stat__value" style="color:{StarGold.GOLD}">${bal.total_balance:,.2f}</div>
                <div class="summary-stat__label">钱包余额</div>
            </div>
            <div class="summary-stat">
                <div class="summary-stat__value" style="color:{StarGold.GREEN}">${bal.available_balance:,.2f}</div>
                <div class="summary-stat__label">可用余额</div>
            </div>
            <div class="summary-stat">
                <div class="summary-stat__value" style="color:{margin_color}">${bal.margin_used:,.2f}</div>
                <div class="summary-stat__label">已用保证金 ({margin_pct:.1f}%)</div>
            </div>
            <div class="summary-stat">
                <div class="summary-stat__value" style="color:{upnl_color}">{_pnl_sign(bal.unrealized_pnl)}</div>
                <div class="summary-stat__label">未实现盈亏</div>
            </div>
        </div>
    </div>
    """, unsafe_allow_html=True)

    # Fund allocation table
    if state.allocations:
        mode_labels = {"equal": "等额", "weighted": "加权", "dynamic": "动态"}
        mode_label = mode_labels.get(state.allocation_mode, state.allocation_mode)

        with st.expander(f"📊 资金分配详情 ({mode_label})"):
            rows_html = []
            for sym in state.allocations:
                alloc = state.allocations[sym]
                sym_color = SYMBOL_COLORS.get(sym, StarGold.GOLD)
                usage_pct = (alloc.used_usd / alloc.allocated_usd * 100) if alloc.allocated_usd > 0 else 0
                usage_color = StarGold.GREEN if usage_pct < 50 else (StarGold.ORANGE if usage_pct < 80 else StarGold.RED)

                rows_html.append(
                    f"<tr>"
                    f"<td style='color:{sym_color}; font-weight:bold'>{sym.replace('USDT','')}</td>"
                    f"<td>{alloc.weight * 100:.1f}%</td>"
                    f"<td style='font-family:Courier New'>${alloc.allocated_usd:,.2f}</td>"
                    f"<td style='color:{usage_color}; font-family:Courier New'>${alloc.used_usd:,.2f}</td>"
                    f"<td style='color:{StarGold.GREEN}; font-family:Courier New'>${alloc.available_usd:,.2f}</td>"
                    f"<td style='font-family:Courier New'>${alloc.max_position_usd:,.0f}</td>"
                    f"</tr>"
                )

            st.markdown(f"""
            <div style="margin-bottom:8px; color:{StarGold.MUTED}; font-size:0.85em">
                分配模式: <span style="color:{StarGold.GOLD}">{mode_label}</span> |
                储备: 5% | 杠杆: 30x
            </div>
            <table class="signal-table">
                <thead>
                    <tr>
                        <th>币种</th><th>权重</th><th>分配</th>
                        <th>已用</th><th>可用</th><th>最大持仓</th>
                    </tr>
                </thead>
                <tbody>
                    {"".join(rows_html)}
                </tbody>
            </table>
            """, unsafe_allow_html=True)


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
            st.session_state["last_good_state"] = state

    # Always render the top navigation ticker at the top-level (not inside columns)
    render_price_ticker(state, symbols=DEFAULT_SYMBOLS)

    left_col, right_col = st.columns([0.7, 4.3], gap="medium")

    with left_col:
        st.markdown('<div class="left-panel">', unsafe_allow_html=True)
        st.markdown('<div class="left-card"><div class="left-card__title">⚡ 6celue Console</div>', unsafe_allow_html=True)
        refresh_rate = REFRESH_SECONDS
        auto_refresh = st.checkbox("Auto Refresh", value=True)
        if auto_refresh:
            refresh_rate = st.slider("Refresh Interval (sec)", 1, 30, REFRESH_SECONDS)
        st.markdown('</div>', unsafe_allow_html=True)

        state_age_sec = (time.time() - state.last_update) if state and state.last_update > 0 else None
        if state_age_sec is None:
            freshness_label = "未连接"
            freshness_color = StarGold.MUTED
        elif state_age_sec <= 10:
            freshness_label = f"实时 ({state_age_sec:.0f}s)"
            freshness_color = StarGold.GREEN
        elif state_age_sec <= 30:
            freshness_label = f"延迟 ({state_age_sec:.0f}s)"
            freshness_color = StarGold.ORANGE
        else:
            freshness_label = f"陈旧 ({state_age_sec:.0f}s)"
            freshness_color = StarGold.RED

        st.markdown('<div class="left-card"><div class="left-card__title">系统状态</div>', unsafe_allow_html=True)
        st.markdown(
            f'<div style="margin-bottom:8px; font-size:0.9em;">'
            f'数据状态: <span style="color:{freshness_color}; font-weight:700;">{freshness_label}</span>'
            f'</div>',
            unsafe_allow_html=True,
        )
        if state:
            st.markdown(f"**Agents**: {len(state.agents)}")
            st.markdown(f"**Trades**: {len(state.trades)}")
        st.markdown(
            f'<span style="color:{StarGold.MUTED}; font-size:0.8em">'
            f'Last Updated: {_ts_fmt(state.last_update) if state else "—"}'
            f'</span>',
            unsafe_allow_html=True,
        )
        st.markdown('</div>', unsafe_allow_html=True)

        st.markdown('<div class="left-card"><div class="left-card__title">🚨 Event Mode</div>', unsafe_allow_html=True)
        current_event = state.event_state if state else EventState()
        mode_color = {
            "NORMAL": StarGold.GREEN,
            "EVENT_MONITORING": StarGold.ORANGE,
            "FORCE_LONG": StarGold.BLUE,
            "FORCE_SHORT": StarGold.RED,
            "PANIC_EXIT": StarGold.RED,
        }.get(current_event.mode, StarGold.MUTED)
        st.markdown(
            f"当前模式: <span style='color:{mode_color}; font-weight:700'>{current_event.mode}</span>",
            unsafe_allow_html=True,
        )
        st.markdown(
            f"执行方式: <span style='color:{StarGold.GOLD}; font-weight:700'>{'自动' if current_event.execution_mode == 'auto' else '手动'}</span>",
            unsafe_allow_html=True,
        )
        display_bias = current_event.bias
        display_confidence = float(current_event.confidence or 0.0)
        if state and (display_confidence <= 1e-9) and (str(display_bias).upper() == "WAIT"):
            core_weights = {"BTCUSDT": 1.0, "ETHUSDT": 0.9, "SOLUSDT": 0.8}
            core_score = 0.0
            for sym, w in core_weights.items():
                snap = state.agents.get(sym)
                if not snap:
                    continue
                pct = float(getattr(snap, "price_change_percent", 0.0) or getattr(snap, "price_change_pct", 0.0) or 0.0)
                omega = float(getattr(snap, "omega", 0.0) or 0.0)
                signal = 0.0
                if pct >= 0.35:
                    signal += 1.0
                elif pct <= -0.35:
                    signal -= 1.0
                if omega >= 2.8:
                    signal += 0.5
                elif 0 < omega <= 1.2:
                    signal -= 0.5
                core_score += w * signal
            if core_score > 1.0:
                display_bias = "LONG"
                display_confidence = min(0.9, 0.4 + min(core_score, 2.0) * 0.15)
            elif core_score < -1.0:
                display_bias = "SHORT"
                display_confidence = min(0.9, 0.4 + min(abs(core_score), 2.0) * 0.15)
            else:
                display_bias = "WAIT"
                display_confidence = 0.0

        bias_color = {
            "LONG": StarGold.GREEN,
            "SHORT": StarGold.RED,
            "WAIT": StarGold.ORANGE,
        }.get(str(display_bias).upper(), StarGold.MUTED)
        st.markdown(
            "趋势判断: "
            f"<span style='color:{bias_color}; font-weight:800'>{str(display_bias).upper()}</span> "
            f"<span style='color:{StarGold.MUTED}'>({display_confidence:.0%})</span>",
            unsafe_allow_html=True,
        )
        if current_event.bias_reason:
            st.caption(f"依据: {current_event.bias_reason}")

        ready_color = StarGold.GREEN if current_event.ready_to_execute else StarGold.ORANGE
        st.markdown(
            "事件监控: "
            f"<span style='color:{ready_color}; font-weight:800'>{'可执行' if current_event.ready_to_execute else '观察中'}</span> "
            f"<span style='color:{StarGold.MUTED}'>[{current_event.status} | {_short_ts(state.last_update) if state else '—'}]</span>",
            unsafe_allow_html=True,
        )
        if current_event.candidate_symbols:
            st.caption("候选币: " + ", ".join(s.replace("USDT", "") for s in current_event.candidate_symbols))
        if current_event.execute_hint:
            st.caption(f"建议: {current_event.execute_hint}")
        if current_event.message:
            st.caption(f"消息: {current_event.message}")
        if current_event.updated_at:
            st.caption(f"更新: {_ts_fmt(current_event.updated_at)}")
        if current_event.last_applied_at:
            st.caption(f"应用: {_ts_fmt(current_event.last_applied_at)}")
        if current_event.execution_mode == "auto":
            cooldown_remaining = max(0, int(float(current_event.auto_cooldown_until or 0.0) - time.time()))
            cd_text = (
                f"冷却 {cooldown_remaining // 60}m {cooldown_remaining % 60}s"
                if cooldown_remaining > 0 else "无冷却"
            )
            st.caption(f"自动确认: {current_event.auto_ready_streak} | {cd_text}")
        if current_event.reason:
            st.caption(f"原因: {current_event.reason}")

        # Alpha Override Status Display
        try:
            from engine.alpha_override import BTCDirectionManager
            btc_stats = BTCDirectionManager.get_stats()
            if btc_stats["direction"] != "UNKNOWN":
                btc_color = {
                    "LONG": StarGold.GREEN,
                    "SHORT": StarGold.RED,
                    "FLAT": StarGold.ORANGE,
                }.get(btc_stats["direction"], StarGold.MUTED)
                
                override_pct = 0
                if btc_stats["conflict_count"] > 0:
                    override_pct = (btc_stats["override_count"] / btc_stats["conflict_count"]) * 100
                
                st.markdown('<div class="left-card"><div class="left-card__title">🎯 Alpha Override</div>', unsafe_allow_html=True)
                st.markdown(
                    f"BTC方向: <span style='color:{btc_color}; font-weight:700'>{btc_stats['direction']}</span><br>"
                    f"Omega: <span style='color:{StarGold.GOLD}'>{btc_stats['omega']:.2f}</span><br>"
                    f"冲突次数: {btc_stats['conflict_count']} | 触发: {btc_stats['override_count']}<br>"
                    f"触发率: <span style='color:{StarGold.GOLD}'>{override_pct:.1f}%</span>",
                    unsafe_allow_html=True,
                )
                st.markdown('</div>', unsafe_allow_html=True)
        except Exception:
            pass

        # Black-Box-Opener: 今日过滤信号统计
        if state and state.signals:
            today = int(time.time() // 86400)
            today_signals = [s for s in state.signals if int(s.timestamp // 86400) == today]
            rejected_signals = [s for s in today_signals if s.action == "rejected"]
            alpha_rejected = [s for s in rejected_signals if "Alpha_Override" in (s.reject_reason or "")]

            if rejected_signals:
                st.markdown('<div class="left-card"><div class="left-card__title">🛡️ 今日过滤统计</div>', unsafe_allow_html=True)
                st.markdown(
                    f"总拒绝信号: <span style='color:{StarGold.RED}'>{len(rejected_signals)}</span><br>"
                    f"Alpha冲突拦截: <span style='color:{StarGold.ORANGE}'>{len(alpha_rejected)}</span><br>"
                    f"通过信号: <span style='color:{StarGold.GREEN}'>{len([s for s in today_signals if s.action == 'executed'])}</span>",
                    unsafe_allow_html=True,
                )
                st.markdown('</div>', unsafe_allow_html=True)

        event_reason = st.text_input(
            "Event Reason",
            value=current_event.reason or "macro / breakout / manual override",
            key="event_reason_input",
        )
        execution_mode_ui = st.radio(
            "执行方式",
            options=["manual", "auto"],
            horizontal=True,
            index=0 if current_event.execution_mode != "auto" else 1,
            format_func=lambda x: "手动" if x == "manual" else "自动",
            key="event_execution_mode",
        )
        if execution_mode_ui != current_event.execution_mode:
            state.event_state = _set_event_execution_mode(current_event, execution_mode_ui)
            st.rerun()
        col1, col2 = st.columns(2)
        with col1:
            if st.button("恢复正常", width="stretch"):
                state.event_state = _request_event_mode("NORMAL", current_event, event_reason)
                st.rerun()
            if st.button("监控模式", width="stretch"):
                state.event_state = _request_event_mode("EVENT_MONITORING", current_event, event_reason)
                st.rerun()
            if st.button("强制做多", width="stretch"):
                state.event_state = _request_event_mode("FORCE_LONG", current_event, event_reason)
                st.rerun()
        with col2:
            if st.button("强制做空", width="stretch"):
                state.event_state = _request_event_mode("FORCE_SHORT", current_event, event_reason)
                st.rerun()
            if st.button("紧急平仓", width="stretch"):
                state.event_state = _request_event_mode("PANIC_EXIT", current_event, event_reason)
                st.rerun()
        st.markdown('</div>', unsafe_allow_html=True)
        st.markdown('</div>', unsafe_allow_html=True)

    with right_col:
        render_summary(state)

        render_balance_panel(state)

        render_agent_cards(state, symbols=DEFAULT_SYMBOLS, cols_per_row=4, compact=False)

        render_coin_detail(state)

        with st.expander("图表", expanded=False):
            render_omega_charts(state, symbols=DEFAULT_SYMBOLS)
            render_price_charts(state, symbols=DEFAULT_SYMBOLS)

        with st.expander("历史与复盘", expanded=False):
            tab1, tab2, tab3, tab4 = st.tabs(["📋 信号历史", "💰 交易记录", "📊 每日复盘", "🔍 诊断终端"])
            with tab1:
                render_signal_history(state)
            with tab2:
                render_trade_history(state)
            with tab3:
                render_daily_review(state)
            with tab4:
                render_diagnostic_terminal()

    # Auto-refresh
    if auto_refresh:
        time.sleep(refresh_rate)
        st.rerun()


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
        with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
            log_content = f.read()
        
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
if __name__ == "__main__":
    main()
else:
    main()
