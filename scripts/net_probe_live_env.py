"""P1 网络稳定性压测：与实盘进程完全相同的环境与形态。

同构点（勿改，改了就不是同环境）：
- 同一解释器（C:\\Python314\\python.exe，与 main_v5.py 相同）；
- 同 .env（load_dotenv override=True）；
- 同连接策略：V5_ALLOW_PROXY=0 / BINANCE_TRUST_ENV=0（直连，与 start_live14.ps1 一致）；
- 同 BinanceClient 代码路径（含 pool 拆分、同超时、同重试）；
- 同并发形态：
  * kline 轮询：23 币 + BTC，并发=WS_POLL_CONCURRENCY(2)，单次超时=WS_POLL_KLINES_TIMEOUT_S(12)，
    周期=orchestrator REST 轮询 10s；
  * 账户查询：ACCOUNT_TIMEOUT_S(20)；
  * 持仓查询：POSITIONS_TIMEOUT_S(20)；
- 只读端点，不下单。

输出：state_live/net_probe_<stamp>.json + 控制台周期性摘要。

用法:
    python scripts/net_probe_live_env.py --duration-min 15
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(str(ROOT / ".env"), override=True)
os.environ.setdefault("V5_ALLOW_PROXY", "0")
os.environ.setdefault("BINANCE_TRUST_ENV", "0")

from exchange.binance_client import BinanceClient  # noqa: E402

SYMBOLS = (
    "AAVEUSDT,ADAUSDT,AVAXUSDT,BCHUSDT,BNBUSDT,DOGEUSDT,ENAUSDT,ETHUSDT,FETUSDT,"
    "HYPEUSDT,LINKUSDT,LTCUSDT,NEARUSDT,OPUSDT,ORDIUSDT,RENDERUSDT,SOLUSDT,SUIUSDT,"
    "TAOUSDT,TIAUSDT,WLDUSDT,XMRUSDT,XRPUSDT,BTCUSDT"
).split(",")


def _env_f(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)) or default)
    except Exception:
        return float(default)


class Probe:
    def __init__(self) -> None:
        self.lat: dict[str, list[float]] = {"kline": [], "account": [], "positions": []}
        self.fails: dict[str, int] = {"kline": 0, "account": 0, "positions": 0}
        self.stale_bars: int = 0
        self.total_bars: int = 0
        self.last_kline_ts: dict[str, int] = {}

    def record(self, kind: str, ok: bool, dt: float) -> None:
        if ok:
            self.lat[kind].append(dt)
        else:
            self.fails[kind] += 1

    def snapshot(self) -> dict:
        out: dict[str, Any] = {}
        for kind in ("kline", "account", "positions"):
            lats = sorted(self.lat[kind])
            n_ok = len(lats)
            n_fail = self.fails[kind]
            total = n_ok + n_fail
            out[kind] = {
                "ok": n_ok,
                "fail": n_fail,
                "success_rate": round(n_ok / total, 4) if total else None,
                "p50_ms": round(lats[int(0.50 * (n_ok - 1))] * 1000, 1) if n_ok else None,
                "p95_ms": round(lats[int(0.95 * (n_ok - 1))] * 1000, 1) if n_ok else None,
                "max_ms": round(lats[-1] * 1000, 1) if n_ok else None,
            }
        out["bars_total"] = self.total_bars
        out["bars_stale_dup"] = self.stale_bars
        return out


async def kline_round(client: BinanceClient, probe: Probe, conc: int, tmo: float) -> None:
    sem = asyncio.Semaphore(conc)

    async def one(sym: str) -> None:
        async with sem:
            t0 = time.monotonic()
            try:
                kl = await asyncio.wait_for(
                    client.get_klines(sym, interval="3m", limit=5), timeout=tmo
                )
                ok = isinstance(kl, list) and len(kl) > 0
            except Exception:
                ok = False
            probe.record("kline", ok, time.monotonic() - t0)
            if ok:
                probe.total_bars += 1
                last_ms = int(kl[-1].get("timestamp", 0) or 0)
                prev = probe.last_kline_ts.get(sym, 0)
                if last_ms <= prev:
                    probe.stale_bars += 1
                probe.last_kline_ts[sym] = last_ms

    await asyncio.gather(*[asyncio.create_task(one(s)) for s in SYMBOLS], return_exceptions=True)


async def account_round(client: BinanceClient, probe: Probe, tmo: float) -> None:
    t0 = time.monotonic()
    try:
        info = await asyncio.wait_for(client.get_account_info(), timeout=tmo)
        ok = isinstance(info, dict) and bool(info)
    except Exception:
        ok = False
    probe.record("account", ok, time.monotonic() - t0)


async def positions_round(client: BinanceClient, probe: Probe, tmo: float) -> None:
    t0 = time.monotonic()
    try:
        pos = await asyncio.wait_for(client.get_positions(), timeout=tmo)
        ok = isinstance(pos, list)
    except Exception:
        ok = False
    probe.record("positions", ok, time.monotonic() - t0)


async def main(duration_min: float, out_dir: Path) -> None:
    conc = int(_env_f("WS_POLL_CONCURRENCY", 2))
    kline_tmo = _env_f("WS_POLL_KLINES_TIMEOUT_S", 12)
    acct_tmo = _env_f("ACCOUNT_TIMEOUT_S", 20)
    pos_tmo = _env_f("POSITIONS_TIMEOUT_S", 20)
    probe = Probe()
    t_end = time.monotonic() + duration_min * 60
    rounds = 0
    print(
        f"[net-probe] start duration={duration_min}min symbols={len(SYMBOLS)} "
        f"conc={conc} kline_tmo={kline_tmo}s acct_tmo={acct_tmo}s pos_tmo={pos_tmo}s"
    )
    async with BinanceClient(
        api_key=os.environ.get("BINANCE_API_KEY", ""),
        api_secret=os.environ.get("BINANCE_API_SECRET", ""),
        demo=str(os.environ.get("V5_DEMO", "0")) in {"1", "true", "yes", "y", "on"},
    ) as client:
        while time.monotonic() < t_end:
            await kline_round(client, probe, conc, kline_tmo)
            await account_round(client, probe, acct_tmo)
            await positions_round(client, probe, pos_tmo)
            rounds += 1
            if rounds % 10 == 0:
                snap = probe.snapshot()
                print(
                    f"[net-probe] rounds={rounds} "
                    f"kline ok/fail={snap['kline']['ok']}/{snap['kline']['fail']} "
                    f"(p95={snap['kline']['p95_ms']}ms) "
                    f"acct={snap['account']['success_rate']} pos={snap['positions']['success_rate']} "
                    f"stale_bars={snap['bars_stale_dup']}/{snap['bars_total']}"
                )
            await asyncio.sleep(10.0)  # orchestrator REST 轮询周期

    report = {
        "run_ts": datetime.now().isoformat(timespec="seconds"),
        "duration_min": duration_min,
        "rounds": rounds,
        "env": {
            "python": sys.version.split()[0],
            "allow_proxy": os.environ.get("V5_ALLOW_PROXY", ""),
            "trust_env": os.environ.get("BINANCE_TRUST_ENV", ""),
            "demo": os.environ.get("V5_DEMO", ""),
            "concurrency": conc,
            "timeouts": {"kline": kline_tmo, "account": acct_tmo, "positions": pos_tmo},
        },
        "results": probe.snapshot(),
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    path = out_dir / f"net_probe_{stamp}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(report["results"], ensure_ascii=False, indent=1))
    print(f"[saved] {path}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--duration-min", type=float, default=15.0)
    ap.add_argument("--out", type=str, default=str(ROOT / "state_live"))
    args = ap.parse_args()
    asyncio.run(main(args.duration_min, Path(args.out)))
