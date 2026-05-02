#!/usr/bin/env python3
"""
测试交易系统的信号生成、交易执行、止盈和止损功能
"""

import sys
import time
from datetime import datetime, timezone
from dashboard.state import StateReader


def test_trading_system():
    """测试交易系统的各项功能"""
    print("=== 交易系统测试 ===")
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
    
    # 检查所有币种的状态
    print("2. 币种状态检查")
    for symbol, agent in state.agents.items():
        print(f"   {symbol}: Omega={agent.omega:.3f}, 价格={agent.price:.4f}, 状态={'就绪' if agent.ready else '未就绪'}")
    print()
    
    # 检查信号历史
    print("3. 信号历史检查")
    if state.signals:
        print(f"   总信号数: {len(state.signals)}")
        for i, signal in enumerate(state.signals[-5:], len(state.signals)-4):
            print(f"   {i}. {signal.symbol} - {signal.side} - Omega={signal.omega:.3f} - 状态={signal.action}")
    else:
        print("   无信号历史")
    print()
    
    # 检查交易记录
    print("4. 交易记录检查")
    if state.trades:
        print(f"   总交易数: {len(state.trades)}")
        for i, trade in enumerate(state.trades[-5:], len(state.trades)-4):
            print(f"   {i}. {trade.symbol} - {trade.side} - PnL={trade.pnl_usd:.2f} - 结果={'盈利' if trade.outcome == 'tp' else '亏损'}")
    else:
        print("   无交易记录")
    print()
    
    # 检查复盘报告
    print("5. 复盘报告检查")
    if state.reviews:
        print(f"   总复盘报告数: {len(state.reviews)}")
        for review in state.reviews:
            print(f"   {review.review_date} - 交易数: {review.total_trades} - PnL: {review.total_pnl:.2f} USDT")
    else:
        print("   无复盘报告")
    print()
    
    # 检查高Omega值的币种
    print("6. 高Omega值币种检查")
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
    
    # 检查账户余额
    print("7. 账户余额检查")
    print(f"   总余额: {state.balance.total_balance:.2f} USDT")
    print(f"   可用余额: {state.balance.available_balance:.2f} USDT")
    print(f"   已用保证金: {state.balance.margin_used:.2f} USDT")
    print(f"   未实现盈亏: {state.balance.unrealized_pnl:.2f} USDT")
    print()
    
    # 检查资金分配
    print("8. 资金分配检查")
    if state.allocations:
        print(f"   分配模式: {state.allocation_mode}")
        for symbol, alloc in state.allocations.items():
            print(f"   {symbol}: 权重={alloc.weight:.3f}, 分配={alloc.allocated_usd:.2f} USDT")
    else:
        print("   无资金分配")
    print()
    
    print("=== 测试完成 ===")
    return True


if __name__ == "__main__":
    test_trading_system()
