#!/usr/bin/env python3
"""
Dashboard Data Alignment Checker
Checks for data alignment issues between:
- Exchange positions vs Dashboard agent positions
- Balance data consistency
- Trade record integrity
- Signal/trade correlation
"""

import json
import sys
from pathlib import Path
from datetime import datetime, timezone
from typing import Any

ROOT = Path(__file__).resolve().parent
STATE_FILE = ROOT / "state_live" / "state.json"

DEFAULT_SYMBOLS = [
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT",
    "BCHUSDT", "LTCUSDT", "XMRUSDT", "FETUSDT", "OPUSDT", "WLDUSDT",
    "ADAUSDT", "SUIUSDT", "TAOUSDT", "AAVEUSDT", "AVAXUSDT", "NEARUSDT",
    "LINKUSDT", "HYPEUSDT", "ORDIUSDT", "TIAUSDT", "ENAUSDT", "RENDERUSDT",
]


def load_state() -> dict[str, Any]:
    if not STATE_FILE.exists():
        print(f"ERROR: State file not found: {STATE_FILE}")
        sys.exit(1)
    
    with open(STATE_FILE, encoding="utf-8") as f:
        return json.load(f)


def check_position_alignment(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Check alignment between exchange positions and dashboard agent positions."""
    issues = []
    
    exchange_positions = state.get("exchange_positions", {}) or {}
    agents = state.get("agents", {}) or {}
    
    # Count open positions from exchange
    exchange_open = set()
    for sym, pos in exchange_positions.items():
        qty = float(pos.get("quantity", 0.0) or 0.0)
        if abs(qty) > 1e-12:
            exchange_open.add(sym)
    
    # Count open positions from dashboard agents
    dashboard_open = set()
    for sym, agent in agents.items():
        if agent.get("position_open", False):
            dashboard_open.add(sym)
    
    # Find orphaned positions (in exchange but not in dashboard)
    orphaned = exchange_open - dashboard_open
    for sym in sorted(orphaned):
        issues.append({
            "type": "ORPHAN_POSITION",
            "severity": "HIGH",
            "symbol": sym,
            "description": f"Position exists in exchange ({exchange_positions[sym].get('quantity')}) but not tracked by dashboard agent",
            "exchange_data": exchange_positions.get(sym, {}),
        })
    
    # Find ghost positions (in dashboard but not in exchange)
    ghosts = dashboard_open - exchange_open
    for sym in sorted(ghosts):
        issues.append({
            "type": "GHOST_POSITION",
            "severity": "HIGH",
            "symbol": sym,
            "description": f"Dashboard shows open position but exchange has none",
            "agent_data": agents.get(sym, {}),
        })
    
    # Check for side mismatches
    for sym in exchange_open & dashboard_open:
        ex_pos = exchange_positions.get(sym, {})
        ag_data = agents.get(sym, {})
        
        ex_side = str(ex_pos.get("side", "")).upper()
        ag_side = str(ag_data.get("position_side", "")).upper()
        
        if ex_side in {"BUY", "LONG"} and ag_side in {"SELL", "SHORT"}:
            issues.append({
                "type": "SIDE_MISMATCH",
                "severity": "CRITICAL",
                "symbol": sym,
                "description": f"Exchange side {ex_side} != Dashboard side {ag_side}",
            })
        elif ex_side in {"SELL", "SHORT"} and ag_side in {"BUY", "LONG"}:
            issues.append({
                "type": "SIDE_MISMATCH",
                "severity": "CRITICAL", 
                "symbol": sym,
                "description": f"Exchange side {ex_side} != Dashboard side {ag_side}",
            })
    
    return issues


def check_balance_consistency(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Check balance data for consistency issues."""
    issues = []
    
    balance = state.get("balance", {}) or {}
    if not balance:
        return issues
    
    # Check for negative available balance when should have funds
    total = float(balance.get("total_balance", 0.0) or 0.0)
    available = float(balance.get("available_balance", 0.0) or 0.0)
    margin_used = float(balance.get("margin_used", 0.0) or 0.0)
    
    # Check if available + margin_used roughly equals total
    expected_available = total - margin_used
    if abs(available - expected_available) > 1.0:
        issues.append({
            "type": "BALANCE_INCONSISTENCY",
            "severity": "MEDIUM",
            "description": f"available ({available}) + margin_used ({margin_used}) != total ({total})",
            "details": {"total": total, "available": available, "margin_used": margin_used},
        })
    
    # Check initial balance is set
    initial = float(balance.get("initial_balance", 0.0) or 0.0)
    if initial <= 0:
        issues.append({
            "type": "MISSING_INITIAL_BALANCE",
            "severity": "HIGH",
            "description": "Initial balance not set or zero",
        })
    
    return issues


def check_trade_integrity(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Check trade records for integrity issues."""
    issues = []
    
    trades = state.get("trades", []) or []
    exchange_positions = state.get("exchange_positions", {}) or {}
    
    # Check for trades with no closed position but exchange has position
    agents = state.get("agents", {}) or {}
    
    for sym, agent in agents.items():
        if not agent.get("position_open", False):
            continue
        
        # Agent shows open position - check if there's a matching trade
        has_open_trade = any(
            t.get("symbol", "").upper() == sym.upper() and t.get("outcome", "").lower() == "open"
            for t in trades
        )
        
        if not has_open_trade:
            issues.append({
                "type": "MISSING_OPEN_TRADE",
                "severity": "MEDIUM",
                "symbol": sym,
                "description": f"Agent shows position_open=True but no open trade record found",
            })
    
    # Check for duplicate closed trades
    trade_sigs = set()
    for t in trades:
        if t.get("outcome", "").lower() in {"tp", "sl"}:
            sig = f"{t.get('symbol')}:{t.get('closed_at')}"
            if sig in trade_sigs:
                issues.append({
                    "type": "DUPLICATE_TRADE",
                    "severity": "MEDIUM",
                    "symbol": t.get("symbol"),
                    "description": f"Potential duplicate trade at {t.get('closed_at')}",
                })
            trade_sigs.add(sig)
    
    return issues


def check_agent_data_completeness(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Check if all expected agents have data."""
    issues = []
    
    agents = state.get("agents", {}) or {}
    
    for sym in DEFAULT_SYMBOLS:
        if sym not in agents:
            issues.append({
                "type": "MISSING_AGENT",
                "severity": "LOW",
                "symbol": sym,
                "description": f"Agent data not found for {sym}",
            })
        else:
            agent = agents[sym]
            # Check key fields exist
            if agent.get("omega") is None:
                issues.append({
                    "type": "MISSING_OMEGA",
                    "severity": "HIGH",
                    "symbol": sym,
                    "description": f"Omega value missing for {sym}",
                })
            if agent.get("price") is None or agent.get("price", 0) == 0:
                issues.append({
                    "type": "MISSING_PRICE",
                    "severity": "HIGH",
                    "symbol": sym,
                    "description": f"Price value missing/zero for {sym}",
                })
    
    return issues


def check_signal_trade_correlation(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Check correlation between signals and trades."""
    issues = []
    
    signals = state.get("signals", []) or []
    trades = state.get("trades", []) or []
    
    # Count executed signals
    executed_signals = [s for s in signals if s.get("action", "").lower() == "executed"]
    # Count closed trades
    closed_trades = [t for t in trades if t.get("outcome", "").lower() in {"tp", "sl"}]
    
    # There should roughly be 2 signals per trade (entry + exit)
    expected_signals = len(closed_trades) * 2
    if len(executed_signals) < expected_signals - 2:
        issues.append({
            "type": "SIGNAL_TRADE_MISMATCH",
            "severity": "MEDIUM",
            "description": f"Executed signals ({len(executed_signals)}) < expected ({expected_signals}) based on trades",
            "details": {"executed_signals": len(executed_signals), "closed_trades": len(closed_trades)},
        })
    
    return issues


def main():
    print("=" * 70)
    print("DASHBOARD DATA ALIGNMENT CHECK")
    print(f"Time: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}")
    print("=" * 70)
    print()
    
    state = load_state()
    
    all_issues = []
    
    # Run all checks
    print("Checking position alignment...")
    issues = check_position_alignment(state)
    all_issues.extend(issues)
    
    print("Checking balance consistency...")
    issues = check_balance_consistency(state)
    all_issues.extend(issues)
    
    print("Checking trade integrity...")
    issues = check_trade_integrity(state)
    all_issues.extend(issues)
    
    print("Checking agent data completeness...")
    issues = check_agent_data_completeness(state)
    all_issues.extend(issues)
    
    print("Checking signal-trade correlation...")
    issues = check_signal_trade_correlation(state)
    all_issues.extend(issues)
    
    # Summary
    print()
    print("=" * 70)
    print("ISSUES FOUND")
    print("=" * 70)
    
    if not all_issues:
        print("✓ No issues found - data is aligned!")
        return 0
    
    # Group by severity
    critical = [i for i in all_issues if i.get("severity") == "CRITICAL"]
    high = [i for i in all_issues if i.get("severity") == "HIGH"]
    medium = [i for i in all_issues if i.get("severity") == "MEDIUM"]
    low = [i for i in all_issues if i.get("severity") == "LOW"]
    
    if critical:
        print(f"\n[X] CRITICAL ({len(critical)}):")
        for i in critical:
            print(f"  - [{i.get('type')}] {i.get('symbol', 'N/A')}: {i.get('description')}")
    
    if high:
        print(f"\n[!] HIGH ({len(high)}):")
        for i in high:
            print(f"  - [{i.get('type')}] {i.get('symbol', 'N/A')}: {i.get('description')}")
    
    if medium:
        print(f"\n[*] MEDIUM ({len(medium)}):")
        for i in medium:
            print(f"  - [{i.get('type')}] {i.get('symbol', 'N/A')}: {i.get('description')}")
    
    if low:
        print(f"\n[.] LOW ({len(low)}):")
        for i in low[:10]:  # Limit output
            print(f"  - [{i.get('type')}] {i.get('symbol', 'N/A')}: {i.get('description')}")
        if len(low) > 10:
            print(f"  ... and {len(low) - 10} more")
    
    # Quick summary stats
    exchange_positions = state.get("exchange_positions", {}) or {}
    agents = state.get("agents", {}) or {}
    
    ex_open = sum(1 for p in exchange_positions.values() if abs(p.get("quantity", 0.0) or 0.0) > 1e-12)
    ag_open = sum(1 for a in agents.values() if a.get("position_open", False))
    
    print()
    print("=" * 70)
    print("QUICK STATS")
    print("=" * 70)
    print(f"Exchange open positions: {ex_open}")
    print(f"Dashboard open positions: {ag_open}")
    print(f"Orphaned (exchange only): {max(0, ex_open - ag_open)}")
    print(f"Ghost (dashboard only): {max(0, ag_open - ex_open)}")
    print(f"Total trades: {len(state.get('trades', []))}")
    print(f"Total signals: {len(state.get('signals', []))}")
    
    balance = state.get("balance", {}) or {}
    print(f"Initial balance: ${balance.get('initial_balance', 0):.2f}")
    print(f"Current balance: ${balance.get('total_balance', 0):.2f}")
    print(f"Unrealized PnL: ${balance.get('unrealized_pnl', 0):.2f}")
    
    return len(all_issues)


if __name__ == "__main__":
    sys.exit(main())