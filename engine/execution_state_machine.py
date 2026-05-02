"""Unified Execution State Machine - for both live and replay."""

from enum import Enum
from dataclasses import dataclass
from typing import Callable
import time


class ExecutionEvent(Enum):
    INTENT_CREATED = "INTENT_CREATED"
    ORDER_SUBMITTED = "ORDER_SUBMITTED"
    ORDER_FILLED = "ORDER_FILLED"
    PARTIAL_FILL = "PARTIAL_FILL"
    STOP_PLACED = "STOP_PLACED"
    POSITION_CLOSED = "POSITION_CLOSED"
    ORDER_REJECTED = "ORDER_REJECTED"
    ORDER_FAILED = "ORDER_FAILED"


@dataclass
class ExecutionState:
    event: ExecutionEvent
    timestamp: float
    coin: str
    side: str  # LONG or SHORT
    order_id: str = ""
    client_order_id: str = ""
    reason: str = ""
    fill_price: float = 0.0
    fill_qty: float = 0.0


class ExecutionStateMachine:
    """Unified state machine for trade execution."""
    
    def __init__(self, logger=None, client=None):
        self.logger = logger
        self.client = client
        self.events: list[ExecutionState] = []
    
    def check_gate(self, gate_type: str, *args) -> tuple[bool, str]:
        """Check a gate condition. Returns (pass, reason)."""
        if gate_type == "duplicate_open":
            return self._check_duplicate_open(*args)
        elif gate_type == "btc_master":
            return self._check_btc_master(*args)
        elif gate_type == "stop_loss":
            return self._check_stop_loss_placement(*args)
        return (True, "")
    
    def _check_duplicate_open(self, existing_side: str, existing_amt: float) -> tuple[bool, str]:
        if existing_side and existing_amt > 0:
            return (False, f"DuplicateOpen:exchange already {existing_side} qty={existing_amt:.6f}")
        return (True, "")
    
    def _check_btc_master(self, btc_ready: bool, ema50: float, ema200: float, valid_bars: int) -> tuple[bool, str]:
        if not btc_ready and valid_bars < 200:
            return (False, "BTC_MASTER_NOT_READY")
        return (True, "")
    
    def _check_stop_loss_placement(self, error: str) -> tuple[bool, str]:
        if error:
            return (False, f"StopLossPlacementFailed:{error}")
        return (True, "")
    
    def record_event(self, event: ExecutionEvent, coin: str, side: str, **kwargs):
        """Record an execution event."""
        es = ExecutionState(
            event=event,
            timestamp=time.time(),
            coin=coin,
            side=side,
            **kwargs
        )
        self.events.append(es)
        return es
    
    def get_event_sequence(self, client_order_id: str = "") -> list[ExecutionState]:
        """Get events for a specific order."""
        if client_order_id:
            return [e for e in self.events if e.client_order_id == client_order_id]
        return self.events
    
    def validate_gate_decisions(self, live_events: list, replay_events: list) -> dict:
        """Compare gate decisions between live and replay."""
        mismatches = []
        
        for le in live_events:
            # Find matching replay event
            matching = [re for re in replay_events if re.client_order_id == le.client_order_id]
            if not matching:
                continue
            
            if le.event != matching[0].event:
                mismatches.append({
                    "order_id": le.client_order_id,
                    "live_event": le.event.value,
                    "replay_event": matching[0].event.value,
                    "reason": le.reason,
                })
        
        return {
            "total": len(live_events),
            "gate_mismatches": len(mismatches),
            "gate_decision_match_rate": round((len(live_events) - len(mismatches)) / len(live_events) * 100, 2) if live_events else 100,
            "details": mismatches[:10],
        }
    
    def can_open_position(
        self,
        coin: str,
        new_side: str,
        existing_side: str,
        existing_amt: float,
        btc_ready: bool = True,
        ema50: float = 0.0,
        ema200: float = 0.0,
        valid_bars: int = 1000,
    ) -> tuple[bool, str]:
        """Check all gates before opening a position."""
        # Gate 1: duplicate position
        pass_duplicate, reason_dup = self._check_duplicate_open(existing_side, existing_amt)
        if not pass_duplicate:
            self.record_event(ExecutionEvent.ORDER_REJECTED, coin, new_side, reason=reason_dup)
            return (False, reason_dup)
        
        # Gate 2: BTC master
        if coin != "BTC":
            pass_btc, reason_btc = self._check_btc_master(btc_ready, ema50, ema200, valid_bars)
            if not pass_btc:
                self.record_event(ExecutionEvent.ORDER_REJECTED, coin, new_side, reason=reason_btc)
                return (False, reason_btc)
        
        return (True, "")
    
    def record_intent(self, coin: str, side: str, client_order_id: str = "") -> ExecutionState:
        """Record INTENT_CREATED event."""
        return self.record_event(ExecutionEvent.INTENT_CREATED, coin, side, client_order_id=client_order_id)
    
    def record_submitted(self, coin: str, side: str, client_order_id: str = "") -> ExecutionState:
        """Record ORDER_SUBMITTED event."""
        return self.record_event(ExecutionEvent.ORDER_SUBMITTED, coin, side, client_order_id=client_order_id)
    
    def record_filled(
        self,
        coin: str,
        side: str,
        client_order_id: str,
        fill_price: float,
        fill_qty: float,
    ) -> ExecutionState:
        """Record ORDER_FILLED event."""
        return self.record_event(
            ExecutionEvent.ORDER_FILLED,
            coin,
            side,
            client_order_id=client_order_id,
            fill_price=fill_price,
            fill_qty=fill_qty,
        )
    
    def record_stop_placed(self, coin: str, side: str, client_order_id: str = "") -> ExecutionState:
        """Record STOP_PLACED event."""
        return self.record_event(ExecutionEvent.STOP_PLACED, coin, side, client_order_id=client_order_id)
    
    def record_closed(
        self,
        coin: str,
        side: str,
        client_order_id: str = "",
        fill_price: float = 0.0,
        fill_qty: float = 0.0,
    ) -> ExecutionState:
        """Record POSITION_CLOSED event."""
        return self.record_event(
            ExecutionEvent.POSITION_CLOSED,
            coin,
            side,
            client_order_id=client_order_id,
            fill_price=fill_price,
            fill_qty=fill_qty,
        )
    
    def record_rejected(self, coin: str, side: str, reason: str) -> ExecutionState:
        """Record ORDER_REJECTED event."""
        return self.record_event(ExecutionEvent.ORDER_REJECTED, coin, side, reason=reason)
    
    def record_failed(self, coin: str, side: str, reason: str) -> ExecutionState:
        """Record ORDER_FAILED event."""
        return self.record_event(ExecutionEvent.ORDER_FAILED, coin, side, reason=reason)