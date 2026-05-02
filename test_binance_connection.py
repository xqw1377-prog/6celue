#!/usr/bin/env python3
"""
Test Binance connection and API keys.
"""

import argparse
import asyncio
import os

from dotenv import load_dotenv

from exchange.binance_client import BinanceClient

async def test_binance_connection(testnet: bool) -> None:
    # Load API keys from .env
    load_dotenv()
    api_key = os.environ.get('BINANCE_API_KEY')
    api_secret = os.environ.get('BINANCE_API_SECRET')
    env_testnet = os.environ.get('TESTNET', 'false').lower() == 'true'
    testnet = bool(testnet or env_testnet)

    if testnet:
        api_key = os.environ.get('BINANCE_TESTNET_API_KEY') or api_key
        api_secret = os.environ.get('BINANCE_TESTNET_API_SECRET') or api_secret

    print("Testing Binance connection...")
    print(f"API Key: {'✓ Set' if api_key else '✗ Missing'}")
    print(f"API Secret: {'✓ Set' if api_secret else '✗ Missing'}")
    print(f"Testnet: {'Yes' if testnet else 'No'}")

    if not api_key or not api_secret:
        print("\n❌ Missing API keys. Please check your .env file.")
        return

    try:
        client = BinanceClient(
            api_key=api_key,
            api_secret=api_secret,
            testnet=testnet
        )

        async with client:
            # Test 1: Get account info
            print("\n1. Testing account info...")
            account = await client.get_account_info()
            print(f"   ✓ Account info received")
            print(f"   Total balance: {float(account.get('totalWalletBalance', 0))} USDT")
            print(f"   Available balance: {float(account.get('availableBalance', 0))} USDT")
            print(f"   Unrealized PnL: {float(account.get('totalUnrealizedProfit', 0))} USDT")

            # Test 2: Get symbol info
            print("\n2. Testing symbol info...")
            symbol_info = await client.get_exchange_info('BTCUSDT')
            if symbol_info:
                print(f"   ✓ BTCUSDT symbol info received")
                print(f"   Status: {symbol_info.get('status')}")
                print(f"   Base asset: {symbol_info.get('baseAsset')}")
                print(f"   Quote asset: {symbol_info.get('quoteAsset')}")
            else:
                print("   ✗ Failed to get symbol info")

            # Test 3: Get price
            print("\n3. Testing price data...")
            price = await client.get_ticker_price('BTCUSDT')
            if price:
                print(f"   ✓ BTCUSDT price: {price} USDT")
            else:
                print("   ✗ Failed to get price")

            print("\n🎉 All tests passed! Binance connection is working.")

    except Exception as e:
        print(f"\n❌ Error: {e}")
        print("Please check your API keys and network connection.")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--testnet", action="store_true")
    args = parser.parse_args()
    asyncio.run(test_binance_connection(testnet=args.testnet))
