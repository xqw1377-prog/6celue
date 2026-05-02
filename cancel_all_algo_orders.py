#!/usr/bin/env python3

import asyncio
import os
import sys
from collections import Counter
from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

load_dotenv()

from exchange.binance_client import BinanceClient


async def main() -> None:
    api_key = os.environ.get("BINANCE_API_KEY", "")
    api_secret = os.environ.get("BINANCE_API_SECRET", "")
    testnet = os.environ.get("LIVE_TRADING", "true").lower() != "true"

    if not api_key or not api_secret:
        print("Error: BINANCE_API_KEY and BINANCE_API_SECRET required")
        return

    async with BinanceClient(api_key=api_key, api_secret=api_secret, testnet=testnet) as client:
        open_algo = await client.get_open_algo_orders()
        total = len(open_algo)
        print(f"Open algo orders before cleanup: {total}")
        if not open_algo:
            return

        by_symbol = Counter(str(o.get("symbol", "") or "UNKNOWN") for o in open_algo)
        print("By symbol before cleanup:")
        for symbol, count in sorted(by_symbol.items()):
            print(f"  {symbol}: {count}")

        success = 0
        failed = 0
        for order in open_algo:
            symbol = str(order.get("symbol", "") or "")
            algo_id = int(order.get("algoId", 0) or 0)
            client_algo_id = str(order.get("clientAlgoId", "") or "")
            order_type = str(order.get("type", order.get("orderType", "")) or "")

            if not symbol:
                print(f"SKIP missing symbol algoId={algo_id} clientAlgoId={client_algo_id} type={order_type}")
                failed += 1
                continue

            try:
                await client.cancel_algo_order(
                    symbol=symbol,
                    algo_id=algo_id if algo_id > 0 else None,
                    client_algo_id=client_algo_id or None,
                )
                print(f"OK   {symbol} algoId={algo_id} clientAlgoId={client_algo_id} type={order_type}")
                success += 1
            except Exception as e:
                print(f"FAIL {symbol} algoId={algo_id} clientAlgoId={client_algo_id} type={order_type} err={e}")
                failed += 1

        remaining = await client.get_open_algo_orders()
        remain_total = len(remaining)
        remain_by_symbol = Counter(str(o.get("symbol", "") or "UNKNOWN") for o in remaining)

        print("\nCleanup summary:")
        print(f"  Success: {success}")
        print(f"  Failed: {failed}")
        print(f"  Remaining open algo orders: {remain_total}")
        if remain_total:
            print("Remaining by symbol:")
            for symbol, count in sorted(remain_by_symbol.items()):
                print(f"  {symbol}: {count}")


if __name__ == "__main__":
    asyncio.run(main())
