# 24-Coin Pool — Configuration Manifest

Generated: 2026-06-08

## Single Source of Truth

- Coin order / default universe: [coin_registry.py](file:///c:/Users/xqw13/6celue_v5/engine/coin_registry.py) `DEFAULT_SYMBOLS_ORDER`
- Live entrypoint (resolves `--symbols` from registry at launch time): [start_live14.ps1](file:///c:/Users/xqw13/6celue_v5/scripts/start_live14.ps1)
- Golden strategy configs: `config/strategies/<coin>02_golden.json`

## Rules (Code-Accurate)

- Default symbols are derived from `engine.coin_registry.default_symbols_usdt(only_with_config=True)` and may be overridden by `V5_SYMBOL_ORDER`.
- Golden config naming is `<coin>02_golden.json` (no underscore); e.g. `btc02_golden.json`.
- Backtest parquet naming default is `<coin>_futures_3m_4y.parquet` (lowercase coin).
- Default universe is not identical to the tradable universe: current live mode loads 24 symbols, but tradable symbols are further constrained by `state_live/open_allow_symbols.json`, `BTC_MASTER_ONLY`, `V5_ALLOW_BTC_TRADING`, and `OPEN_ALLOW_TIERS`.
- Current production posture is 24-symbol monitored universe + 23-symbol tradable universe: BTC remains loaded for master/bias/reference use, while `BTC_MASTER_ONLY=1` and `V5_ALLOW_BTC_TRADING=0` keep BTC out of new opens.

## Current Default Universe (Ordered)

| # | Symbol | Golden Strategy JSON | 4Y Parquet |
|---|--------|----------------------|------------|
| 1 | HYPEUSDT | `hype02_golden.json` | `hype_futures_3m_4y.parquet` |
| 2 | ENAUSDT | `ena02_golden.json` | `ena_futures_3m_4y.parquet` |
| 3 | NEARUSDT | `near02_golden.json` | `near_futures_3m_4y.parquet` |
| 4 | TAOUSDT | `tao02_golden.json` | `tao_futures_3m_4y.parquet` |
| 5 | LINKUSDT | `link02_golden.json` | `link_futures_3m_4y.parquet` |
| 6 | AAVEUSDT | `aave02_golden.json` | `aave_futures_3m_4y.parquet` |
| 7 | DOGEUSDT | `doge02_golden.json` | `doge_futures_3m_4y.parquet` |
| 8 | ADAUSDT | `ada02_golden.json` | `ada_futures_3m_4y.parquet` |
| 9 | XMRUSDT | `xmr02_golden.json` | `xmr_futures_3m_4y.parquet` |
| 10 | SUIUSDT | `sui02_golden.json` | `sui_futures_3m_4y.parquet` |
| 11 | FETUSDT | `fet02_golden.json` | `fet_futures_3m_4y.parquet` |
| 12 | ORDIUSDT | `ordi02_golden.json` | `ordi_futures_3m_4y.parquet` |
| 13 | SOLUSDT | `sol02_golden.json` | `sol_futures_3m_4y.parquet` |
| 14 | ETHUSDT | `eth02_golden.json` | `eth_futures_3m_4y.parquet` |
| 15 | XRPUSDT | `xrp02_golden.json` | `xrp_futures_3m_4y.parquet` |
| 16 | LTCUSDT | `ltc02_golden.json` | `ltc_futures_3m_4y.parquet` |
| 17 | AVAXUSDT | `avax02_golden.json` | `avax_futures_3m_4y.parquet` |
| 18 | WLDUSDT | `wld02_golden.json` | `wld_futures_3m_4y.parquet` |
| 19 | BNBUSDT | `bnb02_golden.json` | `bnb_futures_3m_4y.parquet` |
| 20 | OPUSDT | `op02_golden.json` | `op_futures_3m_4y.parquet` |
| 21 | TIAUSDT | `tia02_golden.json` | `tia_futures_3m_4y.parquet` |
| 22 | RENDERUSDT | `render02_golden.json` | `render_futures_3m_4y.parquet` |
| 23 | BTCUSDT | `btc02_golden.json` | `btc_futures_3m_4y.parquet` |
| 24 | BCHUSDT | `bch02_golden.json` | `bch_futures_3m_4y.parquet` |


