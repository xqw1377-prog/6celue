import json

with open('state_live/state.json', 'r') as f:
    state = json.load(f)

symbols_10 = ['ADAUSDT', 'ETHUSDT', 'HYPEUSDT', 'LTCUSDT', 'RENDERUSDT', 'SOLUSDT', 'SUIUSDT', 'TIAUSDT', 'WLDUSDT', 'XRPUSDT']

print('=== 交易区10个币种状态检查 ===\n')
print(f'{"币种":<12} {"就绪":<6} {"持仓":<8} {"持仓方向":<12} {"最后信号":<10} {"拒绝原因"}')
print('-' * 100)

for symbol in symbols_10:
    if symbol in state.get('agents', {}):
        agent = state['agents'][symbol]
        ready = agent.get('ready', False)
        pos_open = agent.get('position_open', False)
        pos_side = agent.get('position_side', 'NONE')
        last_signal = agent.get('last_signal', 'NONE')
        reject_reason = agent.get('last_reject_reason', '无')
        
        print(f'{symbol:<12} {str(ready):<6} {str(pos_open):<8} {pos_side:<12} {last_signal:<10} {reject_reason}')
    else:
        print(f'{symbol:<12} 未找到该币种的agent配置')

print('\n=== 汇总 ===')
ready_count = sum(1 for s in symbols_10 if state.get('agents', {}).get(s, {}).get('ready', False))
pos_count = sum(1 for s in symbols_10 if state.get('agents', {}).get(s, {}).get('position_open', False))
print(f'就绪币种数: {ready_count}/10')
print(f'有持仓币种数: {pos_count}/10')
