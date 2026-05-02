"""Gate check functions for both live and replay.

抽离 main_v5.py 中的风控门控逻辑，让 replay 也能调用相同的 gate 检查。
"""

from typing import Tuple


def check_duplicate_open(existing_side: str, existing_amt: float) -> Tuple[bool, str]:
    """检查是否重复开仓（交易所已持有同名仓位）"""
    if existing_side and existing_amt > 0:
        return (False, f"DuplicateOpen:exchange already {existing_side} qty={abs(existing_amt):.6f}")
    return (True, "")


def check_btc_master(
    coin: str,
    btc_ready: bool,
    ema50: float,
    ema200: float,
    valid_bars: int,
) -> Tuple[bool, str]:
    """检查 BTC_MASTER 是否ready"""
    if coin != "BTC" and not btc_ready and valid_bars < 200:
        return (False, "BTC_MASTER_NOT_READY")
    return (True, "")


def check_min_notional(qty: float, price: float, min_notional: float = 20.0) -> Tuple[bool, str]:
    """检查名义金额是否满足最小要求"""
    notional = qty * price
    if notional < min_notional:
        return (False, f"MinNotionalTooHigh:{min_notional}")
    return (True, "")


def check_stop_loss_placement(error: str) -> Tuple[bool, str]:
    """检查止损单是否挂成功"""
    if error:
        return (False, f"StopLossPlacementFailed:{error}")
    return (True, "")


def check_all_gates(
    coin: str,
    new_side: str,
    existing_side: str,
    existing_amt: float,
    btc_ready: bool = True,
    ema50: float = 0.0,
    ema200: float = 0.0,
    valid_bars: int = 1000,
    sl_error: str = "",
    qty: float = 0.0,
    price: float = 0.0,
    min_notional: float = 20.0,
) -> Tuple[bool, str]:
    """综合检查所有 gate
    
    Returns: (pass, first_failure_reason)
    """
    # Gate 1: duplicate position
    pass_dup, reason_dup = check_duplicate_open(existing_side, existing_amt)
    if not pass_dup:
        return (False, reason_dup)
    
    # Gate 2: BTC master
    pass_btc, reason_btc = check_btc_master(coin, btc_ready, ema50, ema200, valid_bars)
    if not pass_btc:
        return (False, reason_btc)
    
    # Gate 3: min notional
    pass_min, reason_min = check_min_notional(qty, price, min_notional)
    if not pass_min:
        return (False, reason_min)
    
    # Gate 4: stop loss placement
    pass_sl, reason_sl = check_stop_loss_placement(sl_error)
    if not pass_sl:
        return (False, reason_sl)
    
    return (True, "")


# Gate决策一致的记录（在replay中使用）
def record_gate_decision(
    gate_type: str,
    passed: bool,
    reason: str,
    context: dict,
) -> dict:
    """记录一次 gate 决策，用于后续对账"""
    return {
        "gate_type": gate_type,
        "passed": passed,
        "reason": reason,
        "coin": context.get("coin", ""),
        "side": context.get("side", ""),
        "timestamp": context.get("timestamp", 0),
    }