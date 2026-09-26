"""策略研究工作台：每日总览 / 24币画像 / 四图联动 / 回放 / 审计。只读，不写主链。"""
from __future__ import annotations

__all__ = ["render_strategy_chain_page"]

import html
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import streamlit as st

from dashboard.state import DashboardState
from dashboard.strategy_chain_research_view import (
    envelope_ok,
    fmt_num,
    fmt_pct,
    fmt_usd,
    gate_status,
    heat_bg,
    heat_pnl,
    list_research_days,
    load_daily_profiles,
    load_day_artifacts,
    load_inventory,
    load_isolation_gate,
    load_overview,
    load_pipeline_bundle,
    load_profit_ledger,
    load_replay,
    maps_value,
    spark_svg,
)
from dashboard.theme import StarGold

HAS_PANDAS = True
try:
    import pandas as pd
except Exception:
    HAS_PANDAS = False

NAV = ["每日总览", "24币画像", "四图联动", "事件回放", "实验对照", "数据与审计"]
NAV_LABEL = {
    "每日总览": "总览",
    "24币画像": "24币",
    "四图联动": "四图",
    "事件回放": "回放",
    "实验对照": "实验",
    "数据与审计": "审计",
}


def _inject_css() -> None:
    g, t, m, red, green, gold, border = (
        StarGold.GOLD, StarGold.TEXT, "#C4BFB6", StarGold.RED, StarGold.GREEN, StarGold.GOLD, StarGold.CARD_BORDER,
    )
    st.markdown(
        f"""
<style>
div[data-testid="stToolbar"] {{ display:none; }}
.iq-wrap {{ color:{t}; font-size:13.5px; }}
.iq-kicker {{ color:{g}; font-size:11px; font-weight:800; letter-spacing:.16em; }}
.iq-h1 {{ color:{t}; font-size:22px; font-weight:750; margin:0 0 2px; }}
.iq-sub {{ color:{m}; font-size:13px; margin:0; }}
.iq-badge {{ display:inline-block; padding:3px 8px; border-radius:999px; font-size:11px; margin-right:6px;
  border:1px solid rgba(197,160,89,.35); color:{g}; background:rgba(197,160,89,.08); }}
.iq-badge.dim {{ color:{m}; border-color:rgba(255,255,255,.12); }}
.iq-band {{ display:flex; gap:10px; flex-wrap:wrap; margin:8px 0 12px; }}
.iq-chip {{ flex:1; min-width:180px; border:1px solid {border}; border-radius:10px; padding:8px 12px; background:#10141a; }}
.iq-chip .l {{ color:{m}; font-size:11px; letter-spacing:.04em; }}
.iq-chip .v {{ color:{t}; font-weight:700; font-size:13.5px; }}
.iq-chip.iso .v {{ color:{green}; }}
.iq-hero {{ border:1px solid {border}; border-radius:12px; padding:14px 16px; background:linear-gradient(90deg,#16110c,#10141a); }}
.iq-hero h3 {{ margin:0 0 6px; color:{t}; font-size:18px; }}
.iq-hero p {{ margin:0; color:{m}; line-height:1.55; }}
.iq-kpi {{ border:1px solid {border}; border-radius:12px; padding:12px; background:#10141a; }}
.iq-kpi .l {{ color:{m}; font-size:12px; }}
.iq-kpi .v {{ color:{t}; font-size:22px; font-weight:750; }}
.iq-kpi .s {{ color:{m}; font-size:12px; }}
.iq-q {{ border:1px solid {border}; border-radius:10px; padding:10px 12px; margin-bottom:8px; background:#10141a; }}
.iq-q .n {{ color:{g}; font-weight:800; margin-right:6px; }}
.iq-q .ttl {{ color:{t}; font-weight:650; }}
.iq-q .d {{ color:{m}; font-size:12.5px; margin-top:4px; }}
.iq-tbl {{ width:100%; border-collapse:collapse; font-size:13px; }}
.iq-tbl th {{ color:{m}; font-weight:600; text-align:left; padding:8px 6px; border-bottom:1px solid {border}; }}
.iq-tbl td {{ padding:8px 6px; border-bottom:1px solid rgba(255,255,255,.04); color:{t}; }}
.iq-tbl tr.sel td {{ background:rgba(197,160,89,.12); }}
.iq-dot {{ display:inline-block; width:8px; height:8px; border-radius:50%; margin-right:6px; }}
.iq-note {{ color:{m}; font-size:12.5px; line-height:1.5; }}
.iq-pack {{ border:1px dashed rgba(197,160,89,.35); border-radius:10px; padding:8px 10px; color:{m}; font-size:12.5px; }}
.iq-strip {{ border:1px solid {border}; border-radius:8px; padding:6px 10px; margin:8px 0 10px; background:#10141a;
  color:{t}; font-size:12.5px; line-height:1.45; }}
.iq-strip b {{ color:{g}; }}
div[data-testid="stRadio"] label {{ color:{t} !important; font-size:13.5px !important; }}
</style>
        """,
        unsafe_allow_html=True,
    )


def _esc(v: Any) -> str:
    return html.escape("" if v is None else str(v))


def _short_ts(payload: dict[str, Any], local_tz: Any) -> str:
    ts = str(payload.get("generated_at_utc") or payload.get("generated_at") or "").strip()
    if not ts:
        return "—"
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt.astimezone(local_tz).strftime("%m-%d %H:%M")
    except Exception:
        return ts[:16]


def _profiles_by_sym(profiles: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(p.get("symbol")): p for p in (profiles.get("profiles") or []) if isinstance(p, dict)}


def _tone_num(v: Any) -> str:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return StarGold.MUTED
    if n > 0:
        return StarGold.GREEN
    if n < 0:
        return StarGold.RED
    return StarGold.MUTED


def _quality_dot(q: str) -> tuple[str, str]:
    if q == "OK":
        return "#34D399", "正常"
    if q == "PARTIAL" or q == "KLINE_LAG":
        return "#f39c12", "滞后"
    return "#FB7185", "缺失"


def _set_nav(name: str) -> None:
    st.session_state["sc_nav"] = name


def _pack_feedback(pipeline: dict[str, Any], overview: dict[str, Any], hub: dict[str, Any], local_tz: Any) -> str:
    task = overview.get("research_task") if isinstance(overview.get("research_task"), dict) else {}
    day = task.get("research_day") or pipeline.get("research_day") or "—"
    done = task.get("coins_done") if task.get("coins_done") is not None else pipeline.get("coins_done")
    total = task.get("coins_total") if task.get("coins_total") is not None else pipeline.get("coins_total")
    kind = overview.get("report_kind") or pipeline.get("report_kind") or "—"
    ver = overview.get("artifact_version") or pipeline.get("artifact_version") or "—"
    steps = overview.get("steps") or pipeline.get("steps") or []
    n_ok = sum(1 for s in steps if isinstance(s, dict) and str(s.get("status")) in ("OK", "PARTIAL", "KLINE_LAG"))
    fails = overview.get("failures") or pipeline.get("failures") or []
    launch = hub.get("module05_pipeline_launch") if isinstance(hub.get("module05_pipeline_launch"), dict) else {}
    launch_s = "运行中/已下发" if launch.get("ok") else (str(launch.get("error") or "未下发"))
    fail_txt = "；".join(str(x) for x in fails[:4]) if fails else "无"
    return (
        f"研究日 <b>{_esc(day)}</b> · {kind} · 已完成币 {_esc(done)}/{_esc(total)} · "
        f"步骤 {n_ok}/{len(steps) or 0} · 产物 {_esc(ver)} · 下发 { _esc(launch_s) } · "
        f"更新 {_esc(_short_ts(overview or pipeline, local_tz))}<br/>失败：{_esc(fail_txt)}"
        f"<br/><span class='iq-note'>编排成功 ≠ 研究结论完成。图谱 PARTIAL 表示盘中 3m 量能未入库。</span>"
    )


def _chart(df: Any, *, height: int = 220) -> None:
    if df is None or not HAS_PANDAS:
        st.caption("无序列")
        return
    try:
        st.line_chart(df, height=height)
    except Exception:
        st.dataframe(df, width="stretch", hide_index=True)


def _chart_linked(df: Any, cols: list[str], *, cursor_t: Any, height: int = 200, events: Any = None) -> None:
    if df is None or not HAS_PANDAS:
        st.caption("无序列")
        return
    use = [c for c in cols if c in df.columns]
    if not use:
        st.caption("无序列")
        return
    try:
        import altair as alt

        plot = df.reset_index()
        tcol = "t" if "t" in plot.columns else plot.columns[0]
        long = plot.melt(id_vars=[tcol], value_vars=use, var_name="series", value_name="v")
        lines = (
            alt.Chart(long)
            .mark_line()
            .encode(
                x=alt.X(f"{tcol}:T", title=""),
                y=alt.Y("v:Q", title=""),
                color=alt.Color("series:N", legend=alt.Legend(orient="top")),
                tooltip=[tcol, "series", "v"],
            )
        )
        layers = [lines]
        if cursor_t is not None:
            rule = alt.Chart(pd.DataFrame({tcol: [cursor_t]})).mark_rule(color="#C5A059", strokeWidth=1.6).encode(x=f"{tcol}:T")
            layers.append(rule)
        if events is not None and len(events) > 0:
            ev = alt.Chart(events).mark_tick(color="#f39c12", thickness=2, size=14).encode(
                x="t:T", tooltip=["event", "lane"]
            )
            layers.append(ev)
        st.altair_chart(alt.layer(*layers).properties(height=height), use_container_width=True)
    except Exception:
        _chart(df[use], height=height)


def _market_chart(pts: list[dict[str, Any]]) -> None:
    if not pts or not HAS_PANDAS:
        st.info("结构图未计算。")
        return
    try:
        import altair as alt

        df = pd.DataFrame(pts)
        df["t"] = pd.to_datetime(df["t"], unit="ms", utc=True).dt.tz_convert("Asia/Shanghai")
        base = alt.Chart(df).encode(x=alt.X("t:T", title=""))
        price = base.mark_line(color="#f7931a").encode(
            y=alt.Y("btc_close:Q", axis=alt.Axis(title="BTC", titleColor="#f7931a"))
        )
        med = base.mark_line(color="#34D399").encode(
            y=alt.Y("median_pct:Q", axis=alt.Axis(title="中位%", titleColor="#34D399"))
        )
        top = alt.layer(price, med).resolve_scale(y="independent").properties(height=210)
        vol = base.mark_bar(opacity=0.35, color="#C5A059").encode(y=alt.Y("volume:Q", title="量"))
        nup = base.mark_line(color="#627eea").encode(
            y=alt.Y("n_up:Q", axis=alt.Axis(title="上涨币数", titleColor="#627eea"))
        )
        bot = alt.layer(vol, nup).resolve_scale(y="independent").properties(height=110)
        st.altair_chart((top & bot).resolve_scale(x="shared"), use_container_width=True)
    except Exception:
        df = pd.DataFrame(pts)
        df["t"] = pd.to_datetime(df["t"], unit="ms", utc=True).dt.tz_convert("Asia/Shanghai")
        _chart(df.set_index("t")[["btc_close", "median_pct", "n_up"]], height=240)


def render_strategy_chain_page(
    state: DashboardState,
    run_env: dict[str, Any] | None,
    *,
    state_dir: Path,
    local_tz: Any,
    launch_bg_job: Callable[..., dict[str, Any]],
    load_hub_state: Callable[[], dict[str, Any]],
    save_hub_state: Callable[[dict[str, Any]], None],
    hermes_llm_enabled: Callable[[], bool],
    handle_chat: Callable[[str], None] | None = None,
    append_chat: Callable[[str, str], None] | None = None,
    run_coin_review: Callable[..., str] | None = None,
) -> None:
    del hermes_llm_enabled, append_chat, run_coin_review
    _inject_css()
    hub = load_hub_state()
    inventory = load_inventory()
    gate = load_isolation_gate()
    pipeline = load_pipeline_bundle()
    days = list_research_days()
    default_day = str((load_overview().get("research_day") or load_profit_ledger().get("research_day") or ""))
    if "sc_day" not in st.session_state:
        st.session_state["sc_day"] = default_day or (days[-1] if days else "")
    picked = str(st.session_state.get("sc_day") or default_day)
    art = load_day_artifacts(picked) if picked else {
        "overview": load_overview(), "profiles": load_daily_profiles(),
        "replay": load_replay(), "ledger": load_profit_ledger(),
    }
    overview = art.get("overview") or {}
    profiles = art.get("profiles") or {}
    replay = art.get("replay") or {}
    ledger = art.get("ledger") or {}
    gate_txt, gate_tone = gate_status(gate)
    plist = [p for p in (profiles.get("profiles") or []) if isinstance(p, dict)]
    by_sym = _profiles_by_sym(profiles)
    day = str(overview.get("research_day") or ledger.get("research_day") or "—")
    kind = str(overview.get("report_kind") or "—")
    prod = overview.get("production_ref") if isinstance(overview.get("production_ref"), dict) else {}
    task = overview.get("research_task") if isinstance(overview.get("research_task"), dict) else {}
    maps_st = profiles.get("maps_status") if isinstance(profiles.get("maps_status"), dict) else {}

    if "sc_nav" not in st.session_state:
        st.session_state["sc_nav"] = "每日总览"
    if "sc_coin" not in st.session_state:
        default_q = (overview.get("questions") or [{}])
        q0 = default_q[0] if default_q and isinstance(default_q[0], dict) else {}
        st.session_state["sc_coin"] = q0.get("symbol") or (plist[0]["symbol"] if plist else "ETHUSDT")

    nav_col, main = st.columns([1.15, 6.2], gap="medium")
    with nav_col:
        st.markdown("<div class='iq-kicker'>IQTA</div>", unsafe_allow_html=True)
        st.caption("研究只读 · 无交易权限")
        st.radio("导航", NAV, key="sc_nav", label_visibility="collapsed", format_func=lambda x: NAV_LABEL.get(x, x))
        st.caption("只读 · v2.3")

    with main:
        top_l, top_r = st.columns([4.2, 2.0])
        with top_l:
            st.markdown(
                f"<div class='iq-kicker'>策略研究工作台</div>"
                f"<div class='iq-h1'>每日看懂市场与24币变化</div>"
                f"<p class='iq-sub'>只读产物 · 不授权开仓 · 不写生产参数</p>",
                unsafe_allow_html=True,
            )
            st.markdown(
                f"<span class='iq-badge'>研究只读</span>"
                f"<span class='iq-badge'>无交易权限</span>"
                f"<span class='iq-badge'>{html.escape(kind)}</span>"
                f"<span class='iq-badge dim'>hash {html.escape(str((run_env or {}).get('param_hash') or '—'))}</span>",
                unsafe_allow_html=True,
            )
            if days:
                st.selectbox("研究日", days, index=days.index(picked) if picked in days else len(days) - 1, key="sc_day")
            else:
                st.caption(f"研究日 {html.escape(day)}")
        with top_r:
            b1, b2 = st.columns(2)
            with b1:
                if st.button("生成研究包", use_container_width=True, key="sc_run_m05"):
                    cmd = [sys.executable, "scripts/strategy_research_run_module05.py", "--write", "--state-dir", str(state_dir)]
                    hub["module05_pipeline_launch"] = launch_bg_job(job="module05_pipeline", cmd=cmd)
                    hub["module05_pipeline_launch_ts"] = float(time.time())
                    save_hub_state(hub)
                    st.toast("已启动，只写 research_state")
                    st.rerun()
            with b2:
                if st.button("今日研究报告", use_container_width=True, key="sc_open_report"):
                    st.session_state["sc_show_report"] = True
        st.markdown(
            f"<div class='iq-strip'><b>生产参考</b> {_esc(prod.get('regime'))}/{_esc(prod.get('engine'))}/{_esc(prod.get('directional_bias'))}"
            f"（只读） · <b>研究</b> {_esc(day)} {html.escape(kind)} {_esc(task.get('coins_done'))}/{_esc(task.get('coins_total'))}"
            f" 图谱 {_esc(maps_st.get('label') or task.get('maps_label'))} · <b>隔离</b> {html.escape(gate_txt)} 不等于收益正确或策略有效</div>",
            unsafe_allow_html=True,
        )
        with st.expander("生成进度 / 产物版本", expanded=False):
            st.markdown(f"<div class='iq-pack'>{_pack_feedback(pipeline, overview, hub, local_tz)}</div>", unsafe_allow_html=True)

        if st.session_state.get("sc_show_report"):
            st.session_state["sc_nav"] = "每日总览"
        nav = st.session_state.get("sc_nav") or "每日总览"
        if nav == "每日总览":
            _render_overview(overview, plist, local_tz)
        elif nav == "24币画像":
            _render_matrix(plist, by_sym)
        elif nav == "四图联动":
            _render_four(by_sym, replay)
        elif nav == "事件回放":
            _render_replay(replay, by_sym)
        elif nav == "实验对照":
            st.info("预注册实验尚未产出。此页不放示例对照，避免把演示数据当成研究结果。")
            st.caption("假设卡与反例卡要独立样本门，与今日数值解耦。")
        else:
            _render_audit(inventory, gate, ledger, gate_txt, gate_tone, local_tz, hub, state_dir, launch_bg_job, save_hub_state)

        with st.expander("研究笔记", expanded=False):
            st.caption(f"当前币 {st.session_state.get('sc_coin') or '—'}。对话不写生产参数。")
            t_chat = st.chat_input("问某币拦截原因、对账缺口、K线滞后", key="sc_chat_input", disabled=not bool(handle_chat))
            if t_chat and str(t_chat).strip() and handle_chat:
                handle_chat(f"[Module05][{st.session_state.get('sc_coin')}] {t_chat.strip()}")
                st.rerun()
    del state


def _render_overview(overview: dict[str, Any], plist: list[dict[str, Any]], local_tz: Any) -> None:
    hero = overview.get("headline") if isinstance(overview.get("headline"), dict) else {}
    cov = overview.get("coverage") if isinstance(overview.get("coverage"), dict) else {}
    ev = overview.get("evaluation") if isinstance(overview.get("evaluation"), dict) else {}
    recon = overview.get("reconcile") if isinstance(overview.get("reconcile"), dict) else {}
    questions = [q for q in (overview.get("questions") or []) if isinstance(q, dict)]
    yday = overview.get("vs_yesterday") if isinstance(overview.get("vs_yesterday"), dict) else {}
    report = overview.get("daily_report") if isinstance(overview.get("daily_report"), dict) else {}
    ticker = [x for x in (overview.get("ticker") or []) if isinstance(x, dict)]
    with st.expander("查看今日研究报告", expanded=bool(st.session_state.get("sc_show_report"))):
        st.markdown(f"**{_esc(report.get('title') or '尚未生成')}**")
        st.caption(_esc(report.get("note") or "有来源的初报文本，不是策略有效结论。"))
        for para in report.get("paragraphs") or []:
            if not isinstance(para, dict):
                continue
            st.markdown(f"**{_esc(para.get('h'))}**")
            st.write(para.get("t") or "")
            st.caption(f"来源 {para.get('source') or '—'}")
        if st.session_state.get("sc_show_report"):
            st.session_state["sc_show_report"] = False
    if ticker:
        cols = st.columns(len(ticker))
        for c, tk in zip(cols, ticker):
            with c:
                st.markdown(
                    f"<div class='iq-kpi'><div class='l'>{_esc(str(tk.get('symbol') or '').replace('USDT',''))}</div>"
                    f"<div class='v'>{_esc(tk.get('price'))} <span style='color:{_tone_num(tk.get('cn_change_pct'))};font-size:14px'>{html.escape(fmt_pct(tk.get('cn_change_pct')))}</span></div>"
                    f"<div class='s'>CN 会话 · 午夜开盘 vs 现价</div></div>",
                    unsafe_allow_html=True,
                )
    h1, h2 = st.columns([3.2, 2.3])
    with h1:
        st.markdown(
            f"<div class='iq-hero'><h3>{_esc(hero.get('title') or '尚未生成总览')}</h3>"
            f"<p>{_esc(hero.get('body') or '点右上角生成研究包。不使用示例数据填充。')}</p>"
            f"<p class='iq-note'>昨日对照 {html.escape(str(yday.get('as_of_day') or '—'))}："
            f"更弱 {_esc(yday.get('n_weaker'))} · 更强 {_esc(yday.get('n_stronger'))} · 接近 {_esc(yday.get('n_similar'))}。"
            f"{_esc(yday.get('note'))}</p>"
            f"<p class='iq-note'>来源 {_esc(hero.get('source') or '—')} · 更新 {_esc(_short_ts(overview, local_tz))}</p></div>",
            unsafe_allow_html=True,
        )
    with h2:
        k1, k2, k3 = st.columns(3)
        k1.markdown(f"<div class='iq-kpi'><div class='l'>数据覆盖</div><div class='v'>{_esc(cov.get('label') or '—')}</div><div class='s'>图谱 {_esc((cov.get('maps') or {}).get('label'))}</div></div>", unsafe_allow_html=True)
        k2.markdown(f"<div class='iq-kpi'><div class='l'>评价待完成</div><div class='v'>{_esc(ev.get('pending'))}</div><div class='s'>量能滞后 {_esc(ev.get('kline_lag'))} · 未知R {_esc(ev.get('unknown_pnl_r'))}</div></div>", unsafe_allow_html=True)
        k3.markdown(f"<div class='iq-kpi'><div class='l'>对账待核验</div><div class='v'>{_esc(recon.get('pending_symbols'))}</div><div class='s'>残差 {html.escape(fmt_usd(recon.get('delta')))}</div></div>", unsafe_allow_html=True)

    c_chart, c_q = st.columns([3.2, 1.8])
    with c_chart:
        st.markdown("**市场趋势与内部结构**")
        ms = overview.get("market_structure") if isinstance(overview.get("market_structure"), dict) else {}
        st.caption(f"{ms.get('note') or ''} as_of {ms.get('as_of_day') or '—'} · {ms.get('n_points') or 0} 根 3m · 来源 {ms.get('source') or '—'}")
        pts = [p for p in (ms.get("points") or []) if isinstance(p, dict)]
        if pts:
            _market_chart(pts)
        else:
            st.info(ms.get("missing_reason") or "结构图未计算（K线缺失）。")
    with c_q:
        st.markdown("**今天需要研究**")
        if not questions:
            st.caption("尚无基于真实缺口生成的问题。")
        for i, q in enumerate(questions, 1):
            st.markdown(
                f"<div class='iq-q'><span class='n'>{i}</span><span class='ttl'>{_esc(q.get('title'))}</span>"
                f"<div class='d'>{_esc(q.get('detail'))}<br/>来源 {_esc(q.get('source'))}</div></div>",
                unsafe_allow_html=True,
            )
            if q.get("symbol") and st.button(f"打开 {str(q['symbol']).replace('USDT','')}", key=f"sc_q_{i}"):
                st.session_state["sc_coin"] = q["symbol"]
                _set_nav("24币画像")
                st.rerun()

    st.markdown("**24币画像（预览）**")
    _matrix_html(plist[:8], selected=st.session_state.get("sc_coin"))
    if st.button("查看全部24币", key="sc_goto_matrix"):
        _set_nav("24币画像")
        st.rerun()


def _window_change(p: dict[str, Any], window: str) -> Any:
    maps = p.get("maps") or {}
    if window == "7日":
        return (maps.get("horizon_7d") or {}).get("value")
    if window == "30日":
        return (maps.get("horizon_30d") or {}).get("value")
    return (maps.get("cn_change") or {}).get("value")


def _matrix_html(plist: list[dict[str, Any]], selected: str | None = None, window: str = "今日会话") -> None:
    ch_label = {"今日会话": "CN会话", "7日": "7日", "30日": "30日"}.get(window, "涨跌")
    rows = ["<table class='iq-tbl'><tr>"
            f"<th>#</th><th>币种</th><th>价格</th><th>{html.escape(ch_label)}</th><th>昨日</th><th>BTC关联</th><th>4h</th><th>8h</th>"
            "<th>相对量能</th><th>量价</th><th>已实现净</th><th>spark</th><th>数据</th></tr>"]
    for i, p in enumerate(plist, 1):
        sym = str(p.get("symbol") or "")
        live = p.get("live") or {}
        maps = p.get("maps") or {}
        bv = p.get("breadth_vote") or {}
        cn = _window_change(p, window)
        y = (maps.get("prev_day_change") or {}).get("value")
        corr = (maps.get("btc_resonance") or {}).get("value")
        vol = (maps.get("volume_push") or {}).get("value")
        vp = (maps.get("vp_response") or {}).get("value")
        r4 = bv.get("ret_4h")
        r8 = bv.get("ret_8h")
        r4p = None if r4 is None else float(r4) * 100.0
        r8p = None if r8 is None else float(r8) * 100.0
        pnl = (p.get("profit") or {}).get("period_realized_net_usd")
        q = str(maps.get("quality") or "MISSING")
        dot, lab = _quality_dot(q)
        sel = " class='sel'" if sym == selected else ""
        spark = spark_svg(p.get("maps", {}).get("spark_7d") or [])
        rows.append(
            f"<tr{sel}><td>{i}</td><td>{_esc(sym.replace('USDT',''))}"
            f"<div class='iq-note'>{_esc(p.get('role'))}</div></td>"
            f"<td>{_esc(live.get('price') if live.get('price') is not None else '—')}</td>"
            f"<td style='color:{_tone_num(cn)};background:{heat_bg(cn)}'>{html.escape(fmt_pct(cn))}</td>"
            f"<td style='color:{_tone_num(y)};background:{heat_bg(y)}'>{html.escape(fmt_pct(y))}</td>"
            f"<td style='background:{heat_bg(corr, scale=1)}'>{html.escape(fmt_num(corr, 2))}</td>"
            f"<td style='color:{_tone_num(r4p)};background:{heat_bg(r4p)}'>{html.escape(fmt_pct(r4p))}</td>"
            f"<td style='color:{_tone_num(r8p)};background:{heat_bg(r8p)}'>{html.escape(fmt_pct(r8p))}</td>"
            f"<td style='background:{heat_bg(None if vol is None else float(vol) - 1.0, scale=1)}'>{html.escape(fmt_num(vol, 2))}x</td>"
            f"<td style='color:{_tone_num(vp)};background:{heat_bg(vp, scale=0.5)}'>{html.escape(fmt_num(vp, 2))}</td>"
            f"<td style='color:{heat_pnl(pnl)}'>{html.escape(fmt_usd(pnl))}</td>"
            f"<td>{spark or '—'}</td>"
            f"<td><span class='iq-dot' style='background:{dot}'></span>{lab}</td></tr>"
        )
    rows.append("</table>")
    st.markdown("".join(rows), unsafe_allow_html=True)


def _render_matrix(plist: list[dict[str, Any]], by_sym: dict[str, dict[str, Any]]) -> None:
    st.markdown("**24币数值画像**")
    win = st.radio("涨跌窗口", ["今日会话", "7日", "30日"], horizontal=True, key="sc_hz")
    st.caption("今日=CN 午夜开盘 vs 现价。7日/30日=最近完整K线日收盘对照，不是盘中量能。点币种下钻。")
    ticker = [by_sym.get(s) for s in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT") if by_sym.get(s)]
    if ticker:
        cols = st.columns(len(ticker))
        for c, p in zip(cols, ticker):
            with c:
                maps = p.get("maps") or {}
                ch = _window_change(p, win)
                as_of = "CN会话"
                if win == "7日":
                    as_of = (maps.get("horizon_7d") or {}).get("as_of_day") or "7日"
                elif win == "30日":
                    as_of = (maps.get("horizon_30d") or {}).get("as_of_day") or "30日"
                st.markdown(
                    f"<div class='iq-kpi'><div class='l'>{_esc(str(p.get('symbol') or '').replace('USDT',''))}</div>"
                    f"<div class='v'>{_esc((p.get('live') or {}).get('price'))} "
                    f"<span style='color:{_tone_num(ch)};font-size:14px'>{html.escape(fmt_pct(ch))}</span></div>"
                    f"<div class='s'>{_esc(as_of)}</div></div>",
                    unsafe_allow_html=True,
                )
    left, right = st.columns([3.3, 2.2])
    with left:
        n = min(6, len(plist) or 1)
        cols = st.columns(n)
        for i, p in enumerate(plist):
            lab = str(p.get("symbol") or "").replace("USDT", "")
            with cols[i % n]:
                if st.button(lab, key=f"sc_hit_{p.get('symbol')}", use_container_width=True):
                    st.session_state["sc_coin"] = p.get("symbol")
                    st.rerun()
        _matrix_html(plist, selected=st.session_state.get("sc_coin"), window=win)
    with right:
        _coin_side_panel(by_sym.get(st.session_state.get("sc_coin") or "") or {})


def _coin_side_panel(p: dict[str, Any]) -> None:
    if not p:
        st.info("未选币种或画像未生成。")
        return
    maps = p.get("maps") or {}
    live = p.get("live") or {}
    profit = p.get("profit") or {}
    st.markdown(f"**{str(p.get('symbol') or '').replace('USDT','')} 今日画像**")
    a, b, c, d = st.columns(4)
    a.metric("CN会话", fmt_pct((maps.get("cn_change") or {}).get("value")))
    b.metric("BTC关联", fmt_num((maps.get("btc_resonance") or {}).get("value")))
    c.metric("相对量能", fmt_num((maps.get("volume_push") or {}).get("value")))
    d.metric("已实现净", fmt_usd(profit.get("period_realized_net_usd")))
    st.caption(
        f"7日 {fmt_pct((maps.get('horizon_7d') or {}).get('value'))} · "
        f"30日 {fmt_pct((maps.get('horizon_30d') or {}).get('value'))} · "
        f"仓 {(live.get('position_side') if live.get('position_open') else '空仓')} · 图谱 {maps.get('quality')}"
    )
    pts = (maps.get("series") or {}).get("points") or []
    if pts and HAS_PANDAS:
        df = pd.DataFrame(pts)
        df["t"] = pd.to_datetime(df["t"], unit="ms", utc=True).dt.tz_convert("Asia/Shanghai")
        df = df.set_index("t")
        st.caption("BTC 关联变化（滚动 40 根 3m，最近完整日）")
        if "corr_40" in df.columns:
            _chart(df[["corr_40"]].rename(columns={"corr_40": "corr40"}), height=140)
        st.caption((maps.get("volume_push") or {}).get("note") or "相对量能 3m")
        if "vol" in df:
            st.bar_chart(df[["vol"]].rename(columns={"vol": "volume"}), height=110)
        st.caption((maps.get("vp_response") or {}).get("note") or "3m 量价")
        if "ret" in df and "vol_z" in df:
            _chart(df[["ret", "vol_z"]].rename(columns={"ret": "收益", "vol_z": "量Z"}), height=120)
    live_pts = (maps.get("series") or {}).get("live_points") or []
    if live_pts and HAS_PANDAS:
        ldf = pd.DataFrame(live_pts)
        ldf["t"] = pd.to_datetime(ldf["t"], unit="ms", utc=True).dt.tz_convert("Asia/Shanghai")
        st.caption("盘中价格（state.json price_history 重采样，无成交量）")
        st.line_chart(ldf.set_index("t")[["close"]], height=110)
    obs = [o for o in (p.get("observations") or []) if isinstance(o, dict)]
    st.markdown("**研究观察**")
    if not obs:
        st.caption("无达到阈值的观察。")
    for o in obs:
        st.markdown(f"<div class='iq-q'><span class='ttl'>{_esc(o.get('title'))}</span>"
                    f"<div class='d'>{_esc(o.get('detail'))}<br/>来源 {_esc(o.get('source'))}</div></div>", unsafe_allow_html=True)
    with st.expander("查看证据", expanded=False):
        st.caption(f"共振 {(maps.get('btc_resonance') or {}).get('source')}")
        st.caption(f"量能 {(maps.get('volume_push') or {}).get('source')} as_of {(maps.get('volume_push') or {}).get('as_of_day')}")
        st.caption(f"量价 {(maps.get('vp_response') or {}).get('source')}")
        st.caption(f"价格 {live.get('source')} · 对账 {p.get('reconcile_status')}")
    b1, b2 = st.columns(2)
    with b1:
        if st.button("四图联动", key="sc_to_four"):
            _set_nav("四图联动")
            st.rerun()
    with b2:
        if st.button("事件回放", key="sc_to_replay_side"):
            _set_nav("事件回放")
            st.rerun()


def _render_four(by_sym: dict[str, dict[str, Any]], replay: dict[str, Any]) -> None:
    symbols = list(by_sym)
    if not symbols:
        st.info("尚无画像。先生成研究包。")
        return
    cur = st.session_state.get("sc_coin")
    idx = symbols.index(cur) if cur in symbols else 0
    coin = st.selectbox("币种", symbols, index=idx, key="sc_four_pick")
    st.session_state["sc_coin"] = coin
    p = by_sym.get(coin) or {}
    maps = p.get("maps") or {}
    series = maps.get("series") or {}
    pts = [x for x in (series.get("points") or []) if isinstance(x, dict)]
    live_pts = [x for x in (series.get("live_points") or []) if isinstance(x, dict)]
    n = max(len(pts), 1)
    cursor = st.slider("共用时间游标（parquet 3m）", 0, n - 1, n - 1, key="sc_cursor")
    hit = pts[cursor] if pts else {}
    cursor_t = None
    if hit.get("t") is not None and HAS_PANDAS:
        cursor_t = pd.to_datetime(int(hit["t"]), unit="ms", utc=True).tz_convert("Asia/Shanghai")
    st.caption(
        f"游标 close={hit.get('close')} vol={hit.get('vol')} corr40={hit.get('corr_40')} · "
        f"序列 {series.get('points_source') or '—'} · 盘中点 {len(live_pts)} · 图谱 {maps.get('quality')}。"
        "金线对齐最近完整K线日；研究日成交橙点画在盘中价格/收益路径上。"
    )
    rb = (replay.get("by_symbol") or {}).get(coin) if isinstance(replay.get("by_symbol"), dict) else {}
    ev_df = None
    if HAS_PANDAS and rb:
        ev_rows = []
        for x in rb.get("timeline") or []:
            if not isinstance(x, dict) or x.get("ts_ms") is None:
                continue
            ev_rows.append(
                {
                    "t": pd.to_datetime(int(x["ts_ms"]), unit="ms", utc=True).tz_convert("Asia/Shanghai"),
                    "event": x.get("event"),
                    "lane": x.get("lane"),
                }
            )
        if ev_rows:
            ev_df = pd.DataFrame(ev_rows)
    lagged = str(maps.get("quality") or "") in ("PARTIAL", "KLINE_LAG")
    g1, g2 = st.columns(2)
    g3, g4 = st.columns(2)
    df = None
    if pts and HAS_PANDAS:
        df = pd.DataFrame(pts)
        df["t"] = pd.to_datetime(df["t"], unit="ms", utc=True).dt.tz_convert("Asia/Shanghai")
        df = df.set_index("t")
    ldf = None
    if live_pts and HAS_PANDAS:
        ldf = pd.DataFrame(live_pts)
        ldf["t"] = pd.to_datetime(ldf["t"], unit="ms", utc=True).dt.tz_convert("Asia/Shanghai")
        ldf = ldf.set_index("t")
    with g1:
        if lagged and ldf is not None:
            st.markdown("**盘中价格**")
            _chart_linked(ldf, ["close", "btc_close"] if "btc_close" in ldf.columns else ["close"], cursor_t=None, height=200, events=ev_df)
            st.caption(series.get("live_source") or "price_history 重采样；橙点=研究日事件")
        elif df is not None and "corr_40" in df.columns and df["corr_40"].notna().any():
            st.markdown("**BTC 关联变化**")
            _chart_linked(df, ["corr_40"], cursor_t=cursor_t, height=200, events=ev_df)
            st.caption(f"corr={fmt_num(maps_value(p, 'btc_resonance'))} · 滚动40根 · {(maps.get('btc_resonance') or {}).get('source')}")
        elif df is not None:
            st.markdown("**BTC 共振**")
            _chart_linked(df, ["close", "btc_close"], cursor_t=cursor_t, height=200, events=ev_df)
            st.caption(f"corr={fmt_num(maps_value(p, 'btc_resonance'))} · {(maps.get('btc_resonance') or {}).get('source')}")
        else:
            st.markdown("**BTC 共振**")
            st.caption("无序列")
    with g2:
        st.markdown("**量能**")
        if df is not None:
            _chart_linked(df, ["vol"], cursor_t=cursor_t, height=200, events=None if lagged else ev_df)
            st.caption((maps.get("volume_push") or {}).get("note") or "")
        else:
            st.caption("无 3m 量能")
    with g3:
        if lagged and df is not None and "corr_40" in df.columns and df["corr_40"].notna().any():
            st.markdown("**BTC 关联变化**")
            _chart_linked(df, ["corr_40"], cursor_t=cursor_t, height=200, events=None)
            st.caption(f"corr={fmt_num(maps_value(p, 'btc_resonance'))} · 最近完整日滚动40根，不是盘中")
        else:
            st.markdown("**3m 量价响应**")
            if df is not None:
                _chart_linked(df, ["ret", "vol_z"], cursor_t=cursor_t, height=200, events=None if lagged else ev_df)
                st.caption(f"score={fmt_num(maps_value(p, 'vp_response'))}")
            else:
                st.caption("无量价序列")
    with g4:
        st.markdown("**收益路径**")
        path = (p.get("profit") or {}).get("path") or []
        if path and HAS_PANDAS:
            pdf = pd.DataFrame(path)
            pdf["t"] = pd.to_datetime(pdf["t"], unit="ms", utc=True).dt.tz_convert("Asia/Shanghai")
            pdf = pdf.set_index("t")
            _chart_linked(pdf, ["cum"], cursor_t=None, height=160, events=ev_df)
            st.caption((p.get("profit") or {}).get("path_source"))
        else:
            st.caption("窗口内无已归属交易所现金流。")
        st.metric("期间已实现净", fmt_usd((p.get("profit") or {}).get("period_realized_net_usd")))
        st.metric("快照未实现", fmt_usd((p.get("live") or {}).get("position_pnl")))
        st.caption("未实现是快照，不是路径。trades.jsonl 不是主真值。")
    if not pts and not live_pts:
        st.info("无 3m 序列。")
    st.markdown("**该币回放（金线=游标，橙点=事件）**")
    if rb:
        st.caption(
            f"判断 {rb.get('n_judge')} · 交易 {rb.get('n_trade')} · 策略 {rb.get('n_strategy')} · "
            f"拦截 {rb.get('n_gate_blocked')} · 成交 {rb.get('n_fill')} · 最后拦截 {rb.get('last_gate_reason') or '—'}"
        )
        if st.button("打开事件回放", key="sc_to_replay"):
            _set_nav("事件回放")
            st.rerun()
    else:
        st.caption("无该币回放。")


def _render_replay(replay: dict[str, Any], by_sym: dict[str, dict[str, Any]]) -> None:
    acc = replay.get("account") if isinstance(replay.get("account"), dict) else {}
    st.markdown("**事件回放**")
    st.caption(f"状态 {replay.get('status') or '—'} · 来源 {acc.get('source') or 'execution_events.jsonl'} · 不做上帝视角评价")
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("拦截多", acc.get("n_gate_blocked_long") if acc.get("n_gate_blocked_long") is not None else "—")
    k2.metric("拦截空", acc.get("n_gate_blocked_short") if acc.get("n_gate_blocked_short") is not None else "—")
    k3.metric("意图 多/空", f"{acc.get('n_long_intent') or 0}/{acc.get('n_short_intent') or 0}")
    k4.metric("成交", acc.get("n_order_filled") if acc.get("n_order_filled") is not None else "—")
    st.caption(
        f"判断 {acc.get('n_judge') if acc.get('n_judge') is not None else '—'} · "
        f"交易 {acc.get('n_trade') if acc.get('n_trade') is not None else '—'} · "
        f"策略 {acc.get('n_strategy') if acc.get('n_strategy') is not None else '—'}"
    )
    findings = [f for f in (replay.get("findings") or []) if isinstance(f, dict)]
    if findings:
        st.markdown("**发现（有来源）**")
        for f in findings[:12]:
            st.markdown(f"- **{_esc(f.get('title'))}** — {_esc(f.get('detail'))}  \n来源 `{_esc(f.get('source'))}`")
            if f.get("symbol") and st.button(f"下钻 {str(f.get('symbol')).replace('USDT','')}", key=f"sc_f_{f.get('symbol')}_{f.get('kind')}"):
                st.session_state["sc_coin"] = f["symbol"]
                _set_nav("四图联动")
                st.rerun()
    coin = st.selectbox("按币过滤", ["全部"] + list(by_sym), key="sc_replay_sym")
    lane = st.radio("回放层", ["全部", "判断", "交易", "策略"], horizontal=True, key="sc_replay_lane")
    rows = [x for x in (replay.get("timeline") or []) if isinstance(x, dict)]
    if coin != "全部":
        extra = ((replay.get("by_symbol") or {}).get(coin) or {}).get("timeline") or []
        rows = extra or [x for x in rows if x.get("symbol") == coin]
    if lane != "全部":
        rows = [x for x in rows if x.get("lane") == lane]
    st.caption("判断=拦截/许可 · 交易=意图/下单/成交 · 策略=持仓批次。不做上帝视角评价。")
    if rows and HAS_PANDAS:
        st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True, height=360)
    else:
        st.info(replay.get("missing_reason") or "窗口内无摘录事件。")


def _render_audit(
    inventory: dict[str, Any],
    gate: dict[str, Any],
    ledger: dict[str, Any],
    gate_txt: str,
    gate_tone: str,
    local_tz: Any,
    hub: dict[str, Any],
    state_dir: Path,
    launch_bg_job: Callable[..., dict[str, Any]],
    save_hub_state: Callable[[dict[str, Any]], None],
) -> None:
    st.markdown("**数据与审计**")
    st.caption("隔离门禁、文件清单、哈希。这里的 PASS 不是收益正确，也不是策略有效。")
    st.markdown(
        f"<div class='iq-kpi'><div class='l'>隔离</div><div class='v'>{html.escape(gate_txt)}</div>"
        f"<div class='s'>信封 {'OK' if envelope_ok(gate or inventory) else '—'} · 更新 {_esc(_short_ts(gate or inventory, local_tz))}</div></div>",
        unsafe_allow_html=True,
    )
    c1, c2, c3 = st.columns(3)
    with c1:
        if st.button("跑隔离门禁", key="sc_r0_gate", use_container_width=True):
            cmd = [sys.executable, "scripts/strategy_research_isolation_gate.py", "--write"]
            hub["m05_gate_launch"] = launch_bg_job(job="m05_gate", cmd=cmd)
            save_hub_state(hub)
            st.rerun()
    with c2:
        if st.button("跑只读盘点", key="sc_r0_inv", use_container_width=True):
            cmd = [sys.executable, "scripts/strategy_research_r0_inventory.py", "--write", "--state-dir", str(state_dir)]
            hub["m05_inventory_launch"] = launch_bg_job(job="m05_inventory", cmd=cmd)
            save_hub_state(hub)
            st.rerun()
    with c3:
        if st.button("刷新", key="sc_r0_refresh", use_container_width=True):
            st.rerun()
    src = (inventory.get("data_sources") or {}) if inventory else {}
    rows = [{"来源": k, "存在": bool((v or {}).get("exists")), "字节": (v or {}).get("size_bytes")} for k, v in src.items()]
    if rows and HAS_PANDAS:
        st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
    elif not inventory and not gate:
        st.info("尚未生成 R0 报告。")
    symbols = [x for x in (ledger.get("symbols") or []) if isinstance(x, dict)]
    if symbols and HAS_PANDAS:
        st.markdown("**收益账本（审计口径）**")
        st.dataframe(
            pd.DataFrame([{
                "币种": x.get("symbol"),
                "角色": x.get("role"),
                "已实现净": x.get("period_realized_net_usd"),
                "对账": x.get("reconcile_status"),
            } for x in symbols]),
            width="stretch",
            hide_index=True,
        )
    del gate_tone
