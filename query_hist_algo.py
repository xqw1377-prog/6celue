#!/usr/bin/env python3
"""Query historical algo orders to verify if STOP orders were ever created."""

import asyncio
import os
import sys
from datetime import datetime
from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

load_dotenv()

from exchange.binance_client import BinanceClient

async def query_historical_algo():
    api_key = os.environ.get("BINANCE_API_KEY", "")
    api_secret = os.environ.get("BINANCE_API_SECRET", "")
    testnet = os.environ.get("LIVE_TRADING", "true").lower() != "true"

    if not api_key or not api_secret:
        print("Error: BINANCE_API_KEY and BINANCE_API_SECRET required")
        return

    async with BinanceClient(api_key=api_key, api_secret=api_secret, testnet=testnet) as client:
        # Check the specific algo IDs from the logs
        target_algo_ids = [
            4000001115985511,  # XLM #1 STOP
            4000001116346112,  # XLM #2 STOP
            4000001116416143,  # ZEC STOP
            4000001116416487,  # ETC - current open
            4000001115985511,
        ]
        
        # Use the algo order endpoint to query
        # Unfortunately Binance doesn't have a direct "get algo order by ID" API
        # We need to query all and filter
        
        print("=" * 60)
        print("Checking if specific algo orders exist...")
        print("=" * 60)
        
        # Query all historical algo orders - there's no direct API for this
        # But we can check the open algo orders for comparison
        
        open_algo = await client.get_open_algo_orders()
        open_algo_ids = {o.get('algoId') for o in open_algo}
        
        print(f"\nCurrent open algo IDs: {sorted(open_algo_ids)}")
        print(f"\nSearching for target IDs in open list:")
        for tid in target_algo_ids:
            if tid in open_algo_ids:
                print(f"  Found: {tid}")
            else:
                print(f"  NOT found: {tid}")
        
        # Also check if there's an endpoint for historical algo orders
        # In Binance API, we can only see open algo orders
        
        print("\n" + "=" * 60)
        print("Key Finding Analysis")
        print("=" * 60)
        
        # The fact that no STOP orders appear in allOrders is very telling
        print("""
Key Evidence from Previous Queries:
1. XLM allOrders shows only: MARKET (open), LIMIT (close), MARKET (open), LIMIT (close)
2. ZEC allOrders shows only: LIMIT (open), MARKET (close), LIMIT (open)
3. NO STOP orders ever appear in the order history

This means the STOP orders were NEVER successfully created at Binance level,
even though the code logged "STOP_MARKET SL placed".

Possible reasons:
- API returned success but order wasn't actually created
- Order was created but immediately expired/cancelled
- Some race condition between order placement and confirmation
""")

if __name__ == "__main__":
    asyncio.run(query_historical_algo())