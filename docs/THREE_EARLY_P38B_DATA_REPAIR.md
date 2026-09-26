# P3.8B 历史数据补齐与覆盖复验

**阶段裁定**

```text
趋势引擎架构设计       = COMPLETE
影子工程与因果回放     = COMPLETE
三个早核心能力         = IN DEVELOPMENT
参数与模型选择         = NOT FROZEN
完整执行风险体系       = NOT COMPLETE
样本外赚钱能力         = NO EVIDENCE
生产趋势引擎           = NOT COMPLETE

P3.8B DATA REPAIR             = 数据已补，覆盖复验 FAIL
MODEL PARAMETER CHANGES       = 禁止
LEGACY VALIDATION REUSE       = 禁止
FULL CONTRACT COVERAGE        = FAIL（冻结52：UP 2 / DOWN 1，门仍为各 ≥10）
STRENGTH / PERSISTENCE        = HOLD
ARM / EXTENSION               = HOLD
FORMAL OOS                    = HOLD
PAPER                         = HOLD
LIVE                          = DENIED
```

当前完成的是隔离、可复现、能诚实暴露失败的影子研究系统。**不能**宣称趋势引擎已开发完成，也不能替代现行 `STRONG → FAST_PROBE → 28x` 生产链路。

下一主线：P3.8B 覆盖门 → P3.9 冻结 Strength/Persistence → P4 Arm/Extension/品种 → P5–P8 风险与 OOS/PAPER/LIVE。

## 1. 同步脚本只读审计结论

`scripts/sync_backtest_data_daily.py` **不是日线同步**：

| 项 | 值 |
|----|-----|
| 交易所 | Binance `fapi.binance.com` |
| 合约 | USDT-M 永续 |
| 周期 | **3m**（默认 `--interval 3m`） |
| 输出 | `data/{coin}_futures_3m_{years}y.parquet` |
| 默认保留 | 约 2 年（相对最新 bar 裁剪） |

引擎路径：3m → 15m 聚合；日线/4H 压力由 3m `TimedBar` 流派生。**横截面修复必须补 3m 底层，不能用日线脚本宣称修复完成。**

P3.8B 推荐参数：`retention_years=4`、`trim=false`、`interval=3m`。

## 2. 修复清单（冻结字段）

`p38b_repair_manifest.json` 每条记录含：

```text
exchange, instrument, contract_type, timeframe,
required_start, required_end, warmup_start, source,
expected_bar_count, existing_range, repair_reason, data_layer_role
```

`warmup_start` = 最早 Macro `as_of` − 90d 历史门 − 30d 流动性窗 − 10d 压力回看。

## 3. 三层数据目标

| 层 | 符号 | 说明 |
|----|------|------|
| BTC 目标 | BTCUSDT | 全 Macro 具备 3m/派生 15m/日/4H 压力 |
| 核心确认池 | ETH, SOL, BNB | 各 as-of 分别通过资格 |
| 动态广度池 | `DEFAULT_SYMBOLS_ORDER` 候选 | 每 Macro ≥4 合格 alt；**BNB/ETH/SOL 不计入 alt** |

动态池按预登记宇宙、当时可见上市/流动性选择，禁止 cherry-pick。

## 4. Upsert 与冲突

- 追加合并，主键 `timestamp`
- 同 timestamp OHLCV 不一致 → `p38b_ohlcv_conflicts.json`，**保留已有行，禁止静默覆盖**

## 5. 数据质量验收

见 `p38b_quality_report.json`：单调、无重复主键、缺口清单、边界覆盖、3m→15m 一致、无观察终点后泄漏、上市注册表与本地首 bar 分离。

## 6. 运行

```bash
python -m pytest tests/test_three_early_shadow_p38b.py -q
python -m analysis.three_early.run_p38b_data_repair --dry-run
python -m analysis.three_early.run_p38b_data_repair --use-existing-manifest --backfill-round 1
python -m analysis.three_early.run_p38b_data_repair --use-existing-manifest --backfill-round 2
python -m analysis.three_early.run_p38b_data_repair --use-existing-manifest
```

产物：`analysis/three_early_p38b_20260911/`

覆盖复验必须以 P3.8A 的 52 个 Macro 为冻结单位，禁止因补数后 BTC 变长而扩样本。官方结果：`p38b_frozen_coverage.json`。

```bash
python -m analysis.three_early.run_p38b_frozen_reverify
```

## 7. 冻结 52 Macro 复验（2026-09-11）

| 指标 | 补数前 | 补数后 |
|------|--------|--------|
| `target_btc_complete` | 43 | **52** |
| `core_confirmation_pool_complete` | 6 | 7 |
| `dynamic_breadth_pool_complete` | 30 | 13 |
| `eligible_full_macro_up` | 3 | 2 |
| `eligible_full_macro_down` | 3 | 1 |

首要阻断：核心池 45（BNB 30 日中位成交额约 256 万 < 500 万，**不是缺上市历史**）；另 4 个为 `BREADTH_INSUFFICIENT`。广度从 30 降到 13 是因为 ETH/SOL/BNB 不再计 alt，门槛仍为 alt≥4，**不降门**。

HYPE 质量边界 FAIL：本地首根晚于预热起点，属上市约束，不是静默缺数。ETH 重叠 timestamp 有 OHLCV 冲突，已保留原值、写入冲突报告。

覆盖门通过后：封存新时间验证折 → 再设计 V4；`DEV_VALIDATION_LEGACY_P37` 仅作开发证据。
