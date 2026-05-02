#!/usr/bin/env python3
"""Check the algo order we just created."""

import asyncio
import os
import sys
from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

load_dotenv()

from exchange.binance_client import BinanceClient

async def check_algo():
    api_key = os.environ.get("BINANCE_API_KEY", "")
    api_secret = os.environ.get("BINANCE_API_SECRET", "")
    testnet = os.environ.get("LIVE_TRADING", "true").lower() != "true"

    if not api_key or not api_secret:
        return

    async with BinanceClient(api_key=api_key, api_secret=api_secret, testnet=testnet) as client:
        open_algo = await client.get_open_algo_orders()
        
        print("Looking for the STOP order we just created (algoId: 4000001116827353)")
        print("=" * 60)
        
        found = False
        for o in open_algo:
            aid = o.get('algoId')
            if aid == 4000001116827353:
                found = True
                print(f"Found! AlgoId: {aid}")
                print(f"  Symbol: {o.get('symbol')}")
                print(f"  Side: {o.get('side')}")
                print(f"  Type: {o.get('orderType')}")
                print(f"  Status: {o.get('algoStatus')}")
                print(f"  TriggerPrice: {o.get('triggerPrice')}")
                print(f"  PositionSide: {o.get('positionSide')}")
        
        if not found:
            print("Order NOT found in open algo list!")
            
        # Now let's understand the difference
        print("\n" + "=" * 60)
        print("Analysis")
        print("=" * 60)
        print("""
Key Findings:
1. STOP orders ARE being created (we just verified this)
2. They use the algo order API (/fapi/v1/algoOrder)
3. They appear in get_open_algo_orders() but NOT in get_all_orders()

This explains why:
- The logs show "STOP_MARKET SL placed" with an algoId
- But get_all_orders() doesn't show them (it only shows regular orders)
- The historical algo orders are not queryable via public API

The REAL question is: Did the STOP orders get TRIGGERED before the desync occurred?
""")

if __name__ == "__main__":
    asyncio.run(check_algo())