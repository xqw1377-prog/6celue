"""Event-driven major-trend detector.

BTC rolling 180s impulse ±2% is only a candidate. MAJOR_TREND requires
same-window resonance + same-direction volume expansion. 2% latches the
event; it is not an exit condition.
"""
from __future__ import annotations

import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field
from statistics import median
from typing import Any, Iterable

from engine.orthogonal.constants import (
    PHASE_CONFIRMED,
    PHASE_FAST_TRANSITION,
    PHASE_NORMAL,
    PHASE_SHOCK,
    env_float,
    env_int,
    env_truthy,
    is_btc_symbol,
)
from engine.orthogonal.rolling_book import RollingBook, SymbolWindow

MT_IDLE = "IDLE"
MT_MAJOR_UP = "MAJOR_TREND_UP"
MT_MAJOR_DOWN = "MAJOR_TREND_DOWN"
MT_SHOCK = "ISOLATED_SHOCK"
MT_TRANSITION = "TRANSITION"
MT_UNKNOWN = "UNKNOWN"

DIR_UP = "UP"
DIR_DOWN = "DOWN"
DIR_NONE = "NONE"


def major_trend_enabled() -> bool:
    return env_truthy("V5_MAJOR_TREND_ENABLE", "1")


def _impulse_thr() -> float:
    return max(0.005, env_float("V5_MAJOR_TREND_IMPULSE", 0.02))


def _window_s() -> float:
    return max(30.0, env_float("V5_MAJOR_TREND_WINDOW_S", 180.0))


def _majors() -> tuple[str, ...]:
    raw = str(
        __import__("os").environ.get("V5_MAJOR_TREND_MAJORS", "ETHUSDT,BNBUSDT,SOLUSDT")
        or "ETHUSDT,BNBUSDT,SOLUSDT"
    )
    return tuple(x.strip().upper() for x in raw.split(",") if x.strip())


@dataclass
class MajorTrendSnapshot:
    event_id: str = ""
    detected_at: float = 0.0
    as_of_ms: int = 0
    direction: str = DIR_NONE
    state: str = MT_IDLE
    phase: str = PHASE_NORMAL
    data_ok: bool = False
    btc_return_180s: float = 0.0
    ready_symbols: int = 0
    aligned_symbols: tuple[str, ...] = ()
    aligned_count: int = 0
    align_ratio: float = 0.0
    market_median_return: float = 0.0
    same_side_vol_share: float = 0.0
    aligned_quote_share: float = 0.0
    btc_volume_ratio: float = 0.0
    market_volume_ratio: float = 0.0
    btc_vol_60_ratio: float = 0.0
    confidence: float = 0.0
    impulse_ok: bool = False
    resonance_ok: bool = False
    volume_ok: bool = False
    reason_codes: tuple[str, ...] = ()
    new_event: bool = False
    just_confirmed: bool = False
    just_exited: bool = False

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["aligned_symbols"] = list(self.aligned_symbols)
        d["reason_codes"] = list(self.reason_codes)
        return d

    @property
    def is_major(self) -> bool:
        return self.state in {MT_MAJOR_UP, MT_MAJOR_DOWN}

    @property
    def is_shock(self) -> bool:
        return self.state == MT_SHOCK

    @property
    def is_transition(self) -> bool:
        return self.state == MT_TRANSITION


@dataclass
class _Latch:
    event_id: str = ""
    state: str = MT_IDLE
    direction: str = DIR_NONE
    impulse_armed: bool = False
    anchor_price: float = 0.0
    trigger_price: float = 0.0
    impulse: float = 0.0
    peak_price: float = 0.0
    trough_price: float = 0.0
    confirmed_at_ms: int = 0
    last_impulse_ok: bool = False
    probe_emitted: set[str] = field(default_factory=set)
    exit_streak_s: float = 0.0
    last_eval_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["probe_emitted"] = sorted(self.probe_emitted)
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "_Latch":
        d = d or {}
        probes = d.get("probe_emitted") or []
        return cls(
            event_id=str(d.get("event_id") or ""),
            state=str(d.get("state") or MT_IDLE),
            direction=str(d.get("direction") or DIR_NONE),
            impulse_armed=bool(d.get("impulse_armed")),
            anchor_price=float(d.get("anchor_price") or 0.0),
            trigger_price=float(d.get("trigger_price") or 0.0),
            impulse=float(d.get("impulse") or 0.0),
            peak_price=float(d.get("peak_price") or 0.0),
            trough_price=float(d.get("trough_price") or 0.0),
            confirmed_at_ms=int(d.get("confirmed_at_ms") or 0),
            last_impulse_ok=bool(d.get("last_impulse_ok")),
            probe_emitted={str(x).upper() for x in probes},
            exit_streak_s=float(d.get("exit_streak_s") or 0.0),
            last_eval_ms=int(d.get("last_eval_ms") or 0),
        )


class MajorTrendDetector:
    def __init__(self) -> None:
        self.latch = _Latch()
        self.last = MajorTrendSnapshot()
        self._vol_hist_60: deque[float] = deque(maxlen=40)
        self._vol_hist_180: deque[float] = deque(maxlen=40)
        self._btc_vol_hist_60: deque[float] = deque(maxlen=40)
        self._btc_vol_hist_180: deque[float] = deque(maxlen=40)
        self._last_hist_ms: int = 0

    def to_persist(self) -> dict[str, Any]:
        return {
            "latch": self.latch.to_dict(),
            "last": self.last.to_dict(),
            "vol_hist_60": list(self._vol_hist_60),
            "vol_hist_180": list(self._vol_hist_180),
            "btc_vol_hist_60": list(self._btc_vol_hist_60),
            "btc_vol_hist_180": list(self._btc_vol_hist_180),
            "last_hist_ms": self._last_hist_ms,
        }

    def load_persist(self, d: dict[str, Any] | None) -> None:
        d = d or {}
        self.latch = _Latch.from_dict(d.get("latch"))
        snap = d.get("last") or {}
        try:
            self.last = MajorTrendSnapshot(
                event_id=str(snap.get("event_id") or ""),
                detected_at=float(snap.get("detected_at") or 0.0),
                as_of_ms=int(snap.get("as_of_ms") or 0),
                direction=str(snap.get("direction") or DIR_NONE),
                state=str(snap.get("state") or MT_IDLE),
                phase=str(snap.get("phase") or PHASE_NORMAL),
                data_ok=bool(snap.get("data_ok")),
                btc_return_180s=float(snap.get("btc_return_180s") or 0.0),
                ready_symbols=int(snap.get("ready_symbols") or 0),
                aligned_symbols=tuple(str(x).upper() for x in (snap.get("aligned_symbols") or ())),
                aligned_count=int(snap.get("aligned_count") or 0),
                align_ratio=float(snap.get("align_ratio") or 0.0),
                market_median_return=float(snap.get("market_median_return") or 0.0),
                same_side_vol_share=float(snap.get("same_side_vol_share") or 0.0),
                aligned_quote_share=float(snap.get("aligned_quote_share") or 0.0),
                btc_volume_ratio=float(snap.get("btc_volume_ratio") or 0.0),
                market_volume_ratio=float(snap.get("market_volume_ratio") or 0.0),
                btc_vol_60_ratio=float(snap.get("btc_vol_60_ratio") or 0.0),
                confidence=float(snap.get("confidence") or 0.0),
                impulse_ok=bool(snap.get("impulse_ok")),
                resonance_ok=bool(snap.get("resonance_ok")),
                volume_ok=bool(snap.get("volume_ok")),
                reason_codes=tuple(str(x) for x in (snap.get("reason_codes") or ())),
            )
        except Exception:
            self.last = MajorTrendSnapshot()
        self._vol_hist_60 = deque([float(x) for x in (d.get("vol_hist_60") or [])], maxlen=40)
        self._vol_hist_180 = deque([float(x) for x in (d.get("vol_hist_180") or [])], maxlen=40)
        self._btc_vol_hist_60 = deque([float(x) for x in (d.get("btc_vol_hist_60") or [])], maxlen=40)
        self._btc_vol_hist_180 = deque([float(x) for x in (d.get("btc_vol_hist_180") or [])], maxlen=40)
        self._last_hist_ms = int(d.get("last_hist_ms") or 0)

    def has_probe(self, symbol: str) -> bool:
        return str(symbol or "").upper() in self.latch.probe_emitted

    def mark_probe(self, symbol: str) -> bool:
        s = str(symbol or "").upper()
        if not s or not self.latch.event_id:
            return False
        if s in self.latch.probe_emitted:
            return False
        self.latch.probe_emitted.add(s)
        return True

    def evaluate(self, book: RollingBook, as_of_ms: int) -> MajorTrendSnapshot:
        prev_state = self.latch.state
        prev_event = self.latch.event_id
        hold_dir = self.latch.direction if self.latch.state in {MT_MAJOR_UP, MT_MAJOR_DOWN} else DIR_NONE
        factors = self._factors(book, int(as_of_ms or 0), hold_direction=hold_dir)
        snap = self._advance(factors, prev_state=prev_state, prev_event=prev_event)
        self.last = snap
        return snap

    def _factors(self, book: RollingBook, as_of_ms: int, hold_direction: str = DIR_NONE) -> MajorTrendSnapshot:
        reasons: list[str] = []
        win_s = _window_s()
        windows = book.snapshot(as_of_ms=as_of_ms, window_s=win_s, vol_short_s=60.0)
        btc: SymbolWindow | None = None
        for sym, w in windows.items():
            if is_btc_symbol(sym):
                btc = w
                break
        if btc is None or not btc.ready:
            return MajorTrendSnapshot(
                as_of_ms=as_of_ms,
                state=MT_UNKNOWN if windows else MT_IDLE,
                data_ok=False,
                reason_codes=("btc_window_not_ready",),
            )
        ready_alts = [
            w for sym, w in windows.items()
            if (not is_btc_symbol(sym)) and w.ready
        ]
        min_ready = env_int("V5_MAJOR_TREND_MIN_READY", 16)
        data_ok = len(ready_alts) >= min_ready
        if not data_ok:
            reasons.append(f"ready_alts={len(ready_alts)}<{min_ready}")

        thr = _impulse_thr()
        btc_ret = float(btc.ret)
        direction = DIR_UP if btc_ret >= thr else DIR_DOWN if btc_ret <= -thr else DIR_NONE
        impulse_ok = direction != DIR_NONE

        self._note_volume_hist(windows, btc, as_of_ms)

        align_dir = direction if impulse_ok else str(hold_direction or DIR_NONE)
        aligned, liquid = _aligned_liquid(ready_alts, align_dir)
        n_ready = len(ready_alts)
        n_aligned = len(aligned)
        align_ratio = (n_aligned / n_ready) if n_ready else 0.0
        rets = [w.ret for w in ready_alts]
        med = float(median(rets)) if rets else 0.0
        mkt_vol_180 = sum(max(0.0, w.vol_180) for w in ready_alts) + max(0.0, btc.vol_180)
        aligned_vol = sum(max(0.0, w.vol_180) for w in aligned) + (
            max(0.0, btc.vol_180) if impulse_ok else 0.0
        )
        aligned_share = (aligned_vol / mkt_vol_180) if mkt_vol_180 > 0 else 0.0
        same_side_vol = aligned_share
        taker_num = 0.0
        taker_den = 0.0
        for w in list(aligned) + ([btc] if impulse_ok else []):
            if direction == DIR_UP:
                taker_num += max(0.0, w.taker_buy_180)
            else:
                taker_num += max(0.0, w.vol_180 - w.taker_buy_180)
            taker_den += max(0.0, w.vol_180)
        if taker_den > 0 and taker_num > 0:
            same_side_vol = max(same_side_vol, taker_num / taker_den)

        majors_ok, major_reason = _majors_ok(windows, direction)
        min_aligned = env_int("V5_MAJOR_TREND_MIN_ALIGNED", 12)
        align_need = env_float("V5_MAJOR_TREND_ALIGN_RATIO", 0.60)
        med_min = env_float("V5_MAJOR_TREND_MEDIAN_RET_MIN", 0.004)
        share_need = env_float("V5_MAJOR_TREND_ALIGNED_QUOTE_SHARE", 0.50)
        side_need = env_float("V5_MAJOR_TREND_SAME_SIDE_VOL", 0.55)
        med_ok = (med >= med_min) if direction == DIR_UP else (med <= -med_min) if direction == DIR_DOWN else False
        resonance_ok = bool(
            data_ok
            and impulse_ok
            and n_aligned >= min_aligned
            and align_ratio >= align_need
            and med_ok
            and majors_ok
            and aligned_share >= share_need
            and same_side_vol >= side_need
        )
        if not resonance_ok:
            if not majors_ok:
                reasons.append(major_reason or "majors_oppose")
            if n_aligned < min_aligned:
                reasons.append(f"aligned={n_aligned}<{min_aligned}")
            if align_ratio < align_need:
                reasons.append(f"align_ratio={align_ratio:.2f}<{align_need:.2f}")
            if impulse_ok and not med_ok:
                reasons.append(f"median_ret={med:.4f}")
            if aligned_share < share_need:
                reasons.append(f"quote_share={aligned_share:.2f}")

        btc_r180, mkt_r180, btc_r60 = self._volume_ratios(btc, ready_alts)
        btc_need = env_float("V5_MAJOR_TREND_VOL_RATIO_BTC", 2.0)
        mkt_need = env_float("V5_MAJOR_TREND_VOL_RATIO_MKT", 1.8)
        vol_known = bool(getattr(btc, "vol_known", False))
        if not vol_known:
            volume_ok = False
            if impulse_ok:
                reasons.append("btc_vol_unknown")
        else:
            volume_ok = bool(
                data_ok
                and impulse_ok
                and btc_r180 >= btc_need
                and mkt_r180 >= mkt_need
            )
        if not volume_ok and impulse_ok and vol_known:
            reasons.append(f"btc_vol={btc_r180:.2f}/{btc_need:.2f}")
            reasons.append(f"mkt_vol={mkt_r180:.2f}/{mkt_need:.2f}")

        conf = 0.0
        if impulse_ok:
            conf += min(1.0, abs(btc_ret) / thr) * 0.35
            conf += min(1.0, align_ratio) * 0.30
            conf += min(1.0, max(btc_r180, 0.0) / max(btc_need, 1e-9)) * 0.20
            conf += min(1.0, max(mkt_r180, 0.0) / max(mkt_need, 1e-9)) * 0.15

        aligned_names = tuple(w.symbol for w in aligned)
        if impulse_ok and btc.symbol:
            if btc.symbol not in aligned_names:
                aligned_names = (btc.symbol,) + aligned_names
        elif impulse_ok:
            aligned_names = ("BTCUSDT",) + aligned_names
        return MajorTrendSnapshot(
            as_of_ms=as_of_ms,
            direction=direction,
            data_ok=data_ok,
            btc_return_180s=btc_ret,
            ready_symbols=n_ready + 1,
            aligned_symbols=aligned_names,
            aligned_count=n_aligned,
            align_ratio=align_ratio,
            market_median_return=med,
            same_side_vol_share=same_side_vol,
            aligned_quote_share=aligned_share,
            btc_volume_ratio=btc_r180,
            market_volume_ratio=mkt_r180,
            btc_vol_60_ratio=btc_r60,
            confidence=conf,
            impulse_ok=impulse_ok,
            resonance_ok=resonance_ok,
            volume_ok=volume_ok,
            reason_codes=tuple(reasons),
        )

    def _note_volume_hist(
        self,
        windows: dict[str, SymbolWindow],
        btc: SymbolWindow,
        as_of_ms: int,
    ) -> None:
        gap = env_int("V5_MAJOR_TREND_VOL_HIST_GAP_MS", 15_000)
        if self._last_hist_ms and as_of_ms - self._last_hist_ms < gap:
            return
        alts = [w for s, w in windows.items() if not is_btc_symbol(s) and w.ready and w.vol_known]
        if not getattr(btc, "vol_known", False):
            return
        mkt_60 = sum(max(0.0, w.vol_60) for w in alts) + max(0.0, btc.vol_60)
        mkt_180 = sum(max(0.0, w.vol_180) for w in alts) + max(0.0, btc.vol_180)
        if mkt_60 > 0:
            self._vol_hist_60.append(mkt_60)
        if mkt_180 > 0:
            self._vol_hist_180.append(mkt_180)
        if btc.vol_60 > 0:
            self._btc_vol_hist_60.append(btc.vol_60)
        if btc.vol_180 > 0:
            self._btc_vol_hist_180.append(btc.vol_180)
        self._last_hist_ms = as_of_ms

    def _volume_ratios(
        self,
        btc: SymbolWindow,
        alts: list[SymbolWindow],
    ) -> tuple[float, float, float]:
        mkt_180 = sum(max(0.0, w.vol_180) for w in alts if w.vol_known) + (
            max(0.0, btc.vol_180) if btc.vol_known else 0.0
        )
        mkt_60 = sum(max(0.0, w.vol_60) for w in alts if w.vol_known) + (
            max(0.0, btc.vol_60) if btc.vol_known else 0.0
        )
        if not getattr(btc, "vol_known", False):
            return 0.0, 0.0, 0.0
        btc_180 = _ratio_vs_hist(btc.vol_180, self._btc_vol_hist_180)
        mkt_r = _ratio_vs_hist(mkt_180, self._vol_hist_180)
        btc_60 = _ratio_vs_hist(btc.vol_60, self._btc_vol_hist_60)
        if btc_180 <= 0 and len(self._btc_vol_hist_180) >= 2:
            btc_180 = _ratio_vs_hist(btc.vol_180, self._btc_vol_hist_180)
        _ = mkt_60
        return btc_180, mkt_r, btc_60

    def _advance(
        self,
        factors: MajorTrendSnapshot,
        *,
        prev_state: str,
        prev_event: str,
    ) -> MajorTrendSnapshot:
        as_of = int(factors.as_of_ms or 0)
        now = time.time()
        new_event = False
        just_confirmed = False
        just_exited = False
        state = self.latch.state
        direction = self.latch.direction
        event_id = self.latch.event_id
        phase = PHASE_NORMAL

        if not factors.data_ok and state not in {MT_MAJOR_UP, MT_MAJOR_DOWN}:
            if state != MT_IDLE and not factors.impulse_ok:
                just_exited = self._reset_idle()
                state = MT_IDLE
            snap = MajorTrendSnapshot(
                **{**factors.to_dict(), "state": state if state != MT_IDLE else MT_UNKNOWN,
                   "event_id": event_id, "direction": direction,
                   "phase": PHASE_NORMAL if state == MT_IDLE else phase,
                   "new_event": False, "just_confirmed": False, "just_exited": just_exited,
                   "detected_at": now},
            )
            # to_dict has lists; rebuild cleanly
            return MajorTrendSnapshot(
                event_id=event_id,
                detected_at=now,
                as_of_ms=as_of,
                direction=direction,
                state=MT_UNKNOWN if state == MT_IDLE else state,
                phase=phase,
                data_ok=False,
                btc_return_180s=factors.btc_return_180s,
                ready_symbols=factors.ready_symbols,
                aligned_symbols=factors.aligned_symbols,
                aligned_count=factors.aligned_count,
                align_ratio=factors.align_ratio,
                market_median_return=factors.market_median_return,
                same_side_vol_share=factors.same_side_vol_share,
                aligned_quote_share=factors.aligned_quote_share,
                btc_volume_ratio=factors.btc_volume_ratio,
                market_volume_ratio=factors.market_volume_ratio,
                btc_vol_60_ratio=factors.btc_vol_60_ratio,
                confidence=factors.confidence,
                impulse_ok=factors.impulse_ok,
                resonance_ok=factors.resonance_ok,
                volume_ok=factors.volume_ok,
                reason_codes=factors.reason_codes + ("data_incomplete",),
                just_exited=just_exited,
            )

        if state in {MT_MAJOR_UP, MT_MAJOR_DOWN}:
            self._update_extrema(factors)
            if self._should_exit(factors):
                just_exited = self._reset_idle()
                state = MT_IDLE
                direction = DIR_NONE
                event_id = ""
                phase = PHASE_NORMAL
            else:
                phase = PHASE_CONFIRMED
                self.latch.last_impulse_ok = factors.impulse_ok
        elif factors.impulse_ok and factors.data_ok:
            crossed = (not self.latch.last_impulse_ok) or (not self.latch.impulse_armed)
            if crossed and state == MT_IDLE:
                event_id = _new_event_id(factors.direction, as_of)
                new_event = True
                self.latch.event_id = event_id
                self.latch.impulse_armed = True
                self.latch.direction = factors.direction
                self.latch.anchor_price = 0.0
                self.latch.trigger_price = 0.0
                self.latch.impulse = factors.btc_return_180s
                self.latch.peak_price = 0.0
                self.latch.trough_price = 0.0
                self.latch.probe_emitted.clear()
                self.latch.confirmed_at_ms = 0
            event_id = self.latch.event_id or event_id
            direction = factors.direction
            self.latch.direction = direction
            self.latch.last_impulse_ok = True
            self.latch.impulse = factors.btc_return_180s
            if factors.resonance_ok and factors.volume_ok:
                state = MT_MAJOR_UP if direction == DIR_UP else MT_MAJOR_DOWN
                phase = PHASE_CONFIRMED
                just_confirmed = prev_state not in {MT_MAJOR_UP, MT_MAJOR_DOWN}
                self.latch.state = state
                self.latch.confirmed_at_ms = as_of
                self.latch.exit_streak_s = 0.0
            elif factors.resonance_ok and not factors.volume_ok:
                state = MT_TRANSITION
                phase = PHASE_FAST_TRANSITION
                self.latch.state = state
            else:
                state = MT_SHOCK
                phase = PHASE_SHOCK
                self.latch.state = state
        else:
            if state in {MT_SHOCK, MT_TRANSITION} and not factors.impulse_ok:
                just_exited = self._reset_idle()
                state = MT_IDLE
                direction = DIR_NONE
                event_id = ""
                phase = PHASE_NORMAL
            self.latch.last_impulse_ok = bool(factors.impulse_ok)

        self.latch.state = state
        self.latch.last_eval_ms = as_of
        if state in {MT_MAJOR_UP, MT_MAJOR_DOWN} and not self.latch.confirmed_at_ms:
            self.latch.confirmed_at_ms = as_of

        return MajorTrendSnapshot(
            event_id=event_id,
            detected_at=now,
            as_of_ms=as_of,
            direction=direction if state != MT_IDLE else factors.direction,
            state=state,
            phase=phase,
            data_ok=factors.data_ok,
            btc_return_180s=factors.btc_return_180s,
            ready_symbols=factors.ready_symbols,
            aligned_symbols=factors.aligned_symbols,
            aligned_count=factors.aligned_count,
            align_ratio=factors.align_ratio,
            market_median_return=factors.market_median_return,
            same_side_vol_share=factors.same_side_vol_share,
            aligned_quote_share=factors.aligned_quote_share,
            btc_volume_ratio=factors.btc_volume_ratio,
            market_volume_ratio=factors.market_volume_ratio,
            btc_vol_60_ratio=factors.btc_vol_60_ratio,
            confidence=factors.confidence,
            impulse_ok=factors.impulse_ok,
            resonance_ok=factors.resonance_ok,
            volume_ok=factors.volume_ok,
            reason_codes=factors.reason_codes,
            new_event=new_event,
            just_confirmed=just_confirmed,
            just_exited=just_exited or (prev_state in {MT_MAJOR_UP, MT_MAJOR_DOWN} and state == MT_IDLE),
        )

    def _update_extrema(self, factors: MajorTrendSnapshot) -> None:
        # Peak/trough tracked from rolling now-price is filled by caller via book if needed.
        # Giveback uses median flip / opposite impulse / resonance loss; extrema optional.
        if factors.direction == DIR_UP or self.latch.direction == DIR_UP:
            if factors.btc_return_180s > self.latch.impulse:
                self.latch.impulse = factors.btc_return_180s
        if factors.direction == DIR_DOWN or self.latch.direction == DIR_DOWN:
            if factors.btc_return_180s < self.latch.impulse:
                self.latch.impulse = factors.btc_return_180s

    def _should_exit(self, factors: MajorTrendSnapshot) -> bool:
        """2% rolling impulse is NOT an exit. Hold until structure breaks."""
        if not factors.data_ok:
            return False
        want = self.latch.direction
        opp_thr = _impulse_thr()
        if want == DIR_UP and factors.btc_return_180s <= -opp_thr:
            return True
        if want == DIR_DOWN and factors.btc_return_180s >= opp_thr:
            return True
        med = factors.market_median_return
        flip = (want == DIR_UP and med < 0.0) or (want == DIR_DOWN and med > 0.0)
        res_gone = (
            factors.align_ratio < env_float("V5_MAJOR_TREND_HOLD_ALIGN", 0.40)
            or factors.aligned_count < env_int("V5_MAJOR_TREND_HOLD_ALIGNED", 6)
        )
        vol_dead = (
            factors.btc_volume_ratio < env_float("V5_MAJOR_TREND_HOLD_VOL", 1.0)
            and factors.market_volume_ratio < env_float("V5_MAJOR_TREND_HOLD_VOL", 1.0)
        )
        gb = abs(env_float("V5_MAJOR_TREND_GIVEBACK_RET", 0.008))
        giveback = False
        if want == DIR_UP:
            giveback = factors.btc_return_180s <= -gb
        elif want == DIR_DOWN:
            giveback = factors.btc_return_180s >= gb
        broken = flip or res_gone or giveback
        if not (broken or vol_dead):
            self.latch.exit_streak_s = 0.0
            return False
        dt = 0.0
        if self.latch.last_eval_ms and factors.as_of_ms:
            dt = max(0.0, (factors.as_of_ms - self.latch.last_eval_ms) / 1000.0)
        self.latch.exit_streak_s += dt if dt > 0 else 2.0
        need = env_float("V5_MAJOR_TREND_EXIT_HOLD_S", 20.0)
        return self.latch.exit_streak_s >= max(0.0, need)

    def _reset_idle(self) -> bool:
        was = self.latch.state != MT_IDLE
        self.latch = _Latch(last_impulse_ok=False)
        return was

    def seed_volume_hist(
        self,
        *,
        btc_180: Iterable[float] = (),
        mkt_180: Iterable[float] = (),
        btc_60: Iterable[float] = (),
        mkt_60: Iterable[float] = (),
    ) -> None:
        """Test helper: skip live warmup for volume ratios."""
        self._btc_vol_hist_180 = deque([float(x) for x in btc_180], maxlen=40)
        self._vol_hist_180 = deque([float(x) for x in mkt_180], maxlen=40)
        self._btc_vol_hist_60 = deque([float(x) for x in btc_60], maxlen=40)
        self._vol_hist_60 = deque([float(x) for x in mkt_60], maxlen=40)


def _ratio_vs_hist(current: float, hist: deque[float]) -> float:
    cur = float(current or 0.0)
    if cur <= 0:
        return 0.0
    vals = [float(x) for x in hist if float(x) > 0]
    if len(vals) >= 3:
        base = float(median(vals[:-1] if vals[-1] == cur else vals))
        if base <= 0:
            return 0.0
        return cur / base
    if len(vals) >= 1:
        base = float(vals[0]) if len(vals) == 1 else float(median(vals))
        if base <= 0:
            return 0.0
        return cur / base
    return 0.0


def _aligned_liquid(alts: list[SymbolWindow], direction: str) -> tuple[list[SymbolWindow], list[SymbolWindow]]:
    if direction not in {DIR_UP, DIR_DOWN} or not alts:
        return [], list(alts)
    vols = sorted(max(0.0, w.vol_180) for w in alts)
    med_v = float(median(vols)) if vols else 0.0
    total = sum(max(0.0, w.vol_180) for w in alts)
    min_share = env_float("V5_MAJOR_TREND_MIN_COIN_VOL_SHARE", 0.01)
    liquid: list[SymbolWindow] = []
    for w in alts:
        share = (w.vol_180 / total) if total > 0 else 0.0
        if w.vol_180 >= med_v * 0.15 or share >= min_share:
            liquid.append(w)
    if not liquid:
        liquid = list(alts)
    aligned: list[SymbolWindow] = []
    for w in liquid:
        if direction == DIR_UP and w.ret > 0:
            aligned.append(w)
        elif direction == DIR_DOWN and w.ret < 0:
            aligned.append(w)
    return aligned, liquid


def _majors_ok(windows: dict[str, SymbolWindow], direction: str) -> tuple[bool, str]:
    if direction not in {DIR_UP, DIR_DOWN}:
        return True, ""
    oppose = env_float("V5_MAJOR_TREND_MAJOR_MAX_OPPOSE", 0.005)
    missing = 0
    for sym in _majors():
        w = windows.get(sym)
        if w is None or not w.ready:
            missing += 1
            continue
        if direction == DIR_UP and w.ret <= -oppose:
            return False, f"major_oppose:{sym}={w.ret:.4f}"
        if direction == DIR_DOWN and w.ret >= oppose:
            return False, f"major_oppose:{sym}={w.ret:.4f}"
    if missing >= len(_majors()):
        return False, "majors_missing"
    return True, ""


def _new_event_id(direction: str, as_of_ms: int) -> str:
    tail = uuid.uuid4().hex[:8]
    return f"major_trend_{str(direction or 'NA').lower()}_{int(as_of_ms or 0)}_{tail}"
