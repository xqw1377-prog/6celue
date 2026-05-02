$ErrorActionPreference = 'Stop'

$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PYTHONUNBUFFERED = "1"

# 日更：RUN24 的 3m / 4y parquet；满约 4 年时每次同步裁最旧 1 个 UTC 日。
# 若需立刻补到今天，可把 --min-fresh-hours 改为 0（否则 6h 内刚同步过会 skip）。
python -u -B scripts/sync_backtest_data_daily.py --interval 3m --years 4 --min-fresh-hours 6

# 策略链日跑（需回放目录 + 窗口）与 parquet 解耦，示例：
# python -u scripts/strategy_chain_daily_rerun.py --replay-feed-dir outputs/live_feed_snapshots/<dir> --window-start-utc ... --window-end-utc ...

