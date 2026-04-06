"""
6celue 交易看板 — Streamlit 实时仪表盘

运行: streamlit run dashboard/app.py

功能：
- 6 Agent 实时状态卡片（价格/Omega/持仓/PnL）
- 总览面板（总PnL/胜率/交易次数/持仓数）
- Omega 压强实时折线图（Plotly）
- 价格走势叠加信号标注
- 信号历史表格
- 交易记录（PnL 分布）
- 风险管理状态（冷静期/连亏）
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
    AgentSnapshot,
    DashboardState,
    SignalRecord,
    StateReader,
    TradeRecord,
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
    page_title="6celue · 交易看板",
    page_icon="⚡",
    layout="wide",
    initial_sidebar_state="collapsed",
)
st.markdown(GLOBAL_CSS, unsafe_allow_html=True)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
DEFAULT_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT"]
OMEGA_THRESHOLD = 2.8
REFRESH_SECONDS = 5

# ---------------------------------------------------------------------------
# State reader
# ---------------------------------------------------------------------------
reader = StateReader()


def _ts_fmt(ts: float) -> str:
    if ts <= 0:
        return "—"
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _short_ts(ts: float) -> str:
    if ts <= 0:
        return "—"
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%H:%M:%S")


def _pnl_class(pnl: float) -> str:
    if pnl > 0:
        return "positive"
    elif pnl < 0:
        return "negative"
    return ""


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
    elif omega >= 2.0:
        cls = "omega-high"
    elif omega >= 1.0:
        cls = "omega-mid"
    else:
        cls = "omega-low"
    return (
        f'<div class="omega-gauge">'
        f'<div class="omega-gauge__fill {cls}" style="width:{pct:.0f}%"></div>'
        f'</div>'
    )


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
    total_pnl = sum(a.position_pnl for a in agents if a.position_open)
    realized_pnl = sum(t.pnl_usd for t in state.trades)
    open_count = sum(1 for a in agents if a.position_open)
    total_trades = len(state.trades)
    wins = sum(1 for t in state.trades if t.outcome == "tp")
    win_rate = (wins / total_trades * 100) if total_trades > 0 else 0.0
    uptime = time.time() - state.system_start_time if state.system_start_time > 0 else 0
    uptime_str = f"{int(uptime // 3600)}h {int((uptime % 3600) // 60)}m"

    mode_label = "模拟" if state.dry_run else "实盘"
    mode_color = StarGold.BLUE if state.dry_run else StarGold.RED

    st.markdown(f"""
    <div class="summary-banner">
        <div class="summary-banner__title">
            ⚡ 6celue 交易控制台
            <span style="font-size:0.5em; color:{mode_color}; border:1px solid {mode_color};
                         padding:2px 8px; border-radius:10px; margin-left:12px;">{mode_label}</span>
        </div>
        <div class="summary-banner__grid">
            <div class="summary-stat">
                <div class="summary-stat__value" style="color:{StarGold.GREEN if realized_pnl >= 0 else StarGold.RED}">
                    {_pnl_sign(realized_pnl)}
                </div>
                <div class="summary-stat__label">已实现 PnL</div>
            </div>
            <div class="summary-stat">
                <div class="summary-stat__value" style="color:{StarGold.GREEN if total_pnl >= 0 else StarGold.RED}">
                    {_pnl_sign(total_pnl)}
                </div>
                <div class="summary-stat__label">未实现 PnL</div>
            </div>
            <div class="summary-stat">
                <div class="summary-stat__value">{open_count}</div>
                <div class="summary-stat__label">持仓数</div>
            </div>
            <div class="summary-stat">
                <div class="summary-stat__value">{total_trades}</div>
                <div class="summary-stat__label">总交易</div>
            </div>
            <div class="summary-stat">
                <div class="summary-stat__value" style="color:{StarGold.GREEN if win_rate >= 55 else StarGold.ORANGE}">
                    {win_rate:.1f}%
                </div>
                <div class="summary-stat__label">胜率</div>
            </div>
            <div class="summary-stat">
                <div class="summary-stat__value">{uptime_str}</div>
                <div class="summary-stat__label">运行时间</div>
            </div>
        </div>
    </div>
    """, unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Render: Agent Cards (6 cards in 3x2 grid)
# ---------------------------------------------------------------------------
def render_agent_cards(state: DashboardState) -> None:
    st.markdown('<div class="section-header">📡 Agent 状态面板</div>', unsafe_allow_html=True)

    for row_start in range(0, 6, 3):
        cols = st.columns(3)
        for i, col in enumerate(cols):
            idx = row_start + i
            if idx >= len(DEFAULT_SYMBOLS):
                break
            sym = DEFAULT_SYMBOLS[idx]
            snap = state.agents.get(sym, AgentSnapshot(symbol=sym))
            with col:
                _render_single_card(snap)


def _render_single_card(snap: AgentSnapshot) -> None:
    status_cls, status_text = _agent_status_class(snap)
    sym_color = SYMBOL_COLORS.get(snap.symbol, StarGold.GOLD)

    # Position bar
    if snap.position_open:
        pos_cls = "position-bar__long" if snap.position_side == "BUY" else "position-bar__short"
        pos_label = "LONG" if snap.position_side == "BUY" else "SHORT"
        pos_html = (
            f'<div class="position-bar {pos_cls}">'
            f'<span>{pos_label} @ {snap.position_entry:,.2f}</span>'
            f'<span>数量: {snap.position_qty:.4f}</span>'
            f'<span class="{_pnl_class(snap.position_pnl)}">{_pnl_sign(snap.position_pnl)}</span>'
            f'</div>'
        )
    else:
        pos_html = '<div class="position-bar position-bar__none"><span style="color:#8a8580">无持仓</span></div>'

    # Win rate
    wr = (snap.winning_trades / snap.total_trades * 100) if snap.total_trades > 0 else 0.0

    st.markdown(f"""
    <div class="agent-card">
        <div class="agent-card__header">
            <span class="agent-card__symbol" style="color:{sym_color}">{snap.symbol.replace("USDT","")}/USDT</span>
            <span class="agent-card__status {status_cls}">{status_text}</span>
        </div>
        <div class="agent-card__metrics">
            <div class="metric-box">
                <div class="metric-box__label">价格</div>
                <div class="metric-box__value">{snap.price:,.2f}</div>
            </div>
            <div class="metric-box">
                <div class="metric-box__label">Omega Ω</div>
                <div class="metric-box__value gold">{snap.omega:.3f}</div>
                {_omega_gauge_html(snap.omega)}
            </div>
            <div class="metric-box">
                <div class="metric-box__label">信号</div>
                <div class="metric-box__value">{snap.last_signal}</div>
            </div>
            <div class="metric-box">
                <div class="metric-box__label">ATR(14)</div>
                <div class="metric-box__value">{snap.atr_14:,.2f}</div>
            </div>
            <div class="metric-box">
                <div class="metric-box__label">交易 / 胜率</div>
                <div class="metric-box__value">{snap.total_trades} / {wr:.0f}%</div>
            </div>
            <div class="metric-box">
                <div class="metric-box__label">连亏</div>
                <div class="metric-box__value {"negative" if snap.consecutive_sl >= 3 else ""}">{snap.consecutive_sl}</div>
            </div>
        </div>
        {pos_html}
    </div>
    """, unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Render: Omega Charts (Plotly)
# ---------------------------------------------------------------------------
def render_omega_charts(state: DashboardState) -> None:
    if not HAS_PLOTLY:
        st.warning("plotly 未安装，无法显示图表")
        return

    st.markdown('<div class="section-header">🔬 Omega (Ω) 压强监控</div>', unsafe_allow_html=True)

    fig = make_subplots(
        rows=2, cols=3,
        subplot_titles=[s.replace("USDT", "") for s in DEFAULT_SYMBOLS],
        vertical_spacing=0.12,
        horizontal_spacing=0.05,
    )

    for i, sym in enumerate(DEFAULT_SYMBOLS):
        row = i // 3 + 1
        col_idx = i % 3 + 1
        history = state.omega_history.get(sym, [])
        if history:
            times = [datetime.fromtimestamp(t[0], tz=timezone.utc) for t in history]
            omegas = [t[1] for t in history]
        else:
            times = [datetime.now(timezone.utc)]
            omegas = [0.0]

        color = SYMBOL_COLORS.get(sym, StarGold.GOLD)

        fig.add_trace(
            go.Scatter(
                x=times, y=omegas,
                mode="lines",
                line=dict(color=color, width=1.5),
                name=sym.replace("USDT", ""),
                showlegend=False,
            ),
            row=row, col=col_idx,
        )

        # Threshold line
        fig.add_hline(
            y=OMEGA_THRESHOLD,
            line_dash="dot",
            line_color=StarGold.RED,
            opacity=0.5,
            row=row, col=col_idx,
        )

    fig.update_layout(
        height=500,
        paper_bgcolor=StarGold.BG,
        plot_bgcolor=StarGold.PLOT,
        font=dict(color=StarGold.TEXT, family="Courier New"),
        margin=dict(l=40, r=20, t=40, b=30),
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

    st.markdown('<div class="section-header">📈 价格走势 & 信号标注</div>', unsafe_allow_html=True)

    selected = st.selectbox(
        "选择币种",
        DEFAULT_SYMBOLS,
        format_func=lambda x: x.replace("USDT", "/USDT"),
        key="price_chart_symbol",
    )

    history = state.price_history.get(selected, [])
    if not history:
        st.info(f"{selected} 暂无价格数据")
        return

    times = [datetime.fromtimestamp(t[0], tz=timezone.utc) for t in history]
    prices = [t[1] for t in history]
    color = SYMBOL_COLORS.get(selected, StarGold.GOLD)

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=times, y=prices,
        mode="lines",
        line=dict(color=color, width=2),
        name="Price",
        fill="tozeroy",
        fillcolor=f"rgba({int(color[1:3],16)},{int(color[3:5],16)},{int(color[5:7],16)},0.05)",
    ))

    # Overlay signals
    sym_signals = [s for s in state.signals if s.symbol == selected]
    for sig in sym_signals[-50:]:  # Last 50 signals
        if sig.action == "executed":
            marker_color = StarGold.GREEN if sig.side == "LONG" else StarGold.RED
            marker_sym = "triangle-up" if sig.side == "LONG" else "triangle-down"
            fig.add_trace(go.Scatter(
                x=[datetime.fromtimestamp(sig.timestamp, tz=timezone.utc)],
                y=[sig.entry_price],
                mode="markers",
                marker=dict(color=marker_color, size=12, symbol=marker_sym),
                name=f"{sig.side} {sig.signal_type}",
                showlegend=False,
                hovertext=f"{sig.signal_type} Ω={sig.omega:.2f}",
            ))

    fig.update_layout(
        height=400,
        paper_bgcolor=StarGold.BG,
        plot_bgcolor=StarGold.PLOT,
        font=dict(color=StarGold.TEXT, family="Courier New"),
        margin=dict(l=50, r=20, t=20, b=40),
        xaxis=dict(gridcolor="#1e1e1e"),
        yaxis=dict(gridcolor="#1e1e1e", title="Price (USDT)"),
        legend=dict(bgcolor="rgba(0,0,0,0)"),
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
                <th>Omega</th><th>入场价</th><th>动作</th><th>原因</th>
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
                marker_color=colors,
            ))
            fig.update_layout(
                title="PnL 分布",
                height=250,
                paper_bgcolor=StarGold.BG,
                plot_bgcolor=StarGold.PLOT,
                font=dict(color=StarGold.TEXT, family="Courier New", size=11),
                margin=dict(l=50, r=20, t=40, b=30),
                xaxis=dict(title="Trade #", gridcolor="#1e1e1e"),
                yaxis=dict(title="PnL (USD)", gridcolor="#1e1e1e"),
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
                fillcolor="rgba(212,175,55,0.08)",
            ))
            fig2.update_layout(
                title="累计 PnL",
                height=250,
                paper_bgcolor=StarGold.BG,
                plot_bgcolor=StarGold.PLOT,
                font=dict(color=StarGold.TEXT, family="Courier New", size=11),
                margin=dict(l=50, r=20, t=40, b=30),
                xaxis=dict(gridcolor="#1e1e1e"),
                yaxis=dict(gridcolor="#1e1e1e", title="USD"),
            )
            st.plotly_chart(fig2, use_container_width=True)

    # Trade table
    rows_html = []
    for t in trades:
        pnl_cls = "trade-win" if t.outcome == "tp" else "trade-loss"
        sym_color = SYMBOL_COLORS.get(t.symbol, StarGold.TEXT)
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
            f"</tr>"
        )

    st.markdown(f"""
    <table class="signal-table">
        <thead>
            <tr>
                <th>平仓时间</th><th>币种</th><th>方向</th><th>入场</th>
                <th>出场</th><th>数量</th><th>PnL</th><th>入场Ω</th>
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

    cols = st.columns(6)
    for i, sym in enumerate(DEFAULT_SYMBOLS):
        snap = state.agents.get(sym, AgentSnapshot(symbol=sym))
        with cols[i]:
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
    st.markdown('<div class="section-header">📊 币种收益详情 & 数据指标</div>', unsafe_allow_html=True)

    # Compute per-coin stats
    coin_stats: dict[str, dict] = {}
    for sym in DEFAULT_SYMBOLS:
        sym_trades = [t for t in state.trades if t.symbol == sym]
        sym_signals = [s for s in state.signals if s.symbol == sym]
        snap = state.agents.get(sym, AgentSnapshot(symbol=sym))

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
    tabs = st.tabs([f"{sym.replace('USDT', '')}" for sym in DEFAULT_SYMBOLS])
    for i, sym in enumerate(DEFAULT_SYMBOLS):
        with tabs[i]:
            _render_single_coin_detail(sym, coin_stats[sym], state)


def _render_coin_summary_table(coin_stats: dict[str, dict]) -> None:
    """Render a comparison table across all 6 coins."""
    rows_html = []
    for sym in DEFAULT_SYMBOLS:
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
                <th>币种</th><th>状态</th><th>当前价</th><th>已实现PnL</th>
                <th>总PnL</th><th>交易数</th><th>胜率</th><th>盈亏比</th>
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
            <div class="coin-pnl-card__label">已实现 PnL</div>
            <div class="coin-pnl-card__value" style="color:{rpnl_color}">{_pnl_sign(rpnl)}</div>
        </div>
        <div class="coin-pnl-card">
            <div class="coin-pnl-card__label">未实现 PnL</div>
            <div class="coin-pnl-card__value" style="color:{upnl_color}">{_pnl_sign(upnl)}</div>
        </div>
        <div class="coin-pnl-card">
            <div class="coin-pnl-card__label">总 PnL</div>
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
        pos_side = "LONG" if snap.position_side == "BUY" else "SHORT"
        pos_color = StarGold.GREEN if snap.position_side == "BUY" else StarGold.RED
        pnl_color = StarGold.GREEN if snap.position_pnl >= 0 else StarGold.RED
        st.markdown(f"""
        <div class="agent-card" style="border-left: 3px solid {pos_color}">
            <div style="display:flex; justify-content:space-between; align-items:center">
                <span style="color:{pos_color}; font-weight:bold; font-size:1.1em">{pos_side} 持仓中</span>
                <span style="color:{pnl_color}; font-weight:bold; font-size:1.3em; font-family:Courier New">{_pnl_sign(snap.position_pnl)}</span>
            </div>
            <div style="display:grid; grid-template-columns:repeat(4,1fr); gap:8px; margin-top:10px">
                <div class="metric-box">
                    <div class="metric-box__label">入场价</div>
                    <div class="metric-box__value">{snap.position_entry:,.2f}</div>
                </div>
                <div class="metric-box">
                    <div class="metric-box__label">数量</div>
                    <div class="metric-box__value">{snap.position_qty:.4f}</div>
                </div>
                <div class="metric-box">
                    <div class="metric-box__label">止损价</div>
                    <div class="metric-box__value" style="color:{StarGold.RED}">{snap.position_sl:,.2f}</div>
                </div>
                <div class="metric-box">
                    <div class="metric-box__label">当前价</div>
                    <div class="metric-box__value">{snap.price:,.2f}</div>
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
                name="累计PnL",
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
                showlegend=False,
            )
            st.plotly_chart(fig, use_container_width=True)

        with col2:
            trade_pnls = [t.pnl_usd for t in stats["trades"]]
            colors = [StarGold.GREEN if p >= 0 else StarGold.RED for p in trade_pnls]
            fig2 = go.Figure(go.Bar(
                x=list(range(1, len(trade_pnls) + 1)),
                y=trade_pnls,
                marker_color=colors,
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
                yaxis=dict(title="USD", gridcolor="#1e1e1e"),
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
# Render: Demo mode (when no live state)
# ---------------------------------------------------------------------------
def render_demo_state() -> DashboardState:
    """Generate demo data for display when trading engine is not running."""
    import random
    random.seed(42)

    state = DashboardState(
        system_start_time=time.time() - 7200,
        last_update=time.time(),
        dry_run=True,
    )

    demo_prices = {
        "BTCUSDT": 84500.0,
        "ETHUSDT": 1820.0,
        "SOLUSDT": 130.0,
        "BNBUSDT": 610.0,
        "XRPUSDT": 2.15,
        "DOGEUSDT": 0.175,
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
            winning_trades=random.randint(3, 25),
            timestamp=time.time(),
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
            reject_reason=random.choice(["", "", "btc01_hour_filter", "year1_dow_filter", "interceptor_pressure"]),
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
            signal_type=random.choice(signal_types),
        ))

    return state


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> None:
    # Try to read live state
    state = reader.read()

    # Sidebar
    with st.sidebar:
        st.markdown(f"### ⚡ 6celue 控制台")
        demo_mode = st.checkbox("演示模式 (Demo)", value=state is None)
        auto_refresh = st.checkbox("自动刷新", value=True)
        if auto_refresh:
            refresh_rate = st.slider("刷新间隔 (秒)", 1, 30, REFRESH_SECONDS)

        st.markdown("---")
        st.markdown(f"**Omega 阈值**: {OMEGA_THRESHOLD}")
        st.markdown(f"**杠杆**: 30x")
        st.markdown(f"**风险/笔**: 1.5%")
        st.markdown("---")
        st.markdown(
            f'<span style="color:{StarGold.MUTED}; font-size:0.8em">'
            f'最后更新: {_ts_fmt(state.last_update) if state else "—"}'
            f'</span>',
            unsafe_allow_html=True,
        )

    if demo_mode or state is None:
        state = render_demo_state()
        st.info("📡 演示模式 — 显示模拟数据。启动交易引擎后将显示实时数据。", icon="ℹ️")

    # Render all panels
    render_summary(state)
    render_agent_cards(state)

    # Per-coin detail panel (收益详情 & 数据指标)
    render_coin_detail(state)

    # Two-column layout for charts
    col_left, col_right = st.columns([3, 2])
    with col_left:
        render_omega_charts(state)
    with col_right:
        render_risk_panel(state)

    render_price_charts(state)

    # Two-column layout for tables
    tab1, tab2 = st.tabs(["📋 信号历史", "💰 交易记录"])
    with tab1:
        render_signal_history(state)
    with tab2:
        render_trade_history(state)

    # Auto-refresh
    if auto_refresh:
        time.sleep(refresh_rate)
        st.rerun()


if __name__ == "__main__":
    main()
else:
    main()
