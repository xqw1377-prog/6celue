#!/usr/bin/env python3
"""
Check the minimum order quantity for BNBUSDT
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
    format='%(asctime)s [%(levelname)s] %(message)s'
)
logger = logging.getLogger(__name__)

async def check_min_quantity():
    """Check the minimum order quantity for BNBUSDT"""
    logger.info("Checking BNBUSDT minimum order quantity...")
    
    # Load environment variables
    load_dotenv()
    
    # Get API keys
    api_key = os.getenv('BINANCE_API_KEY')
    api_secret = os.getenv('BINANCE_API_SECRET')
    
    if not api_key or not api_secret:
        logger.error("API keys not found in .env file")
        return
    
    client = BinanceClient(api_key=api_key, api_secret=api_secret, testnet=False)
    
    try:
        async with client:
            # Get exchange info for BNBUSDT
            symbol_info = await client.get_exchange_info("BNBUSDT")
            
            if symbol_info:
                logger.info("BNBUSDT exchange info:")
                logger.info(f"Status: {symbol_info.get('status')}")
                
                # Get filters
                filters = symbol_info.get('filters', [])
                for filter in filters:
                    if filter.get('filterType') == 'LOT_SIZE':
                        logger.info("LOT_SIZE filter:")
                        logger.info(f"  Min quantity: {filter.get('minQty')}")
                        logger.info(f"  Max quantity: {filter.get('maxQty')}")
                        logger.info(f"  Step size: {filter.get('stepSize')}")
                    elif filter.get('filterType') == 'PRICE_FILTER':
                        logger.info("PRICE_FILTER filter:")
                        logger.info(f"  Min price: {filter.get('minPrice')}")
                        logger.info(f"  Max price: {filter.get('maxPrice')}")
                        logger.info(f"  Tick size: {filter.get('tickSize')}")
    except Exception as e:
        logger.error(f"Error: {e}")

if __name__ == "__main__":
    asyncio.run(check_min_quantity())
