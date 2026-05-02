#!/usr/bin/env python3
"""
Test script to verify V5 strategy trading functionality.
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

# Test data - recent BTCUSDT 3M bars
test_bars = [
    Bar(
        timestamp="2026-04-08T13:00:00Z",
        open=71900.0,
        high=72000.0,
        low=71800.0,
        close=71950.0,
        volume=100000000.0
    ),
    Bar(
        timestamp="2026-04-08T13:03:00Z",
        open=71950.0,
        high=72100.0,
        low=71900.0,
        close=72050.0,
        volume=120000000.0
    ),
    Bar(
        timestamp="2026-04-08T13:06:00Z",
        open=72050.0,
        high=72200.0,
        low=72000.0,
        close=72150.0,
        volume=150000000.0
    ),
    Bar(
        timestamp="2026-04-08T13:09:00Z",
        open=72150.0,
        high=72300.0,
        low=72100.0,
        close=72250.0,
        volume=180000000.0
    ),
    Bar(
        timestamp="2026-04-08T13:12:00Z",
        open=72250.0,
        high=72400.0,
        low=72200.0,
        close=72350.0,
        volume=200000000.0
    )
]

print("Testing V5 strategy trading functionality...")
print(f"Loaded config: {config['strategy_id']} (v{config['version']})")
print(f"Omega range: {config['signal']['omega_range']}")
print()

# Process each bar
for i, bar in enumerate(test_bars):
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
        print(f"  Position side: {trader.position_side}")
        print(f"  Entry price: {trader.position_entry}")
    print()
    
    # Wait a bit
    time.sleep(0.5)

print("Test completed!")
