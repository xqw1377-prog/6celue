"""
Regime / environment trace — 可重放、可审计（与「交易=策略回放」合同对齐）。

设计要点
--------
1. **纯函数**：`assess_regime()` 只接受已对齐的数值序列，不做 IO；离线回放用同一输入必得同一输出。
2. **默认不落交易语义**：本模块产出 `conservative_recommended`；仅当 `V5_REGIME_CONSERVATIVE_ENFORCE=1` 时由 `main_v5._handle_open`（及可选 `gate_checks.check_all_gates(state_dir=...)`）拦新开仓。
3. **留痕**：心跳调用 `maybe_emit_regime_trace()` 写 `hermes_audit/regime_live.json`（每轮覆盖，供门禁读）+ 节流的 `regime_trace.jsonl` + `execution_events`（stage=regime）。

数据说明：BTC 不在交易列表时，实盘必须用 `btc_observer` 的 3m 收盘序列。
不得把 `state.json` 里残留的 BTC `price_history`（可能数周不更新）当成活证据。
V8 / `run_strategy_chain` 在 `enable_regime_overlay_enforce` 时使用 **ref 币 parquet + `precompute` 的 close/omega**，与 3m bar 对齐，用于回跑与策略优化对照。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import time
from pathlib import Path
from typing import Any, Sequence

import numpy as np


def _mean(xs: Sequence[float]) -> float:
    if not xs:
        return 0.0
    return float(sum(xs) / len(xs))


def _std(xs: Sequence[float]) -> float:
    if len(xs) < 2:
        return 0.0
    m = _mean(xs)
    v = sum((float(x) - m) ** 2 for x in xs) / (len(xs) - 1)
    return float(math.sqrt(max(0.0, v)))


def _log_ret_ratio(prices: Sequence[float]) -> list[float]:
    out: list[float] = []
    for i in range(1, len(prices)):
        a = float(prices[i - 1])
        b = float(prices[i])
        if a <= 0 or b <= 0:
            continue
        out.append(math.log(b / a))
    return out


def assess_regime(
    *,
    prices: Sequence[float],
    omegas: Sequence[float],
    short_n: int,
    long_n: int,
    vol_ratio_trigger: float,
    omega_disp_trigger: float,
) -> dict[str, Any]:
    """对对齐后的价格 / omega 序列做环境评估（纯函数）。

    conservative_recommended 规则（v1，可解释）：
    - 短窗对数收益波动率 > 长窗波动率 * vol_ratio_trigger → 认为波动抬升 → 建议保守
    - 或短窗 omega 标准差 > 长窗标准差 * omega_disp_trigger → 认为信号环境更「躁」→ 建议保守

    omegas 允许为空（BTC 独立参考源没有策略 omega）：此时 omega 项跳过，
    只按价格波动率判定，并在结果里标注 omega_source=unavailable。
    """
    n = len(prices)
    if n < 8:
        return {
            "contract_version": "regime_trace/1.0",
            "data_insufficient": True,
            "n_points": int(n),
            "conservative_recommended": False,
            "reason_codes": ["INSUFFICIENT_POINTS"],
        }
    p = [float(prices[i]) for i in range(n)]
    omega_available = len(omegas) >= n
    if omega_available:
        o = [float(omegas[i]) for i in range(n)]
    else:
        o = [0.0] * n
    sn = max(4, min(int(short_n), n // 2))
    ln = max(sn + 2, min(int(long_n), n))

    p_s = p[-sn:]
    p_l = p[-ln:]
    o_s = o[-sn:]
    o_l = o[-ln:]

    lr_s = _log_ret_ratio(p_s)
    lr_l = _log_ret_ratio(p_l)
    rv_s = _std(lr_s) if lr_s else 0.0
    rv_l = _std(lr_l) if lr_l else 0.0
    rv_l = max(rv_l, 1e-12)

    ostd_s = _std(o_s)
    ostd_l = _std(o_l)
    ostd_l = max(ostd_l, 1e-12)

    vol_spike = bool(rv_s > rv_l * float(vol_ratio_trigger))
    omega_chop = bool(omega_available and ostd_s > ostd_l * float(omega_disp_trigger))

    reason_codes: list[str] = []
    if vol_spike:
        reason_codes.append("VOL_SHORT_GT_LONG")
    if omega_chop:
        reason_codes.append("OMEGA_DISP_SHORT_GT_LONG")

    conservative = bool(vol_spike or omega_chop)
    if omega_available:
        score = 0.0
        if conservative:
            score = min(100.0, 40.0 + 30.0 * (rv_s / rv_l - 1.0) + 20.0 * (ostd_s / ostd_l - 1.0))
        else:
            score = max(0.0, 30.0 - 10.0 * max(0.0, (rv_s / rv_l) - 1.0))
    else:
        score = 0.0
        if conservative:
            score = min(100.0, 40.0 + 30.0 * (rv_s / rv_l - 1.0))
        else:
            score = max(0.0, 30.0 - 10.0 * max(0.0, (rv_s / rv_l) - 1.0))

    out = {
        "contract_version": "regime_trace/1.0",
        "data_insufficient": False,
        "n_points": int(n),
        "short_n": int(sn),
        "long_n": int(ln),
        "rv_short": round(rv_s, 8),
        "rv_long": round(rv_l, 8),
        "rv_ratio": round(rv_s / rv_l, 6),
        "omega_std_short": round(ostd_s, 6) if omega_available else None,
        "omega_std_long": round(ostd_l, 6) if omega_available else None,
        "omega_std_ratio": round(ostd_s / ostd_l, 6) if omega_available else None,
        "omega_mean_short": round(_mean(o_s), 6) if omega_available else None,
        "omega_mean_long": round(_mean(o_l), 6) if omega_available else None,
        "regime_score": round(float(score), 2),
        "conservative_recommended": conservative,
        "reason_codes": reason_codes,
        "thresholds": {
            "vol_ratio_trigger": float(vol_ratio_trigger),
            "omega_disp_trigger": float(omega_disp_trigger),
        },
    }
    if not omega_available:
        out["omega_source"] = "unavailable"
    return out


class RegimeBarSeriesOverlay:
    """V8 / 离线回跑：在 ref 币对齐的 close、omega（如 `precompute` 输出）上按 bar 时间戳做因果评估。

    仅用 ``timestamp <= ts_ms`` 的前缀调用 `assess_regime`，与 3m K 序列一致；不同于实盘的 `omega_history` 心跳采样。
    """

    __slots__ = (
        "ts_sorted",
        "closes",
        "omegas",
        "short_n",
        "long_n",
        "vol_ratio_trigger",
        "omega_disp_trigger",
        "_q_ts",
        "_cons",
        "_asm",
    )

    def __init__(
        self,
        bar_timestamps_ms: np.ndarray | Sequence[float | int],
        closes: np.ndarray | Sequence[float],
        omegas: np.ndarray | Sequence[float],
        *,
        short_n: int,
        long_n: int,
        vol_ratio_trigger: float,
        omega_disp_trigger: float,
    ) -> None:
        self.ts_sorted = np.asarray(bar_timestamps_ms, dtype=np.int64)
        self.closes = np.asarray(closes, dtype=np.float64)
        om = np.asarray(omegas, dtype=np.float64)
        self.omegas = np.nan_to_num(om, nan=0.0, posinf=0.0, neginf=0.0)
        m = int(min(len(self.ts_sorted), len(self.closes), len(self.omegas)))
        self.ts_sorted = self.ts_sorted[:m]
        self.closes = self.closes[:m]
        self.omegas = self.omegas[:m]
        self.short_n = int(short_n)
        self.long_n = int(long_n)
        self.vol_ratio_trigger = float(vol_ratio_trigger)
        self.omega_disp_trigger = float(omega_disp_trigger)
        self._q_ts: int | None = None
        self._cons = False
        self._asm: dict[str, Any] = {}

    def eval_at(self, ts_ms: int) -> tuple[bool, dict[str, Any]]:
        """返回 (是否建议保守且数据足够, 完整 assessment dict)。"""
        t = int(ts_ms)
        if self._q_ts == t:
            return self._cons, self._asm
        j = int(np.searchsorted(self.ts_sorted, t, side="right")) - 1
        if j < 0:
            self._q_ts = t
            self._cons = False
            self._asm = {"data_insufficient": True, "n_points": 0, "contract_version": "regime_trace/1.0"}
            return self._cons, self._asm
        p = self.closes[: j + 1]
        o = self.omegas[: j + 1]
        asm = assess_regime(
            prices=p,
            omegas=o,
            short_n=self.short_n,
            long_n=self.long_n,
            vol_ratio_trigger=self.vol_ratio_trigger,
            omega_disp_trigger=self.omega_disp_trigger,
        )
        self._cons = bool(asm.get("conservative_recommended")) and not bool(asm.get("data_insufficient"))
        self._asm = asm
        self._q_ts = t
        return self._cons, self._asm


def canonical_inputs_hash(ref_symbol: str, prices: Sequence[float], omegas: Sequence[float], params: dict[str, Any]) -> str:
    blob = {
        "ref": str(ref_symbol).upper(),
        "n": min(len(prices), len(omegas)),
        "tail_prices": [round(float(x), 8) for x in prices[-64:]],
        "tail_omegas": [round(float(x), 6) for x in omegas[-64:]],
        "params": params,
    }
    raw = json.dumps(blob, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def choose_ref_symbol(active_symbols: Sequence[str], env_ref: str) -> str:
    """BTCUSDT is the independent market observer. Never alpha-sort (AAVE) fallback."""
    _ = active_symbols
    _ = env_ref
    return "BTCUSDT"


def _as_epoch_sec(raw: float | int | None) -> float:
    try:
        ts = float(raw or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if ts <= 0:
        return 0.0
    if ts > 1e12:
        return ts / 1000.0
    return ts


def extract_price_omega_series(
    state: Any,
    ref_symbol: str,
) -> tuple[list[float], list[float]]:
    """从 DashboardState 的心跳采样序列取对齐的 price / omega。"""
    prices, omegas, _last = extract_price_omega_series_meta(state, ref_symbol)
    return prices, omegas


def extract_price_omega_series_meta(
    state: Any,
    ref_symbol: str,
) -> tuple[list[float], list[float], float]:
    """Return aligned price/omega series plus last sample epoch seconds."""
    sym = str(ref_symbol).upper().strip()
    oh = list(getattr(state, "omega_history", {}).get(sym, []) or [])
    ph = list(getattr(state, "price_history", {}).get(sym, []) or [])
    n = min(len(oh), len(ph))
    if n <= 0:
        return [], [], 0.0
    last_ts = 0.0
    try:
        last_ts = _as_epoch_sec(ph[-1][0] if ph else 0.0)
    except (TypeError, ValueError, IndexError):
        last_ts = 0.0
    omegas = [float(x[1]) for x in oh[-n:]]
    prices = [float(x[1]) for x in ph[-n:]]
    return prices, omegas, last_ts


def resolve_regime_ref_series(
    *,
    state: Any,
    ref_symbol: str,
    active_symbols: Sequence[str] | None = None,
    now: float | None = None,
    max_age_sec: float | None = None,
    long_n: int | None = None,
) -> tuple[list[float], list[float], str, float]:
    """Pick a live BTC series. Never trust leftover dashboard history when stale.

    BTC is usually observer-only. Persisted ``price_history['BTCUSDT']`` can sit
    unchanged for weeks and still look 'present'. Prefer ``btc_observer`` 3m
    closes unless BTC is a trading agent *and* its heartbeat series is fresh.
    """
    now_ts = float(now if now is not None else time.time())
    params = regime_trace_env_params()
    age_lim = float(max_age_sec if max_age_sec is not None else params.get("series_max_age_sec") or 900.0)
    want_n = int(long_n if long_n is not None else params.get("long_n") or 600)
    traded = str(ref_symbol).upper().strip() in {
        str(s).upper().strip() for s in (active_symbols or []) if str(s).strip()
    }
    hist_p, hist_o, hist_ts = extract_price_omega_series_meta(state, ref_symbol)
    hist_fresh = bool(hist_p) and hist_ts > 0 and (now_ts - hist_ts) <= age_lim
    if traded and hist_fresh:
        return hist_p, hist_o, "state_history", hist_ts

    obs_p: list[float] = []
    obs_ts = 0.0
    try:
        from engine.live import btc_observer as _btc_obs

        obs_p = [float(x) for x in _btc_obs.recent_closes(max(8, want_n * 2)) if float(x) > 0]
        obs_ts = _as_epoch_sec(_btc_obs.last_close_ts_ms())
    except Exception:
        obs_p = []
        obs_ts = 0.0
    obs_fresh = bool(obs_p) and obs_ts > 0 and (now_ts - obs_ts) <= age_lim
    if obs_fresh:
        return obs_p, [], "btc_observer", obs_ts
    if hist_fresh:
        return hist_p, hist_o, "state_history", hist_ts
    if obs_p and obs_ts >= hist_ts:
        return obs_p, [], "btc_observer", obs_ts
    if hist_p:
        return hist_p, hist_o, "state_history", hist_ts
    return [], [], "none", 0.0


def _append_jsonl(path: Any, obj: dict[str, Any]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def write_regime_live_snapshot(state_dir: Path | str, payload: dict[str, Any]) -> None:
    """原子写入 `hermes_audit/regime_live.json`，供实盘门禁与回放对账。"""
    p = Path(state_dir) / "hermes_audit" / "regime_live.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        tmp.replace(p)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def read_regime_live_snapshot(state_dir: Path | str) -> dict[str, Any]:
    p = Path(state_dir) / "hermes_audit" / "regime_live.json"
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return {}


def apply_conservative_hysteresis(
    *,
    raw_recommended: bool,
    rv_ratio: float,
    enter_trigger: float,
    prev_latched: bool,
    exit_delta: float | None = None,
) -> bool:
    """Latch conservative after enter_trigger; release only below enter - exit_delta.

    Does not change the 1.35 enter threshold. Default exit is 1.25.
    """
    try:
        delta = float(os.environ.get("V5_REGIME_VOL_HYSTERESIS", "0.10") or 0.10)
    except (TypeError, ValueError):
        delta = 0.10
    if exit_delta is not None:
        try:
            delta = float(exit_delta)
        except (TypeError, ValueError):
            pass
    exit_trigger = max(0.0, float(enter_trigger) - float(delta))
    if prev_latched:
        if raw_recommended:
            return True
        return float(rv_ratio or 0.0) >= exit_trigger
    return bool(raw_recommended)


def _snapshot_market_unknown(snap: dict[str, Any]) -> bool:
    return bool(snap.get("data_insufficient")) or str(snap.get("market_data") or "").upper() == "UNKNOWN"


def conservative_evidence_from_snapshot(snap: dict[str, Any] | None, *, now: float | None = None) -> Any:
    """Map regime_live.json to PortfolioRegime ConservativeEvidence.

    File rewrite lag (heartbeat stuck on REST) is not market-unknown.
    Missing snapshot, data_insufficient, and a stale BTC series still are.
    """
    from engine.orthogonal.portfolio_regime import ConservativeEvidence

    params = regime_trace_env_params()
    if not isinstance(snap, dict) or not snap:
        return ConservativeEvidence(unknown=True, reason_codes=("snapshot_missing",))
    ts = float(snap.get("ts") or 0.0)
    max_age = float(params.get("live_max_age_sec") or 120.0)
    age_now = float(now if now is not None else time.time())
    write_lag = ts <= 0 or (age_now - ts) > max_age
    if _snapshot_market_unknown(snap):
        return ConservativeEvidence(
            unknown=True,
            reason_codes=tuple(snap.get("reason_codes") or ("data_insufficient",)),
        )
    if ts <= 0:
        return ConservativeEvidence(unknown=True, reason_codes=("snapshot_stale",))
    ref = str(snap.get("ref_symbol") or "").upper().strip()
    if ref and ref != "BTCUSDT":
        return ConservativeEvidence(unknown=False, recommended=False, reason_codes=("non_btc_ref_ignored",))
    assessment = snap.get("assessment") if isinstance(snap.get("assessment"), dict) else {}
    try:
        rv_ratio = float(assessment.get("rv_ratio") or snap.get("rv_ratio") or 0.0)
    except (TypeError, ValueError):
        rv_ratio = 0.0
    rec = bool(snap.get("conservative_latched", snap.get("conservative_recommended", False)))
    codes = tuple(snap.get("reason_codes") or ())
    if write_lag:
        codes = tuple(list(codes) + ["snapshot_write_lag"])
    if "series_last_ts" in snap:
        series_ts = _as_epoch_sec(snap.get("series_last_ts"))
        series_max = float(params.get("series_max_age_sec") or 900.0)
        if series_ts <= 0 or (age_now - series_ts) > series_max:
            return ConservativeEvidence(
                unknown=True,
                rv_ratio=rv_ratio,
                reason_codes=tuple(list(codes) + ["series_stale"]),
            )
    return ConservativeEvidence(recommended=rec, unknown=False, rv_ratio=rv_ratio, reason_codes=codes)


def regime_enforce_should_block(*, state_dir: Path | str) -> tuple[bool, str]:
    """`V5_REGIME_CONSERVATIVE_ENFORCE=1` 时的开仓拦截。

    PortfolioRegime ENFORCE 开启后，CONSERVATIVE 不再作为独立总闸：
    只拦 UNKNOWN（快照缺失 / 数据不足）。心跳写文件滞后不是 UNKNOWN。
    波动扩张由 PortfolioRegime 消费。Portfolio 未启用时保留旧语义：CONSERVATIVE 仍拦一切新开。
    """
    params = regime_trace_env_params()
    if not bool(params.get("enforce")):
        return False, ""
    unknown_block = str(os.environ.get("V5_REGIME_UNKNOWN_BLOCK", "1") or "1").strip().lower()
    unknown_block_on = unknown_block not in {"0", "false", "no", "off"}
    snap = read_regime_live_snapshot(state_dir)
    if not snap:
        return (
            unknown_block_on,
            "RegimeOverlay:UNKNOWN|snapshot_missing" if unknown_block_on else "",
        )
    ts = float(snap.get("ts") or 0.0)
    if _snapshot_market_unknown(snap):
        codes = ",".join(snap.get("reason_codes") or []) or "data_insufficient"
        return (
            unknown_block_on,
            f"RegimeOverlay:UNKNOWN|{codes}" if unknown_block_on else "",
        )
    if ts <= 0:
        return (
            unknown_block_on,
            "RegimeOverlay:UNKNOWN|snapshot_stale" if unknown_block_on else "",
        )
    ref = str(snap.get("ref_symbol") or "").upper().strip()
    # AAVE/alpha-sort vol must not independently veto after PortfolioEngine is chosen.
    if ref and ref != "BTCUSDT":
        return False, ""
    try:
        from engine.orthogonal.constants import portfolio_enforce_enabled

        if portfolio_enforce_enabled():
            return False, ""
    except Exception:
        pass
    if not bool(snap.get("conservative_recommended")):
        return False, ""
    h = str(snap.get("inputs_hash") or "")
    h16 = h[:16] + ("..." if len(h) > 16 else "")
    return True, f"BlockedByRegimeOverlay:CONSERVATIVE|inputs_hash={h16}|ref={snap.get('ref_symbol', '')}"


def maybe_emit_regime_trace(
    *,
    state_writer: Any,
    active_symbols: Sequence[str],
    event_state_mode: str,
    heartbeat_seq: int,
) -> None:
    """心跳侧：评估环境并写 jsonl + execution_events（受环境变量开关与节流控制）。"""
    if not state_writer or not getattr(state_writer, "_state", None):
        return
    en = str(os.environ.get("V5_REGIME_TRACE_ENABLE", "1") or "1").strip().lower()
    if en in {"0", "false", "no", "off"}:
        return

    ref = choose_ref_symbol(active_symbols, "BTCUSDT")
    params = regime_trace_env_params()
    now_ts = time.time()
    prices, omegas, ref_source, series_last_ts = resolve_regime_ref_series(
        state=state_writer._state,
        ref_symbol=ref,
        active_symbols=active_symbols,
        now=now_ts,
        max_age_sec=float(params.get("series_max_age_sec") or 900.0),
        long_n=int(params["long_n"]),
    )
    series_age_ok = (
        series_last_ts > 0
        and (now_ts - series_last_ts) <= float(params.get("series_max_age_sec") or 900.0)
    )
    if not prices or not series_age_ok:
        # BTC unavailable / frozen leftover history -> UNKNOWN, not a latched conservative.
        unknown_codes = ["BTC_REF_UNKNOWN"] if not prices else ["BTC_SERIES_STALE"]
        assessment = {
            "contract_version": "regime_trace/1.0",
            "data_insufficient": True,
            "n_points": int(len(prices or [])),
            "conservative_recommended": False,
            "reason_codes": unknown_codes,
            "market_data": "UNKNOWN",
        }
        in_hash = canonical_inputs_hash(ref, [], [], params)
        assessment["inputs_hash"] = in_hash
        assessment["ref_symbol"] = ref
        assessment["event_state_mode"] = str(event_state_mode or "")
        conservative = False
        interval = int(params["interval_hb"])
        from engine.v5_state_dir import resolve_v5_state_dir
        base_dir = Path(getattr(state_writer, "_dir", None) or resolve_v5_state_dir())
        live_payload = {
            "ts": now_ts,
            "heartbeat_seq": int(heartbeat_seq),
            "ref_symbol": ref,
            "ref_source": ref_source or "none",
            "series_last_ts": float(series_last_ts or 0.0),
            "inputs_hash": in_hash,
            "conservative_recommended": False,
            "data_insufficient": True,
            "market_data": "UNKNOWN",
            "regime_score": None,
            "reason_codes": unknown_codes,
            "assessment": assessment,
            "params": {
                "short_n": int(params["short_n"]),
                "long_n": int(params["long_n"]),
                "vol_ratio_trigger": float(params["vol_ratio_trigger"]),
                "omega_disp_trigger": float(params["omega_disp_trigger"]),
            },
        }
        try:
            write_regime_live_snapshot(base_dir, live_payload)
        except Exception:
            pass
        return
    assessment = assess_regime(
        prices=prices,
        omegas=omegas,
        short_n=int(params["short_n"]),
        long_n=int(params["long_n"]),
        vol_ratio_trigger=float(params["vol_ratio_trigger"]),
        omega_disp_trigger=float(params["omega_disp_trigger"]),
    )
    in_hash = canonical_inputs_hash(ref, prices, omegas, params)
    assessment = dict(assessment)
    assessment["inputs_hash"] = in_hash
    assessment["ref_symbol"] = ref
    assessment["event_state_mode"] = str(event_state_mode or "")

    from engine.v5_state_dir import resolve_v5_state_dir

    base_dir = Path(getattr(state_writer, "_dir", None) or resolve_v5_state_dir())
    conservative_raw = bool(assessment.get("conservative_recommended"))
    try:
        prev_live = read_regime_live_snapshot(base_dir)
    except Exception:
        prev_live = {}
    prev_latched = bool((prev_live or {}).get("conservative_latched", (prev_live or {}).get("conservative_recommended", False)))
    try:
        rv_ratio = float((assessment or {}).get("rv_ratio") or 0.0)
    except (TypeError, ValueError):
        rv_ratio = 0.0
    conservative = apply_conservative_hysteresis(
        raw_recommended=conservative_raw,
        rv_ratio=rv_ratio,
        enter_trigger=float(params["vol_ratio_trigger"]),
        prev_latched=prev_latched,
    )
    if conservative and not conservative_raw:
        codes = list(assessment.get("reason_codes") or [])
        if "VOL_HYSTERESIS_LATCH" not in codes:
            codes.append("VOL_HYSTERESIS_LATCH")
        assessment["reason_codes"] = codes
    assessment["conservative_recommended"] = conservative
    interval = int(params["interval_hb"])
    live_payload: dict[str, Any] = {
        "ts": now_ts,
        "heartbeat_seq": int(heartbeat_seq),
        "ref_symbol": ref,
        "ref_source": ref_source,
        "series_last_ts": float(series_last_ts or 0.0),
        "inputs_hash": in_hash,
        "conservative_recommended": conservative,
        "conservative_latched": conservative,
        "data_insufficient": bool(assessment.get("data_insufficient")),
        "regime_score": assessment.get("regime_score"),
        "reason_codes": list(assessment.get("reason_codes") or []),
        "assessment": assessment,
        "params": {
            "short_n": int(params["short_n"]),
            "long_n": int(params["long_n"]),
            "vol_ratio_trigger": float(params["vol_ratio_trigger"]),
            "omega_disp_trigger": float(params["omega_disp_trigger"]),
        },
    }
    try:
        write_regime_live_snapshot(base_dir, live_payload)
    except Exception:
        pass

    prev = getattr(maybe_emit_regime_trace, "_prev", None)
    changed = prev is None or prev[0] != conservative or prev[1] != in_hash
    periodic = interval > 0 and (int(heartbeat_seq) % interval == 0)
    if not changed and not periodic:
        maybe_emit_regime_trace._prev = (conservative, in_hash)
        return

    row = {
        "ts": now_ts,
        "heartbeat_seq": int(heartbeat_seq),
        "ref_symbol": ref,
        "inputs_hash": in_hash,
        "assessment": assessment,
        "conservative_flip": bool(prev is not None and prev[0] != conservative),
    }
    path = base_dir / "hermes_audit" / "regime_trace.jsonl"
    _append_jsonl(path, row)

    flip = bool(prev is not None and prev[0] != conservative)
    ev_payload = {
        "regime": assessment,
        "jsonl": str(path).replace("\\", "/"),
        "conservative_flip": flip,
        "regime_live": str((base_dir / "hermes_audit" / "regime_live.json")).replace("\\", "/"),
    }
    try:
        state_writer.record_execution_event(
            {
                "ts": now_ts,
                "stage": "regime",
                "event": "REGIME_SNAPSHOT",
                "symbol": ref,
                "side": "CONSERVATIVE" if conservative else "NORMAL",
                "reason": (
                    f"inputs_hash={in_hash} conservative={int(conservative)} flip={int(flip)} "
                    f"codes={','.join(assessment.get('reason_codes') or [])}"
                )[:4000],
                "payload": ev_payload,
            }
        )
    except Exception:
        pass

    maybe_emit_regime_trace._prev = (conservative, in_hash)


def regime_trace_env_params() -> dict[str, Any]:
    def _i(name: str, default: int) -> int:
        try:
            return int(float(str(os.environ.get(name, str(default)) or str(default)).strip()))
        except (TypeError, ValueError):
            return int(default)

    def _f(name: str, default: float) -> float:
        try:
            return float(str(os.environ.get(name, str(default)) or str(default)).strip())
        except (TypeError, ValueError):
            return float(default)

    return {
        "short_n": max(4, _i("V5_REGIME_SHORT_N", 120)),
        "long_n": max(32, _i("V5_REGIME_LONG_N", 600)),
        "vol_ratio_trigger": max(1.0, _f("V5_REGIME_VOL_RATIO_TRIGGER", 1.35)),
        "omega_disp_trigger": max(1.0, _f("V5_REGIME_OMEGA_DISP_TRIGGER", 1.45)),
        "interval_hb": max(1, _i("V5_REGIME_TRACE_INTERVAL_HEARTBEATS", 36)),
        "enforce": str(os.environ.get("V5_REGIME_CONSERVATIVE_ENFORCE", "0") or "0").strip().lower()
        in {"1", "true", "yes", "y", "on"},
        "live_max_age_sec": max(15.0, _f("V5_REGIME_LIVE_MAX_AGE_SEC", 120.0)),
        "series_max_age_sec": max(60.0, _f("V5_REGIME_SERIES_MAX_AGE_SEC", 900.0)),
    }
