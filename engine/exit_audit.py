"""
V5 Exit Audit Engine — 退出审计引擎
======================================
从 APT OS 借鉴: 记录每次退出的完整上下文, 提供分析能力。

核心功能:
1. 记录每笔退出的完整链路 (信号特征+出场原因+盈亏)
2. 按退出原因/Omega区间/持仓时间聚合统计
3. 反馈给 LearningLoop 用于参数优化

用法:
    from engine.exit_audit import exit_auditor
    exit_auditor.record_exit(coin, side, pnl_r, exit_reason, omega, hold_bars, ...)
    summary = exit_auditor.get_summary(hours=24)
"""

from __future__ import annotations

import json
import math
import os
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field, asdict, replace
from pathlib import Path
from typing import Any, Optional
from statistics import mean, stdev


def _finite_positive(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def _realized_r(side: str, entry: Any, exit_price: Any, risk: Any) -> float | None:
    """Price PnL in R. Missing or non-finite inputs stay unknown."""
    ep = _finite_positive(entry)
    xp = _finite_positive(exit_price)
    rd = _finite_positive(risk)
    if ep is None or xp is None or rd is None:
        return None
    sd = str(side or "").upper()
    if sd == "LONG":
        return (xp - ep) / rd
    if sd == "SHORT":
        return (ep - xp) / rd
    return None


@dataclass
class ExitRecord:
    """单笔退出审计记录"""
    coin: str
    side: str  # LONG / SHORT
    exit_reason: str
    pnl_r: float
    entry_price: float = 0.0
    exit_price: float = 0.0
    hold_bars: int = 0
    omega: float = 0.0
    vol_ratio: float = 0.0
    signal_tier: str = ""
    stop_loss: float = 0.0
    entry_ts: float = 0.0
    exit_ts: float = 0.0
    source: str = "replay"  # live | replay
    record_id: str = ""
    verified: bool = True  # live 平仓需交易所确认后才计入统计
    position_lifecycle_id: str = ""
    exit_request_id: str = ""
    strategy_estimated_r: float | None = None
    realized_r: float | None = None
    net_r: float | None = None
    risk_distance: float = 0.0
    position_qty: float = 0.0
    initial_qty: float = 0.0
    remaining_ratio: float = 1.0
    client_order_id: str = ""
    price_move_r: float | None = None
    lifecycle_realized_r: float | None = None
    lifecycle_cumulative_complete: bool = False
    
    def __post_init__(self):
        if not self.record_id:
            self.record_id = f"exit_{int(time.time() * 1000000)}_{uuid.uuid4().hex[:6]}"
        if not self.exit_ts:
            self.exit_ts = time.time()

    @property
    def is_win(self) -> bool:
        return self.pnl_r > 0

    @property
    def pnl_class(self) -> str:
        if self.pnl_r >= 2.0: return "BIG_WIN"
        if self.pnl_r > 0: return "WIN"
        if self.pnl_r >= -1.0: return "SMALL_LOSS"
        return "BIG_LOSS"

    @property
    def omega_bucket(self) -> str:
        if self.omega <= 0: return "unknown"
        if self.omega < 0.8: return "low_(<0.8)"
        if self.omega < 1.5: return "mid_(0.8-1.5)"
        if self.omega < 3.0: return "high_(1.5-3.0)"
        return "very_high_(>3.0)"

    def to_dict(self) -> dict:
        return {
            "coin": self.coin,
            "side": self.side,
            "exit_reason": self.exit_reason,
            "pnl_r": round(self.pnl_r, 4),
            "is_win": self.is_win,
            "pnl_class": self.pnl_class,
            "hold_bars": self.hold_bars,
            "omega": round(self.omega, 3),
            "omega_bucket": self.omega_bucket,
            "signal_tier": self.signal_tier,
            "source": self.source,
            "verified": self.verified,
            "record_id": self.record_id,
            "exit_ts": self.exit_ts,
            "position_lifecycle_id": self.position_lifecycle_id,
            "exit_request_id": self.exit_request_id,
            "strategy_estimated_r": self.strategy_estimated_r,
            "realized_r": self.realized_r,
            "net_r": self.net_r,
            "entry_price": self.entry_price,
            "risk_distance": self.risk_distance,
            "position_qty": self.position_qty,
            "initial_qty": self.initial_qty,
            "remaining_ratio": self.remaining_ratio,
            "client_order_id": self.client_order_id,
            "price_move_r": self.price_move_r,
            "lifecycle_realized_r": self.lifecycle_realized_r,
            "lifecycle_cumulative_complete": self.lifecycle_cumulative_complete,
        }


@dataclass
class ReasonStats:
    """按退出原因的聚合统计"""
    reason: str
    count: int = 0
    wins: int = 0
    total_pnl_r: float = 0.0
    avg_pnl_r: float = 0.0
    win_rate: float = 0.0
    avg_hold_bars: float = 0.0
    hold_bars_list: list[int] = field(default_factory=list)
    pnl_r_list: list[float] = field(default_factory=list)

    def update(self, r: ExitRecord) -> None:
        self.count += 1
        if r.is_win:
            self.wins += 1
        self.total_pnl_r += r.pnl_r
        self.pnl_r_list.append(r.pnl_r)
        self.hold_bars_list.append(r.hold_bars)
        self.avg_pnl_r = self.total_pnl_r / self.count
        self.win_rate = self.wins / self.count if self.count > 0 else 0.0
        self.avg_hold_bars = mean(self.hold_bars_list) if self.hold_bars_list else 0.0

    def to_dict(self) -> dict:
        return {
            "reason": self.reason,
            "count": self.count,
            "wins": self.wins,
            "win_rate": round(self.win_rate, 3),
            "total_pnl_r": round(self.total_pnl_r, 4),
            "avg_pnl_r": round(self.avg_pnl_r, 4),
            "avg_hold_bars": round(self.avg_hold_bars, 1),
            "pnl_std": round(stdev(self.pnl_r_list), 4) if len(self.pnl_r_list) > 1 else 0.0,
        }


class ExitAuditor:
    """
    退出审计器 - 单例模式
    
    记录每笔退出的上下文, 按维聚合分析。
    数据持久化到 JSONL 文件, 支持重启后恢复统计。
    """

    _instance: Optional["ExitAuditor"] = None

    def __init__(self, max_records: int = 5000):
        self.max_records = max_records
        self.records: list[ExitRecord] = []
        self._by_reason: dict[str, ReasonStats] = {}
        self._by_omega: dict[str, ReasonStats] = {}
        self._by_coin: dict[str, ReasonStats] = {}
        self._log_path: Optional[Path] = None
        self._log_path_live: Optional[Path] = None
        self._log_path_replay: Optional[Path] = None
        # live 平仓在交易所确认前的暂存（防止失败平仓/幽灵仓位污染统计）
        self._pending: dict[str, ExitRecord] = {}
        self._booked_qty: dict[str, float] = {}
        self._lifecycle_realized: dict[str, float] = {}
        self._fills: dict[str, float] = {}
        self._order_cum: dict[str, float] = {}
        self._orders: dict[str, dict] = {}
        self._request_booked: dict[str, float] = {}
        self._ledger_path_loaded: str = ""
        self._ledger_fault: bool = False
        
        # 初始化日志路径（live / replay 分文件，避免回测污染实盘审计）
        try:
            from engine.v5_state_dir import resolve_v5_state_dir
            st_dir = resolve_v5_state_dir()
            self._log_path_live = st_dir / "exit_audit_live.jsonl"
            self._log_path_replay = st_dir / "exit_audit_replay.jsonl"
            self._log_path = self._log_path_live
            self._log_path_live.parent.mkdir(parents=True, exist_ok=True)
        except Exception:
            base = Path("./shared/vault/stargold")
            self._log_path_live = base / "exit_audit_live.jsonl"
            self._log_path_replay = base / "exit_audit_replay.jsonl"
            self._log_path = self._log_path_live
            self._log_path_live.parent.mkdir(parents=True, exist_ok=True)

    @classmethod
    def get_instance(cls) -> "ExitAuditor":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def record_exit(
        self,
        coin: str,
        side: str,
        pnl_r: float,
        exit_reason: str,
        omega: float = 0.0,
        vol_ratio: float = 0.0,
        hold_bars: int = 0,
        entry_price: float = 0.0,
        exit_price: float = 0.0,
        signal_tier: str = "",
        stop_loss: float = 0.0,
        entry_ts: float = 0.0,
        source: str = "replay",
        verified: bool = True,
        position_lifecycle_id: str = "",
        exit_request_id: str = "",
        risk_distance: float = 0.0,
        position_qty: float = 0.0,
        initial_qty: float = 0.0,
        remaining_ratio: float = 1.0,
    ) -> ExitRecord:
        """记录一笔退出。source=live 才写入实盘审计流。

        verified=False（live 交易所未确认）：只进暂存，不进统计、不落 jsonl；
        随后必须 confirm_exit()（确认后提交）或 void_exit()（作废留痕）。
        """
        src = str(source or "replay").strip().lower()
        if src not in {"live", "replay"}:
            src = "replay"
        r = ExitRecord(
            coin=coin.upper(),
            side=str(side).upper(),
            exit_reason=str(exit_reason or "UNKNOWN"),
            pnl_r=float(pnl_r),
            entry_price=float(entry_price),
            exit_price=float(exit_price),
            hold_bars=int(hold_bars),
            omega=float(omega) if not (float(omega) != float(omega)) else 0.0,
            vol_ratio=float(vol_ratio) if not (float(vol_ratio) != float(vol_ratio)) else 0.0,
            signal_tier=str(signal_tier or ""),
            stop_loss=float(stop_loss),
            entry_ts=float(entry_ts),
            source=src,
            verified=bool(verified),
            position_lifecycle_id=str(position_lifecycle_id or "").strip(),
            exit_request_id=str(exit_request_id or "").strip(),
            strategy_estimated_r=float(pnl_r),
            realized_r=None,
            net_r=None,
            risk_distance=float(risk_distance or 0.0),
            position_qty=float(position_qty or 0.0),
            remaining_ratio=max(0.0, min(1.0, float(remaining_ratio if remaining_ratio is not None else 1.0))),
            initial_qty=float(initial_qty or 0.0),
        )
        if r.initial_qty <= 0 and r.remaining_ratio > 0 and r.position_qty > 0:
            r.initial_qty = r.position_qty / r.remaining_ratio
        if (not r.verified) and src == "live":
            life = r.position_lifecycle_id
            req = r.exit_request_id
            if life and req:
                self._pending[f"{life}|{req}"] = r
            else:
                self._pending[f"unbound:{r.record_id}"] = r
            return r
        self._commit(r)
        return r

    def attach_exchange_order(
        self,
        position_lifecycle_id: str,
        exit_request_id: str,
        client_order_id: str,
    ) -> Optional[ExitRecord]:
        """Map one existing exit request to its exchange client order id.

        A lifecycle does not identify which pending request this order belongs to.
        """
        life = str(position_lifecycle_id or "").strip()
        req = str(exit_request_id or "").strip()
        coid = str(client_order_id or "").strip()
        if not life or not req or not coid:
            return None
        current = self._pending.get(f"{life}|{req}")
        if current is None:
            return None
        mapped = str(current.client_order_id or "")
        if mapped and mapped != coid:
            return None
        current.client_order_id = coid
        return current

    def bind_exit_request(self, position_lifecycle_id: str, exit_request_id: str) -> Optional[ExitRecord]:
        """Exact request only. An unbound lifecycle slot is not a request."""
        life = str(position_lifecycle_id or "").strip()
        req = str(exit_request_id or "").strip()
        if not life or not req:
            return None
        return self._pending.get(f"{life}|{req}")

    def _ledger_file(self) -> Optional[Path]:
        path = self._log_path_live
        if path is None:
            return None
        return Path(path).parent / "exit_fill_ledger.json"

    def reset_runtime_ledger(self) -> None:
        """Drop the in-memory copy and force the next claim to read the ledger file."""
        self._booked_qty = {}
        self._lifecycle_realized = {}
        self._fills = {}
        self._order_cum = {}
        self._orders = {}
        self._request_booked = {}
        self._ledger_fault = False
        self._ledger_path_loaded = ""

    def _ensure_ledger(self) -> bool:
        """Load the ledger. A damaged file blocks verified returns and leaves the close path alone."""
        for name in ("_booked_qty", "_lifecycle_realized", "_fills", "_order_cum", "_orders", "_request_booked"):
            if getattr(self, name, None) is None:
                setattr(self, name, {})
        path = self._ledger_file()
        key = str(path or "")
        if getattr(self, "_ledger_path_loaded", None) == key and not self._ledger_fault:
            return True
        self._booked_qty = {}
        self._lifecycle_realized = {}
        self._fills = {}
        self._order_cum = {}
        self._orders = {}
        self._request_booked = {}
        self._ledger_path_loaded = key
        self._ledger_fault = False
        if path is None or not path.exists():
            return True
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("ledger")
            self._booked_qty = self._ledger_floats(data.get("booked_qty"))
            self._lifecycle_realized = self._ledger_floats(data.get("lifecycle_realized"))
            self._request_booked = self._ledger_floats(data.get("request_booked"))
            self._orders = self._ledger_orders(data)
            self._sync_order_views()
        except Exception:
            self._booked_qty = {}
            self._lifecycle_realized = {}
            self._fills = {}
            self._order_cum = {}
            self._orders = {}
            self._request_booked = {}
            self._ledger_fault = True
            return False
        return True

    @staticmethod
    def _ledger_floats(raw: Any) -> dict[str, float]:
        if raw is None:
            return {}
        if not isinstance(raw, dict):
            raise ValueError("ledger map")
        out: dict[str, float] = {}
        for key, value in raw.items():
            number = float(value)
            if not math.isfinite(number):
                raise ValueError("ledger number")
            out[str(key)] = number
        return out

    def _ledger_orders(self, data: dict) -> dict[str, dict]:
        raw = data.get("orders")
        if isinstance(raw, dict):
            orders: dict[str, dict] = {}
            for key, item in raw.items():
                if not isinstance(item, dict):
                    raise ValueError("ledger order")
                fills_raw = item.get("fills") or {}
                if not isinstance(fills_raw, dict):
                    raise ValueError("ledger fills")
                fills = {}
                for fid, fill in fills_raw.items():
                    if not isinstance(fill, dict):
                        raise ValueError("ledger fill")
                    qty = float(fill.get("qty"))
                    notional = float(fill.get("notional"))
                    if not math.isfinite(qty) or not math.isfinite(notional):
                        raise ValueError("ledger fill number")
                    fills[str(fid)] = {
                        "qty": qty,
                        "notional": notional,
                        "matched": bool(fill.get("matched", False)),
                    }
                booked_qty = float(item.get("booked_qty") or 0.0)
                notional_raw = item.get("booked_notional")
                booked_notional = None if notional_raw is None else float(notional_raw)
                if not math.isfinite(booked_qty) or (
                    booked_notional is not None and not math.isfinite(booked_notional)
                ):
                    raise ValueError("ledger order number")
                cum_raw = item.get("cum_qty")
                cum_qty = booked_qty if cum_raw is None else float(cum_raw)
                cum_notional_raw = item.get("cum_notional")
                if cum_notional_raw is None:
                    cum_notional = booked_notional
                else:
                    cum_notional = float(cum_notional_raw)
                orders[str(key)] = {
                    "booked_qty": booked_qty,
                    "booked_notional": booked_notional,
                    "fill_qty": float(item.get("fill_qty") or 0.0),
                    "fill_notional": float(item.get("fill_notional") or 0.0),
                    "cum_qty": cum_qty,
                    "cum_notional": cum_notional,
                    "matched_qty": float(item.get("matched_qty") or 0.0),
                    "matched_notional": float(item.get("matched_notional") or 0.0),
                    "fills": fills,
                }
            return orders
        orders = {}
        for key, qty in self._ledger_floats(data.get("order_cum")).items():
            orders[key] = {
                "booked_qty": qty,
                "booked_notional": None,
                "fill_qty": 0.0,
                "fill_notional": 0.0,
                "cum_qty": qty,
                "cum_notional": None,
                "matched_qty": 0.0,
                "matched_notional": 0.0,
                "fills": {},
            }
        return orders

    def _sync_order_views(self) -> None:
        self._order_cum = {
            key: float(item.get("booked_qty") or 0.0)
            for key, item in self._orders.items()
        }
        self._fills = {}
        for key, item in self._orders.items():
            for fid, fill in dict(item.get("fills") or {}).items():
                self._fills[f"{key}|{fid}"] = float(fill.get("qty") or 0.0)

    def _save_ledger(self) -> bool:
        path = self._ledger_file()
        if path is None:
            return False
        payload = {
            "booked_qty": self._booked_qty,
            "lifecycle_realized": self._lifecycle_realized,
            "request_booked": self._request_booked,
            "orders": self._orders,
            "order_cum": self._order_cum,
            "fills": self._fills,
        }
        tmp = path.with_name(path.name + ".tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(payload, ensure_ascii=False))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
            return True
        except Exception:
            try:
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass
            return False

    @staticmethod
    def _order_key(account: str, symbol: str, order_id: int) -> str:
        return "|".join((
            str(account or "default").strip() or "default",
            str(symbol or "").upper(),
            str(int(order_id)),
        ))

    @staticmethod
    def _blank_order() -> dict:
        return {
            "booked_qty": 0.0,
            "booked_notional": 0.0,
            "fill_qty": 0.0,
            "fill_notional": 0.0,
            "cum_qty": 0.0,
            "cum_notional": 0.0,
            "matched_qty": 0.0,
            "matched_notional": 0.0,
            "fills": {},
        }

    @staticmethod
    def _same_notional(left: float, right: float) -> bool:
        return abs(float(left) - float(right)) <= max(1e-6, abs(float(right)) * 1e-4)

    @staticmethod
    def _qty_covered(left: float, right: float) -> bool:
        return float(left) <= float(right) + max(1e-8, abs(float(right)) * 1e-6)

    def _claim_fill(
        self,
        order: dict,
        *,
        fill_id: str,
        reported_qty: float,
        reported_price: float,
    ) -> tuple[str, float, float, dict]:
        """One exchange report. Cumulative averages price only their new quantity.

        A per-fill report that cannot be separated from an earlier cumulative
        snapshot stays unresolved instead of being booked twice.
        """
        current = {
            "booked_qty": float(order.get("booked_qty") or 0.0),
            "booked_notional": order.get("booked_notional"),
            "fill_qty": float(order.get("fill_qty") or 0.0),
            "fill_notional": float(order.get("fill_notional") or 0.0),
            "cum_qty": float(order.get("cum_qty") or 0.0),
            "cum_notional": order.get("cum_notional"),
            "matched_qty": float(order.get("matched_qty") or 0.0),
            "matched_notional": float(order.get("matched_notional") or 0.0),
            "fills": {str(k): dict(v) for k, v in dict(order.get("fills") or {}).items()},
        }
        notional_known = current["booked_notional"] is not None
        booked_notional = float(current["booked_notional"] or 0.0)
        fid = str(fill_id or "").strip()
        if fid:
            if fid in current["fills"]:
                return "duplicate", 0.0, 0.0, current
            fill_notional = float(reported_qty) * float(reported_price)
            unexplained = current["cum_qty"] - current["matched_qty"]
            unexplained_notional = current.get("cum_notional")
            if unexplained > 1e-12:
                if unexplained_notional is None:
                    return "unknown", 0.0, 0.0, current
                same_qty = self._qty_covered(reported_qty, unexplained) and self._qty_covered(
                    unexplained, reported_qty,
                )
                if not same_qty:
                    return "unknown", 0.0, 0.0, current
                if self._same_notional(fill_notional, float(unexplained_notional) - current["matched_notional"]):
                    current["fills"][fid] = {
                        "qty": float(reported_qty), "notional": fill_notional, "matched": True,
                    }
                    current["fill_qty"] += float(reported_qty)
                    current["fill_notional"] += fill_notional
                    current["matched_qty"] += float(reported_qty)
                    current["matched_notional"] += fill_notional
                    return "identify", 0.0, 0.0, current
            current["fills"][fid] = {
                "qty": float(reported_qty), "notional": fill_notional, "matched": False,
            }
            current["fill_qty"] += float(reported_qty)
            current["fill_notional"] += fill_notional
            current["booked_qty"] += float(reported_qty)
            current["booked_notional"] = booked_notional + fill_notional
            return "book", float(reported_qty), float(reported_price), current
        report_notional = float(reported_qty) * float(reported_price)
        if self._qty_covered(reported_qty, current["booked_qty"]):
            return "duplicate", 0.0, 0.0, current
        if not notional_known:
            return "unknown", 0.0, 0.0, current
        delta_qty = float(reported_qty) - current["booked_qty"]
        delta_notional = report_notional - booked_notional
        if delta_qty <= 1e-12:
            return "duplicate", 0.0, 0.0, current
        price = delta_notional / delta_qty
        if not math.isfinite(price) or price <= 0:
            return "unknown", 0.0, 0.0, current
        current["booked_qty"] = float(reported_qty)
        current["booked_notional"] = report_notional
        current["cum_qty"] = float(reported_qty)
        current["cum_notional"] = report_notional
        return "book", delta_qty, price, current

    def confirm_exit(
        self,
        coin: str,
        *,
        exit_price: float | None = None,
        pnl_r: float | None = None,
        position_lifecycle_id: str = "",
        exit_request_id: str = "",
        entry_price: float | None = None,
        risk_distance: float | None = None,
        side: str = "",
        fill_qty: float | None = None,
        client_order_id: str = "",
        order_id: int = 0,
        fill_id: str = "",
        account: str = "",
        symbol: str = "",
    ) -> Optional[ExitRecord]:
        """Book one new exchange fill. The request stays open while more fills can arrive."""
        del coin, pnl_r
        life = str(position_lifecycle_id or "").strip()
        req = str(exit_request_id or "").strip()
        if not life or not req:
            return None
        if int(order_id or 0) <= 0:
            return None
        key = f"{life}|{req}"
        r = self._pending.get(key)
        if r is None:
            return None
        mapped = str(r.client_order_id or "")
        receipt = str(client_order_id or "").strip()
        if mapped or receipt:
            if not mapped or not receipt or mapped != receipt:
                return None
        entry = _finite_positive(entry_price)
        if entry is None:
            entry = _finite_positive(r.entry_price)
        risk = _finite_positive(risk_distance)
        if risk is None:
            risk = _finite_positive(r.risk_distance)
        reported = _finite_positive(fill_qty)
        if reported is None:
            reported = _finite_positive(r.position_qty)
        price = _finite_positive(exit_price)
        initial = _finite_positive(r.initial_qty)
        if reported is None or price is None or initial is None or entry is None or risk is None:
            return None
        if not self._ensure_ledger() or self._ledger_fault:
            return None
        order_key = self._order_key(account, symbol or r.coin, int(order_id))
        action, delta, slice_price, updated = self._claim_fill(
            self._orders.get(order_key) or self._blank_order(),
            fill_id=fill_id,
            reported_qty=float(reported),
            reported_price=float(price),
        )
        if action in {"unknown", "duplicate"}:
            return None
        already = float(self._booked_qty.get(life, 0.0) or 0.0)
        room = max(0.0, initial - already)
        if action == "book" and not self._qty_covered(delta, room):
            return None
        orders_before = dict(self._orders)
        booked_before = dict(self._booked_qty)
        realized_before = dict(self._lifecycle_realized)
        requests_before = dict(self._request_booked)
        self._orders[order_key] = updated
        self._sync_order_views()
        committed = None
        pop_request = False
        if action == "book":
            price_move = _realized_r(side or r.side, entry, slice_price, risk)
            if price_move is None:
                self._orders = orders_before
                self._sync_order_views()
                return None
            take = float(delta)
            realized = price_move * (take / initial)
            cumulative = float(self._lifecycle_realized.get(life, 0.0) or 0.0) + realized
            self._booked_qty[life] = already + take
            self._lifecycle_realized[life] = cumulative
            done = float(self._request_booked.get(key, 0.0) or 0.0) + take
            self._request_booked[key] = done
            target = _finite_positive(r.position_qty) or initial
            pop_request = done + 1e-8 >= target
            committed = replace(r)
            committed.record_id = f"exit_{int(time.time() * 1000000)}_{uuid.uuid4().hex[:6]}"
            committed.entry_price = float(entry)
            committed.risk_distance = float(risk)
            committed.exit_price = float(slice_price)
            committed.position_qty = take
            committed.price_move_r = price_move
            committed.realized_r = realized
            committed.lifecycle_realized_r = cumulative
            committed.lifecycle_cumulative_complete = (already + take) + 1e-8 >= initial
            committed.net_r = None
            committed.pnl_r = realized
            committed.verified = True
        if not self._save_ledger():
            self._orders = orders_before
            self._booked_qty = booked_before
            self._lifecycle_realized = realized_before
            self._request_booked = requests_before
            self._sync_order_views()
            return None
        if pop_request:
            self._pending.pop(key, None)
        if committed is not None:
            self._commit(committed)
        return committed

    def void_exit(
        self,
        coin: str,
        reason: str = "",
        *,
        position_lifecycle_id: str = "",
        exit_request_id: str = "",
    ) -> Optional[ExitRecord]:
        """作废这一条退出请求。没有请求号时不按生命周期猜测。"""
        del coin
        life = str(position_lifecycle_id or "").strip()
        req = str(exit_request_id or "").strip()
        if not life or not req:
            return None
        r = self._pending.pop(f"{life}|{req}", None)
        if r is None:
            return None
        try:
            path = self._log_path_live if r.source == "live" else self._log_path_replay
            if path is not None:
                d = r.to_dict()
                d["voided"] = True
                d["void_reason"] = str(reason or "unverified")[:200]
                with open(path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(d, ensure_ascii=False) + "\n")
        except Exception:
            pass
        return r

    def _commit(self, r: ExitRecord) -> None:
        self.records.append(r)
        
        # 更新按退出原因统计
        reason = r.exit_reason or "UNKNOWN"
        if reason not in self._by_reason:
            self._by_reason[reason] = ReasonStats(reason=reason)
        self._by_reason[reason].update(r)
        
        # 更新按Omega区间统计
        ob = r.omega_bucket
        if ob not in self._by_omega:
            self._by_omega[ob] = ReasonStats(reason=ob)
        self._by_omega[ob].update(r)
        
        # 更新按币种统计
        coin_name = r.coin
        if coin_name not in self._by_coin:
            self._by_coin[coin_name] = ReasonStats(reason=coin_name)
        self._by_coin[coin_name].update(r)
        
        # 循环缓冲区
        if len(self.records) > self.max_records:
            trim = int(self.max_records * 0.1)
            self.records = self.records[trim:]
        
        # 写日志
        self._append_log(r)

    def _append_log(self, r: ExitRecord) -> None:
        try:
            path = self._log_path_live if r.source == "live" else self._log_path_replay
            if path is None:
                path = self._log_path
            if path is None:
                return
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(r.to_dict(), ensure_ascii=False) + "\n")
        except Exception:
            pass

    def get_summary(self, hours: int = 24) -> dict:
        """获取指定时间窗口的聚合统计"""
        cutoff = time.time() - hours * 3600
        recent = [r for r in self.records if r.exit_ts >= cutoff]
        
        wins = sum(1 for r in recent if r.is_win)
        total = len(recent)
        
        return {
            "window_hours": hours,
            "total_exits": total,
            "wins": wins,
            "win_rate": round(wins / total, 3) if total > 0 else 0.0,
            "avg_pnl_r": round(mean([r.pnl_r for r in recent]), 4) if recent else 0.0,
            "by_reason": {
                k: v.to_dict() for k, v in sorted(
                    self._by_reason.items(),
                    key=lambda x: x[1].count,
                    reverse=True
                )[:10]
            },
            "by_omega": {
                k: v.to_dict() for k, v in self._by_omega.items()
            },
            "by_coin": {
                k: v.to_dict() for k, v in sorted(
                    self._by_coin.items(),
                    key=lambda x: x[1].count,
                    reverse=True
                )[:10]
            },
        }

    def get_learning_feedback(self) -> dict:
        """
        生成学习反馈 - 分析各退出原因的表现, 给出参数调整建议
        
        返回:
        {
            "win_rate_by_reason": {...},
            "omega_performance": {...},
            "suggestions": [...]
        }
        """
        suggestions = []
        
        # 分析每类退出原因
        for reason, stats in self._by_reason.items():
            if stats.count < 3:
                continue
            
            # 逻辑失效 (LOGIC_KILL) 胜率低 → 检查阈值是否过松
            if "LOGIC" in reason.upper() and stats.win_rate < 0.3:
                suggestions.append(
                    f"LOGIC_KILL win_rate={stats.win_rate:.0%} "
                    f"(count={stats.count}) → 考虑收紧逻辑失效阈值"
                )
            
            # 时间衰减 (TIME_DECAY) 过多 → 平庸单太多
            if "TIME" in reason.upper() and stats.count > 10:
                suggestions.append(
                    f"TIME_DECAY exits={stats.count} (avg_hold={stats.avg_hold_bars:.0f}bars) "
                    f"→ 信号质量可能不足, 考虑提高Omega阈值"
                )
            
            # 硬止损 (HARD_STOP/STOP) 亏损大 → 止损位太近
            if "STOP" in reason.upper() and stats.avg_pnl_r < -0.8:
                suggestions.append(
                    f"HARD_STOP avg_pnl={stats.avg_pnl_r:.2f}R "
                    f"→ 考虑放宽ATR止损倍数"
                )
        
        # 分析Omega区间表现
        best_omega = None
        best_wr = 0.0
        for bucket, stats in self._by_omega.items():
            if stats.count >= 5 and stats.win_rate > best_wr:
                best_wr = stats.win_rate
                best_omega = bucket
        
        if best_omega:
            suggestions.append(
                f"最佳Omega区间: {best_omega} (WR={best_wr:.0%}, count={stats.count})"
            )
        
        return {
            "total_records": len(self.records),
            "suggestions": suggestions,
        }

    def clear(self) -> None:
        """清空所有记录"""
        self.records.clear()
        self._by_reason.clear()
        self._by_omega.clear()
        self._by_coin.clear()


# 全局单例
exit_auditor = ExitAuditor.get_instance()
