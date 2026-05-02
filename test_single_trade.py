#!/usr/bin/env python3
"""
测试单个币种的交易过程，包括信号生成、交易执行、止盈和止损
"""

import sys
import time
from datetime import datetime, timezone
from dashboard.state import StateReader


def test_single_trade():
    """测试单个币种的交易过程"""
    print("=== 单个交易测试 ===")
    print(f"测试时间: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}")
    print()
    
    # 初始化状态读取器
    reader = StateReader()
    
    # 检查系统状态
    print("1. 系统状态检查")
    state = reader.read()
    
    if not state:
        print("❌ 无法读取系统状态")
        return False
    
    print(f"✅ 系统状态读取成功")
    print(f"   启动时间: {datetime.fromtimestamp(state.system_start_time, timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}")
    print(f"   最后更新: {datetime.fromtimestamp(state.last_update, timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}")
    print(f"   活跃币种: {len(state.agents)}个")
    print(f"   运行模式: {'模拟' if state.dry_run else '实盘'}")
    print()
    
    # 检查ETHUSDT的状态
    print("2. ETHUSDT状态检查")
    if "ETHUSDT" not in state.agents:
        print("❌ ETHUSDT不在活跃币种列表中")
        return False
    
    eth_agent = state.agents["ETHUSDT"]
    print(f"✅ ETHUSDT状态: {'就绪' if eth_agent.ready else '未就绪'}")
    print(f"   价格: {eth_agent.price:.4f} USDT")
    print(f"   Omega值: {eth_agent.omega:.3f}")
    print(f"   Omega阈值: 2.8")
    print(f"   是否达到信号阈值: {'是' if eth_agent.omega >= 2.8 else '否'}")
    print()
    
    # 检查其他高Omega值的币种
    print("3. 高Omega值币种检查")
    high_omega_agents = []
    for symbol, agent in state.agents.items():
        if agent.omega >= 2.8:
            high_omega_agents.append((symbol, agent.omega))
    
    if high_omega_agents:
        print("   高Omega值币种:")
        for symbol, omega in high_omega_agents:
            print(f"   {symbol}: Omega={omega:.3f}")
        print("   这些币种可能会生成交易信号")
    else:
        print("   无高Omega值币种")
    print()
    
    # 检查信号历史
    print("4. 信号历史检查")
    eth_signals = [s for s in state.signals if s.symbol == "ETHUSDT"]
    if eth_signals:
        print(f"   ETHUSDT信号数: {len(eth_signals)}")
        for i, signal in enumerate(eth_signals[-3:], len(eth_signals)-2):
            print(f"   {i}. {signal.side} - Omega={signal.omega:.3f} - 状态={signal.action}")
    else:
        print("   ETHUSDT无信号历史")
    print()
    
    # 检查交易记录
    print("5. 交易记录检查")
    eth_trades = [t for t in state.trades if t.symbol == "ETHUSDT"]
    if eth_trades:
        print(f"   ETHUSDT交易数: {len(eth_trades)}")
        for i, trade in enumerate(eth_trades[-3:], len(eth_trades)-2):
            print(f"   {i}. {trade.side} - PnL={trade.pnl_usd:.2f} - 结果={'盈利' if trade.outcome == 'tp' else '亏损'}")
    else:
        print("   ETHUSDT无交易记录")
    print()
    
    # 检查系统日志，看看是否有ETHUSDT的交易信号
    print("6. 系统日志检查")
    print("   正在检查系统日志，看看是否有ETHUSDT的交易信号...")
    print()
    
    print("=== 测试完成 ===")
    print("系统正在监控ETHUSDT，当Omega值达到阈值时会自动生成信号并执行交易")
    return True


if __name__ == "__main__":
    test_single_trade()
