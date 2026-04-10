"""
6celue 排名看板 — 12币种收益回撤比实时排名 (端口 5183)

功能:
- 12币种V5策略回测指标排名表
- 实时PnL/胜率/收益回撤比对比
- AB实验状态与对比面板
- Group_Alpha_V5 基线配置总览

运行: streamlit run dashboard/ranking.py --server.port=5183
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import streamlit as st

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from dashboard.state import DashboardState, StateReader
from dashboard.theme import GLOBAL_CSS, SYMBOL_COLORS, StarGold
from strategies.ab_experiment import ExperimentManager

try:
    import plotly.graph_objects as go
    HAS_PLOTLY = True
except ImportError:
    HAS_PLOTLY = False

# ---------------------------------------------------------------------------
# Page config
# ---------------------------------------------------------------------------
st.set_page_config(
    page_title="6celue · 排名看板",
    page_icon="🏆",
    layout="wide",
    initial_sidebar_state="collapsed",
)
st.markdown(GLOBAL_CSS, unsafe_allow_html=True)

# Additional CSS for ranking page
st.markdown("""
<style>
    .ranking-table {
        width: 100%;
        border-collapse: collapse;
        font-size: 0.9em;
        margin: 12px 0;
    }
    .ranking-table th {
        background: #121212;
        color: #d4af37;
        padding: 10px 14px;
        text-align: center;
        border-bottom: 2px solid #3d3528;
        font-weight: bold;
        font-family: 'Courier New', monospace;
        position: sticky;
        top: 0;
    }
    .ranking-table td {
        padding: 10px 14px;
        border-bottom: 1px solid #1e1e1e;
        color: #e8e4dc;
        font-family: 'Courier New', monospace;
        text-align: center;
    }
    .ranking-table tr:hover {
        background: #1a1510;
    }
    .ranking-table tr:nth-child(1) td { background: rgba(212,175,55,0.08); }
    .ranking-table tr:nth-child(2) td { background: rgba(212,175,55,0.05); }
    .ranking-table tr:nth-child(3) td { background: rgba(212,175,55,0.03); }
    .rank-medal { font-size: 1.2em; }
    .rank-number { color: #8a8580; font-size: 0.9em; }
    .bar-cell {
        position: relative;
        min-width: 100px;
    }
    .bar-bg {
        position: absolute;
        top: 0; left: 0; bottom: 0;
        background: rgba(212,175,55,0.12);
        border-radius: 3px;
    }
    .bar-text {
        position: relative;
        z-index: 1;
    }
    .experiment-card {
        background: #121212;
        border: 1px solid #3d3528;
        border-radius: 8px;
        padding: 16px;
        margin-bottom: 12px;
    }
    .experiment-card__title {
        font-size: 1.1em;
        font-weight: bold;
        color: #d4af37;
        font-family: 'Courier New', monospace;
        margin-bottom: 8px;
    }
    .ab-grid {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: 12px;
    }
    .ab-group {
        background: #0e0e0e;
        border: 1px solid #1e1e1e;
        border-radius: 6px;
        padding: 12px;
    }
    .ab-group__label {
        font-size: 0.8em;
        color: #8a8580;
        text-transform: uppercase;
        margin-bottom: 8px;
    }
    .ab-group--a { border-left: 3px solid #3498db; }
    .ab-group--b { border-left: 3px solid #f39c12; }
    .ab-metric {
        display: flex;
        justify-content: space-between;
        padding: 3px 0;
        font-size: 0.85em;
        font-family: 'Courier New', monospace;
    }
    .ab-metric__key { color: #8a8580; }
    .ab-metric__val { color: #e8e4dc; font-weight: bold; }
    .config-grid {
        display: grid;
        grid-template-columns: repeat(4, 1fr);
        gap: 10px;
        margin: 12px 0;
    }
    .config-card {
        background: #121212;
        border: 1px solid #1e1e1e;
        border-radius: 8px;
        padding: 12px;
        text-align: center;
    }
    .config-card__symbol {
        font-size: 1.1em;
        font-weight: bold;
        font-family: 'Courier New', monospace;
        margin-bottom: 6px;
    }
    .config-card__metric {
        font-size: 0.78em;
        color: #8a8580;
        margin: 2px 0;
    }
    .config-card__value {
        color: #e8e4dc;
        font-weight: bold;
        font-family: 'Courier New', monospace;
    }
</style>
""", unsafe_allow_html=True)

# ---------------------------------------------------------------------------
# Constants / Readers
# ---------------------------------------------------------------------------
REFRESH_SECONDS = 10
reader = StateReader()
exp_manager = ExperimentManager()


def _rank_medal(rank: int) -> str:
    if rank == 1:
        return '<span class="rank-medal">🥇</span>'
    elif rank == 2:
        return '<span class="rank-medal">🥈</span>'
    elif rank == 3:
        return '<span class="rank-medal">🥉</span>'
    return f'<span class="rank-number">{rank}</span>'


def _pnl_color(v: float) -> str:
    if v > 0:
        return StarGold.GREEN
    elif v < 0:
        return StarGold.RED
    return StarGold.TEXT


def _bar_html(value: float, max_value: float, text: str, color: str = StarGold.GOLD) -> str:
    pct = min(value / max_value * 100, 100) if max_value > 0 else 0
    return (
        f'<div class="bar-cell">'
        f'<div class="bar-bg" style="width:{pct:.0f}%; background:rgba({int(color[1:3],16)},{int(color[3:5],16)},{int(color[5:7],16)},0.15)"></div>'
        f'<span class="bar-text">{text}</span>'
        f'</div>'
    )


# ---------------------------------------------------------------------------
# Render: V5 Baseline Ranking Table
# ---------------------------------------------------------------------------
def render_ranking_table() -> None:
    st.markdown('<div class="section-header">🏆 Group_Alpha_V5 — 12币种收益回撤比排名</div>', unsafe_allow_html=True)

    ranking = exp_manager.get_baseline_ranking()
    if not ranking:
        st.warning("无法加载V5基线配置，请确认 config/strategies/ 目录存在")
        return

    max_annual = max(r["年化收益率"] for r in ranking) if ranking else 1
    max_rdd = max(r["收益回撤比"] for r in ranking) if ranking else 1

    rows_html = []
    for i, r in enumerate(ranking):
        sym = r["symbol"]
        color = SYMBOL_COLORS.get(sym, StarGold.GOLD)
        coin_name = sym.replace("USDT", "")

        annual_bar = _bar_html(r["年化收益率"], max_annual, f'{r["年化收益率"]:.1f}%', color)
        rdd_bar = _bar_html(r["收益回撤比"], max_rdd, f'{r["收益回撤比"]:.1f}', color)

        wr_color = StarGold.GREEN if r["胜率"] >= 0.52 else StarGold.ORANGE
        dd_color = StarGold.GREEN if r["最大回撤"] <= 12 else StarGold.ORANGE

        rows_html.append(
            f"<tr>"
            f"<td>{_rank_medal(i + 1)}</td>"
            f"<td style='color:{color}; font-weight:bold; text-align:left'>{coin_name}/USDT</td>"
            f"<td>{annual_bar}</td>"
            f"<td style='color:{dd_color}'>{r['最大回撤']:.1f}%</td>"
            f"<td>{rdd_bar}</td>"
            f"<td style='color:{wr_color}'>{r['胜率']*100:.1f}%</td>"
            f"<td>{r['盈亏比']:.2f}</td>"
            f"<td>{r['每年交易数']:.0f}</td>"
            f"<td>{r['最大连亏']}</td>"
            f"<td>V{r['version']}</td>"
            f"</tr>"
        )

    st.markdown(f"""
    <table class="ranking-table">
        <thead>
            <tr>
                <th>排名</th>
                <th style="text-align:left">币种</th>
                <th>年化收益率</th>
                <th>最大回撤</th>
                <th>收益回撤比</th>
                <th>胜率</th>
                <th>盈亏比</th>
                <th>每年交易</th>
                <th>最大连亏</th>
                <th>版本</th>
            </tr>
        </thead>
        <tbody>
            {"".join(rows_html)}
        </tbody>
    </table>
    """, unsafe_allow_html=True)

    # 统计摘要
    if ranking:
        avg_annual = sum(r["年化收益率"] for r in ranking) / len(ranking)
        avg_dd = sum(r["最大回撤"] for r in ranking) / len(ranking)
        avg_rdd = sum(r["收益回撤比"] for r in ranking) / len(ranking)
        avg_wr = sum(r["胜率"] for r in ranking) / len(ranking)

        st.markdown(f"""
        <div style="display:grid; grid-template-columns:repeat(4,1fr); gap:12px; margin:16px 0;">
            <div class="config-card">
                <div class="config-card__metric">平均年化收益率</div>
                <div class="config-card__value" style="font-size:1.3em; color:{StarGold.GOLD}">{avg_annual:.1f}%</div>
            </div>
            <div class="config-card">
                <div class="config-card__metric">平均最大回撤</div>
                <div class="config-card__value" style="font-size:1.3em; color:{StarGold.ORANGE}">{avg_dd:.1f}%</div>
            </div>
            <div class="config-card">
                <div class="config-card__metric">平均收益回撤比</div>
                <div class="config-card__value" style="font-size:1.3em; color:{StarGold.GREEN}">{avg_rdd:.1f}</div>
            </div>
            <div class="config-card">
                <div class="config-card__metric">平均胜率</div>
                <div class="config-card__value" style="font-size:1.3em; color:{StarGold.BLUE}">{avg_wr*100:.1f}%</div>
            </div>
        </div>
        """, unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Render: Live Performance (from dashboard state)
# ---------------------------------------------------------------------------
def render_live_performance(state: DashboardState | None) -> None:
    st.markdown('<div class="section-header">📡 实盘实时表现</div>', unsafe_allow_html=True)

    if not state or not state.agents:
        st.info("暂无实盘数据 — 启动交易引擎后将显示实时排名")
        return

    # Compute per-symbol PnL from trades
    sym_stats: dict[str, dict] = {}
    for sym in state.agents:
        sym_stats[sym] = {
            "symbol": sym,
            "trades": 0,
            "wins": 0,
            "total_pnl": 0.0,
            "peak": 0.0,
            "max_dd": 0.0,
            "r_dd_ratio": 0.0,
        }

    for t in state.trades:
        if t.symbol in sym_stats:
            s = sym_stats[t.symbol]
            s["trades"] += 1
            if t.outcome == "tp":
                s["wins"] += 1
            s["total_pnl"] += t.pnl_usd
            if s["total_pnl"] > s["peak"]:
                s["peak"] = s["total_pnl"]
            dd = s["peak"] - s["total_pnl"]
            if dd > s["max_dd"]:
                s["max_dd"] = dd

    # Calculate derived metrics
    for s in sym_stats.values():
        if s["trades"] > 0:
            s["win_rate"] = s["wins"] / s["trades"]
        else:
            s["win_rate"] = 0.0
        if s["max_dd"] > 0:
            s["r_dd_ratio"] = s["total_pnl"] / s["max_dd"]
        else:
            s["r_dd_ratio"] = float("inf") if s["total_pnl"] > 0 else 0.0

    # Sort by r_dd_ratio
    sorted_stats = sorted(
        sym_stats.values(),
        key=lambda x: x["r_dd_ratio"] if x["r_dd_ratio"] != float("inf") else 9999,
        reverse=True,
    )

    rows_html = []
    for i, s in enumerate(sorted_stats):
        sym = s["symbol"]
        color = SYMBOL_COLORS.get(sym, StarGold.GOLD)
        coin = sym.replace("USDT", "")
        pnl_c = _pnl_color(s["total_pnl"])
        wr_c = StarGold.GREEN if s["win_rate"] >= 0.52 else StarGold.ORANGE
        rdd_str = f'{s["r_dd_ratio"]:.1f}' if s["r_dd_ratio"] != float("inf") else "∞"

        rows_html.append(
            f"<tr>"
            f"<td>{_rank_medal(i+1)}</td>"
            f"<td style='color:{color}; font-weight:bold; text-align:left'>{coin}/USDT</td>"
            f"<td style='color:{pnl_c}'>${s['total_pnl']:,.2f}</td>"
            f"<td>${s['max_dd']:,.2f}</td>"
            f"<td>{rdd_str}</td>"
            f"<td style='color:{wr_c}'>{s['win_rate']*100:.1f}%</td>"
            f"<td>{s['trades']}</td>"
            f"</tr>"
        )

    st.markdown(f"""
    <table class="ranking-table">
        <thead>
            <tr>
                <th>排名</th>
                <th style="text-align:left">币种</th>
                <th>总PnL</th>
                <th>最大回撤</th>
                <th>收益回撤比</th>
                <th>胜率</th>
                <th>交易数</th>
            </tr>
        </thead>
        <tbody>
            {"".join(rows_html)}
        </tbody>
    </table>
    """, unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Render: Ranking Bar Chart (Plotly)
# ---------------------------------------------------------------------------
def render_ranking_chart() -> None:
    if not HAS_PLOTLY:
        return

    st.markdown('<div class="section-header">📊 收益回撤比 对比图</div>', unsafe_allow_html=True)

    ranking = exp_manager.get_baseline_ranking()
    if not ranking:
        return

    coins = [r["symbol"].replace("USDT", "") for r in ranking]
    rdd_values = [r["收益回撤比"] for r in ranking]
    annual_values = [r["年化收益率"] for r in ranking]
    colors = [SYMBOL_COLORS.get(r["symbol"], StarGold.GOLD) for r in ranking]

    fig = go.Figure()

    fig.add_trace(go.Bar(
        x=coins,
        y=rdd_values,
        name="收益回撤比",
        marker_color=colors,
        opacity=0.85,
        text=[f"{v:.1f}" for v in rdd_values],
        textposition="outside",
        textfont=dict(color=StarGold.TEXT, size=11),
    ))

    fig.add_trace(go.Scatter(
        x=coins,
        y=annual_values,
        name="年化收益率%",
        mode="lines+markers+text",
        line=dict(color=StarGold.GOLD, width=2, dash="dot"),
        marker=dict(color=StarGold.GOLD, size=8),
        text=[f"{v:.0f}%" for v in annual_values],
        textposition="top center",
        textfont=dict(color=StarGold.GOLD, size=10),
        yaxis="y2",
    ))

    fig.update_layout(
        height=400,
        paper_bgcolor=StarGold.BG,
        plot_bgcolor=StarGold.PLOT,
        font=dict(color=StarGold.TEXT, family="Courier New"),
        margin=dict(l=50, r=50, t=30, b=40),
        xaxis=dict(gridcolor="#1e1e1e"),
        yaxis=dict(gridcolor="#1e1e1e", title="收益回撤比"),
        yaxis2=dict(
            title="年化收益率%",
            overlaying="y",
            side="right",
            gridcolor="#1e1e1e",
        ),
        legend=dict(
            bgcolor="rgba(0,0,0,0)",
            x=0.01, y=0.99,
        ),
        barmode="group",
    )

    st.plotly_chart(fig, use_container_width=True)


# ---------------------------------------------------------------------------
# Render: AB Experiment Panel
# ---------------------------------------------------------------------------
def render_experiments() -> None:
    st.markdown('<div class="section-header">🧪 AB 实验面板</div>', unsafe_allow_html=True)

    running = exp_manager.list_running()

    if not running:
        st.markdown("""
        <div class="experiment-card">
            <div style="color:#8a8580; text-align:center; padding:20px;">
                暂无运行中的实验<br>
                <span style="font-size:0.85em">
                    通过 ExperimentManager.create_experiment() 创建AB实验<br>
                    B组在shadow模式下运行，不影响A组实盘
                </span>
            </div>
        </div>
        """, unsafe_allow_html=True)

        # Show example
        with st.expander("如何创建AB实验"):
            st.code("""
from strategies.ab_experiment import ExperimentManager

manager = ExperimentManager()

# 示例: 测试AAVE止损调窄
exp = manager.create_experiment(
    name="AAVE止损调窄0.1",
    symbol="AAVEUSDT",
    param_changes={"exit_rules.atr_sl_multiplier": 7.0},
)

# B组在shadow模式下运行，不影响A组实盘
# 达到min_trades后可以对比
# 人工确认: manager.conclude_experiment(exp.experiment_id, switch_to_b=True)
            """, language="python")
        return

    for comp in running:
        sym = comp["symbol"]
        color = SYMBOL_COLORS.get(sym, StarGold.GOLD)
        evaluable = comp["evaluable"]
        b_wins = comp.get("b_wins")

        verdict = ""
        if evaluable:
            if b_wins:
                verdict = f'<span style="color:{StarGold.GREEN}">✓ B组领先</span>'
            else:
                verdict = f'<span style="color:{StarGold.BLUE}">← A组领先</span>'
        else:
            a_trades = comp["group_a"]["trades"]
            b_trades = comp["group_b"]["trades"]
            needed = comp["min_trades"]
            verdict = f'<span style="color:{StarGold.MUTED}">数据不足 (A:{a_trades}/{needed} B:{b_trades}/{needed})</span>'

        ga = comp["group_a"]
        gb = comp["group_b"]

        st.markdown(f"""
        <div class="experiment-card">
            <div class="experiment-card__title">
                <span style="color:{color}">{sym.replace('USDT','')}</span> — {comp['name']}
                <span style="float:right">{verdict}</span>
            </div>
            <div class="ab-grid">
                <div class="ab-group ab-group--a">
                    <div class="ab-group__label" style="color:{StarGold.BLUE}">A组: {ga['label']}</div>
                    <div class="ab-metric"><span class="ab-metric__key">交易数</span><span class="ab-metric__val">{ga['trades']}</span></div>
                    <div class="ab-metric"><span class="ab-metric__key">胜率</span><span class="ab-metric__val">{ga['win_rate']*100:.1f}%</span></div>
                    <div class="ab-metric"><span class="ab-metric__key">PnL</span><span class="ab-metric__val" style="color:{_pnl_color(ga['total_pnl'])}">${ga['total_pnl']:,.2f}</span></div>
                    <div class="ab-metric"><span class="ab-metric__key">收益回撤比</span><span class="ab-metric__val">{ga['r_dd_ratio']:.1f}</span></div>
                    <div class="ab-metric"><span class="ab-metric__key">模式</span><span class="ab-metric__val" style="color:{StarGold.GREEN}">{'实盘' if ga['is_live'] else 'Shadow'}</span></div>
                </div>
                <div class="ab-group ab-group--b">
                    <div class="ab-group__label" style="color:{StarGold.ORANGE}">B组: {gb['label']}</div>
                    <div class="ab-metric"><span class="ab-metric__key">交易数</span><span class="ab-metric__val">{gb['trades']}</span></div>
                    <div class="ab-metric"><span class="ab-metric__key">胜率</span><span class="ab-metric__val">{gb['win_rate']*100:.1f}%</span></div>
                    <div class="ab-metric"><span class="ab-metric__key">PnL</span><span class="ab-metric__val" style="color:{_pnl_color(gb['total_pnl'])}">${gb['total_pnl']:,.2f}</span></div>
                    <div class="ab-metric"><span class="ab-metric__key">收益回撤比</span><span class="ab-metric__val">{gb['r_dd_ratio']:.1f}</span></div>
                    <div class="ab-metric"><span class="ab-metric__key">模式</span><span class="ab-metric__val" style="color:{StarGold.ORANGE}">{'实盘' if gb['is_live'] else 'Shadow'}</span></div>
                </div>
            </div>
        </div>
        """, unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Render: Config Overview
# ---------------------------------------------------------------------------
def render_config_overview() -> None:
    st.markdown('<div class="section-header">⚙️ Group_Alpha_V5 配置总览</div>', unsafe_allow_html=True)

    ranking = exp_manager.get_baseline_ranking()
    if not ranking:
        return

    # 分两组展示: Top 6 ("优等生") 和 Bottom 6
    top6 = ranking[:6]
    bottom6 = ranking[6:]

    st.markdown("**优等生 (Top 6)** — 可用更激进的V5参数", unsafe_allow_html=True)
    _render_config_group(top6)

    st.markdown("**稳健组 (Bottom 6)** — 建议用稳健参数", unsafe_allow_html=True)
    _render_config_group(bottom6)


def _render_config_group(items: list[dict]) -> None:
    cards_html = []
    for r in items:
        sym = r["symbol"]
        color = SYMBOL_COLORS.get(sym, StarGold.GOLD)
        coin = sym.replace("USDT", "")

        cards_html.append(f"""
        <div class="config-card">
            <div class="config-card__symbol" style="color:{color}">{coin}/USDT</div>
            <div class="config-card__metric">年化 <span class="config-card__value">{r['年化收益率']:.0f}%</span></div>
            <div class="config-card__metric">回撤 <span class="config-card__value">{r['最大回撤']:.1f}%</span></div>
            <div class="config-card__metric">收益/回撤 <span class="config-card__value">{r['收益回撤比']:.1f}</span></div>
            <div class="config-card__metric">胜率 <span class="config-card__value">{r['胜率']*100:.1f}%</span></div>
        </div>
        """)

    n_cols = min(len(items), 6)
    st.markdown(f"""
    <div style="display:grid; grid-template-columns:repeat({n_cols},1fr); gap:10px; margin:12px 0;">
        {"".join(cards_html)}
    </div>
    """, unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> None:
    state = reader.read()

    with st.sidebar:
        st.markdown("### 🏆 排名看板")
        auto_refresh = st.checkbox("自动刷新", value=True)
        if auto_refresh:
            refresh_rate = st.slider("刷新间隔 (秒)", 5, 60, REFRESH_SECONDS)
        st.markdown("---")
        st.markdown(
            f'<span style="color:{StarGold.MUTED}; font-size:0.8em">'
            f"端口: 5183 | Group_Alpha_V5"
            f"</span>",
            unsafe_allow_html=True,
        )

    # Title
    st.markdown(f"""
    <div class="summary-banner">
        <div class="summary-banner__title">
            🏆 6celue 排名看板 — Group_Alpha_V5
        </div>
        <div style="color:{StarGold.MUTED}; font-size:0.85em;">
            12币种V5策略 | 收益回撤比实时排名 | AB实验对比
        </div>
    </div>
    """, unsafe_allow_html=True)

    # Tabs
    tab1, tab2, tab3, tab4 = st.tabs([
        "🏆 V5回测排名",
        "📡 实盘表现",
        "📊 对比图表",
        "🧪 AB实验",
    ])

    with tab1:
        render_ranking_table()
        render_config_overview()

    with tab2:
        render_live_performance(state)

    with tab3:
        render_ranking_chart()

    with tab4:
        render_experiments()

    # Auto-refresh
    if auto_refresh:
        time.sleep(refresh_rate)
        st.rerun()


if __name__ == "__main__":
    main()
else:
    main()
