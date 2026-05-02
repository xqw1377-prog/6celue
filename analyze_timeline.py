#!/usr/bin/env python3
"""Analyze the timeline between open and close for XLM trade 1."""

import asyncio
import os
import sys
from datetime import datetime
from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

load_dotenv()

from exchange.binance_client import BinanceClient

async def analyze_timeline():
    api_key = os.environ.get("BINANCE_API_KEY", "")
    api_secret = os.environ.get("BINANCE_API_SECRET", "")
    testnet = os.environ.get("LIVE_TRADING", "true").lower() != "true"

    if not api_key or not api_secret:
        return

    async with BinanceClient(api_key=api_key, api_secret=api_secret, testnet=testnet) as client:
        trades = await client.get_user_trades("XLMUSDT", limit=100)
        
        print("=" * 60)
        print("XLM Trade Timeline Analysis")
        print("=" * 60)
        
        # Find the specific trade by order ID
        for t in trades:
            oid = t.get('orderId')
            if oid in [21381747164, 21381805100]:
                print(f"\nOrder ID: {oid}")
                print(f"  Side: {t.get('side')}")
                print(f"  Price: {t.get('price')}")
                print(f"  Qty: {t.get('qty')}")
                print(f"  Commission: {t.get('commission')}")
                print(f"  Realized PnL: {t.get('realizedPnl')}")
                print(f"  Time: {datetime.fromtimestamp(t.get('time', 0)/1000)}")
                print(f"  Order Create Time: {t.get('orderCreateTime')}")
                print(f"  Transaction Time: {t.get('transactionTime')}")
        
        # Now let's understand the flow:
        # Open: 04:39:02 - OrderId 21381747164 (MARKET SELL)
        # Close: 04:54:02 - OrderId 21381805100 (LIMIT BUY)
        
        print("\n" + "=" * 60)
        print("Key Timeline:")
        print("=" * 60)
        print("""
Order 21381747164 (OPEN):
  Type: MARKET
  Side: SELL
  Time: 04:39:02.695000
  
Order 21381805100 (CLOSE):
  Type: LIMIT  
  Side: BUY
  Time: 04:54:02.081000
  
Time difference: ~15 minutes

But wait - the open was at 04:39:02 and close at 04:54:02
That's 15 minutes apart!

The close was a LIMIT order, NOT a STOP trigger.
This means the position was closed manually or by some other mechanism,
NOT by the stop-loss being triggered.

Key insight: The position existed for 15 minutes, price moved from 
0.1691 to 0.1699 (up 0.5%), then was closed. The stop was at 0.1714
which was never reached.

The mystery: What closed the position at 04:54:02?
""")

if __name__ == "__main__":
    asyncio.run(analyze_timeline())