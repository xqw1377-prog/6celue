# 6celue — 六币种 V4 策略 + 4年历史数据

## 概述

6 个币种的 V4 量化交易策略配置 + 4 年合约 3M K 线历史数据，供前端交易测试使用。

## 币种

| 币种 | 配置文件 | ATR | Trail | WR% | MaxCL | 年化% | DD% |
|------|---------|-----|-------|-----|-------|-------|-----|
| BTC | `btc02_golden.json` | 15.0 | 0.7 | 50.4 | 8 | 457 | 16.6 |
| ETH | `eth02_golden.json` | 12.0 | 0.5 | 57.2 | 8 | 637 | 16.2 |
| SOL | `sol02_golden.json` | 12.0 | 0.5 | 59.6 | 6 | 670 | 9.5 |
| BNB | `bnb02_golden.json` | 10.0 | 0.7 | 50.3 | 9 | 730 | 19.3 |
| DOGE | `doge02_golden.json` | 10.0 | 0.7 | 52.5 | 9 | 853 | 14.2 |
| XRP | `xrp02_golden.json` | 8.0 | 0.7 | 54.4 | 7 | 989 | 15.6 |

## 目录结构

```
config/strategies/    # V4 策略配置 JSON (6 个币种)
data/                 # 4 年合约 3M K 线数据 (parquet, Git LFS)
```

## 成本模型

- Fee: 0.04%/side (Binance USDT-M taker)
- Slippage: 0.02%/side
- Round-trip: 0.12%
- 已内嵌在回测引擎中

## 数据说明

- 时间范围: 2022-04-07 ~ 2026-04-06 (4 年)
- K 线周期: 3 分钟
- 每币种约 701,000 根 K 线
- 数据格式: Parquet (通过 Git LFS 存储)
- 列: open, high, low, close, volume, timestamp

## 回测参数

- Risk: 5% (固定金额, 非复利)
- 信号层: κ/Ω 引擎 (Ω∈[各币种区间])
- 约束: WR >= 42%, MaxCL <= 12
