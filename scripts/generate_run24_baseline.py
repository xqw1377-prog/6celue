import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_v5

RUN24 = [
    "HYPE",
    "ENA",
    "NEAR",
    "TAO",
    "LINK",
    "AAVE",
    "DOGE",
    "ADA",
    "XMR",
    "SUI",
    "FET",
    "ORDI",
    "SOL",
    "ETH",
    "XRP",
    "LTC",
    "AVAX",
    "WLD",
    "BNB",
    "OP",
    "TIA",
    "RENDER",
    "BTC",
    "BCH",
]


def _sha1_bytes(b: bytes) -> str:
    h = hashlib.sha1()
    h.update(b)
    return h.hexdigest()


def _iso_utc_from_ms(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).isoformat()


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    os.environ["PYTHONUNBUFFERED"] = "1"
    os.environ["VPE_DECISION_ENABLE"] = os.environ.get("RUN24_VPE_DECISION_ENABLE") or "1"
    os.environ["VPE_DYNAMIC_THRESH_ENABLE"] = os.environ.get("RUN24_VPE_DYNAMIC_THRESH_ENABLE") or "1"
    os.environ["VPE_DYNAMIC_TREND_PCTL"] = os.environ.get("RUN24_VPE_DYNAMIC_TREND_PCTL") or "90"
    os.environ["VPE_VACUUM_ENABLE"] = os.environ.get("RUN24_VPE_VACUUM_ENABLE") or "0"
    os.environ["VPE_RECHECK_ENABLE"] = os.environ.get("RUN24_VPE_RECHECK_ENABLE") or "0"

    if hasattr(run_v5, "jit_warmup"):
        run_v5.jit_warmup()

    coins_env = (os.environ.get("RUN24_COINS") or "").strip()
    if coins_env:
        coins = [c.strip().upper() for c in coins_env.split(",") if c.strip()]
    else:
        coins = RUN24

    stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
    now = datetime.now(tz=timezone.utc).isoformat()
    out_json = Path(os.environ.get("RUN24_OUT_JSON") or f"docs/baselines/run24_baseline_{stamp}.json")
    out_md = Path(os.environ.get("RUN24_OUT_MD") or f"docs/baselines/run24_baseline_{stamp}.md")

    meta = {
        "generated_at_utc": now,
        "env": {
            "VPE_DECISION_ENABLE": os.environ.get("VPE_DECISION_ENABLE"),
            "VPE_DYNAMIC_THRESH_ENABLE": os.environ.get("VPE_DYNAMIC_THRESH_ENABLE"),
            "VPE_DYNAMIC_TREND_PCTL": os.environ.get("VPE_DYNAMIC_TREND_PCTL"),
            "VPE_VACUUM_ENABLE": os.environ.get("VPE_VACUUM_ENABLE"),
            "VPE_RECHECK_ENABLE": os.environ.get("VPE_RECHECK_ENABLE"),
            "VPE_POST_OMEGA_MODE": os.environ.get("VPE_POST_OMEGA_MODE") or "range",
            "VPE_POST_OMEGA_LOW_MULT": os.environ.get("VPE_POST_OMEGA_LOW_MULT") or "1.0",
            "VPE_POST_OMEGA_HIGH_MULT": os.environ.get("VPE_POST_OMEGA_HIGH_MULT") or "1.0",
            "VPE_POST_VOL_DISABLE": os.environ.get("VPE_POST_VOL_DISABLE") or "0",
            "VPE_POST_VOL_MULT": os.environ.get("VPE_POST_VOL_MULT") or "1.0",
            "VPE_POST_VOL_MAX": os.environ.get("VPE_POST_VOL_MAX"),
        },
        "coins": coins,
    }

    rows: list[dict] = []
    baseline = {"meta": meta, "rows": rows}
    _write_json(out_json, baseline)

    for coin in coins:
        print(f"RUN {coin}...", flush=True)
        cfg_path = ROOT / "config" / "strategies" / run_v5.COIN_MAP[coin][0]
        data_path = ROOT / "data" / run_v5.COIN_MAP[coin][1]
        cfg_sha1 = _sha1_bytes(cfg_path.read_bytes()) if cfg_path.exists() else ""
        data_sha1 = _sha1_bytes(data_path.read_bytes()[:1024 * 1024]) if data_path.exists() else ""

        df = run_v5.load_data(coin)
        mn = int(df.select(pl.col("timestamp").min()).item())
        mx = int(df.select(pl.col("timestamp").max()).item())

        m = run_v5.run_coin(coin, verbose=False)
        if not m:
            continue

        rows.append(
            {
                "coin": coin,
                "years": float(m.get("years") or 0.0),
                "data_min_utc": _iso_utc_from_ms(mn),
                "data_max_utc": _iso_utc_from_ms(mx),
                "cfg_file": str(cfg_path.as_posix()),
                "data_file": str(data_path.as_posix()),
                "cfg_sha1": cfg_sha1,
                "data_head1mb_sha1": data_sha1,
                "n_trades": int(m["n_trades"]),
                "trades_per_year": float(m["n_yr"]),
                "wr_pct": float(m["wr"]) * 100.0,
                "pf": float(m["pf"]),
                "max_cl": int(m["max_cl"]),
                "dd_pct": float(m["dd_pct"]),
                "ann_pct": float(m["ann_pct"]),
                "r_dd": float(m["r_dd"]),
            }
        )
        _write_json(out_json, baseline)

    md_lines: list[str] = []
    md_lines.append("# Run24 baseline\n\n")
    md_lines.append(f"- generated_at_utc: {now}\n")
    md_lines.append(
        "- env: "
        + ", ".join([f"{k}={v}" for k, v in meta["env"].items() if v is not None])
        + "\n"
    )
    md_lines.append("\n")
    md_lines.append("|Coin|Years|WR%|PF|CL|DD%|Ann%|R/DD|Trades|Data(min)|Data(max)|\n")
    md_lines.append("|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|\n")
    for r in rows:
        md_lines.append(
            f"|{r['coin']}|{r['years']:.2f}|{r['wr_pct']:.2f}|{r['pf']:.2f}|{r['max_cl']}|{r['dd_pct']:.1f}|{r['ann_pct']:.1f}|{r['r_dd']:.1f}|{r['n_trades']}|{r['data_min_utc'][:10]}|{r['data_max_utc'][:10]}|\n"
        )
    _write_text(out_md, "".join(md_lines))

    print(f"Wrote {out_json}", flush=True)
    print(f"Wrote {out_md}", flush=True)


if __name__ == "__main__":
    main()
