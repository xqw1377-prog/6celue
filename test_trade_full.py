#!/usr/bin/env python3
"""
Test script to verify V5 strategy trading functionality with more historical data.
"""

import json
import time
from pathlib import Path
from engine.trader import V4LiveTrader, Bar

# Load V5 strategy config
config_path = Path(__file__).parent / "config" / "strategies" / "btc02_golden.json"
with open(config_path, 'r') as f:
    config = json.load(f)

# Create V4LiveTrader with V5 config
trader = V4LiveTrader.from_config(config_path)

# Generate 500 3M bars of historical data to populate buffers
print("Generating historical data...")
test_bars = []
base_price = 70000.0
for i in range(500):
    # Generate some random price movement
    price_change = (i % 2 - 0.5) * 100  # Alternate up/down
    open_price = base_price
    close_price = base_price + price_change
    high_price = max(open_price, close_price) + 50
    low_price = min(open_price, close_price) - 50
    volume = 100000000.0 + i * 1000000.0
    
    bar = Bar(
        timestamp=f"2026-04-08T10:00:00Z",
        open=open_price,
        high=high_price,
        low=low_price,
        close=close_price,
        volume=volume
    )
    test_bars.append(bar)
    base_price = close_price

print(f"Generated {len(test_bars)} historical bars")
print()

# Process historical bars to populate buffers
print("Populating buffers with historical data...")
for i, bar in enumerate(test_bars):
    trader.on_bar(bar)
    if (i + 1) % 20 == 0:
        print(f"Processed {i + 1} bars...")

print()
print("Buffers populated!")
print()

# Now test with current market data
print("Testing with current market data...")
print(f"Loaded config: {config['strategy_id']} (v{config['version']})")
print(f"Omega range: {config['signal']['omega_range']}")
print()

# Current market data
test_bars_current = [
    Bar(
        timestamp="2026-04-08T13:00:00Z",
        open=71900.0,
        high=72000.0,  # Smaller range to lower Omega
        low=71800.0,
        close=71950.0,  # Close near open to lower Omega
        volume=100000000.0  # Lower volume to lower Volume Ratio
    ),
    Bar(
        timestamp="2026-04-08T13:03:00Z",
        open=71950.0,
        high=72100.0,  # Higher high to trigger edge
        low=71900.0,
        close=72050.0,  # Close near high
        volume=120000000.0  # Lower volume to lower Volume Ratio
    ),
    Bar(
        timestamp="2026-04-08T13:06:00Z",
        open=72050.0,
        high=72200.0,  # Higher high to trigger edge
        low=72000.0,
        close=72150.0,  # Close near high
        volume=150000000.0  # Lower volume to lower Volume Ratio
    )
]

# Process each current bar
for i, bar in enumerate(test_bars_current):
    print(f"Processing bar {i+1}: {bar.timestamp}")
    print(f"  Open: {bar.open}, High: {bar.high}, Low: {bar.low}, Close: {bar.close}, Volume: {bar.volume}")
    
    # Process the bar through the trader
    events = trader.on_bar(bar)
    
    # Print any events
    if events:
        print(f"  Events: {len(events)}")
        for event in events:
            print(f"    - {event.event}: {event.side} @ {event.entry_price if event.entry_price else event.close_price}")
    else:
        print("  No events")
    
    # Print trader state
    print(f"  Position open: {trader.has_position}")
    if trader.has_position:
        print(f"  Position side: {trader._position.side}")
        print(f"  Entry price: {trader._position.entry_price}")
    
    # Print current indicators
    print(f"  Current Omega: {trader._cur_omega:.4f}")
    print(f"  Current Volume Ratio: {trader._cur_vol_ratio:.4f}")
    print(f"  4H High: {trader._cur_h_max_4h:.2f}")
    print(f"  4H Low: {trader._cur_l_min_4h:.2f}")
    print()
    
    # Wait a bit
    time.sleep(0.5)

print("Test completed!")
