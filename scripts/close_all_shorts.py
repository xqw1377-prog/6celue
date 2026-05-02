import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from exchange.binance_client import BinanceClient


def _load_dotenv_local(path: str) -> None:
    p = Path(path)
    if not p.exists():
        return
    dq = chr(34)
    sq = chr(39)
    for line in p.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if (not s) or s.startswith("#") or ("=" not in s):
            continue
        k, v = s.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and ((v[0] == dq and v[-1] == dq) or (v[0] == sq and v[-1] == sq)):
            v = v[1:-1]
        if k and v and (k not in os.environ):
            os.environ[k] = v


async def _main() -> int:
    _load_dotenv_local(".env")
    api_key = os.environ.get("BINANCE_API_KEY", "") or ""
    api_secret = os.environ.get("BINANCE_API_SECRET", "") or ""
    testnet = str(os.environ.get("BINANCE_TESTNET", "") or "").strip().lower() in {"1", "true", "yes", "y", "on"}
    if (not api_key) or (not api_secret):
        print("missing BINANCE_API_KEY/BINANCE_API_SECRET")
        return 2

    async with BinanceClient(api_key=api_key, api_secret=api_secret, testnet=testnet) as client:
        positions = await client.get_positions()
        shorts = [p for p in positions if float(p.get("positionAmt", 0) or 0.0) < -1e-12]
        symbols = sorted({str(p.get("symbol", "") or "") for p in shorts if str(p.get("symbol", "") or "")})
        print(f"short_positions={len(symbols)} symbols={','.join(symbols)}")
        if not symbols:
            return 0

        for sym in symbols:
            try:
                await client.cancel_all_orders(sym)
            except Exception as e:
                print(f"cancel_all_orders_failed {sym} {e}")

        for sym in symbols:
            coid = f"V5C_FORCE_{int(asyncio.get_running_loop().time()*1000)}"
            try:
                r = await client.close_position(sym, client_order_id=coid)
                if r and getattr(r, "error", None):
                    print(f"close_failed {sym} {r.error}")
                else:
                    print(f"closed {sym}")
            except Exception as e:
                print(f"close_exception {sym} {e}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
