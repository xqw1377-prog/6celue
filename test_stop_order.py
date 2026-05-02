#!/usr/bin/env python3
"""Test placing a STOP_MARKET order and see the exact API response."""

import asyncio
import os
import sys
from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

load_dotenv()

from exchange.binance_client import BinanceClient

async def test_stop_order():
    api_key = os.environ.get("BINANCE_API_KEY", "")
    api_secret = os.environ.get("BINANCE_API_SECRET", "")
    testnet = os.environ.get("LIVE_TRADING", "true").lower() != "true"

    if not api_key or not api_secret:
        print("Error: BINANCE_API_KEY and BINANCE_API_SECRET required")
        return

    async with BinanceClient(api_key=api_key, api_secret=api_secret, testnet=testnet) as client:
        # Try to place a STOP_MARKET order for XLM
        # Use a far-out stop price that won't trigger
        print("Testing STOP_MARKET order placement...")
        print("=" * 60)
        
        # Get current price first
        current_price = await client.get_ticker_price("XLMUSDT")
        print(f"Current XLM price: {current_price}")
        
        # Place a test STOP order with far out price
        result = await client.place_stop_market_order(
            symbol="XLMUSDT",
            side="BUY",  # For SHORT position, we buy to close
            quantity=1,  # Very small qty
            stop_price=current_price * 1.5,  # 50% above current
            position_side="SHORT",
        )
        
        print(f"\nResult:")
        print(f"  order_id: {result.order_id}")
        print(f"  error: {result.error}")
        print(f"  status: {result.status}")
        print(f"  type: {result.order_type}")
        print(f"  side: {result.side}")
        print(f"  raw: {result.raw}")

if __name__ == "__main__":
    asyncio.run(test_stop_order())