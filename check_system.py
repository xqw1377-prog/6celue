from dashboard.state import StateReader

reader = StateReader()
state = reader.read()

if state:
    print('系统状态检查:')
    print(f'系统启动时间: {state.system_start_time}')
    print(f'最后更新时间: {state.last_update}')
    print(f'运行模式: {"模拟" if state.dry_run else "实盘"}')
    print(f'活跃交易对: {len(state.agents)}个')
    print('\n交易对状态:')
    for symbol, agent in state.agents.items():
        status = '持仓中' if agent.position_open else '无持仓'
        print(f'{symbol}: {status} - 价格: {agent.price:.4f} - Omega: {agent.omega:.3f}')
    print(f'\n总交易数: {len(state.trades)}')
    print(f'总信号数: {len(state.signals)}')
    print(f'总复盘报告: {len(state.reviews)}')
else:
    print('系统状态数据不存在')
