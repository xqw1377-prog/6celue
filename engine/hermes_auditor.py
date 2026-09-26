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


def _resolve_anthropic_api_key() -> str:
    names = ("ANTHROPIC_API_KEY", "anthropic_api_key", "Anthropic_API_Key")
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


def _resolve_bai_api_key() -> str:
    names = ("BAI_API_KEY", "bai_api_key", "BAIAPIKEY")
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


def _resolve_bai_base_url() -> str:
    names = ("BAI_BASE_URL", "bai_base_url")
    for name in names:
        v = str(os.getenv(name) or "").strip()
        if v:
            return v
    for dotenv_path in _dotenv_candidates():
        for name in names:
            v = _read_dotenv_value(name, dotenv_path).strip()
            if v:
                return v
    return "https://api.b.ai/v1"


def _resolve_deepseek_api_key() -> str:
    names = ("DEEPSEEK_API_KEY", "deepseek_api_key")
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


def _resolve_deepseek_base_url() -> str:
    names = ("DEEPSEEK_BASE_URL", "deepseek_base_url")
    for name in names:
        v = str(os.getenv(name) or "").strip()
        if v:
            raw = v
            break
    else:
        raw = ""
    for dotenv_path in _dotenv_candidates():
        for name in names:
            v = _read_dotenv_value(name, dotenv_path).strip()
            if v:
                raw = v
                break
        if raw:
            break
    if not raw:
        raw = "https://api.deepseek.com/v1"
    b = str(raw).strip().rstrip("/")
    if b.endswith("api.deepseek.com") and (not b.endswith("/v1")):
        b = b + "/v1"
    return b


def _resolve_openai_compat_api_key(explicit: str | None = None) -> str:
    k0 = str(explicit or "").strip()
    if k0:
        return k0
    dk = _resolve_deepseek_api_key()
    if dk:
        return dk
    return _resolve_bai_api_key()


def _resolve_openai_compat_base_url() -> str:
    if _resolve_deepseek_api_key():
        return _resolve_deepseek_base_url()
    return _resolve_bai_base_url()


def _resolve_hermes_model(task_type: str | None, explicit: str | None = None) -> str:
    e = str(explicit or "").strip()
    if e:
        return e
    for k in ("HERMES_LLM_MODEL", "V5_HERMES_LLM_MODEL", "HERMES_MODEL"):
        v = str(os.getenv(k) or "").strip()
        if v:
            return v
    _ = task_type
    return "deepseek-v4-pro"


def _model_sequence(requested: str) -> list[str]:
    out: list[str] = []
    r = str(requested or "").strip()
    if r:
        out.append(r)
    fallback = str(os.getenv("HERMES_LLM_FALLBACK") or "").strip()
    is_deepseek = bool(_resolve_deepseek_api_key())
    if not fallback:
        fallback = "deepseek-v4-flash" if is_deepseek else "claude-sonnet-4.6"
    if is_deepseek and "claude" in fallback.lower():
        fallback = ""
    if fallback and fallback not in out:
        out.append(fallback)
    return out


def _join_url(base: str, path: str) -> str:
    b = str(base or "").strip()
    p = str(path or "").strip()
    if not b:
        return p
    if b.endswith("/") and p.startswith("/"):
        return b[:-1] + p
    if (not b.endswith("/")) and (not p.startswith("/")):
        return b + "/" + p
    return b + p


def v8_claude_dispatch_model(task_type: str | None) -> str:
    return _resolve_hermes_model(task_type, explicit=None)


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

    if raw_err == "missing_bai_api_key":
        hint = "【曦宝诊断】未找到 Key。请配置 `BAI_API_KEY`（建议通过系统配置入口/安全存储注入，或启动前注入环境变量）。"
    elif raw_err == "missing_anthropic_api_key":
        hint = "【曦宝诊断】未找到 Claude Key。请配置 `ANTHROPIC_API_KEY`（建议通过系统配置入口/安全存储注入，或启动前注入环境变量）。"
    elif raw_err in {"bai_all_models_failed", "openai_compat_all_models_failed", "anthropic_all_models_failed"}:
        hint = "【曦宝诊断】大模型全部候选模型均不可用。请检查网络、代理、余额与模型名称是否可用。"
    elif "http_402" in raw_err or '"code":402' in detail or '"code": 402' in detail:
        hint = "【曦宝诊断】余额或配额不足（402）。请检查控制台余额与套餐。"
    elif "http_403" in raw_err or "403" in blob or "Terms Of Service" in detail or "TOS" in detail.upper():
        hint = "【曦宝诊断】请求被拒绝（403）。常见原因：内容安全/策略限制、或 Key 权限不足；请检查控制台策略与 Key 范围。"
    elif "http_404" in raw_err or "404" in blob or "No endpoints" in detail or "No allowed providers" in detail:
        hint = "【曦宝诊断】模型不可用（404）。请确认 `model` 字段拼写与账号权限。"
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


def _build_messages(
    user_prompt: str,
    system_prompt: str | None = None,
    image_paths: list[str | Path] | None = None,
    *,
    for_anthropic: bool = False,
) -> tuple[list[dict[str, Any]], str | None]:
    """构建 messages 列表，支持可选的图片路径。

    Returns:
        (messages, system_text): OpenAI 格式 messages 列表 + 分离的 system prompt（Anthropic 用）。
    """
    messages: list[dict[str, Any]] = []
    system_text: str | None = str(system_prompt) if system_prompt else None

    if image_paths:
        user_content: list[dict[str, Any]] = [{"type": "text", "text": str(user_prompt or "")}]
        for ip in image_paths:
            try:
                p = Path(ip)
                b = p.read_bytes()
                mt, _ = mimetypes.guess_type(str(p))
                mime = str(mt or "image/png")
                payload = base64.b64encode(b).decode("ascii")
                if for_anthropic:
                    user_content.append({"type": "image", "source": {"type": "base64", "media_type": mime, "data": payload}})
                else:
                    user_content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{payload}"}})
            except Exception:
                continue
        if not for_anthropic and system_text:
            messages.append({"role": "system", "content": system_text})
        messages.append({"role": "user", "content": user_content})
    else:
        if not for_anthropic and system_text:
            messages.append({"role": "system", "content": system_text})
        messages.append({"role": "user", "content": str(user_prompt or "")})

    return messages, system_text


def _call_openai_compat(
    messages: list[dict[str, Any]],
    model0: str,
    base_url: str,
    headers: dict[str, str],
    timeout_sec: int,
) -> dict[str, Any]:
    """调用 OpenAI 兼容接口，含多模型回退。"""
    last_err: dict[str, Any] = {"ok": False, "error": "unknown_error", "content": ""}
    for mm in _model_sequence(model0):
        payload = {"model": mm, "messages": messages}
        req = urllib.request.Request(
            url=_join_url(base_url, "/chat/completions"),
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
            return {"ok": True, "error": "", "content": content, "raw": data, "model_used": mm, "backend": "openai_compat"}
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
    return _hermes_apply_xibao_hint({**last_err, "error": "openai_compat_all_models_failed", "http_detail": last_err.get("http_detail", "")})


def _call_anthropic(
    messages: list[dict[str, Any]],
    system_text: str | None,
    model0: str,
    headers: dict[str, str],
    timeout_sec: int,
) -> dict[str, Any]:
    """调用 Anthropic API，含多模型回退。"""
    last_err: dict[str, Any] = {"ok": False, "error": "unknown_error", "content": ""}
    for mm in _model_sequence(model0):
        payload2: dict[str, Any] = {
            "model": mm,
            "max_tokens": 1200,
            "messages": messages,
        }
        if system_text:
            payload2["system"] = system_text
        req2 = urllib.request.Request(
            url="https://api.anthropic.com/v1/messages",
            data=json.dumps(payload2, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req2, timeout=timeout_sec) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                data = json.loads(body)
            try:
                parts = data.get("content") or []
                if isinstance(parts, list):
                    content = "".join([str(p.get("text") or "") for p in parts if isinstance(p, dict)])
                else:
                    content = ""
            except Exception:
                content = ""
            return {"ok": True, "error": "", "content": content, "raw": data, "model_used": mm, "backend": "anthropic"}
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
    return _hermes_apply_xibao_hint({**last_err, "error": "anthropic_all_models_failed", "http_detail": last_err.get("http_detail", "")})


def hermes_chat_completion(
    *,
    user_prompt: str,
    system_prompt: str | None = None,
    model: str = "",
    task_type: str | None = None,
    api_key: str | None = None,
    timeout_sec: int = 120,
    image_paths: list[str | Path] | None = None,
) -> dict[str, Any]:
    """Hermes LLM：默认走 BAI（OpenAI 兼容接口，模型 claude-sonnet-4.6），若未配置则回退 Anthropic。

    支持可选的 image_paths 参数用于多模态调用。
    """
    _ensure_proxy_from_dotenv()
    model0 = _resolve_hermes_model(task_type, explicit=str(model or ""))

    key_oa = _resolve_openai_compat_api_key(api_key)
    base_url = _resolve_openai_compat_base_url()
    if key_oa:
        messages, _ = _build_messages(user_prompt, system_prompt, image_paths, for_anthropic=False)
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {key_oa}"}
        return _call_openai_compat(messages, model0, base_url, headers, timeout_sec)

    key_anthropic = str(_resolve_anthropic_api_key() or "").strip()
    if not key_anthropic:
        return _hermes_apply_xibao_hint({"ok": False, "error": "missing_bai_api_key", "content": ""})

    messages, system_text = _build_messages(user_prompt, system_prompt, image_paths, for_anthropic=True)
    headers = {"Content-Type": "application/json", "x-api-key": key_anthropic, "anthropic-version": "2023-06-01"}
    return _call_anthropic(messages, system_text, model0, headers, timeout_sec)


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
    """多模态 LLM 调用，委托给 hermes_chat_completion 的 image_paths 参数。"""
    result = hermes_chat_completion(
        user_prompt=user_prompt,
        system_prompt=system_prompt,
        model=model,
        task_type=task_type,
        api_key=api_key,
        timeout_sec=timeout_sec,
        image_paths=image_paths,
    )
    if not result.get("ok") and result.get("backend") == "anthropic":
        # Anthropic 多模态失败时回退纯文本
        text_fallback = hermes_chat_completion(
            user_prompt=user_prompt,
            system_prompt=system_prompt,
            model=model,
            task_type=task_type,
            api_key=api_key,
            timeout_sec=timeout_sec,
        )
        if text_fallback.get("ok"):
            return {**text_fallback, "multimodal_fallback": True}
    return result

