#!/usr/bin/env python3
"""Query Binance for open algo orders to verify if STOP orders were created."""

import asyncio
import os
import sys
from datetime import datetime
from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

load_dotenv()

from exchange.binance_client import BinanceClient

async def query_open_algo_orders():
    api_key = os.environ.get("BINANCE_API_KEY", "")
    api_secret = os.environ.get("BINANCE_API_SECRET", "")
    testnet = os.environ.get("LIVE_TRADING", "true").lower() != "true"

    if not api_key or not api_secret:
        print("Error: BINANCE_API_KEY and BINANCE_API_SECRET required")
        return

    async with BinanceClient(api_key=api_key, api_secret=api_secret, testnet=testnet) as client:
        # Get all open algo orders
        print("=" * 60)
        print("Open Algo Orders (STOP, TRAILING, etc.)")
        print("=" * 60)

        open_algo = await client.get_open_algo_orders()
        print(f"\nTotal open algo orders: {len(open_algo)}")

        if open_algo:
            for order in open_algo:
                print(f"\n  AlgoId: {order.get('algoId')}")
                print(f"    Symbol: {order.get('symbol')}")
                print(f"    Side: {order.get('side')}")
                print(f"    Type: {order.get('type')}")
                print(f"    Status: {order.get('algoStatus')}")
                print(f"    Price: {order.get('price')}")
                print(f"    Stop Price: {order.get('stopPrice')}")
                print(f"    Qty: {order.get('qty')}")
                print(f"    Time: {datetime.fromtimestamp(order.get('time', 0)/1000)}")
        else:
            print("\nNo open algo orders currently.")

        # Also check regular open orders
        print("\n" + "=" * 60)
        print("Regular Open Orders")
        print("=" * 60)

        # Get open orders for XLM and ZEC
        for symbol in ["XLMUSDT", "ZECUSDT"]:
            open_orders = await client.get_open_orders(symbol)
            print(f"\n{symbol} open orders: {len(open_orders)}")
            for o in open_orders:
                print(f"  OrderId: {o.get('orderId')}, Type: {o.get('type')}, Side: {o.get('side')}, Status: {o.get('status')}")

if __name__ == "__main__":
    asyncio.run(query_open_algo_orders())