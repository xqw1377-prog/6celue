from __future__ import annotations

import base64
import json
import mimetypes
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from statistics import mean
from typing import Any


@dataclass
class AuditInput:
    catalog: dict[str, Any]
    per_coin_results: dict[str, Any]
    market_context: dict[str, Any]


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
        if x != x:
            return default
        return x
    except Exception:
        return default


def _safe_int(v: Any, default: int = 0) -> int:
    try:
        return int(v)
    except Exception:
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _read_dotenv_value(key: str, dotenv_path: Path) -> str:
    if not dotenv_path.exists():
        return ""
    try:
        text = dotenv_path.read_text(encoding="utf-8")
    except Exception:
        return ""
    if text.startswith("\ufeff"):
        text = text.lstrip("\ufeff")
    target = str(key).strip()
    target_l = target.lower()
    for raw in text.splitlines():
        line = raw.strip()
        if (not line) or line.startswith("#") or ("=" not in line):
            continue
        k, v = line.split("=", 1)
        ks = k.strip()
        if ks != target and ks.lower() != target_l:
            continue
        val = v.strip().strip('"').strip("'")
        return val
    return ""


def _dotenv_candidates() -> list[Path]:
    """Hermes 可能在不同 cwd 下由 Streamlit 启动，多路径兜底读取 .env。"""
    engine_dir = Path(__file__).resolve().parent
    root = engine_dir.parent
    out: list[Path] = []
    for p in (root / ".env", Path.cwd() / ".env", root.parent / ".env"):
        if p not in out:
            out.append(p)
    return out


def _resolve_deepseek_api_key() -> str:
    names = ("DEEPSEEK_API_KEY", "deepseek_API_KEY", "DeepSeek_API_KEY")
    for name in names:
        v = str(os.getenv(name) or "").strip()
        if v:
            return v
    for dotenv_path in _dotenv_candidates():
        for name in names:
            v = _read_dotenv_value(name, dotenv_path).strip()
            if v:
                return v
    return ""


def v8_deepseek_dispatch_model(task_type: str | None) -> str:
    """按任务类型选择首选 DeepSeek 模型（与 hermes_chat_completion 分流一致）。"""
    if (task_type or "").strip().upper() == "DEEP_AUDIT":
        return "deepseek-v4-pro"
    return "deepseek-v4-flash"


def _deepseek_model_sequence(requested: str) -> list[str]:
    """首选模型失败后依次尝试稳定版与 chat。"""
    fallbacks = ["deepseek-v4", "deepseek-v4-preview", "deepseek-chat"]
    out: list[str] = []
    r = str(requested or "").strip()
    if r:
        out.append(r)
    for m in fallbacks:
        if m not in out:
            out.append(m)
    return out


def _ensure_proxy_from_dotenv() -> None:
    """若进程未继承代理，则从 .env 补齐（与终端行为一致）。"""
    for pk in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
        if (os.getenv(pk) or "").strip():
            continue
        for path in _dotenv_candidates():
            v = _read_dotenv_value(pk, path) or _read_dotenv_value(pk.upper(), path)
            if v.strip():
                os.environ[pk] = v.strip()
                break


def _hermes_apply_xibao_hint(result: dict[str, Any]) -> dict[str, Any]:
    """失败时注入中文诊断提示；成功原样返回。保留 error_code 便于排查。"""
    if result.get("ok"):
        return result
    out = dict(result)
    raw_err = str(out.get("error") or "")
    detail = str(out.get("http_detail") or "")
    blob = f"{raw_err}\n{detail}"

    if raw_err == "missing_deepseek_api_key":
        hint = "【曦宝诊断】未找到 DeepSeek Key。请在 `.env` 配置 `DEEPSEEK_API_KEY`（或启动前注入环境变量）。"
    elif raw_err == "deepseek_all_models_failed":
        hint = "【曦宝诊断】DeepSeek 全部候选模型均不可用。请检查网络、代理、余额与模型名称是否在官方支持列表内。"
    elif "http_402" in raw_err or '"code":402' in detail or '"code": 402' in detail:
        hint = "【曦宝诊断】余额或配额不足（402）。请检查 DeepSeek 控制台余额与套餐。"
    elif "http_403" in raw_err or "403" in blob or "Terms Of Service" in detail or "TOS" in detail.upper():
        hint = "【曦宝诊断】请求被拒绝（403）。常见原因：内容安全/策略限制、或 Key 权限不足；请检查 DeepSeek 控制台策略与 Key 范围。"
    elif "http_404" in raw_err or "404" in blob or "No endpoints" in detail or "No allowed providers" in detail:
        hint = (
            "【曦宝诊断】模型不可用（404）。请确认 DeepSeek 官方文档中的 `model` 字段拼写；"
            "分流：`DEEP_AUDIT`→`deepseek-v4-pro`，否则→`deepseek-v4-flash`，"
            "之后依次 `deepseek-v4` → `deepseek-v4-preview` → `deepseek-chat`。"
        )
    elif "http_401" in raw_err or '"code":401' in detail:
        hint = "【曦宝诊断】鉴权失败（401）。请检查 API Key 是否有效、是否复制完整。"
    elif "http_429" in raw_err or '"code":429' in detail or "rate" in detail.lower():
        hint = "【曦宝诊断】触发限流（429）。请稍后再试或降低并发。"
    elif raw_err.startswith("url_error") or "Timeout" in blob or "timed out" in blob.lower():
        hint = "【曦宝诊断】网络/超时或 TLS 失败。请检查 `.env` 中 `HTTP_PROXY`/`HTTPS_PROXY`、本机网络与超时时间。"
    else:
        hint = f"【曦宝诊断】未知错误：{raw_err}"

    out["error_code"] = raw_err
    out["error"] = hint
    return out


def load_inputs(catalog_path: str | Path, per_coin_path: str | Path, market_ctx_path: str | Path) -> AuditInput:
    catalog = json.loads(Path(catalog_path).read_text(encoding="utf-8"))
    per_coin_results = json.loads(Path(per_coin_path).read_text(encoding="utf-8"))
    market_context = json.loads(Path(market_ctx_path).read_text(encoding="utf-8"))
    return AuditInput(catalog=catalog, per_coin_results=per_coin_results, market_context=market_context)


def _extract_trade_rows(per_coin_results: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for key in ("profit_trades", "loss_trades"):
        arr = per_coin_results.get(key) or []
        if isinstance(arr, list):
            rows.extend([x for x in arr if isinstance(x, dict)])
    return rows


def build_audit_context(data: AuditInput) -> dict[str, Any]:
    results = data.per_coin_results
    summary = results.get("summary") or {}
    rows = _extract_trade_rows(results)

    slippage_bps: list[float] = []
    fill_delay_ms: list[int] = []
    for r in rows:
        req = _safe_float(r.get("entry_price_requested"), 0.0)
        fill = _safe_float(r.get("entry_price"), 0.0)
        if req > 0 and fill > 0:
            slippage_bps.append((fill - req) / req * 10000.0)
        ts_signal = _safe_int(r.get("signal_ts_ms"), 0)
        ts_fill = _safe_int(r.get("fill_ts_ms"), 0)
        if ts_signal > 0 and ts_fill >= ts_signal:
            fill_delay_ms.append(ts_fill - ts_signal)

    loss_count = _safe_int(summary.get("eth_loss_close_count"), 0)
    profit_count = _safe_int(summary.get("eth_profit_close_count"), 0)
    total = loss_count + profit_count
    wr = (profit_count / total) if total > 0 else 0.0
    pnl_profit = _safe_float(summary.get("eth_profit_realized_pnl_usd"), 0.0)
    pnl_loss = abs(_safe_float(summary.get("eth_loss_realized_pnl_usd"), 0.0))
    pf = (pnl_profit / pnl_loss) if pnl_loss > 0 else 0.0

    gate_pen = results.get("gate_penetration") or {}
    gate_rejects = gate_pen.get("reject_by_gate") or gate_pen.get("rejected_by_gate") or {}
    if not isinstance(gate_rejects, dict):
        gate_rejects = {}
    top_gate_rejects = sorted(
        [{"gate": str(k), "count": _safe_int(v, 0)} for k, v in gate_rejects.items()],
        key=lambda x: x["count"],
        reverse=True,
    )[:5]

    return {
        "scope": results.get("scope") or {},
        "wr": wr,
        "pf": pf,
        "trade_counts": {"profit": profit_count, "loss": loss_count, "total": total},
        "slippage_bps_avg": mean(slippage_bps) if slippage_bps else 0.0,
        "fill_delay_ms_avg": mean(fill_delay_ms) if fill_delay_ms else 0.0,
        "top_gate_rejects": top_gate_rejects,
        "market_context": data.market_context,
        "catalog_slots": ((data.catalog.get("floating") or {}).get("slot_ranges") or {}),
    }


def run_diagnosis(context: dict[str, Any]) -> dict[str, Any]:
    wr = _safe_float(context.get("wr"), 0.0)
    pf = _safe_float(context.get("pf"), 0.0)
    slip = abs(_safe_float(context.get("slippage_bps_avg"), 0.0))
    delay = _safe_float(context.get("fill_delay_ms_avg"), 0.0)
    btc_vol = _safe_float(((context.get("market_context") or {}).get("btc_24h") or {}).get("volatility_pct"), 0.0)

    env_score = 0.0
    if slip > 8:
        env_score += 0.35
    if delay > 180000:
        env_score += 0.25
    if btc_vol > 3.0:
        env_score += 0.2
    if wr < 0.5 and pf < 1.2:
        env_score += 0.2
    env_score = min(1.0, env_score)
    param_score = max(0.0, 1.0 - env_score)

    risks: list[str] = []
    if wr < 0.5:
        risks.append("win_rate_below_50pct")
    if pf < 1.2:
        risks.append("profit_factor_weak")
    if slip > 8:
        risks.append("slippage_spike")
    if delay > 180000:
        risks.append("fill_delay_high")

    return {
        "root_cause_split": {"environment_drift": round(env_score, 3), "param_failure": round(param_score, 3)},
        "top_risks": risks,
    }


def propose_patch(context: dict[str, Any], diagnosis: dict[str, Any]) -> dict[str, Any]:
    slots = context.get("catalog_slots") or {}
    edge_spec = slots.get("signal.edge_threshold") or {}
    vol_spec = slots.get("signal.volume_ratio_max") or {}
    edge_min = _safe_float(edge_spec.get("min"), 0.001)
    edge_max = _safe_float(edge_spec.get("max"), 0.02)
    vol_min = _safe_float(vol_spec.get("min"), 0.05)
    vol_max = _safe_float(vol_spec.get("max"), 1.0)

    # Conservative recommendation: tighten noisy entries slightly.
    edge_rec = min(edge_max, max(edge_min, edge_min + (edge_max - edge_min) * 0.55))
    vol_rec = min(vol_max, max(vol_min, vol_min + (vol_max - vol_min) * 0.4))

    return {
        "target": "ETHUSDT",
        "changes": {
            "signal.edge_threshold": round(edge_rec, 6),
            "signal.volume_ratio_max": round(vol_rec, 6),
        },
        "reason": diagnosis.get("top_risks") or ["general_quality_filtering"],
        "expected_metric_change": {"wr": "up_or_flat", "pf": "up_or_flat", "trade_count": "down"},
    }


def decide_promote(shadow_result: dict[str, Any]) -> dict[str, Any]:
    wr = _safe_float(shadow_result.get("wr_pct"), 0.0)
    odds = _safe_float(shadow_result.get("odds"), 0.0)
    cl_ok = bool(shadow_result.get("cl_not_worse", False))
    dd_ok = bool(shadow_result.get("dd_not_worse", False))
    passed = (wr > 60.0) and (odds > 2.0) and cl_ok and dd_ok
    return {
        "pass": passed,
        "checks": {"wr_gt_60": wr > 60.0, "odds_gt_2": odds > 2.0, "cl_not_worse": cl_ok, "dd_not_worse": dd_ok},
        "action": "keep_candidate" if passed else "reject",
    }


def hermes_system_prompt_v1() -> str:
    return (
        "你是 V8 策略审计专家。目标是修正胜率低于50%的币种。\n"
        "任务1（诊断）：区分环境漂移与参数失效。\n"
        "任务2（寻优）：只在Catalog范围内推荐参数。\n"
        "硬约束：参数必须先通过V8影子回放，并满足 WR>60%、赔率>2、CL/DD不劣化。"
    )


def generate_daily_audit(
    *,
    catalog_path: str | Path,
    per_coin_path: str | Path,
    market_ctx_path: str | Path,
    out_path: str | Path,
) -> dict[str, Any]:
    data = load_inputs(catalog_path, per_coin_path, market_ctx_path)
    context = build_audit_context(data)
    diagnosis = run_diagnosis(context)
    patch = propose_patch(context, diagnosis)
    payload = {
        "generated_at_utc": __import__("datetime").datetime.utcnow().isoformat() + "Z",
        "context": context,
        "diagnosis": diagnosis,
        "patch_proposal": patch,
        "system_prompt_v1": hermes_system_prompt_v1(),
        "note": "Audit-only mode. No production mutation.",
    }
    _write_json(Path(out_path), payload)
    return payload


def hermes_chat_completion(
    *,
    user_prompt: str,
    system_prompt: str | None = None,
    model: str = "",
    task_type: str | None = None,
    api_key: str | None = None,
    timeout_sec: int = 120,
) -> dict[str, Any]:
    """Hermes LLM：DeepSeek 官方 OpenAI 兼容接口。

    模型分流：task_type 为 DEEP_AUDIT 时首选 deepseek-v4-pro，否则首选 deepseek-v4-flash。
    若 model 非空则覆盖上述分流，再按 _deepseek_model_sequence 回退。
    """
    _ensure_proxy_from_dotenv()
    explicit = str(model or "").strip()
    model0 = explicit if explicit else v8_deepseek_dispatch_model(task_type)

    messages: list[dict[str, str]] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": user_prompt})

    key = str(api_key or _resolve_deepseek_api_key() or "").strip()
    if not key:
        return _hermes_apply_xibao_hint({"ok": False, "error": "missing_deepseek_api_key", "content": ""})

    referer = (os.getenv("HERMES_DEEPSEEK_HTTP_REFERER") or "").strip()
    if not referer:
        for path in _dotenv_candidates():
            referer = _read_dotenv_value("HERMES_DEEPSEEK_HTTP_REFERER", path).strip()
            if referer:
                break
    if not referer:
        referer = "http://localhost:5173"
    title = (os.getenv("HERMES_DEEPSEEK_X_TITLE") or "").strip() or "V8_DeepSeek_Upgrade"

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {key}",
        "HTTP-Referer": referer,
        "X-Title": title,
    }

    last_err: dict[str, Any] = {"ok": False, "error": "unknown_error", "content": ""}
    for mm in _deepseek_model_sequence(model0):
        payload = {"model": mm, "messages": messages}
        req = urllib.request.Request(
            url="https://api.deepseek.com/v1/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                data = json.loads(body)
            try:
                content = str((((data.get("choices") or [])[0] or {}).get("message") or {}).get("content") or "")
            except Exception:
                content = ""
            return {"ok": True, "error": "", "content": content, "raw": data, "model_used": mm, "backend": "deepseek"}
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", errors="replace")
            except Exception:
                detail = ""
            last_err = {"ok": False, "error": f"http_{e.code}", "content": "", "http_detail": detail, "model_used": mm}
            continue
        except urllib.error.URLError as e:
            reason = getattr(e, "reason", e)
            last_err = {"ok": False, "error": f"url_error:{reason!s}", "content": "", "http_detail": "", "model_used": mm}
            continue
        except Exception as e:
            last_err = {"ok": False, "error": str(e), "content": "", "model_used": mm}
            continue

    return _hermes_apply_xibao_hint(
        {**last_err, "error": "deepseek_all_models_failed", "http_detail": last_err.get("http_detail", "")}
    )


def _encode_image_data_url(path: str | Path) -> str:
    p = Path(path)
    b = p.read_bytes()
    mt, _ = mimetypes.guess_type(str(p))
    mime = str(mt or "image/png")
    payload = base64.b64encode(b).decode("ascii")
    return f"data:{mime};base64,{payload}"


def hermes_chat_completion_multimodal(
    *,
    user_prompt: str,
    image_paths: list[str | Path],
    system_prompt: str | None = None,
    model: str = "",
    task_type: str | None = None,
    api_key: str | None = None,
    timeout_sec: int = 120,
) -> dict[str, Any]:
    _ensure_proxy_from_dotenv()
    explicit = str(model or "").strip()
    model0 = explicit if explicit else v8_deepseek_dispatch_model(task_type)

    user_content: list[dict[str, Any]] = [{"type": "text", "text": str(user_prompt or "")}]
    for ip in image_paths or []:
        try:
            url = _encode_image_data_url(ip)
        except Exception:
            continue
        user_content.append({"type": "image_url", "image_url": {"url": url}})

    messages: list[dict[str, Any]] = []
    if system_prompt:
        messages.append({"role": "system", "content": str(system_prompt)})
    messages.append({"role": "user", "content": user_content})

    key = str(api_key or _resolve_deepseek_api_key() or "").strip()
    if not key:
        return _hermes_apply_xibao_hint({"ok": False, "error": "missing_deepseek_api_key", "content": ""})

    referer = (os.getenv("HERMES_DEEPSEEK_HTTP_REFERER") or "").strip()
    if not referer:
        for path in _dotenv_candidates():
            referer = _read_dotenv_value("HERMES_DEEPSEEK_HTTP_REFERER", path).strip()
            if referer:
                break
    if not referer:
        referer = "http://localhost:5173"
    title = (os.getenv("HERMES_DEEPSEEK_X_TITLE") or "").strip() or "V8_DeepSeek_Upgrade"

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {key}",
        "HTTP-Referer": referer,
        "X-Title": title,
    }

    last_err: dict[str, Any] = {"ok": False, "error": "unknown_error", "content": ""}
    for mm in _deepseek_model_sequence(model0):
        payload = {"model": mm, "messages": messages}
        req = urllib.request.Request(
            url="https://api.deepseek.com/v1/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                data = json.loads(body)
            try:
                content = str((((data.get("choices") or [])[0] or {}).get("message") or {}).get("content") or "")
            except Exception:
                content = ""
            return {"ok": True, "error": "", "content": content, "raw": data, "model_used": mm, "backend": "deepseek"}
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", errors="replace")
            except Exception:
                detail = ""
            last_err = {"ok": False, "error": f"http_{e.code}", "content": "", "http_detail": detail, "model_used": mm}
            if int(e.code) in {400, 404}:
                break
            continue
        except urllib.error.URLError as e:
            reason = getattr(e, "reason", e)
            last_err = {"ok": False, "error": f"url_error:{reason!s}", "content": "", "http_detail": "", "model_used": mm}
            continue
        except Exception as e:
            last_err = {"ok": False, "error": str(e), "content": "", "model_used": mm}
            continue

    text_fallback = hermes_chat_completion(
        user_prompt=user_prompt,
        system_prompt=system_prompt,
        model=model0,
        task_type=task_type,
        api_key=api_key,
        timeout_sec=timeout_sec,
    )
    if not text_fallback.get("ok"):
        return _hermes_apply_xibao_hint({**last_err, "error": "deepseek_all_models_failed", "http_detail": last_err.get("http_detail", "")})
    return {**text_fallback, "multimodal_fallback": True}

