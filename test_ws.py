import json
import websockets
import asyncio

async def test_ws():
    url = 'wss://fstream.binance.com/stream?streams=btcusdt@kline_3m'
    async with websockets.connect(url) as ws:
        for i in range(3):
            msg = await ws.recv()
            data = json.loads(msg)
            print(json.dumps(data, indent=2))
            break

asyncio.run(test_ws())