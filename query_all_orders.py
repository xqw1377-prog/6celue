#!/usr/bin/env python3
"""Query Binance for all orders (not just recent) to find STOP orders."""

import asyncio
import os
import sys
from datetime import datetime
from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

load_dotenv()

from exchange.binance_client import BinanceClient

async def query_all_orders_for_symbols():
    api_key = os.environ.get("BINANCE_API_KEY", "")
    api_secret = os.environ.get("BINANCE_API_SECRET", "")
    testnet = os.environ.get("LIVE_TRADING", "true").lower() != "true"
    
    if not api_key or not api_secret:
        print("Error: BINANCE_API_KEY and BINANCE_API_SECRET required")
        return
    
    async with BinanceClient(api_key=api_key, api_secret=api_secret, testnet=testnet) as client:
        # Query for more orders with larger limit
        for symbol in ["XLMUSDT", "ZECUSDT"]:
            print(f"\n{'='*60}")
            print(f"{symbol} ALL Orders (limit=500)")
            print(f"{'='*60}")
            
            orders = await client.get_all_orders(symbol, limit=500)
            print(f"Total orders: {len(orders)}")
            
            # Filter for specific time range around April 19, 2026
            # Convert April 19, 2026 timestamps
            start_ts = int(datetime(2026, 4, 19, 0, 0, 0).timestamp() * 1000)
            end_ts = int(datetime(2026, 4, 20, 0, 0, 0).timestamp() * 1000)
            
            print(f"\nFiltering for: 2026-04-19")
            
            filtered_orders = [
                o for o in orders 
                if start_ts <= o.get('time', 0) <= end_ts
            ]
            
            print(f"Orders in range: {len(filtered_orders)}")
            
            for o in filtered_orders:
                order_type = o.get('type', '')
                status = o.get('status', '')
                side = o.get('side', '')
                stop_price = o.get('stopPrice', 0)
                
                print(f"\n  OrderId: {o.get('orderId')}")
                print(f"    Type: {order_type} | Side: {side} | Status: {status}")
                print(f"    Price: {o.get('price')} | Stop: {stop_price}")
                print(f"    OrigQty: {o.get('origQty')} | ExecQty: {o.get('executedQty')}")
                print(f"    Time: {datetime.fromtimestamp(o.get('time', 0)/1000)}")
                print(f"    UpdateTime: {datetime.fromtimestamp(o.get('updateTime', 0)/1000)}")

if __name__ == "__main__":
    asyncio.run(query_all_orders_for_symbols())