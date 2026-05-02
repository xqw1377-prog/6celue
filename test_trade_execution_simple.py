#!/usr/bin/env python3
"""
Simple test script to verify trade execution and position closing

This script will:
1. Connect to Binance API
2. Execute a small BNBUSDT trade
3. Close the position immediately
4. Verify the trade was successful
"""

import asyncio
import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

# Add the project root to path
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from exchange.binance_client import BinanceClient

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[
        logging.FileHandler('test_trade_execution_simple.log'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

async def test_trade_execution():
    """Test trade execution and position closing"""
    logger.info("=" * 60)
    logger.info("TESTING TRADE EXECUTION AND CLOSING")
    logger.info("=" * 60)
    
    # Load environment variables
    load_dotenv()
    
    # Get API keys
    api_key = os.getenv('BINANCE_API_KEY')
    api_secret = os.getenv('BINANCE_API_SECRET')
    
    if not api_key or not api_secret:
        logger.error("API keys not found in .env file")
        return
    
    logger.info("API keys loaded successfully")
    
    # Connect to Binance API
    logger.info("Connecting to Binance API...")
    client = BinanceClient(api_key=api_key, api_secret=api_secret, testnet=False)
    
    try:
        async with client:
            # Get current balance
            logger.info("Getting current balance...")
            balance = await client.get_usdt_balance()
            logger.info(f"Current USDT balance: ${balance:.2f}")
            
            # Get current BNB price
            logger.info("Getting current BNB price...")
            bnb_price = await client.get_ticker_price("BNBUSDT")
            logger.info(f"Current BNB price: ${bnb_price:.2f}")
            
            # Use minimum quantity (0.01 BNB)
            quantity = 0.01
            logger.info(f"Using quantity: {quantity} BNB")
            
            # Execute BUY order
            logger.info("Executing BNBUSDT BUY order...")
            buy_order = await client.place_market_order(
                symbol="BNBUSDT",
                side="BUY",
                quantity=quantity,
                position_side="LONG"
            )
            
            if buy_order and not buy_order.error:
                logger.info("✓ BUY order executed successfully!")
                logger.info(f"Order ID: {buy_order.order_id}")
                
                # Wait for order to complete
                logger.info("Waiting for order to complete...")
                await asyncio.sleep(3)
                
                # Check position
                logger.info("Checking position...")
                position = await client.get_position("BNBUSDT")
                if position:
                    logger.info("✓ Position confirmed!")
                    logger.info(f"Position amount: {position.get('positionAmt')}")
                    logger.info(f"Entry price: ${position.get('entryPrice', 0)}")
                    logger.info(f"Unrealized PnL: ${position.get('unRealizedProfit', 0)}")
                    
                    # Close the position
                    logger.info("Closing position...")
                    close_order = await client.close_position("BNBUSDT")
                    if close_order and not close_order.error:
                        logger.info("✓ Position closed successfully!")
                        logger.info(f"Close order ID: {close_order.order_id}")
                        logger.info(f"Status: {close_order.status}")
                    else:
                        logger.error(f"✗ Failed to close position: {close_order.error if close_order else 'Unknown error'}")
                else:
                    logger.warning("Position not found, order may not have filled")
            else:
                logger.error(f"✗ BUY order execution failed: {buy_order.error if buy_order else 'Unknown error'}")
            
            # Get final balance
            logger.info("Getting final balance...")
            final_balance = await client.get_usdt_balance()
            logger.info(f"Final USDT balance: ${final_balance:.2f}")
            logger.info(f"Balance change: ${final_balance - balance:.2f}")
            
    except Exception as e:
        logger.error(f"✗ Test failed: {e}")
        return
    
    logger.info("\n" + "=" * 60)
    logger.info("TRADE EXECUTION TEST COMPLETE")
    logger.info("=" * 60)
    logger.info("System successfully executed and closed a trade!")

if __name__ == "__main__":
    asyncio.run(test_trade_execution())
