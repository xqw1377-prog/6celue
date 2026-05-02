from __future__ import annotations

import argparse
import json
import os
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path


def _default_state_path() -> Path:
    base = os.environ.get("V5_STATE_DIR") or (Path(os.environ.get("LOCALAPPDATA", "")) / "6celue" / "dashboard_state")
    p = Path(base)
    return p / "state.json"


def _ts_range_for_day(day: str) -> tuple[float, float]:
    y, m, d = [int(x) for x in day.split("-")]
    import datetime

    start = datetime.datetime(y, m, d, 0, 0, 0).timestamp()
    end = datetime.datetime(y, m, d, 0, 0, 0).timestamp() + 86400.0
    return start, end


def _h(ts: float) -> str:
    import datetime

    return datetime.datetime.fromtimestamp(ts).strftime("%H")


def _fmt_pct(x: float) -> str:
    return f"{x:.1f}%"


@dataclass
class WindowStats:
    n: int = 0
    pnl: float = 0.0
    wins: int = 0

    def add(self, pnl_usd: float) -> None:
        self.n += 1
        self.pnl += float(pnl_usd or 0.0)
        if float(pnl_usd or 0.0) > 0:
            self.wins += 1

    def win_rate(self) -> float:
        return (self.wins / self.n) * 100.0 if self.n else 0.0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", type=str, required=True, help="YYYY-MM-DD")
    ap.add_argument("--state", type=str, default="")
    ap.add_argument("--cluster-min", type=int, default=6, help="cluster min executed trades in window")
    ap.add_argument("--cluster-window-min", type=int, default=15, help="cluster window minutes")
    args = ap.parse_args()

    p = Path(args.state) if str(args.state or "").strip() else _default_state_path()
    if not p.is_absolute():
        p = Path(__file__).resolve().parent / p
    obj = json.loads(p.read_text(encoding="utf-8"))
    trades = obj.get("trades", []) or []
    signals = obj.get("signals", []) or []

    start_ts, end_ts = _ts_range_for_day(args.day)

    day_trades = [t for t in trades if start_ts <= float(t.get("closed_at", 0) or 0) < end_ts]
    day_signals = [s for s in signals if start_ts <= float(s.get("timestamp", 0) or 0) < end_ts]

    print(f"state={p}")
    print(f"day={args.day}")
    print(f"trades={len(day_trades)} signals={len(day_signals)}")

    by_hour = defaultdict(WindowStats)
    by_exit = Counter()
    by_sigtype = Counter()
    by_side = Counter()

    for t in day_trades:
        ts = float(t.get("closed_at", 0) or 0)
        pnl = float(t.get("pnl_usd", 0) or 0)
        by_hour[_h(ts)].add(pnl)
        by_exit[str(t.get("exit_reason_cn", "") or "")] += 1
        by_sigtype[str(t.get("signal_type", "") or "")] += 1
        by_side[str(t.get("side", "") or "")] += 1

    total = WindowStats()
    for t in day_trades:
        total.add(float(t.get("pnl_usd", 0) or 0))
    print(f"total_pnl={total.pnl:.2f} win_rate={_fmt_pct(total.win_rate())}")
    print("by_exit_reason_cn:", by_exit.most_common(10))
    print("by_signal_type:", by_sigtype.most_common(10))
    print("by_side:", by_side.most_common(10))

    print("")
    print("hourly:")
    for hh in [f"{i:02d}" for i in range(24)]:
        ws = by_hour.get(hh, WindowStats())
        if ws.n == 0:
            continue
        print(f"{hh}: n={ws.n:3d} pnl={ws.pnl:8.2f} win={_fmt_pct(ws.win_rate())}")

    exe = [s for s in day_signals if str(s.get("action", "") or "").lower() == "executed"]
    exe.sort(key=lambda s: float(s.get("timestamp", 0) or 0))
    if exe:
        print("")
        print(f"executed_signals={len(exe)} (latest 20)")
        for s in exe[-20:]:
            ts = float(s.get("timestamp", 0) or 0)
            import datetime

            print(
                datetime.datetime.fromtimestamp(ts).strftime("%H:%M:%S"),
                s.get("symbol"),
                s.get("side"),
                f"omega={float(s.get('omega',0) or 0):.3f}",
                str(s.get("reject_reason", "") or ""),
            )

    cluster_min = int(args.cluster_min)
    window_min = int(args.cluster_window_min)
    if cluster_min > 1 and window_min > 1 and day_trades:
        import datetime

        pts = sorted(float(t.get("closed_at", 0) or 0) for t in day_trades)
        clusters = []
        for i in range(len(pts)):
            t0 = pts[i]
            t1 = t0 + window_min * 60.0
            j = i
            while j < len(pts) and pts[j] < t1:
                j += 1
            if j - i >= cluster_min:
                clusters.append((t0, t1, j - i))
        merged = []
        for c in clusters:
            if not merged:
                merged.append(list(c))
                continue
            if c[0] <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], c[1])
                merged[-1][2] = max(merged[-1][2], c[2])
            else:
                merged.append(list(c))
        if merged:
            print("")
            print(f"clusters(window={window_min}m,min={cluster_min}):")
            for t0, t1, n in merged[:10]:
                cl = [t for t in day_trades if t0 <= float(t.get("closed_at", 0) or 0) < t1]
                pnl = sum(float(t.get("pnl_usd", 0) or 0) for t in cl)
                wins = sum(1 for t in cl if float(t.get("pnl_usd", 0) or 0) > 0)
                print(
                    datetime.datetime.fromtimestamp(t0).strftime("%H:%M:%S"),
                    "-",
                    datetime.datetime.fromtimestamp(t1).strftime("%H:%M:%S"),
                    f"n={len(cl)} pnl={pnl:.2f} win={_fmt_pct((wins/len(cl))*100.0 if cl else 0.0)}",
                )


if __name__ == "__main__":
    main()

