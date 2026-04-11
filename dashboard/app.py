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
import time
from datetime import datetime, timezone
from pathlib import Path

import streamlit as st

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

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
    initial_sidebar_state="collapsed",
)

# Add custom CSS for top navigation bar
custom_css = """
<style>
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
        position: sticky;
        top: 0;
        z-index: 100;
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
            transform: translateX(100%);
        }
        100% {
            transform: translateX(-100%);
        }
    }
    /* Hide default Streamlit header */
    [data-testid="stHeader"] {
        display: none !important;
    }
    section[data-testid="stSidebar"] {
        background: #000000 !important;
        border-right: 1px solid #8f7a3a !important;
    }
    section[data-testid="stSidebar"] * {
        color: #f5f2ea;
    }
    section[data-testid="stSidebar"] [data-testid="stMarkdownContainer"] p,
    section[data-testid="stSidebar"] [data-testid="stMarkdownContainer"] li,
    section[data-testid="stSidebar"] label,
    section[data-testid="stSidebar"] .stCaption {
        color: #f5f2ea !important;
    }
    section[data-testid="stSidebar"] [data-baseweb="input"] > div {
        background: #000000 !important;
        border: 1px solid #8f7a3a !important;
        border-radius: 12px !important;
        box-shadow: none !important;
    }
    section[data-testid="stSidebar"] input {
        background: transparent !important;
        color: #f5f2ea !important;
        caret-color: #f5f2ea !important;
    }
    section[data-testid="stSidebar"] input::placeholder {
        color: #cfc7b8 !important;
        opacity: 1 !important;
    }
    section[data-testid="stSidebar"] .stButton > button {
        width: 100%;
        background: #000000 !important;
        color: #f5f2ea !important;
        border: 1px solid #8f7a3a !important;
        border-radius: 12px !important;
        box-shadow: none !important;
    }
    section[data-testid="stSidebar"] .stButton > button:hover {
        border-color: #d4af37 !important;
        color: #ffffff !important;
        background: #0b0b0b !important;
    }
    section[data-testid="stSidebar"] .stButton > button:disabled {
        background: #050505 !important;
        color: #b8b0a0 !important;
        border-color: #5d5130 !important;
        opacity: 1 !important;
    }
    section[data-testid="stSidebar"] hr {
        border-color: #8f7a3a !important;
    }
</style>
"""
st.markdown(custom_css, unsafe_allow_html=True)
st.markdown(GLOBAL_CSS, unsafe_allow_html=True)

# ---------------------------------------------------------------------------
# Top Price Ticker
# ---------------------------------------------------------------------------
def render_price_ticker(state: DashboardState) -> None:
    """Render a dynamic 24h ticker bar in the header."""
    top_symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT", "DOTUSDT", "LINKUSDT", "LTCUSDT", "TAOUSDT", "AAVEUSDT"]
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
DEFAULT_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT", "DOTUSDT", "LINKUSDT", "LTCUSDT", "TAOUSDT", "AAVEUSDT"]
OMEGA_THRESHOLD = 2.8
REFRESH_SECONDS = 5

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
    write_event_state(next_state)
    return next_state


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
    write_event_state(next_state)
    return next_state


def _pnl_sign(pnl: float) -> str:
    if pnl > 0:
        return f"+${pnl:,.2f}"
    elif pnl < 0:
        return f"-${abs(pnl):,.2f}"
    return "$0.00"


def _omega_gauge_html(omega: float) -> str:
    pct = min(omega / 5.0 * 100, 100)
    if omega >= OMEGA_THRESHOLD:
        cls = "omega-vacuum"
        color = "#ff00ff"  # Magenta
    elif omega >= 2.0:
        cls = "omega-high"
        color = "#3498db"  # Blue
    elif omega >= 1.0:
        cls = "omega-mid"
        color = "#f39c12"  # Orange
    else:
        cls = "omega-low"
        color = "#8a8580"  # Gray
    return '<div class="omega-gauge"><div class="omega-gauge__fill ' + cls + '" style="width:' + str(int(pct)) + '%; background: linear-gradient(90deg, ' + color + ' 0%, ' + color + '80 100%); transition: width 0.5s ease;"></div></div>'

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
    
    # Calculate total return rate
    total_return_rate = 0.0
    if initial_balance > 0:
        total_return_rate = ((current_balance - initial_balance) / initial_balance) * 100
    
    # Calculate today's return rate (simplified: use today's PnL vs initial balance)
    today_return_rate = 0.0
    if initial_balance > 0:
        today_return_rate = (today_pnl / initial_balance) * 100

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
                    {total_return_rate:+.1f}%
                </div>
                <div class="summary-stat__label">累计收益率</div>
            </div>
            <div class="summary-stat">
                <div class="summary-stat__value" style="color:{StarGold.GREEN if today_return_rate >= 0 else StarGold.RED}">
                    {today_return_rate:+.1f}%
                </div>
                <div class="summary-stat__label">今日收益率</div>
            </div>
            <div class="summary-stat">
                <div class="summary-stat__value" style="color:{StarGold.GREEN if realized_pnl >= 0 else StarGold.RED}">
                    {_pnl_sign(realized_pnl)}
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
def render_agent_cards(state: DashboardState) -> None:
    st.markdown('<div class="section-header">📡 交易状态</div>', unsafe_allow_html=True)

    # Display agents with attention-first ordering:
    # open positions first, then ready symbols, while preserving default symbol order.
    default_order = {symbol: idx for idx, symbol in enumerate(DEFAULT_SYMBOLS)}
    agents = [state.agents[symbol] for symbol in DEFAULT_SYMBOLS if symbol in state.agents]
    agents.sort(
        key=lambda snap: (
            0 if snap.position_open else 1,
            0 if snap.ready else 1,
            default_order.get(snap.symbol, len(DEFAULT_SYMBOLS)),
        )
    )

    if not agents:
        st.info("暂无交易状态数据，请检查后端是否运行。")
        return
    
    # Display agents in a grid
    cols_per_row = 3
    for row_start in range(0, len(agents), cols_per_row):
        cols = st.columns(cols_per_row)
        for i, col in enumerate(cols):
            idx = row_start + i
            if idx >= len(agents):
                break
            snap = agents[idx]
            with col:
                _render_single_card(snap)


def _render_single_card(snap: AgentSnapshot) -> None:
    status_cls, status_text = _agent_status_class(snap)
    sym_color = SYMBOL_COLORS.get(snap.symbol, StarGold.GOLD)
    if snap.cooldown_active:
        execution_label = "冷静期"
        execution_color = StarGold.ORANGE
    elif snap.position_open:
        execution_label = "持仓中"
        execution_color = StarGold.BLUE
    elif snap.ready:
        execution_label = "可交易"
        execution_color = StarGold.GREEN
    else:
        execution_label = "加载中"
        execution_color = StarGold.MUTED

    # Position bar
    if snap.position_open:
        pos_cls = "position-bar__long" if snap.position_side == "BUY" else "position-bar__short"
        pos_label = "做多" if snap.position_side == "BUY" else "做空"
        # Calculate margin used (notional value / leverage) directly in frontend
        leverage = 30
        margin_used = 0.0
        if snap.position_entry > 0 and snap.position_qty > 0:
            notional_value = abs(snap.position_entry * snap.position_qty)
            margin_used = notional_value / leverage
        pos_html = '<div class="position-bar ' + pos_cls + '">'  
        pos_html += '<span style="flex:1">' + pos_label + ' @ ' + str(round(snap.position_entry, 2)) + '</span>'
        pos_html += '<span style="flex:1">数量: ' + str(round(snap.position_qty, 4)) + '</span>'
        pos_html += '<span style="flex:0.8">杠杆: ' + str(leverage) + 'x</span>'
        pos_html += '<span style="flex:1">保证金: $' + str(round(margin_used, 2)) + '</span>'
        pos_html += '<span style="flex:1" class="' + _pnl_class(snap.position_pnl) + '">' + _pnl_sign(snap.position_pnl) + '</span>'
        pos_html += '</div>'
    else:
        pos_html = '<div class="position-bar position-bar__none"><span style="color:#8a8580">无持仓</span></div>'

    # Win rate
    wr = (snap.winning_trades / snap.total_trades * 100) if snap.total_trades > 0 else 0.0

    # Create HTML content
    html_content = '<div class="agent-card">'
    html_content += '<div class="agent-card__header">'
    html_content += '<span class="agent-card__symbol" style="color:' + sym_color + '">' + snap.symbol.replace("USDT", "") + '/USDT</span>'
    html_content += '<span class="agent-card__status ' + status_cls + '">' + status_text + '</span>'
    html_content += '</div>'
    html_content += '<div class="agent-card__metrics">'
    
    # Price metric
    html_content += '<div class="metric-box">'
    html_content += '<div class="metric-box__label">价格</div>'
    html_content += '<div class="metric-box__value">' + str(round(snap.price, 2)) + '</div>'
    html_content += '</div>'
    
    # Signal execution status
    html_content += '<div class="metric-box">'
    html_content += '<div class="metric-box__label">信号执行</div>'
    html_content += '<div class="metric-box__value" style="color:' + execution_color + '">' + execution_label + '</div>'
    html_content += '</div>'
    
    # Omega metric
    html_content += '<div class="metric-box">'
    html_content += '<div class="metric-box__label">Omega Ω</div>'
    html_content += '<div class="metric-box__value gold">' + str(round(snap.omega, 3)) + '</div>'
    html_content += _omega_gauge_html(snap.omega)
    html_content += '</div>'
    

    
    # Trades and win rate metric
    html_content += '<div class="metric-box">'
    html_content += '<div class="metric-box__label">交易 / 胜率</div>'
    html_content += '<div class="metric-box__value">' + str(snap.total_trades) + ' / ' + str(round(wr, 0)) + '%</div>'
    html_content += '</div>'
    
    # Consecutive SL metric
    html_content += '<div class="metric-box">'
    html_content += '<div class="metric-box__label">连亏</div>'
    if snap.consecutive_sl >= 3:
        html_content += '<div class="metric-box__value negative">' + str(snap.consecutive_sl) + '</div>'
    else:
        html_content += '<div class="metric-box__value">' + str(snap.consecutive_sl) + '</div>'
    html_content += '</div>'
    
    html_content += '</div>'
    html_content += pos_html
    html_content += '</div>'
    
    st.markdown(html_content, unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Render: Omega Charts (Plotly)
# ---------------------------------------------------------------------------
def render_omega_charts(state: DashboardState) -> None:
    if not HAS_PLOTLY:
        st.warning("Plotly not installed, cannot display charts")
        return

    st.markdown('<div class="section-header">🔬 Omega (Ω) 监控</div>', unsafe_allow_html=True)

    # Display agents in the correct order
    agents = []
    for symbol in DEFAULT_SYMBOLS:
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

    st.plotly_chart(fig, use_container_width=True)


# ---------------------------------------------------------------------------
# Render: Price Charts with signals
# ---------------------------------------------------------------------------
def render_price_charts(state: DashboardState) -> None:
    if not HAS_PLOTLY:
        return

    st.markdown('<div class="section-header">📈 价格趋势 & 信号</div>', unsafe_allow_html=True)

    agents = list(state.agents.values())
    if not agents:
        st.info("暂无交易状态数据")
        return

    symbols = [a.symbol for a in agents]
    selected = st.selectbox(
        "Select Symbol",
        symbols,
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

    st.plotly_chart(fig, use_container_width=True)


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
        rows_html.append(
            f"<tr>"
            f"<td>{_short_ts(sig.timestamp)}</td>"
            f"<td style='color:{SYMBOL_COLORS.get(sig.symbol, StarGold.TEXT)}'>{sig.symbol.replace('USDT','')}</td>"
            f"<td>{sig.signal_type}</td>"
            f"<td style='color:{side_color}'>{sig.side}</td>"
            f"<td style='color:{StarGold.GOLD}'>{sig.omega:.3f}</td>"
            f"<td>{sig.entry_price:,.2f}</td>"
            f"<td style='color:{action_color}'>{sig.action}</td>"
            f"<td style='color:{StarGold.MUTED}'>{sig.reject_reason[:30] if sig.reject_reason else '—'}</td>"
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
            st.plotly_chart(fig, use_container_width=True)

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
            st.plotly_chart(fig2, use_container_width=True)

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
            f"<td><span style='color:{source_color}; font-weight:700'>{source_label}</span></td>"
            f"</tr>"
        )

    st.markdown(f"""
    <table class="signal-table">
        <thead>
            <tr>
                <th>平仓时间</th><th>币种</th><th>方向</th><th>入场</th>
                <th>出场</th><th>数量</th><th>PnL</th><th>入场Ω</th><th>来源</th>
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
        pf_str = f'{s["profit_factor"]:.2f}' if s["profit_factor"] != float("inf") else "∞"
        pf_color = StarGold.GREEN if s["profit_factor"] > 1.5 else (StarGold.ORANGE if s["profit_factor"] >= 1.0 else StarGold.RED)

        snap = s["snap"]
        status_text = "持仓中" if snap.position_open else ("冷静期" if snap.cooldown_active else "待机")
        status_color = StarGold.GREEN if snap.position_open else (StarGold.ORANGE if snap.cooldown_active else StarGold.BLUE)

        rows_html.append(
            f"<tr>"
            f"<td style='color:{sym_color}; font-weight:bold'>{sym.replace('USDT','')}/USDT</td>"
            f"<td style='color:{status_color}'>{status_text}</td>"
            f"<td style='font-family:Courier New'>{snap.price:,.2f}</td>"
            f"<td style='color:{rpnl_color}; font-family:Courier New'>{_pnl_sign(s['realized_pnl'])}</td>"
            f"<td style='color:{pnl_color}; font-family:Courier New'>{_pnl_sign(s['total_pnl'])}</td>"
            f"<td>{s['total']}</td>"
            f"<td style='color:{wr_color}'>{s['win_rate']:.1f}%</td>"
            f"<td style='color:{pf_color}'>{pf_str}</td>"
            f"<td style='color:{StarGold.GOLD}'>{snap.omega:.3f}</td>"
            f"<td style='color:{StarGold.RED if s['max_dd'] > 0 else StarGold.MUTED}'>"
            f"-${s['max_dd']:,.2f}</td>"
            f"</tr>"
        )

    st.markdown(f"""
    <table class="signal-table">
        <thead>
            <tr>
                <th>币种</th><th>状态</th><th>价格</th><th>已实现盈亏</th>
                <th>总盈亏</th><th>交易</th><th>胜率</th><th>盈亏比</th>
                <th>Omega Ω</th><th>最大回撤</th>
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
    st.markdown(f"""
    <div class="coin-detail-header">
        <span class="coin-detail-header__symbol" style="color:{sym_color}">{sym_short}/USDT</span>
        <span class="coin-detail-header__price">{snap.price:,.2f}</span>
        <span class="agent-card__status {status_cls}">{status_text}</span>
    </div>
    """, unsafe_allow_html=True)

    # PnL row: 5 key metrics
    rpnl = stats["realized_pnl"]
    upnl = stats["unrealized_pnl"]
    tpnl = stats["total_pnl"]
    rpnl_color = StarGold.GREEN if rpnl >= 0 else StarGold.RED
    upnl_color = StarGold.GREEN if upnl >= 0 else StarGold.RED
    tpnl_color = StarGold.GREEN if tpnl >= 0 else StarGold.RED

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
            <div class="coin-pnl-card__label">盈亏比</div>
            <div class="coin-pnl-card__value" style="color:{StarGold.GOLD}">
                {'∞' if stats['profit_factor'] == float('inf') else f"{stats['profit_factor']:.2f}"}
            </div>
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
        pos_side = "做多" if snap.position_side == "BUY" else "做空"
        pos_color = StarGold.GREEN if snap.position_side == "BUY" else StarGold.RED
        pnl_color = StarGold.GREEN if snap.position_pnl >= 0 else StarGold.RED
        # Calculate leverage and margin directly in frontend
        leverage = 30
        margin_used = 0.0
        if snap.position_entry > 0 and snap.position_qty > 0:
            notional_value = abs(snap.position_entry * snap.position_qty)
            margin_used = notional_value / leverage
        # Calculate stop loss if not available
        position_sl = snap.position_sl
        if position_sl == 0:
            # Estimate stop loss (1% of entry price)
            if snap.position_side == "BUY":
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
                    <div class="metric-box__value">{snap.position_qty:.4f}</div>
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
            st.plotly_chart(fig, use_container_width=True)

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
            st.plotly_chart(fig2, use_container_width=True)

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

    # Sidebar
    with st.sidebar:
        st.markdown(f"### ⚡ 6celue Console")
        demo_mode = st.checkbox("Demo Mode", value=state is None)
        auto_refresh = st.checkbox("Auto Refresh", value=True)
        if auto_refresh:
            refresh_rate = st.slider("Refresh Interval (sec)", 1, 30, REFRESH_SECONDS)

        st.markdown("---")
        st.markdown(f"**Omega Threshold**: {OMEGA_THRESHOLD}")
        st.markdown(f"**Leverage**: 30x")
        st.markdown(f"**Risk/Trade**: 1.5%")
        st.markdown("---")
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
            unsafe_allow_html=True
        )

        st.markdown("---")
        st.markdown("### 🚨 Event Mode")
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
        if current_event.execution_mode == "auto":
            cooldown_remaining = max(0, int(float(current_event.auto_cooldown_until or 0.0) - time.time()))
            cooldown_text = (
                f"冷却中 {cooldown_remaining // 60}m {cooldown_remaining % 60}s"
                if cooldown_remaining > 0 else "可自动执行"
            )
            st.caption(
                f"自动保护: 置信度≥70% 且连续确认≥2 次 | 当前连续确认: {current_event.auto_ready_streak}"
            )
            st.caption(f"自动冷却: {cooldown_text}")
        if current_event.reason:
            st.caption(f"原因: {current_event.reason}")
        bias_color = {
            "LONG": StarGold.GREEN,
            "SHORT": StarGold.RED,
            "WAIT": StarGold.ORANGE,
        }.get(current_event.bias, StarGold.MUTED)
        st.markdown(
            f"建议方向: <span style='color:{bias_color}; font-weight:700'>{current_event.bias}</span>"
            f" <span style='color:{StarGold.MUTED}'>({current_event.confidence:.0%})</span>",
            unsafe_allow_html=True,
        )
        if current_event.bias_reason:
            st.caption(f"判向依据: {current_event.bias_reason}")
        execute_ready_color = StarGold.GREEN if current_event.ready_to_execute else StarGold.ORANGE
        st.markdown(
            f"执行条件: <span style='color:{execute_ready_color}; font-weight:700'>{'已满足' if current_event.ready_to_execute else '观察中'}</span>",
            unsafe_allow_html=True,
        )
        if current_event.candidate_symbols:
            st.caption(f"候选核心币: {', '.join(sym.replace('USDT', '') for sym in current_event.candidate_symbols)}")
        if current_event.execute_hint:
            st.caption(f"执行建议: {current_event.execute_hint}")
        if current_event.message:
            message_items = [item.strip() for item in str(current_event.message).split(",") if item.strip()]
            if len(message_items) <= 1:
                st.caption(f"执行结果: {current_event.message}")
            else:
                st.markdown("执行结果:")
                for item in message_items[:8]:
                    st.caption(f"- {item}")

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
        suggested_mode = ""
        if current_event.bias == "LONG":
            suggested_mode = "FORCE_LONG"
        elif current_event.bias == "SHORT":
            suggested_mode = "FORCE_SHORT"
        suggestion_ready = bool(suggested_mode) and current_event.ready_to_execute and current_event.confidence >= 0.55
        if st.button(
            "按建议执行",
            use_container_width=True,
            disabled=not suggestion_ready,
            help="需要 bias 为 LONG/SHORT 且系统判定已满足执行条件",
        ):
            state.event_state = _request_event_mode(
                suggested_mode,
                current_event,
                f"suggested:{current_event.bias} | {event_reason}",
            )
            st.rerun()
        col1, col2 = st.columns(2)
        with col1:
            if st.button("恢复正常", use_container_width=True):
                state.event_state = _request_event_mode("NORMAL", current_event, event_reason)
                st.rerun()
            if st.button("监控模式", use_container_width=True):
                state.event_state = _request_event_mode("EVENT_MONITORING", current_event, event_reason)
                st.rerun()
            if st.button("强制做多", use_container_width=True):
                state.event_state = _request_event_mode("FORCE_LONG", current_event, event_reason)
                st.rerun()
        with col2:
            if st.button("强制做空", use_container_width=True):
                state.event_state = _request_event_mode("FORCE_SHORT", current_event, event_reason)
                st.rerun()
            if st.button("紧急平仓", use_container_width=True):
                state.event_state = _request_event_mode("PANIC_EXIT", current_event, event_reason)
                st.rerun()

    if state is None:
        st.warning("🔌 Trading engine not running. Please start the trading engine to see real data.", icon="⚠️")
        # Create an empty state instead of returning
        from dashboard.state import DashboardState
        state = DashboardState()
        # Set some default values to avoid errors
        state.dry_run = True
    
    if demo_mode:
        st.warning("📡 Demo Mode is disabled. Only real data will be displayed.", icon="ℹ️")
        demo_mode = False

    # Render price ticker at the top
    render_price_ticker(state)
    
    # Render all panels
    render_summary(state)

    # Account balance & fund allocation
    render_balance_panel(state)

    render_agent_cards(state)

    # Per-coin detail panel (收益详情 & 数据指标)
    render_coin_detail(state)

    # Combined layout for charts and risk data
    render_omega_charts(state)

    render_price_charts(state)

    # Tabs for history, review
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
    log_path = "/Users/xinquanwang/Star_Goal_Factory/claude star/7/6celue/shared/vault/stargold/diagnostics.log"
    if Path(log_path).exists():
        with open(log_path, "r") as f:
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
