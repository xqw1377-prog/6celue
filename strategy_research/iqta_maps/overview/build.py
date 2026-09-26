"""Daily research overview for the workbench homepage. Real sources only."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from strategy_research.iqta_maps.contracts import research_output_envelope
from strategy_research.iqta_maps.kline import cn_day_id, cn_day_iso, load_3m_range, parquet_span
from strategy_research.iqta_maps.live_reads import load_orthogonal, production_status_ref
from strategy_research.iqta_maps.profit_ledger.build import build_profit_ledger_snapshot

ARTIFACT_VERSION = "iqta_maps_workbench_v2.3"


def _num(v: Any) -> float | None:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _report_kind(end_ms: int, generated_at: datetime) -> str:
    now_ms = int(generated_at.timestamp() * 1000)
    return "终报" if end_ms and now_ms >= end_ms else "初报"


def _headline(ortho: dict[str, Any], profiles: list[dict[str, Any]]) -> dict[str, Any]:
    breadth = ortho.get("breadth") if isinstance(ortho.get("breadth"), dict) else {}
    votes = breadth.get("votes") if isinstance(breadth.get("votes"), dict) else {}
    notionals = []
    for sym, v in votes.items():
        if isinstance(v, dict):
            notionals.append((sym, float(v.get("notional") or 0.0)))
    notionals.sort(key=lambda x: -x[1])
    tot = sum(x[1] for x in notionals) or 1.0
    top3 = sum(x[1] for x in notionals[:3])
    conc = top3 / tot
    n_up = int(breadth.get("n_up") or 0)
    n_down = int(breadth.get("n_down") or 0)
    n_neu = int(breadth.get("n_neutral") or 0)
    state = str(breadth.get("state") or "—")
    cn_vals = []
    for p in profiles:
        v = _num(((p.get("maps") or {}).get("cn_change") or {}).get("value"))
        if v is not None:
            cn_vals.append(v)
    n_cn_up = sum(1 for x in cn_vals if x > 0)
    n_cn_dn = sum(1 for x in cn_vals if x < 0)
    if state == "MIXED" and conc >= 0.45:
        title = "市场分化扩大，量能集中于少数币种"
    elif n_down > n_up:
        title = "广度偏空，下跌票多于上涨票"
    elif n_up > n_down:
        title = "广度偏多，上涨票占优"
    else:
        title = "市场结构待对照"
    body = (
        f"正交广度 {state}：{n_up}上/{n_down}下/{n_neu}中性。"
        f"前三名义额占比 {conc:.0%}。"
        f"CN 会话涨跌（午夜开盘 vs 现价）{n_cn_up}涨/{n_cn_dn}跌。"
        "BTC 为观察者，本页不授予 TREND。"
    )
    return {
        "title": title,
        "body": body,
        "breadth_state": state,
        "n_up": n_up,
        "n_down": n_down,
        "n_neutral": n_neu,
        "notional_top3_share": round(conc, 4),
        "cn_up": n_cn_up,
        "cn_down": n_cn_dn,
        "source": "orthogonal_state.json breadth.votes + parquet day_open vs live price",
    }


def _research_questions(profiles: list[dict[str, Any]], replay: dict[str, Any], ledger: dict[str, Any]) -> list[dict[str, Any]]:
    qs: list[dict[str, Any]] = []
    scored: list[tuple[float, dict[str, Any]]] = []
    for p in profiles:
        if p.get("role") == "OBSERVER":
            continue
        cn = _num(((p.get("maps") or {}).get("cn_change") or {}).get("value"))
        if cn is None:
            continue
        scored.append((abs(cn), p))
    scored.sort(key=lambda x: -x[0])
    if scored:
        p = scored[0][1]
        cn = _num(((p.get("maps") or {}).get("cn_change") or {}).get("value"))
        replay_s = p.get("replay_summary") or {}
        qs.append(
            {
                "id": "move",
                "title": f"{str(p['symbol']).replace('USDT','')} 会话涨跌 {cn:+.2f}% 为何这样交易？",
                "detail": (
                    f"拦截 {replay_s.get('n_gate_blocked') or 0} · 意图 {replay_s.get('n_intent') or 0} · "
                    f"成交 {replay_s.get('n_fill') or 0} · 持仓 {('是 '+str((p.get('live') or {}).get('position_side'))) if (p.get('live') or {}).get('position_open') else '否'}"
                ),
                "symbol": p["symbol"],
                "source": "maps.cn_change + execution_events",
            }
        )
    low_corr: list[tuple[float, dict[str, Any]]] = []
    for p in profiles:
        if p.get("role") == "OBSERVER":
            continue
        corr = _num(((p.get("maps") or {}).get("btc_resonance") or {}).get("value"))
        cn = _num(((p.get("maps") or {}).get("cn_change") or {}).get("value")) or 0.0
        if corr is None:
            continue
        if abs(cn) >= 0.5 or corr < 0.35:
            low_corr.append((corr, p))
    low_corr.sort(key=lambda x: x[0])
    if low_corr:
        p = low_corr[0][1]
        corr = _num(((p.get("maps") or {}).get("btc_resonance") or {}).get("value"))
        qs.append(
            {
                "id": "corr",
                "title": f"{str(p['symbol']).replace('USDT','')} 与 BTC 关联偏弱（{corr:.2f}）",
                "detail": "需对照量能、拦截原因与仓位方向，不能把低相关当成独立趋势许可。",
                "symbol": p["symbol"],
                "source": "orthogonal_state.beta corr / parquet 7d",
            }
        )
    recon = ledger.get("account_reconcile") if isinstance(ledger.get("account_reconcile"), dict) else {}
    n_mismatch = sum(1 for p in profiles if p.get("reconcile_status") in ("MISMATCH", "EXCHANGE_ONLY", "LOCAL_ONLY", "UNKNOWN"))
    delta = _num(recon.get("delta"))
    if n_mismatch or (delta is not None and abs(delta) > 0.01):
        qs.append(
            {
                "id": "recon",
                "title": f"{n_mismatch} 币对账待核验" if n_mismatch else "账户对账残差待核验",
                "detail": f"账户残差 {delta}。未实现目前仅有账户级 upnl_delta，不能摊到 24 币。",
                "symbol": None,
                "source": "profit_ledger account_reconcile",
            }
        )
    findings = [f for f in (replay.get("findings") or []) if isinstance(f, dict)]
    for f in findings:
        if f.get("kind") == "OPEN_LOT" and len(qs) < 3:
            qs.append(
                {
                    "id": "lot",
                    "title": f.get("title"),
                    "detail": f.get("detail"),
                    "symbol": f.get("symbol"),
                    "source": f.get("source"),
                }
            )
        if len(qs) >= 3:
            break
    return qs[:3]


def _ticker(profiles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    want = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT"]
    by = {p.get("symbol"): p for p in profiles}
    out = []
    for s in want:
        p = by.get(s)
        if not p:
            continue
        out.append(
            {
                "symbol": s,
                "price": (p.get("live") or {}).get("price"),
                "cn_change_pct": ((p.get("maps") or {}).get("cn_change") or {}).get("value"),
                "source": "state.json agents.price + parquet day_open",
            }
        )
    return out


def _market_structure(profiles: list[dict[str, Any]], *, start_ms: int, data_root: Path | None) -> dict[str, Any]:
    span = parquet_span("BTCUSDT", data_root=data_root)
    if not span.get("exists") or not span.get("max_ms"):
        return {"status": "MISSING", "points": [], "missing_reason": "btc parquet missing"}
    kmax = int(span["max_ms"])
    last_did = cn_day_id(kmax)
    # If max is the opening bar of research day, structure chart uses previous complete day.
    if kmax <= start_ms:
        last_did -= 1
    day_start = last_did * 86_400_000 - 8 * 3600 * 1000
    day_end = day_start + 86_400_000 - 1
    btc = load_3m_range("BTCUSDT", day_start, day_end, data_root=data_root)
    if not btc:
        return {"status": "MISSING", "points": [], "missing_reason": "no btc bars in last complete day"}
    symbols = [p["symbol"] for p in profiles if p.get("symbol") != "BTCUSDT"][:24]
    closes_by_sym: dict[str, dict[int, float]] = {}
    day_open_by_sym: dict[str, float] = {}
    vol_by_t: dict[int, float] = {}
    for row in btc:
        t = int(row["timestamp"])
        vol_by_t[t] = vol_by_t.get(t, 0.0) + float(row.get("volume") or 0.0)
    for sym in symbols:
        rows = load_3m_range(sym, day_start, day_end, data_root=data_root)
        if not rows:
            continue
        m: dict[int, float] = {}
        for r in rows:
            t = int(r["timestamp"])
            m[t] = float(r["close"])
            vol_by_t[t] = vol_by_t.get(t, 0.0) + float(r.get("volume") or 0.0)
        closes_by_sym[sym] = m
        day_open_by_sym[sym] = float(rows[0]["open"])
    points = []
    btc_open = float(btc[0]["open"])
    for row in btc:
        t = int(row["timestamp"])
        btc_close = float(row["close"])
        rets = []
        n_up = 0
        n_seen = 0
        for sym, m in closes_by_sym.items():
            c = m.get(t)
            o = day_open_by_sym.get(sym)
            if c is None or not o:
                continue
            n_seen += 1
            if c > o:
                n_up += 1
            rets.append((c - o) / o)
        median_pct = None
        if rets:
            srt = sorted(rets)
            mid = len(srt) // 2
            median_pct = srt[mid] if len(srt) % 2 else (srt[mid - 1] + srt[mid]) / 2
        points.append(
            {
                "t": t,
                "btc_close": btc_close,
                "btc_index": (btc_close / btc_open * 100.0) if btc_open else None,
                "median_pct": None if median_pct is None else round(median_pct * 100.0, 4),
                "n_up": n_up,
                "n_seen": n_seen,
                "volume": vol_by_t.get(t),
            }
        )
    return {
        "status": "OK",
        "as_of_day": cn_day_iso(last_did),
        "n_points": len(points),
        "points": points,
        "source": span.get("path"),
        "note": "结构图用最近完整 3m 日；若研究日盘中K线未入库，这不是今日盘中走势。",
    }


def _vs_yesterday(profiles: list[dict[str, Any]]) -> dict[str, Any]:
    weaker = stronger = same = 0
    as_of = None
    samples: list[dict[str, Any]] = []
    for p in profiles:
        maps = p.get("maps") or {}
        cn = _num((maps.get("cn_change") or {}).get("value"))
        y = _num((maps.get("prev_day_change") or {}).get("value"))
        if y is not None and not as_of:
            as_of = (maps.get("prev_day_change") or {}).get("as_of_day")
        if cn is None or y is None:
            continue
        delta = cn - y
        if delta <= -0.5:
            weaker += 1
        elif delta >= 0.5:
            stronger += 1
        else:
            same += 1
        samples.append({"symbol": p.get("symbol"), "cn": cn, "yesterday": y, "delta": round(delta, 4)})
    samples.sort(key=lambda x: abs(float(x.get("delta") or 0)), reverse=True)
    return {
        "as_of_day": as_of,
        "n_weaker": weaker,
        "n_stronger": stronger,
        "n_similar": same,
        "n_compared": weaker + stronger + same,
        "leaders": samples[:5],
        "source": "parquet 昨日完整日 open→close vs 今日 CN 午夜开盘→现价",
        "note": "昨日是完整 3m 日涨跌；今日是初报会话涨跌，口径不同，只作对照不是同一指标相减结论。",
    }


def _daily_report(
    *,
    research_day: str,
    report_kind: str,
    headline: dict[str, Any],
    questions: list[dict[str, Any]],
    vs_yesterday: dict[str, Any],
    replay: dict[str, Any],
    recon: dict[str, Any],
    maps_status: dict[str, Any],
) -> dict[str, Any]:
    acc = replay.get("account") if isinstance(replay.get("account"), dict) else {}
    paras = [
        {
            "h": "市场",
            "t": f"{headline.get('title') or '—'}。{headline.get('body') or ''}",
            "source": headline.get("source"),
        },
        {
            "h": "昨日对照",
            "t": (
                f"对照日 {vs_yesterday.get('as_of_day') or '—'}："
                f"更弱 {vs_yesterday.get('n_weaker')} / 更强 {vs_yesterday.get('n_stronger')} / 接近 {vs_yesterday.get('n_similar')}。"
                f"{vs_yesterday.get('note') or ''}"
            ),
            "source": vs_yesterday.get("source"),
        },
        {
            "h": "待核实",
            "t": "；".join(str(q.get("title") or "") for q in questions) or "无自动问题",
            "source": "questions[].source",
        },
        {
            "h": "回放事实",
            "t": (
                f"拦截多 {acc.get('n_gate_blocked_long')} / 空 {acc.get('n_gate_blocked_short')}；"
                f"意图 多 {acc.get('n_long_intent')} / 空 {acc.get('n_short_intent')}；成交 {acc.get('n_order_filled')}。"
                "只陈述已做/被挡，不做上帝视角。"
            ),
            "source": acc.get("source") or "execution_events.jsonl",
        },
        {
            "h": "数据缺口",
            "t": (
                f"图谱 {maps_status.get('label')}；对账残差 {recon.get('delta')}；"
                "盘中 3m 量能未入库则量能/量价用最近完整日；未实现仅账户级；pnl_r 未知不编造。"
            ),
            "source": "daily_profiles maps_status + profit_ledger",
        },
    ]
    return {
        "title": f"{research_day} {report_kind}",
        "kind": report_kind,
        "paragraphs": paras,
        "maturity": "NUMERICAL_ONLY",
        "note": "有来源的初报/终报文本，不是策略有效结论。",
    }


def build_daily_overview(
    *,
    profiles: dict[str, Any],
    ledger: dict[str, Any],
    replay: dict[str, Any],
    state_dir: Path,
    data_root: Path | None = None,
    steps: list[dict[str, Any]] | None = None,
    failures: list[str] | None = None,
) -> dict[str, Any]:
    generated = datetime.now(timezone.utc)
    win = ledger.get("window_ms") if isinstance(ledger.get("window_ms"), dict) else {}
    start_ms = int(win.get("start") or 0)
    end_ms = int(win.get("end") or 0)
    plist = [p for p in (profiles.get("profiles") or []) if isinstance(p, dict)]
    ortho = load_orthogonal(state_dir)
    maps_status = profiles.get("maps_status") if isinstance(profiles.get("maps_status"), dict) else {}
    recon = ledger.get("account_reconcile") if isinstance(ledger.get("account_reconcile"), dict) else {}
    questions = _research_questions(plist, replay, ledger)
    n_recon = sum(1 for p in plist if p.get("reconcile_status") not in ("MATCHED", "HOLD"))
    n_unknown_r = sum(1 for p in plist if (p.get("profit") or {}).get("pnl_r") in ("UNKNOWN", None))
    n_missing_maps = sum(1 for p in plist if (p.get("maps") or {}).get("quality") == "MISSING")
    n_kline_lag = sum(1 for p in plist if (p.get("maps") or {}).get("quality") == "PARTIAL")
    report_kind = _report_kind(end_ms, generated)
    kline_intraday = sum(1 for p in plist if (p.get("maps") or {}).get("kline", {}).get("covers_intraday_volume"))
    headline = _headline(ortho, plist)
    vs_y = _vs_yesterday(plist)
    overview = research_output_envelope(
        schema="daily_research_overview_v1",
        artifact_version=ARTIFACT_VERSION,
        research_day=ledger.get("research_day") or profiles.get("research_day"),
        window_ms=win,
        generated_at_utc=generated.isoformat(),
        report_kind=report_kind,
        maturity="NUMERICAL_ONLY",
        maturity_note="仅数值与回放事实，不构成策略有效或预测结论。",
        headline=headline,
        ticker=_ticker(plist),
        coverage={
            "universe": int(profiles.get("universe_size") or len(plist)),
            "profiles": len(plist),
            "maps": maps_status,
            "kline_intraday_volume_coins": kline_intraday,
            "label": f"{len(plist)}/{int(profiles.get('universe_size') or len(plist) or 0)}",
        },
        evaluation={
            "pending": len(questions),
            "kline_lag": n_kline_lag,
            "unknown_pnl_r": n_unknown_r,
            "missing_maps": n_missing_maps,
            "note": "待完成=今日研究问题。量能滞后与未知R单独计数，不把K线滞后显示成零覆盖。",
        },
        reconcile={
            "pending_symbols": n_recon,
            "delta": recon.get("delta"),
            "aligned": recon.get("aligned"),
            "period_total_usd_account": recon.get("period_total_usd_account"),
            "note": recon.get("note"),
        },
        questions=questions,
        vs_yesterday=vs_y,
        daily_report=_daily_report(
            research_day=str(ledger.get("research_day") or profiles.get("research_day") or ""),
            report_kind=report_kind,
            headline=headline,
            questions=questions,
            vs_yesterday=vs_y,
            replay=replay,
            recon=recon,
            maps_status=maps_status,
        ),
        market_structure=_market_structure(plist, start_ms=start_ms, data_root=data_root),
        production_ref=production_status_ref(state_dir),
        isolation_note="隔离 PASS 只代表研究包未写入生产、未调用执行。不代表收益正确或策略有效。",
        research_task={
            "research_day": ledger.get("research_day"),
            "report_kind": report_kind,
            "coins_done": len(plist),
            "coins_total": int(profiles.get("universe_size") or len(plist)),
            "maps_label": maps_status.get("label"),
            "replay_status": replay.get("status"),
            "net_complete": ledger.get("net_complete"),
        },
        steps=steps or [],
        failures=failures or [],
        artifact_version_display=ARTIFACT_VERSION,
        grants_entry_permission=False,
    )
    slim = {k: v for k, v in overview.items() if k not in ("market_structure", "input_hash")}
    overview["input_hash"] = hashlib.sha256(
        json.dumps(slim, sort_keys=True, default=str, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:16]
    return overview


def build_module05_pack(
    *,
    state_dir: Path,
    account_scope: str = "live_demo",
    data_root: Path | None = None,
) -> dict[str, Any]:
    from strategy_research.iqta_maps.daily_profiles.build import build_daily_profiles
    from strategy_research.iqta_maps.ingest.inventory import build_r0_inventory
    from strategy_research.iqta_maps.isolation_audit import build_isolation_gate_report, protected_file_hashes
    from strategy_research.iqta_maps.replay.build import build_replay

    steps: list[dict[str, Any]] = []
    failures: list[str] = []
    hashes = protected_file_hashes()
    try:
        inventory = build_r0_inventory(state_dir=state_dir)
        steps.append({"id": "r0_inventory", "status": "OK"})
    except Exception as e:
        inventory = {}
        failures.append(f"r0_inventory:{e}")
        steps.append({"id": "r0_inventory", "status": "FAIL", "error": str(e)})
    try:
        gate = build_isolation_gate_report(start_hashes=hashes, end_hashes=hashes)
        steps.append({"id": "isolation_gate", "status": "OK" if gate.get("protected_hashes_match") else "FAIL"})
    except Exception as e:
        gate = {}
        failures.append(f"isolation_gate:{e}")
        steps.append({"id": "isolation_gate", "status": "FAIL", "error": str(e)})
    try:
        ledger = build_profit_ledger_snapshot(state_dir=state_dir, account_scope=account_scope)
        steps.append({"id": "profit_ledger", "status": "OK", "research_day": ledger.get("research_day")})
    except Exception as e:
        ledger = {}
        failures.append(f"profit_ledger:{e}")
        steps.append({"id": "profit_ledger", "status": "FAIL", "error": str(e)})
    try:
        profiles = build_daily_profiles(state_dir=state_dir, account_scope=account_scope, data_root=data_root)
        steps.append(
            {
                "id": "daily_profiles",
                "status": "OK",
                "coins_done": len(profiles.get("profiles") or []),
                "coins_total": profiles.get("universe_size"),
            }
        )
    except Exception as e:
        profiles = {}
        failures.append(f"daily_profiles:{e}")
        steps.append({"id": "daily_profiles", "status": "FAIL", "error": str(e)})
    win = ledger.get("window_ms") if isinstance(ledger.get("window_ms"), dict) else {}
    try:
        replay = build_replay(
            state_dir=state_dir,
            start_ms=int(win.get("start") or 0),
            end_ms=int(win.get("end") or 0),
            research_day=str(ledger.get("research_day") or ""),
            symbols=[p.get("symbol") for p in (profiles.get("profiles") or []) if isinstance(p, dict)],
        )
        steps.append({"id": "replay", "status": replay.get("status") or "OK"})
    except Exception as e:
        replay = {}
        failures.append(f"replay:{e}")
        steps.append({"id": "replay", "status": "FAIL", "error": str(e)})
    maps_label = (profiles.get("maps_status") or {}).get("label") if isinstance(profiles.get("maps_status"), dict) else None
    steps.append({"id": "maps", "status": maps_label or "MISSING"})
    try:
        overview = build_daily_overview(
            profiles=profiles,
            ledger=ledger,
            replay=replay,
            state_dir=state_dir,
            data_root=data_root,
            steps=steps,
            failures=failures,
        )
        steps.append({"id": "overview", "status": "OK"})
        overview["steps"] = steps
        overview["failures"] = failures
    except Exception as e:
        overview = {"status": "FAIL", "error": str(e)}
        failures.append(f"overview:{e}")
        steps.append({"id": "overview", "status": "FAIL", "error": str(e)})

    gate_ok = bool(
        gate.get("live_import_research_ok")
        and gate.get("research_import_execution_ok")
        and gate.get("import_idle_ok")
        and gate.get("protected_hashes_match")
    )
    bundle = research_output_envelope(
        schema="module05_pipeline_v2",
        artifact_version=ARTIFACT_VERSION,
        inventory_schema=inventory.get("schema"),
        gate_ok=gate_ok,
        research_day=ledger.get("research_day"),
        report_kind=overview.get("report_kind") if isinstance(overview, dict) else None,
        universe_size=profiles.get("universe_size"),
        coins_done=len(profiles.get("profiles") or []),
        coins_total=profiles.get("universe_size"),
        net_complete=ledger.get("net_complete"),
        maps_status=profiles.get("maps_status"),
        ledger_hash=ledger.get("input_hash"),
        profiles_hash=profiles.get("input_hash"),
        replay_hash=replay.get("input_hash") if isinstance(replay, dict) else None,
        overview_hash=overview.get("input_hash") if isinstance(overview, dict) else None,
        steps=steps,
        failures=failures,
        grants_entry_permission=False,
    )
    return {
        "inventory": inventory,
        "gate": gate,
        "ledger": ledger,
        "profiles": profiles,
        "replay": replay,
        "overview": overview,
        "bundle": bundle,
    }
