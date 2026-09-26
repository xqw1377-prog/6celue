"""市价开/平仓对账：客户端报错后，用 clientOrderId / 持仓回读降低「超时但已成交」的假阴性。"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from exchange.binance_client import BinanceClient, OrderResult

_log = logging.getLogger(__name__)


def order_error_is_ambiguous(msg: str | None) -> bool:
    m = (msg or "").lower()
    keys = (
        "timeout",
        "timed out",
        "connection reset",
        "connection aborted",
        "temporarily",
        "temporar",
        "broken pipe",
        "ssl",
        "-1007",
        "disconnect",
        "cannot connect",
        "network is unreachable",
    )
    return any(k in m for k in keys)


def should_attempt_open_reconcile(msg: str | None) -> bool:
    if str(os.environ.get("V5_POST_ORDER_RECONCILE_ON_ERROR", "1") or "1").strip().lower() in {"0", "false", "no", "off"}:
        return False
    if order_error_is_ambiguous(msg):
        return True
    return str(os.environ.get("V5_RECONCILE_OPEN_ON_ANY_ERROR", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}


async def reconcile_market_open_order(
    client: Any,
    symbol: str,
    *,
    client_order_id: str,
    intended_long: bool,
    expected_qty: float,
    logger: logging.Logger | None = None,
) -> Any:
    """若交易所已成交但本地收到异常，返回补全后的 OrderResult；否则返回 None。"""
    lg = logger or _log
    delay = float(os.environ.get("V5_POST_ORDER_RECONCILE_DELAY_S", "0.35") or 0.35)
    if delay > 0:
        await asyncio.sleep(delay)

    coid = str(client_order_id or "").strip()
    if coid:
        try:
            hit = await client.lookup_filled_order_by_client_id(symbol, coid, limit=80)
        except Exception as e:
            lg.warning("[%s] reconcile: lookup order by client id failed: %s", symbol, e)
            hit = None
        if hit is not None and not getattr(hit, "error", None):
            lg.warning("[%s] reconcile: matched FILLED order clientOrderId=%s orderId=%s", symbol, coid, getattr(hit, "order_id", 0))
            return hit

    try:
        pos = await client.get_position(symbol)
    except Exception as e:
        lg.warning("[%s] reconcile: get_position failed: %s", symbol, e)
        return None

    if not pos:
        return None
    amt = float(pos.get("positionAmt", 0) or 0.0)
    if abs(amt) <= 1e-12:
        return None
    is_long = amt > 0.0
    if is_long != bool(intended_long):
        return None
    qty = abs(amt)
    exp = float(expected_qty or 0.0)
    if exp > 1e-12:
        ratio = qty / exp
        if ratio < 0.15 or ratio > 1.35:
            return None

    from exchange.binance_client import OrderResult

    ep = float(pos.get("entryPrice", 0) or 0.0)
    lg.warning(
        "[%s] reconcile: using exchange position qty=%.8f entry=%.8f (clientOrderId=%s)",
        symbol,
        qty,
        ep,
        coid or "-",
    )
    return OrderResult(
        order_id=0,
        symbol=str(symbol),
        side="BUY" if is_long else "SELL",
        order_type="MARKET",
        status="FILLED",
        price=ep,
        avg_price=ep,
        quantity=qty,
        executed_qty=qty,
        raw=dict(pos),
        error=None,
        client_order_id=coid,
    )


def should_attempt_close_reconcile(msg: str | None) -> bool:
    if str(os.environ.get("V5_POST_ORDER_RECONCILE_CLOSE", "1") or "1").strip().lower() in {"0", "false", "no", "off"}:
        return False
    if str(os.environ.get("V5_POST_ORDER_RECONCILE_ON_ERROR", "1") or "1").strip().lower() in {"0", "false", "no", "off"}:
        return False
    if order_error_is_ambiguous(msg):
        return True
    return str(os.environ.get("V5_RECONCILE_CLOSE_ON_ANY_ERROR", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}


async def reconcile_market_close_order(
    client: Any,
    symbol: str,
    *,
    client_order_id: str,
    logger: logging.Logger | None = None,
) -> Any:
    """平仓请求报错后：若 allOrders 已有 FILLED，或持仓已平，则返回可视为成功的 OrderResult。"""
    lg = logger or _log
    delay = float(os.environ.get("V5_POST_ORDER_RECONCILE_DELAY_S", "0.35") or 0.35)
    if delay > 0:
        await asyncio.sleep(delay)

    coid = str(client_order_id or "").strip()
    if coid:
        try:
            hit = await client.lookup_filled_order_by_client_id(symbol, coid, limit=80)
        except Exception as e:
            lg.warning("[%s] close reconcile: lookup failed: %s", symbol, e)
            hit = None
        if hit is not None and not getattr(hit, "error", None):
            if str(getattr(hit, "status", "") or "").upper() == "FILLED":
                lg.warning("[%s] close reconcile: FILLED clientOrderId=%s orderId=%s", symbol, coid, getattr(hit, "order_id", 0))
                return hit

    try:
        pos = await client.get_position(symbol)
    except Exception as e:
        lg.warning("[%s] close reconcile: get_position failed: %s", symbol, e)
        return None

    amt = 0.0 if not pos else float(pos.get("positionAmt", 0) or 0.0)
    if abs(amt) > 1e-8:
        return None

    from exchange.binance_client import OrderResult

    lg.warning("[%s] close reconcile: position already flat (order may have filled before error surfaced)", symbol)
    return OrderResult(
        order_id=0,
        symbol=str(symbol),
        side="",
        order_type="MARKET",
        status="FILLED",
        price=0.0,
        avg_price=0.0,
        quantity=0.0,
        executed_qty=0.0,
        raw=None,
        error=None,
        client_order_id=coid,
    )


def should_attempt_reduce_reconcile(msg: str | None) -> bool:
    if str(os.environ.get("V5_POST_ORDER_RECONCILE_REDUCE", "1") or "1").strip().lower() in {"0", "false", "no", "off"}:
        return False
    if str(os.environ.get("V5_POST_ORDER_RECONCILE_ON_ERROR", "1") or "1").strip().lower() in {"0", "false", "no", "off"}:
        return False
    if order_error_is_ambiguous(msg):
        return True
    return str(os.environ.get("V5_RECONCILE_REDUCE_ON_ANY_ERROR", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}


async def reconcile_reduce_market_order(
    client: Any,
    symbol: str,
    *,
    client_order_id: str,
    pre_qty_abs: float | None,
    reduce_ratio: float,
    logger: logging.Logger | None = None,
) -> Any:
    """减仓市价单报错后：优先按 clientOrderId 找 FILLED；否则用减仓前后仓位数量推断是否已成交。"""
    from exchange.binance_client import OrderResult

    lg = logger or _log
    delay = float(os.environ.get("V5_POST_ORDER_RECONCILE_DELAY_S", "0.35") or 0.35)
    if delay > 0:
        await asyncio.sleep(delay)

    coid = str(client_order_id or "").strip()
    if coid:
        try:
            hit = await client.lookup_filled_order_by_client_id(symbol, coid, limit=80)
        except Exception as e:
            lg.warning("[%s] reduce reconcile: lookup failed: %s", symbol, e)
            hit = None
        if hit is not None and not getattr(hit, "error", None):
            if str(getattr(hit, "status", "") or "").upper() == "FILLED":
                lg.warning("[%s] reduce reconcile: FILLED clientOrderId=%s", symbol, coid)
                return hit

    pre = float(pre_qty_abs or 0.0)
    if pre <= 1e-12:
        return None
    rr = max(0.0, min(1.0, float(reduce_ratio or 0.0)))
    if rr <= 0.0:
        return None
    exp_rem = pre * (1.0 - rr)
    tol = max(1e-8, pre * 0.05)

    try:
        pos = await client.get_position(symbol)
    except Exception as e:
        lg.warning("[%s] reduce reconcile: get_position failed: %s", symbol, e)
        return None
    if not pos:
        return None
    amt = float(pos.get("positionAmt", 0) or 0.0)
    new_abs = abs(amt)
    ok = False
    if rr >= 0.999:
        ok = new_abs <= max(1e-8, tol * 0.5)
    else:
        ok = abs(new_abs - exp_rem) <= tol

    if not ok:
        return None

    reduced = max(0.0, pre - new_abs)
    ep = float(pos.get("entryPrice", 0) or 0.0)
    lg.warning(
        "[%s] reduce reconcile: qty pre=%.8f now=%.8f ratio=%.4f (matched by position)",
        symbol,
        pre,
        new_abs,
        rr,
    )
    return OrderResult(
        order_id=0,
        symbol=str(symbol),
        side="",
        order_type="MARKET",
        status="FILLED",
        price=ep,
        avg_price=ep,
        quantity=reduced,
        executed_qty=reduced,
        raw=dict(pos),
        error=None,
        client_order_id=coid,
    )


def should_attempt_stop_reconcile(msg: str | None) -> bool:
    if str(os.environ.get("V5_POST_ORDER_RECONCILE_STOP", "1") or "1").strip().lower() in {"0", "false", "no", "off"}:
        return False
    if str(os.environ.get("V5_POST_ORDER_RECONCILE_ON_ERROR", "1") or "1").strip().lower() in {"0", "false", "no", "off"}:
        return False
    m = (msg or "").lower()
    if order_error_is_ambiguous(msg):
        return True
    if "verification failed" in m:
        return True
    return str(os.environ.get("V5_RECONCILE_STOP_ON_ANY_ERROR", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}


async def reconcile_stop_market_after_place_error(
    client: Any,
    symbol: str,
    *,
    side: str,
    position_side: str,
    stop_price: float,
    client_order_id: str = "",
    logger: logging.Logger | None = None,
) -> Any:
    """STOP_MARKET 下单返回 error 后：延迟再扫盘，若保护单已在交易所则视为成功。"""
    from exchange.binance_client import OrderResult

    lg = logger or _log
    delay = float(os.environ.get("V5_POST_ORDER_RECONCILE_DELAY_S", "0.35") or 0.35)
    if delay > 0:
        await asyncio.sleep(delay)
    try:
        ok = await client.verify_stop_market_order_present(
            symbol=symbol,
            side=str(side or ""),
            position_side=str(position_side or ""),
            stop_price=float(stop_price or 0.0),
            order_id=0,
            client_order_id=str(client_order_id or ""),
            max_attempts=4,
        )
    except Exception as e:
        lg.warning("[%s] stop reconcile: verify failed: %s", symbol, e)
        return None
    if not ok:
        return None
    lg.warning("[%s] stop reconcile: STOP_MARKET present on exchange (post-error)", symbol)
    return OrderResult(
        order_id=0,
        symbol=str(symbol),
        side=str(side or ""),
        order_type="STOP_MARKET",
        status="NEW",
        price=0.0,
        avg_price=0.0,
        quantity=0.0,
        executed_qty=0.0,
        raw=None,
        error=None,
        client_order_id=str(client_order_id or ""),
    )


def should_attempt_tp_reconcile(msg: str | None) -> bool:
    if str(os.environ.get("V5_POST_ORDER_RECONCILE_TP", "1") or "1").strip().lower() in {"0", "false", "no", "off"}:
        return False
    if str(os.environ.get("V5_POST_ORDER_RECONCILE_ON_ERROR", "1") or "1").strip().lower() in {"0", "false", "no", "off"}:
        return False
    m = (msg or "").lower()
    if order_error_is_ambiguous(msg):
        return True
    if "verification failed" in m:
        return True
    return str(os.environ.get("V5_RECONCILE_TP_ON_ANY_ERROR", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}


async def reconcile_take_profit_market_after_place_error(
    client: Any,
    symbol: str,
    *,
    side: str,
    position_side: str,
    trigger_price: float,
    client_order_id: str = "",
    logger: logging.Logger | None = None,
) -> Any:
    """TAKE_PROFIT_MARKET 下单返回 error 后：延迟再扫盘，若止盈条件单已在交易所则视为成功。"""
    from exchange.binance_client import OrderResult

    lg = logger or _log
    delay = float(os.environ.get("V5_POST_ORDER_RECONCILE_DELAY_S", "0.35") or 0.35)
    if delay > 0:
        await asyncio.sleep(delay)
    try:
        ok = await client.verify_take_profit_market_order_present(
            symbol=symbol,
            side=str(side or ""),
            position_side=str(position_side or ""),
            trigger_price=float(trigger_price or 0.0),
            order_id=0,
            client_order_id=str(client_order_id or ""),
            max_attempts=4,
        )
    except Exception as e:
        lg.warning("[%s] tp reconcile: verify failed: %s", symbol, e)
        return None
    if not ok:
        return None
    lg.warning("[%s] tp reconcile: TAKE_PROFIT_MARKET present on exchange (post-error)", symbol)
    return OrderResult(
        order_id=0,
        symbol=str(symbol),
        side=str(side or ""),
        order_type="TAKE_PROFIT_MARKET",
        status="NEW",
        price=0.0,
        avg_price=0.0,
        quantity=0.0,
        executed_qty=0.0,
        raw=None,
        error=None,
        client_order_id=str(client_order_id or ""),
    )
