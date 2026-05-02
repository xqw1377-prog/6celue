from dashboard.state import StateReader

reader = StateReader()
state = reader.read()

print('=== 系统详细检查 ===')
print(f'系统启动时间: {state.system_start_time}')
print(f'最后更新时间: {state.last_update}')
print(f'运行模式: {"模拟" if state.dry_run else "实盘"}')
print(f'活跃交易对: {len(state.agents)}个')

print('\n=== DOGE持仓详情 ===')
doge = state.agents['DOGEUSDT']
print(f'DOGE状态: {"持仓中" if doge.position_open else "无持仓"}')
print(f'当前价格: {doge.price:.6f}')
print(f'入场价格: {doge.position_entry:.6f}')
print(f'持仓盈亏: {doge.position_pnl:.4f} USDT')
print(f'持仓方向: {doge.position_side}')
print(f'持仓数量: {doge.position_qty:.4f}')
print(f'持仓止损: {doge.position_sl:.6f}')
print(f'Omega值: {doge.omega:.4f}')

print('\n=== 信号历史 ===')
print(f'总信号数: {len(state.signals)}')
for i, signal in enumerate(state.signals):
    print(f'{i+1}. {signal.symbol} {signal.side} {signal.signal_type} @ {signal.entry_price:.6f} - {signal.action}')

print('\n=== 交易记录 ===')
print(f'总交易数: {len(state.trades)}')
for i, trade in enumerate(state.trades):
    print(f'{i+1}. {trade.symbol} {trade.side} {trade.entry_price:.6f} -> {trade.exit_price:.6f} - {trade.pnl_usd:.4f} USDT {trade.outcome}')

print('\n=== 复盘报告 ===')
print(f'总复盘报告: {len(state.reviews)}')
for i, review in enumerate(state.reviews):
    print(f'{i+1}. {review.review_date} - 交易数: {review.total_trades} - PnL: {review.total_pnl:.4f} USDT')

print('\n=== 所有交易对状态 ===')
for symbol, agent in state.agents.items():
    status = '持仓中' if agent.position_open else '无持仓'
    print(f'{symbol}: {status} - 价格: {agent.price:.4f} - Omega: {agent.omega:.3f}')
