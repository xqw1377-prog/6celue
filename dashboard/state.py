"""
Shared state bridge between trading engine and dashboard.

The trading engine writes JSON state files; the dashboard reads them.
Thread-safe via atomic write (write-to-temp + rename).
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

try:
    import filelock
    HAS_FILELOCK = True
except ImportError:
    HAS_FILELOCK = False


def _is_writable_dir(p: Path) -> bool:
    try:
        p.mkdir(parents=True, exist_ok=True)
        test_path = p / f".writetest.{os.getpid()}.{time.time_ns()}"
        with open(test_path, "w", encoding="utf-8") as f:
            f.write("ok")
            f.flush()
            os.fsync(f.fileno())
        test_path.unlink(missing_ok=True)
        return True
    except Exception:
        return False


from engine.v5_state_dir import resolve_v5_state_dir

STATE_DIR = resolve_v5_state_dir()
STATE_DIR.mkdir(parents=True, exist_ok=True)
EVENT_STATE_PATH = STATE_DIR / "event_state.json"
STATE_FORMAT_SPLIT_V1 = "split_v1"


def _split_state_enabled() -> bool:
    return str(os.environ.get("V5_SPLIT_STATE", "1") or "1").strip().lower() not in {"0", "false", "no", "off"}


def _state_sidecar_paths(state_dir: Path) -> dict[str, Path]:
    d = Path(state_dir)
    return {
        "state": d / "state.json",
        "trades": d / "trades.jsonl",
        "signals": d / "signals.jsonl",
        "execution_events": d / "execution_events.jsonl",
    }


def _append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        f.flush()
        os.fsync(f.fileno())


def _read_jsonl_tail(path: Path, max_lines: int) -> list[dict[str, Any]]:
    if max_lines <= 0 or not path.exists():
        return []
    # Seek from EOF. execution_events.jsonl can exceed 100MB; a full scan
    # on every dashboard refresh freezes Streamlit / drops the websocket.
    tail_bytes = max(256_000, int(max_lines) * 2048)
    try:
        with open(path, "rb") as fb:
            fb.seek(0, os.SEEK_END)
            size = int(fb.tell() or 0)
            start = max(0, size - int(tail_bytes))
            fb.seek(start, os.SEEK_SET)
            raw = fb.read()
        txt = raw.decode("utf-8", errors="ignore")
    except Exception:
        return []
    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
    if start > 0 and lines:
        lines = lines[1:]
    out: list[dict[str, Any]] = []
    for line in lines[-int(max_lines) :]:
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                out.append(obj)
        except json.JSONDecodeError:
            continue
    return out


def _atomic_write_json(path: Path, data: dict[str, Any], *, lock_path: Path | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = lock_path or (path.parent / f"{path.name}.lock")
    last_err: Exception | None = None

    def _write_replace() -> None:
        tmp_path = path.parent / f"{path.name}.tmp.{os.getpid()}.{time.time_ns()}"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(data, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, path)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    for i in range(60):
        try:
            if HAS_FILELOCK:
                lock.touch(exist_ok=True)
                fl = filelock.FileLock(lock)
                with fl.acquire(timeout=5.0):
                    _write_replace()
                    return
            _write_replace()
            return
        except Exception as e:
            last_err = e
            time.sleep(min(1.0, 0.02 * (i + 1)))
    if last_err is not None:
        raise last_err


@dataclass
class TradeRecord:
    """A single completed trade."""
    # Identity fields (for parity tracking)
    signal_id: str = ""
    position_lifecycle_id: str = ""
    # Order IDs
    order_id: int = 0
    client_order_id: str = ""
    open_client_order_id: str = ""
    close_client_order_id: str = ""
    # Fill info
    open_fill_ts: float = 0.0
    open_fill_price: float = 0.0
    open_fill_qty: float = 0.0
    close_fill_ts: float = 0.0
    close_fill_price: float = 0.0
    close_fill_qty: float = 0.0
    # Trade data
    symbol: str = ""
    side: str = ""  # "LONG" or "SHORT"
    entry_price: float = 0.0
    exit_price: float = 0.0
    quantity: float = 0.0
    pnl_usd: float = 0.0
    fee_usd: float = 0.0
    pnl_r: float = 0.0  # R-multiple profit/loss
    pnl_known: bool = True  # False = exclude from win-rate denominator
    outcome: str = ""  # "tp" or "sl"
    opened_at: float = 0.0
    closed_at: float = 0.0
    omega_at_entry: float = 0.0
    signal_type: str = ""
    exit_reason_cn: str = ""
    # Parity tracking
    invalid_for_parity: bool = False
    invalid_reason: str = ""


def trade_pnl_known(t: Any) -> bool:
    """Win-rate samples must drop UNKNOWN PnL (phantom flat with no fill/income)."""
    if t is None:
        return False
    flag = getattr(t, "pnl_known", None)
    if flag is False:
        return False
    if isinstance(t, dict) and t.get("pnl_known") is False:
        return False
    reason = str(getattr(t, "invalid_reason", "") or (t.get("invalid_reason") if isinstance(t, dict) else "") or "")
    if reason.startswith("unknown_pnl"):
        return False
    return True


@dataclass
class SignalRecord:
    """A signal event (whether acted upon or rejected)."""
    timestamp: float = 0.0
    symbol: str = ""
    signal_type: str = ""
    side: str = ""
    order_id: int = 0
    client_order_id: str = ""
    omega: float = 0.0
    entry_price: float = 0.0
    action: str = ""  # "executed", "rejected", "cooldown"
    reject_reason: str = ""
    signal_tier: str = ""  # "S", "A", "B" for Dynamic-Gearbox


@dataclass
class AgentSnapshot:
    """Point-in-time snapshot of one agent."""
    symbol: str = ""
    ready: bool = False
    bar_count: int = 0
    price: float = 0.0
    price_change_percent: float = 0.0
    price_change_pct: float = 0.0
    omega: float = 0.0
    kappa: float = 0.0
    entity: float = 0.0
    atr_14: float = 0.0
    volume: float = 0.0
    position_open: bool = False
    position_side: str = ""
    position_entry: float = 0.0
    position_qty: float = 0.0
    position_pnl: float = 0.0
    position_sl: float = 0.0
    leverage: int = 30
    margin_used: float = 0.0
    last_signal: str = "NONE"
    last_reject_reason: str = ""
    cooldown_active: bool = False
    consecutive_sl: int = 0
    total_trades: int = 0
    winning_trades: int = 0
    timestamp: float = 0.0
    v5_state: dict = field(default_factory=dict)  # V5 trader internal state for Zero-Liquidation display


@dataclass
class AccountBalance:
    """Binance account balance snapshot."""
    total_balance: float = 0.0       # Total wallet balance (USDT)
    available_balance: float = 0.0   # Available for new positions
    margin_used: float = 0.0        # Currently locked as margin
    unrealized_pnl: float = 0.0     # Total unrealized PnL from exchange
    margin_ratio: float = 0.0       # Margin ratio (0-1, >0.8 is dangerous)
    initial_balance: float = 0.0     # Initial balance when system started
    timestamp: float = 0.0
    sync_ok: bool = False            # True only after a successful exchange account sync
    sync_error: str = ""             # Last sync error (e.g. -2015); empty when ok


@dataclass
class ExchangePosition:
    symbol: str = ""
    side: str = ""
    quantity: float = 0.0
    entry_price: float = 0.0
    unrealized_pnl: float = 0.0
    leverage: int = 0
    margin_type: str = ""
    isolated_margin: float = 0.0
    mark_price: float = 0.0
    liquidation_price: float = 0.0
    update_time: float = 0.0


@dataclass
class FundAllocation:
    """Per-symbol capital allocation."""
    symbol: str = ""
    weight: float = 0.0              # 0-1, fraction of total capital
    allocated_usd: float = 0.0       # USD allocated to this symbol
    used_usd: float = 0.0           # USD currently in use (margin)
    available_usd: float = 0.0      # USD available for this symbol
    max_position_usd: float = 0.0   # Max notional position allowed


@dataclass
class FactorSuggestion:
    """A suggested parameter adjustment from daily review."""
    factor_name: str = ""           # e.g. "omega_threshold", "volume_shrink_ratio"
    current_value: float = 0.0
    suggested_value: float = 0.0
    reason: str = ""                # Why this change is suggested
    impact_estimate: str = ""       # Expected impact description
    confidence: float = 0.0         # 0-1 confidence in the suggestion


@dataclass
class CoinReviewStats:
    """Daily review statistics for a single coin."""
    symbol: str = ""
    trade_count: int = 0
    win_count: int = 0
    loss_count: int = 0
    win_rate: float = 0.0
    total_pnl: float = 0.0
    avg_win: float = 0.0
    avg_loss: float = 0.0
    profit_factor: float = 0.0
    signal_count: int = 0
    signal_hit_rate: float = 0.0    # Signals that led to trades / total signals
    avg_omega_at_entry: float = 0.0
    best_trade_pnl: float = 0.0
    worst_trade_pnl: float = 0.0
    avg_hold_time_min: float = 0.0


@dataclass
class DailyReview:
    """Daily review/backtesting report."""
    review_date: str = ""            # YYYY-MM-DD
    generated_at: float = 0.0
    coin_stats: list[CoinReviewStats] = field(default_factory=list)
    total_pnl: float = 0.0
    total_trades: int = 0
    overall_win_rate: float = 0.0
    suggestions: list[FactorSuggestion] = field(default_factory=list)
    applied: bool = False            # Whether suggestions have been applied
    applied_at: float = 0.0
    applied_by: str = ""            # "manual" or "auto"


@dataclass
class EventState:
    mode: str = "NORMAL"
    execution_mode: str = "manual"
    auto_ready_streak: int = 0
    auto_cooldown_until: float = 0.0
    requested_by: str = ""
    reason: str = ""
    bias: str = "WAIT"
    confidence: float = 0.0
    bias_reason: str = ""
    ready_to_execute: bool = False
    candidate_symbols: list[str] = field(default_factory=list)
    execute_hint: str = ""
    updated_at: float = 0.0
    last_applied_at: float = 0.0
    status: str = "idle"
    message: str = ""


@dataclass
class DashboardState:
    """Full dashboard state."""
    exchange: str = ""
    fee_rate: float = 0.0
    slippage: float = 0.0
    margin_mode: str = ""
    catalog_id: str = ""
    param_hash: str = ""
    last_opt: float = 0.0
    runtime_version: str = ""
    agents: dict[str, AgentSnapshot] = field(default_factory=dict)
    trades: list[TradeRecord] = field(default_factory=list)
    signals: list[SignalRecord] = field(default_factory=list)
    omega_history: dict[str, list[tuple[float, float]]] = field(default_factory=dict)
    price_history: dict[str, list[tuple[float, float]]] = field(default_factory=dict)
    realtime_backtests: dict = field(default_factory=dict)
    system_start_time: float = 0.0
    last_update: float = 0.0
    dry_run: bool = True
    parity_window_start_ts: float = 0.0
    parity_window_reason: str = ""
    # New: account balance
    balance: AccountBalance = field(default_factory=AccountBalance)
    exchange_positions: dict[str, ExchangePosition] = field(default_factory=dict)
    positions_book_status: str = ""
    positions_book_ts: float = 0.0
    # New: fund allocation per symbol
    allocations: dict[str, FundAllocation] = field(default_factory=dict)
    allocation_mode: str = "equal"   # "equal", "weighted", "dynamic"
    # GlobalRiskManager summary
    global_risk: dict = field(default_factory=dict)
    # New: daily reviews
    reviews: list[DailyReview] = field(default_factory=list)
    pending_suggestions: list[FactorSuggestion] = field(default_factory=list)
    event_state: EventState = field(default_factory=EventState)
    daily_universe: dict = field(default_factory=dict)
    # Unified execution audit trail (signal / gate / order / fill / close) for live↔replay parity.
    # Each item: ts, stage, event, symbol, side, reason, client_order_id, order_id, position_lifecycle_id.
    execution_events: list[dict[str, Any]] = field(default_factory=list)


class StateWriter:
    """Used by the trading engine to push state updates."""

    def __init__(self, state_dir: Path | str = STATE_DIR) -> None:
        self._dir = Path(state_dir)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._flush_lock = threading.Lock()
        # Try to load existing state
        path = self._dir / "state.json"
        if path.exists():
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                self._state = _deserialize(data)
            except (json.JSONDecodeError, KeyError):
                self._state = DashboardState(system_start_time=time.time())
        else:
            self._state = DashboardState(system_start_time=time.time())
        self._max_history = int(os.environ.get("V5_MAX_HISTORY_POINTS", "1000") or 1000)
        self._max_execution_events = int(os.environ.get("V5_MAX_EXECUTION_EVENTS", "4000") or 4000)
        self._trim_loaded_state()
        self._load_sidecar_records()
        self._maybe_migrate_monolith_sidecars()

    def _maybe_migrate_monolith_sidecars(self) -> None:
        """One-time export of in-memory arrays to jsonl when upgrading from monolith state.json."""
        if not _split_state_enabled():
            return
        paths = _state_sidecar_paths(self._dir)
        if paths["trades"].exists() or paths["signals"].exists() or paths["execution_events"].exists():
            return
        if not self._state.trades and not self._state.signals and not self._state.execution_events:
            return
        try:
            for t in self._state.trades:
                _append_jsonl(paths["trades"], asdict(t))
            for s in self._state.signals:
                _append_jsonl(paths["signals"], asdict(s))
            for ev in self._state.execution_events:
                if isinstance(ev, dict):
                    _append_jsonl(paths["execution_events"], ev)
        except Exception:
            pass

    def _load_sidecar_records(self) -> None:
        if not _split_state_enabled():
            return
        paths = _state_sidecar_paths(self._dir)
        max_trades = int(os.environ.get("V5_MAX_TRADES_IN_STATE", "1000") or 1000)
        max_signals = int(os.environ.get("V5_MAX_SIGNALS_IN_STATE", "3000") or 3000)
        max_exec = max(100, int(self._max_execution_events))
        trade_rows = _read_jsonl_tail(paths["trades"], max_trades)
        signal_rows = _read_jsonl_tail(paths["signals"], max_signals)
        exec_rows = _read_jsonl_tail(paths["execution_events"], max_exec)
        try:
            from engine.live.perf_epoch import load_perf_epoch, trade_in_epoch

            ep = load_perf_epoch(self._dir)
        except Exception:
            ep = None
        if trade_rows:
            recs = [TradeRecord(**_trade_kwargs(t)) for t in trade_rows]
            if ep:
                recs = [t for t in recs if trade_in_epoch(float(getattr(t, "closed_at", 0.0) or 0.0), ep)]
            self._state.trades = recs
        elif ep:
            self._state.trades = []
        if ep and self._state.balance is not None:
            try:
                ini = float(ep.get("initial_balance") or 0.0)
            except (TypeError, ValueError):
                ini = 0.0
            if ini > 0:
                self._state.balance.initial_balance = ini
        if signal_rows:
            self._state.signals = [SignalRecord(**s) for s in signal_rows]
        if exec_rows:
            self._state.execution_events = exec_rows

    def _trim_loaded_state(self) -> None:
        """Keep in-memory state bounded after reload (prevents multi-MB state.json)."""
        max_trades = int(os.environ.get("V5_MAX_TRADES_IN_STATE", "1000") or 1000)
        max_signals = int(os.environ.get("V5_MAX_SIGNALS_IN_STATE", "3000") or 3000)
        max_exec = max(100, int(self._max_execution_events))
        if len(self._state.trades) > max_trades:
            self._state.trades = self._state.trades[-max_trades:]
        if len(self._state.signals) > max_signals:
            self._state.signals = self._state.signals[-max_signals:]
        if len(self._state.execution_events) > max_exec:
            self._state.execution_events = self._state.execution_events[-max_exec:]
        for sym in list(self._state.omega_history.keys()):
            pts = self._state.omega_history.get(sym) or []
            if len(pts) > self._max_history:
                self._state.omega_history[sym] = pts[-self._max_history :]
                self._state.price_history[sym] = (self._state.price_history.get(sym) or [])[-self._max_history :]

    def record_execution_event(self, rec: dict[str, Any]) -> None:
        """Append one execution audit event (live gate/order/fill/close semantics)."""
        if not isinstance(rec, dict):
            return
        ev: dict[str, Any] = {
            "ts": float(rec.get("ts") or time.time()),
            "stage": str(rec.get("stage") or ""),
            "event": str(rec.get("event") or ""),
            "symbol": str(rec.get("symbol") or ""),
            "side": str(rec.get("side") or ""),
            "reason": str(rec.get("reason") or "")[:4000],
            "client_order_id": str(rec.get("client_order_id") or "")[:128],
            "order_id": int(rec.get("order_id") or 0),
            "position_lifecycle_id": str(rec.get("position_lifecycle_id") or "")[:128],
        }
        fp = rec.get("fill_price")
        fq = rec.get("fill_qty")
        if fp is not None and float(fp or 0.0) != 0.0:
            ev["fill_price"] = float(fp)
        if fq is not None and float(fq or 0.0) != 0.0:
            ev["fill_qty"] = float(fq)
        bt = rec.get("bar_ts_ms")
        if bt is not None:
            try:
                bi = int(bt)
                if bi > 0:
                    ev["bar_ts_ms"] = bi
            except (TypeError, ValueError):
                pass
        payload = rec.get("payload")
        if isinstance(payload, dict) and payload:
            try:
                txt = json.dumps(payload, ensure_ascii=False)
                if len(txt) > 8000:
                    txt = txt[:8000]
                ev["payload"] = txt
            except Exception:
                pass
        try:
            from engine.live.fill_ledger import is_duplicate_execution_event

            if is_duplicate_execution_event(self._state.execution_events, ev):
                return
        except Exception:
            pass
        self._state.execution_events.append(ev)
        cap = max(100, int(self._max_execution_events))
        if len(self._state.execution_events) > cap:
            self._state.execution_events = self._state.execution_events[-cap:]
        if _split_state_enabled():
            try:
                _append_jsonl(_state_sidecar_paths(self._dir)["execution_events"], ev)
            except Exception:
                pass

    def _is_duplicate_trade(self, trade: TradeRecord) -> bool:
        # Cheap path: dedup by strong identity keys first (orderId / client_order_id).
        # Only fall back to the fuzzy (symbol+side+180s+qty+pnl) match against the
        # most recent window to avoid O(N) scans over the full trade history.
        in_oid = int(trade.order_id or 0)
        in_coid = str(trade.client_order_id or "").strip()
        in_sig = str(trade.signal_id or "").strip()
        in_closed = float(trade.closed_at or 0.0)
        # Scan at most the last N recent trades; older ones cannot reasonably
        # collide with a fresh close under the 180s fuzzy window anyway.
        recent = self._state.trades[-800:] if len(self._state.trades) > 800 else self._state.trades
        for existing in reversed(recent):
            if in_sig and str(existing.signal_id or "").strip() == in_sig:
                return True
            if existing.symbol != trade.symbol:
                continue
            # Strong identity keys from exchange: same symbol + same order/client order
            ex_oid = int(existing.order_id or 0)
            if ex_oid > 0 and in_oid > 0 and ex_oid == in_oid:
                return True
            ex_coid = str(existing.client_order_id or "").strip()
            if ex_coid and in_coid and ex_coid == in_coid:
                return True
            if str(existing.side).upper() != str(trade.side).upper():
                continue
            if abs(float(existing.closed_at or 0.0) - in_closed) > 180.0:
                continue
            if abs(float(existing.quantity or 0.0) - float(trade.quantity or 0.0)) > 1e-9:
                continue
            if abs(float(existing.pnl_usd or 0.0) - float(trade.pnl_usd or 0.0)) > 1e-6:
                continue
            return True
        return False

    def update_agent(self, snap: AgentSnapshot) -> None:
        self._state.agents[snap.symbol] = snap
        # Append to history
        ts = snap.timestamp or time.time()
        if snap.symbol not in self._state.omega_history:
            self._state.omega_history[snap.symbol] = []
            self._state.price_history[snap.symbol] = []
        self._state.omega_history[snap.symbol].append((ts, snap.omega))
        self._state.price_history[snap.symbol].append((ts, snap.price))
        # Trim history
        if len(self._state.omega_history[snap.symbol]) > self._max_history:
            self._state.omega_history[snap.symbol] = self._state.omega_history[snap.symbol][-self._max_history:]
            self._state.price_history[snap.symbol] = self._state.price_history[snap.symbol][-self._max_history:]

    def record_trade(self, trade: TradeRecord) -> None:
        if self._is_duplicate_trade(trade):
            return
        self._state.trades.append(trade)
        max_trades = int(os.environ.get("V5_MAX_TRADES_IN_STATE", "1000") or 1000)
        if len(self._state.trades) > max_trades:
            self._state.trades = self._state.trades[-max_trades:]
        if _split_state_enabled():
            try:
                _append_jsonl(_state_sidecar_paths(self._dir)["trades"], asdict(trade))
            except Exception:
                pass

    def record_signal(self, signal: SignalRecord) -> None:
        self._state.signals.append(signal)
        max_signals = int(os.environ.get("V5_MAX_SIGNALS_IN_STATE", "3000") or 3000)
        if len(self._state.signals) > max_signals:
            self._state.signals = self._state.signals[-max_signals:]
        if _split_state_enabled():
            try:
                _append_jsonl(_state_sidecar_paths(self._dir)["signals"], asdict(signal))
            except Exception:
                pass

    def flush(self) -> None:
        """Write state to disk."""
        with self._flush_lock:
            self._state.last_update = time.time()
            if _split_state_enabled():
                data = _serialize_hot(self._state)
            else:
                data = _serialize(self._state)
            paths = _state_sidecar_paths(self._dir)
            _atomic_write_json(paths["state"], data, lock_path=self._dir / "state.json.lock")
            return


class StateReader:
    """Used by the dashboard to read the latest state."""

    def __init__(self, state_dir: Path | str = STATE_DIR) -> None:
        self._dir = Path(state_dir)

    def read(self) -> DashboardState | None:
        paths = _state_sidecar_paths(self._dir)
        path = paths["state"]
        lock_path = self._dir / "state.json.lock"
        if not path.exists():
            return None
        last_err: Exception | None = None
        for i in range(10):
            try:
                if HAS_FILELOCK:
                    try:
                        self._dir.mkdir(parents=True, exist_ok=True)
                        try:
                            lock_path.touch(exist_ok=True)
                            lock = filelock.FileLock(lock_path)
                            with lock.acquire(timeout=1.0):
                                with open(path, encoding="utf-8") as f:
                                    data = json.load(f)
                        except FileNotFoundError:
                            with open(path, encoding="utf-8") as f:
                                data = json.load(f)
                    except Exception:
                        with open(path, encoding="utf-8") as f:
                            data = json.load(f)
                else:
                    with open(path, encoding="utf-8") as f:
                        data = json.load(f)
                if isinstance(data, dict):
                    last_update = data.get("last_update")
                    if not last_update:
                        max_ts = 0.0
                        agents = data.get("agents") or {}
                        if isinstance(agents, dict):
                            for snap in agents.values():
                                if not isinstance(snap, dict):
                                    continue
                                try:
                                    max_ts = max(max_ts, float(snap.get("timestamp") or 0.0))
                                except (TypeError, ValueError):
                                    continue
                        if max_ts <= 0.0:
                            try:
                                max_ts = float(path.stat().st_mtime)
                            except Exception:
                                max_ts = 0.0
                        data["last_update"] = float(max_ts)
                st = _deserialize(data)
                if _split_state_enabled() or str(data.get("state_format") or "") == STATE_FORMAT_SPLIT_V1:
                    max_trades = int(os.environ.get("V5_MAX_TRADES_IN_STATE", "1000") or 1000)
                    max_signals = int(os.environ.get("V5_MAX_SIGNALS_IN_STATE", "3000") or 3000)
                    max_exec = int(os.environ.get("V5_MAX_EXECUTION_EVENTS", "4000") or 4000)
                    trade_rows = _read_jsonl_tail(paths["trades"], max_trades)
                    signal_rows = _read_jsonl_tail(paths["signals"], max_signals)
                    exec_rows = _read_jsonl_tail(paths["execution_events"], max(100, max_exec))
                    if trade_rows:
                        st.trades = [TradeRecord(**_trade_kwargs(t)) for t in trade_rows]
                    elif not paths["trades"].exists() and data.get("trades"):
                        pass
                    if signal_rows:
                        st.signals = [SignalRecord(**s) for s in signal_rows]
                    if exec_rows:
                        st.execution_events = exec_rows
                return st
            except Exception as e:
                last_err = e
                time.sleep(0.03 * (i + 1))
        _ = last_err
        return None


def _agent_kwargs(snap: dict[str, Any]) -> dict[str, Any]:
    kwargs = dict(snap)
    if "price_change_pct" not in kwargs and "price_change_percent" in kwargs:
        kwargs["price_change_pct"] = kwargs.get("price_change_percent", 0.0)
    if "price_change_percent" not in kwargs and "price_change_pct" in kwargs:
        kwargs["price_change_percent"] = kwargs.get("price_change_pct", 0.0)
    return kwargs


def _trade_kwargs(t: dict[str, Any]) -> dict[str, Any]:
    d = dict(t or {})
    if "order_id" not in d and "orderId" in d:
        d["order_id"] = d.get("orderId")
    if "client_order_id" not in d and "clientOrderId" in d:
        d["client_order_id"] = d.get("clientOrderId")

    str_fields = {
        "signal_id",
        "position_lifecycle_id",
        "client_order_id",
        "open_client_order_id",
        "close_client_order_id",
        "symbol",
        "side",
        "outcome",
        "signal_type",
        "exit_reason_cn",
        "invalid_reason",
    }
    int_fields = {"order_id"}
    bool_fields = {"invalid_for_parity"}
    # pnl_known missing on old rows must stay True (exclude only explicit False)
    float_fields = {
        "open_fill_ts",
        "open_fill_price",
        "open_fill_qty",
        "close_fill_ts",
        "close_fill_price",
        "close_fill_qty",
        "entry_price",
        "exit_price",
        "quantity",
        "pnl_usd",
        "fee_usd",
        "pnl_r",
        "opened_at",
        "closed_at",
        "omega_at_entry",
    }

    out: dict[str, Any] = {}
    for k in str_fields:
        v = d.get(k)
        out[k] = "" if v is None else str(v)
    for k in int_fields:
        v = d.get(k)
        try:
            out[k] = int(v) if v is not None else 0
        except (TypeError, ValueError):
            out[k] = 0
    for k in bool_fields:
        v = d.get(k)
        out[k] = bool(v) if v is not None else False
    pk = d.get("pnl_known")
    out["pnl_known"] = True if pk is None else bool(pk)
    for k in float_fields:
        v = d.get(k)
        try:
            out[k] = float(v) if v is not None else 0.0
        except (TypeError, ValueError):
            out[k] = 0.0
    return out


def _serialize(state: DashboardState) -> dict[str, Any]:
    data = _serialize_hot(state)
    data["trades"] = [asdict(t) for t in state.trades]
    data["signals"] = [asdict(s) for s in state.signals]
    data["execution_events"] = list(state.execution_events or [])
    data["state_format"] = "monolith"
    return data


def _serialize_hot(state: DashboardState) -> dict[str, Any]:
    return {
        "state_format": STATE_FORMAT_SPLIT_V1,
        "exchange": state.exchange,
        "fee_rate": state.fee_rate,
        "slippage": state.slippage,
        "margin_mode": state.margin_mode,
        "catalog_id": state.catalog_id,
        "param_hash": state.param_hash,
        "last_opt": state.last_opt,
        "runtime_version": state.runtime_version,
        "agents": {k: asdict(v) for k, v in state.agents.items()},
        "omega_history": state.omega_history,
        "price_history": state.price_history,
        "realtime_backtests": state.realtime_backtests,
        "system_start_time": state.system_start_time,
        "last_update": state.last_update,
        "dry_run": state.dry_run,
        "parity_window_start_ts": state.parity_window_start_ts,
        "parity_window_reason": state.parity_window_reason,
        "balance": asdict(state.balance),
        "exchange_positions": {k: asdict(v) for k, v in state.exchange_positions.items()},
        "positions_book_status": str(getattr(state, "positions_book_status", "") or ""),
        "positions_book_ts": float(getattr(state, "positions_book_ts", 0.0) or 0.0),
        "allocations": {k: asdict(v) for k, v in state.allocations.items()},
        "allocation_mode": state.allocation_mode,
        "reviews": [asdict(r) for r in state.reviews],
        "pending_suggestions": [asdict(s) for s in state.pending_suggestions],
        "event_state": asdict(state.event_state),
        "global_risk": state.global_risk,
        "daily_universe": state.daily_universe,
    }


def _deserialize(data: dict[str, Any]) -> DashboardState:
    st = DashboardState(
        system_start_time=data.get("system_start_time", 0.0),
        last_update=data.get("last_update", 0.0),
    )
    st.exchange = str(data.get("exchange") or "")
    try:
        st.fee_rate = float(data.get("fee_rate") or 0.0)
    except (TypeError, ValueError):
        st.fee_rate = 0.0
    try:
        st.slippage = float(data.get("slippage") or 0.0)
    except (TypeError, ValueError):
        st.slippage = 0.0
    st.margin_mode = str(data.get("margin_mode") or "")
    st.catalog_id = str(data.get("catalog_id") or "")
    st.param_hash = str(data.get("param_hash") or "")
    try:
        st.parity_window_start_ts = float(data.get("parity_window_start_ts") or 0.0)
    except (TypeError, ValueError):
        st.parity_window_start_ts = 0.0
    st.parity_window_reason = str(data.get("parity_window_reason") or "")
    try:
        st.last_opt = float(data.get("last_opt") or 0.0)
    except (TypeError, ValueError):
        st.last_opt = 0.0
    st.runtime_version = str(data.get("runtime_version") or "")
    st.dry_run = data.get("dry_run", True)
    st.omega_history = data.get("omega_history", {})
    st.price_history = data.get("price_history", {})
    st.realtime_backtests = data.get("realtime_backtests", {}) or {}
    st.allocation_mode = data.get("allocation_mode", "equal")
    st.daily_universe = data.get("daily_universe", {}) or {}
    st.agents = {
        sym: AgentSnapshot(**_agent_kwargs(snap))
        for sym, snap in data.get("agents", {}).items()
    }
    st.trades = []
    for t in data.get("trades", []):
        trade = TradeRecord(**_trade_kwargs(t))
        if trade.closed_at <= 0 or str(trade.outcome).lower() == "open":
            continue
        st.trades.append(trade)
    st.signals = [SignalRecord(**s) for s in data.get("signals", [])]
    st.omega_history = {
        sym: [tuple(p) for p in pts]
        for sym, pts in data.get("omega_history", {}).items()
    }
    st.price_history = {
        sym: [tuple(p) for p in pts]
        for sym, pts in data.get("price_history", {}).items()
    }
    bal = data.get("balance")
    if bal:
        st.balance = AccountBalance(**bal)
    st.exchange_positions = {
        k: ExchangePosition(**v)
        for k, v in data.get("exchange_positions", {}).items()
    }
    st.positions_book_status = str(data.get("positions_book_status") or "")
    try:
        st.positions_book_ts = float(data.get("positions_book_ts") or 0.0)
    except (TypeError, ValueError):
        st.positions_book_ts = 0.0
    st.allocations = {
        k: FundAllocation(**v)
        for k, v in data.get("allocations", {}).items()
    }
    for r in data.get("reviews", []):
        coins = [CoinReviewStats(**c) for c in r.pop("coin_stats", [])]
        sugs = [FactorSuggestion(**s) for s in r.pop("suggestions", [])]
        st.reviews.append(DailyReview(**r, coin_stats=coins, suggestions=sugs))
    for ps in data.get("pending_suggestions", []):
        st.pending_suggestions.append(FactorSuggestion(**ps))
    event_state = data.get("event_state")
    if event_state:
        st.event_state = EventState(**event_state)
    st.global_risk = data.get("global_risk", {})
    st.execution_events = list(data.get("execution_events") or [])
    return st


def read_event_state(state_dir: Path | str = STATE_DIR) -> EventState:
    """Read event_state.json. Missing/corrupt → UNKNOWN, never mint NORMAL.

    UNKNOWN ≠ NORMAL. This function must not create the file.
    """
    from engine.live.boot_governance import REASON_MISSING, REASON_UNREADABLE, unknown_event_state

    base_dir = Path(state_dir)
    path = base_dir / EVENT_STATE_PATH.name
    lock_path = base_dir / f"{EVENT_STATE_PATH.name}.lock"
    if not path.exists():
        return unknown_event_state(reason=REASON_MISSING)
    last_err: Exception | None = None
    for i in range(10):
        try:
            if HAS_FILELOCK:
                try:
                    lock_path.touch(exist_ok=True)
                    lock = filelock.FileLock(lock_path)
                    with lock.acquire(timeout=1.0):
                        with open(path, encoding="utf-8") as f:
                            data = json.load(f)
                except Exception:
                    with open(path, encoding="utf-8") as f:
                        data = json.load(f)
            else:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
            if isinstance(data, dict):
                try:
                    es = EventState(**data)
                except TypeError:
                    return unknown_event_state(reason=REASON_UNREADABLE)
                from engine.live.boot_governance import is_known_event_mode

                mode = str(getattr(es, "mode", "") or "").upper().strip()
                if not is_known_event_mode(mode):
                    return unknown_event_state(reason="EVENT_STATE_UNKNOWN_MODE")
                return es
            return unknown_event_state(reason=REASON_UNREADABLE)
        except (json.JSONDecodeError, OSError, TypeError) as e:
            last_err = e
            time.sleep(0.03 * (i + 1))
    _ = last_err
    return unknown_event_state(reason=REASON_UNREADABLE)


def write_event_state(event_state: EventState, state_dir: Path | str = STATE_DIR) -> None:
    base_dir = Path(state_dir)
    base_dir.mkdir(parents=True, exist_ok=True)
    path = base_dir / EVENT_STATE_PATH.name
    lock_path = base_dir / f"{EVENT_STATE_PATH.name}.lock"
    last_err: Exception | None = None
    for i in range(10):
        try:
            if HAS_FILELOCK:
                try:
                    base_dir.mkdir(parents=True, exist_ok=True)
                    lock_path.touch(exist_ok=True)
                    lock = filelock.FileLock(lock_path)
                    with lock.acquire(timeout=1.0):
                        with open(path, "w", encoding="utf-8") as f:
                            json.dump(asdict(event_state), f)
                            f.flush()
                            os.fsync(f.fileno())
                except Exception:
                    with open(path, "w", encoding="utf-8") as f:
                        json.dump(asdict(event_state), f)
                        f.flush()
                        os.fsync(f.fileno())
            else:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(asdict(event_state), f)
                    f.flush()
                    os.fsync(f.fileno())
            return
        except Exception as e:
            last_err = e
            time.sleep(0.05 * (i + 1))
    if last_err is not None:
        raise last_err


def verify_state_stability(state_dir: Path | str = STATE_DIR, duration_sec: int = 60, check_interval_sec: int = 10) -> dict:
    """
    自检函数：验证 state.json 写入是否稳定。

    监控 last_update 是否持续递增。考虑到读时刻可能刚好落在 heartbeat 写入前，
    采用窗口内轮询方式减少误判。
    """
    import logging
    logger = logging.getLogger("state_stability")

    state_path = Path(state_dir) / "state.json"
    logger.info(f"[StateStability] 监控路径: {state_path}")
    logger.info(f"[StateStability] 开始自检: 持续{duration_sec}秒, 检查间隔{check_interval_sec}秒")

    expected_checks = max(1, int(duration_sec // max(1, check_interval_sec)))
    target_increments = max(0, expected_checks - 1)
    required_increments = max(0, target_increments - 2)

    poll_interval_s = 0.5
    window_grace_s = 2.0

    checks: list[dict] = []
    last_update: float | None = None
    success_count = 0
    reader = StateReader(state_dir=Path(state_dir))

    start_time = time.time()
    for idx in range(expected_checks):
        window_deadline = time.time() + check_interval_sec + window_grace_s
        observed = False
        last_err: str | None = None

        while time.time() < window_deadline and (time.time() - start_time) <= duration_sec + window_grace_s:
            try:
                st = reader.read()
                current_update = float(getattr(st, "last_update", 0.0) or 0.0) if st is not None else 0.0

                if last_update is None:
                    last_update = current_update
                    checks.append(
                        {"index": idx, "timestamp": time.time(), "last_update": current_update, "baseline": True}
                    )
                    logger.info(f"[StateStability] 初始 last_update: {current_update}")
                    observed = True
                    break

                if current_update > last_update + 1e-6:
                    checks.append(
                        {
                            "index": idx,
                            "timestamp": time.time(),
                            "last_update": current_update,
                            "increasing": True,
                            "delta": current_update - last_update,
                        }
                    )
                    logger.info(f"[StateStability] ✓ last_update: {last_update:.3f} -> {current_update:.3f}")
                    last_update = current_update
                    success_count += 1
                    observed = True
                    break

            except Exception as e:
                last_err = str(e)

            time.sleep(poll_interval_s)

        if not observed:
            checks.append(
                {"index": idx, "timestamp": time.time(), "last_update": last_update, "increasing": False, "error": last_err}
            )
            logger.warning("[StateStability] 写入停滞/读取失败 (窗口 %d/%d)", idx + 1, expected_checks)

        if (time.time() - start_time) >= duration_sec:
            break

    is_stable = success_count >= required_increments
    result = {
        "stable": is_stable,
        "total_checks": len(checks),
        "success_count": success_count,
        "expected_checks": expected_checks,
        "required_increments": required_increments,
        "duration_sec": duration_sec,
        "checks": checks,
    }

    if is_stable:
        logger.info(f"[StateStability] ✅ 自检通过! ({success_count}/{target_increments} 次递增)")
    else:
        logger.warning(f"[StateStability] ❌ 自检失败! ({success_count}/{target_increments} 次递增)")

    return result
