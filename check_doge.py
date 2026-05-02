from dashboard.state import StateReader

reader = StateReader()
state = reader.read()

if state and 'DOGEUSDT' in state.agents:
    doge = state.agents['DOGEUSDT']
    print('DOGE状态:', '持仓中' if doge.position_open else '无持仓')
    print('持仓方向:', doge.position_side)
    print('入场价格:', doge.position_entry)
    print('当前价格:', doge.price)
    print('持仓盈亏:', doge.position_pnl)
else:
    print('DOGE数据不存在')
