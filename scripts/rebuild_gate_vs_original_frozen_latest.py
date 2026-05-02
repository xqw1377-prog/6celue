from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BASELINES_DIR = ROOT / "docs" / "baselines"


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> None:
    selected_files = sorted(BASELINES_DIR.glob("gate_selected_*.json"))
    if not selected_files:
        raise SystemExit("No gate_selected_*.json found in docs/baselines/")

    latest_by_coin: dict[str, tuple[float, dict]] = {}
    cutoff_baseline: str | None = None
    eps_profit: dict | None = None

    for p in selected_files:
        try:
            obj = _load_json(p)
        except Exception:
            continue
        rows = obj.get("rows") or []
        if not isinstance(rows, list):
            continue
        cb = obj.get("cutoff_baseline")
        if isinstance(cb, str) and cb:
            cutoff_baseline = cb
        ep = obj.get("eps_profit")
        if isinstance(ep, dict) and ep:
            eps_profit = ep
        for r in rows:
            if not isinstance(r, dict):
                continue
            coin = str(r.get("coin") or "").strip().upper()
            if not coin:
                continue
            prev = latest_by_coin.get(coin)
            mtime = p.stat().st_mtime
            if prev is None or mtime > prev[0]:
                latest_by_coin[coin] = (mtime, r)

    rows_out = []
    for coin in sorted(latest_by_coin.keys()):
        r = dict(latest_by_coin[coin][1])
        r.pop("rigorous_fails", None)
        r.pop("profit_fails", None)
        r.pop("near_miss", None)
        r.pop("eps_profit", None)
        rows_out.append(r)

    n_ok = sum(1 for r in rows_out if bool(r.get("ok")))
    out = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "cutoff_baseline": cutoff_baseline or "",
        "eps_profit": eps_profit or {},
        "summary": {"ok": n_ok, "total": len(rows_out)},
        "rows": rows_out,
        "source": {"gate_selected_files": len(selected_files), "coins": len(rows_out)},
    }

    out_path = BASELINES_DIR / "gate_vs_original_frozen_latest.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path}", flush=True)
    print(f"Summary: {n_ok}/{len(rows_out)} OK", flush=True)


if __name__ == "__main__":
    main()

