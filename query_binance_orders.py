#!/usr/bin/env python3
"""Query Binance for order history to verify what happened to the 3 losing trades."""

import asyncio
import os
import sys
from datetime import datetime
from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Load .env file
load_dotenv()

from exchange.binance_client import BinanceClient

async def query_order_history():
    api_key = os.environ.get("BINANCE_API_KEY", "")
    api_secret = os.environ.get("BINANCE_API_SECRET", "")
    testnet = os.environ.get("LIVE_TRADING", "true").lower() != "true"
    
    if not api_key or not api_secret:
        print("Error: BINANCE_API_KEY and BINANCE_API_SECRET required")
        return
    
    async with BinanceClient(api_key=api_key, api_secret=api_secret, testnet=testnet) as client:
        # Query for XLM orders around the time of the 2 losing trades
        # Trade 1: entry at 04:39:02 on 2026-04-19, orderId 21381805100
        # Trade 2: entry at 06:06:02 on 2026-04-19, orderId 21382311022
        
        print("=" * 60)
        print("XLMUSDT Order History Query")
        print("=" * 60)
        
        # Get all orders for XLM - need to get enough to cover the time period
        all_orders = await client.get_all_orders("XLMUSDT", limit=100)
        print(f"\nTotal orders fetched: {len(all_orders)}")
        
        # Find specific orders
        target_order_ids = [21381805100, 21382311022]
        
        print("\n--- Looking for target orders ---")
        for order in all_orders:
            oid = order.get("orderId")
            if oid in target_order_ids:
                print(f"\nOrder ID: {oid}")
                print(f"  Symbol: {order.get('symbol')}")
                print(f"  Side: {order.get('side')}")
                print(f"  Type: {order.get('type')}")
                print(f"  Status: {order.get('status')}")
                print(f"  Price: {order.get('price')}")
                print(f"  Stop Price: {order.get('stopPrice')}")
                print(f"  Orig Qty: {order.get('origQty')}")
                print(f"  Exec Qty: {order.get('executedQty')}")
                print(f"  Time: {datetime.fromtimestamp(order.get('time', 0)/1000)}")
                print(f"  Update Time: {datetime.fromtimestamp(order.get('updateTime', 0)/1000)}")
        
        # Get user trades
        print("\n" + "=" * 60)
        print("XLMUSDT User Trades (last 100)")
        print("=" * 60)
        
        user_trades = await client.get_user_trades("XLMUSDT", limit=100)
        print(f"\nTotal trades fetched: {len(user_trades)}")
        
        # Find the specific trades by order ID
        print("\n--- Looking for target trades ---")
        target_trade_ids = [21381805100, 21382311022, 799178372834]
        
        for trade in user_trades:
            oid = trade.get("orderId")
            if oid in target_trade_ids:
                print(f"\nTrade Order ID: {oid}")
                print(f"  Symbol: {trade.get('symbol')}")
                print(f"  Side: {trade.get('side')}")
                print(f"  Order Side: {trade.get('orderSide')}")
                print(f"  Price: {trade.get('price')}")
                print(f"  Qty: {trade.get('qty')}")
                print(f"  Commission: {trade.get('commission')}")
                print(f"  Realized PnL: {trade.get('realizedPnl')}")
                print(f"  Time: {datetime.fromtimestamp(trade.get('time', 0)/1000)}")
                print(f"  Order ID: {trade.get('orderId')}")
                print(f"  Trade ID: {trade.get('tradeId')}")
        
        # Also query for ZEC
        print("\n" + "=" * 60)
        print("ZECUSDT Order History Query")
        print("=" * 60)
        
        zec_orders = await client.get_all_orders("ZECUSDT", limit=100)
        print(f"\nTotal orders fetched: {len(zec_orders)}")
        
        # Find the ZEC order
        zec_target_id = 799178372834
        print("\n--- Looking for ZEC order ---")
        for order in zec_orders:
            oid = order.get("orderId")
            if oid == zec_target_id:
                print(f"\nOrder ID: {oid}")
                print(f"  Symbol: {order.get('symbol')}")
                print(f"  Side: {order.get('side')}")
                print(f"  Type: {order.get('type')}")
                print(f"  Status: {order.get('status')}")
                print(f"  Price: {order.get('price')}")
                print(f"  Stop Price: {order.get('stopPrice')}")
                print(f"  Orig Qty: {order.get('origQty')}")
                print(f"  Exec Qty: {order.get('executedQty')}")
                print(f"  Time: {datetime.fromtimestamp(order.get('time', 0)/1000)}")
                print(f"  Update Time: {datetime.fromtimestamp(order.get('updateTime', 0)/1000)}")
        
        # Check ZEC user trades
        print("\n--- ZEC User Trades ---")
        zec_trades = await client.get_user_trades("ZECUSDT", limit=100)
        print(f"Total trades: {len(zec_trades)}")
        
        for trade in zec_trades:
            oid = trade.get("orderId")
            if oid == zec_target_id:
                print(f"\nTrade Order ID: {oid}")
                print(f"  Symbol: {trade.get('symbol')}")
                print(f"  Side: {trade.get('side')}")
                print(f"  Price: {trade.get('price')}")
                print(f"  Qty: {trade.get('qty')}")
                print(f"  Realized PnL: {trade.get('realizedPnl')}")
                print(f"  Time: {datetime.fromtimestamp(trade.get('time', 0)/1000)}")

if __name__ == "__main__":
    asyncio.run(query_order_history())