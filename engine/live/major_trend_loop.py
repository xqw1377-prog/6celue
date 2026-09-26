"""REST ticker poll → rolling 180s book → detector → DecisionEngine v2.

Decision layer does not emit TREND entry Intents. After the close
barrier is exchange-flat, Trend Engine may open on its own path.
"""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any

from engine.orthogonal.constants import env_float
from engine.orthogonal.decision_engine import DE_CLOSING, DE_MR, DE_TRANSITION, TREND_LIVE
from engine.orthogonal.major_trend import major_trend_enabled

logger = logging.getLogger("engine.live.major_trend")


async def major_trend_loop(
    agents: dict[str, Any],
    client: Any,
    *,
    state_dir: Path | str | None = None,
    symbols: list[str] | None = None,
) -> None:
    from engine.live.constants import DEFAULT_SYMBOLS
    from engine.live.decision_handover import apply_decision_handover, collect_position_views
    from engine.orthogonal.runtime import apply_major_trend_tick, get_runtime, last_decision_v2

    universe = [str(s).upper() for s in (symbols or list(agents.keys()) or DEFAULT_SYMBOLS)]
    if "BTCUSDT" not in universe:
        universe = ["BTCUSDT"] + universe
    sd = Path(state_dir) if state_dir else None
    interval = max(1.0, env_float("V5_MAJOR_TREND_POLL_S", 2.0))
    logger.info("[DecisionV2] rolling detector on %d symbols every %.1fs", len(universe), interval)
    while True:
        try:
            await asyncio.sleep(interval)
            if not major_trend_enabled() or client is None:
                continue
            now_ms = int(time.time() * 1000)
            tickers = await _fetch_tickers(client, universe)
            if not tickers:
                continue
            rt = get_runtime()
            for sym, row in tickers.items():
                # lastPrice only. 24h quoteVolume is NOT 60/180s turnover.
                rt.book_ticks.push(
                    sym,
                    ts_ms=now_ms,
                    price=float(row.get("lastPrice") or 0.0),
                )
                rt.coin(sym)
            views = collect_position_views(agents)
            query_ok = True
            try:
                from engine.live.position_caps import positions_book_unknown

                sw = next((getattr(a, "state_writer", None) for a in agents.values() if getattr(a, "state_writer", None)), None)
                if sw is not None and positions_book_unknown(sw):
                    query_ok = False
            except Exception:
                query_ok = False
            snap = apply_major_trend_tick(
                as_of_ms=now_ms,
                state_dir=sd,
                symbols=universe,
                positions=views,
                positions_query_ok=query_ok,
                positions_source="exchange" if query_ok else "unknown",
            )
            dec = last_decision_v2()
            if snap is None or dec is None:
                continue
            if dec.state == DE_MR:
                continue
            need_handover = (
                dec.state in TREND_LIVE
                or dec.state == DE_CLOSING
                or dec.just_confirmed
                or dec.barrier_required()
                or dec.mr_pending_policy in {"CANCEL_ALL", "CANCEL_REVERSE"}
            )
            if need_handover:
                out = await apply_decision_handover(
                    agents, dec, client=client, state_dir=sd, snap=snap,
                )
                # Re-step after flatten so barrier can clear from local book.
                views2 = collect_position_views(agents)
                apply_major_trend_tick(
                    as_of_ms=now_ms,
                    state_dir=sd,
                    symbols=universe,
                    positions=views2,
                    unknown_symbols=list((out.get("flatten") or {}).get("unknown") or []),
                    positions_query_ok=query_ok,
                    positions_source="exchange" if query_ok else "unknown",
                )
                dec = last_decision_v2()
            if (
                dec is not None
                and str(getattr(dec, "state", "") or "") in TREND_LIVE
                and str(getattr(dec, "close_barrier", "") or "").upper() == "PASSED"
            ):
                from engine.trend.live_runner import run_trend_engine_tick

                await run_trend_engine_tick(
                    agents, dec, client=client, state_dir=sd, as_of_ms=now_ms,
                )
            elif dec is not None and str(getattr(dec, "state", "") or "") in {DE_CLOSING, DE_TRANSITION}:
                from engine.trend.live_runner import run_trend_engine_tick

                await run_trend_engine_tick(
                    agents, dec, client=client, state_dir=sd, as_of_ms=now_ms,
                )
        except asyncio.CancelledError:
            logger.info("[DecisionV2] loop cancelled")
            raise
        except Exception:
            logger.exception("[DecisionV2] tick failed")


async def _fetch_tickers(client: Any, symbols: list[str]) -> dict[str, dict[str, float]]:
    try:
        resp = await client.get_24hr_tickers(symbols)
    except Exception:
        logger.warning("[DecisionV2] ticker fetch failed", exc_info=True)
        return {}
    return resp if isinstance(resp, dict) else {}
