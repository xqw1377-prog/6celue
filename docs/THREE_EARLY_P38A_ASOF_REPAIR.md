# P3.8A As-Of Data and Metric Repair

**阶段裁定（2026-09-11）**

```text
P3.8 COVERAGE DIAGNOSIS     = PASS
FULL CONTRACT COVERAGE      = FAIL（待补数后重评）
LISTING/DATA SEMANTICS      = REPAIRED（P3.8A）
TIMING SIGN CONVENTION      = FROZEN（P3.8A）
P3.8A AS-OF DATA REPAIR     = 可运行
V2                          = LEADING DEV CANDIDATE
V2/V3 时间比较               = TIMING_METRIC_UNVERIFIED
V4 / ARM / EXTENSION / OOS / PAPER = HOLD
LIVE                        = DENIED
```

## 1. 上市语义 vs 本地历史

P3.8 将「本地首根 K 线」误当作「上市时间」，导致早期 Macro 把 BTC/BNB 标成「上市不足 90 天」。P3.8A 拆成两个独立量：

| 字段 | 含义 |
|------|------|
| `instrument_listing_age` | 相对交易所真实上市时间的年龄 |
| `local_history_available_age` | 相对本地 parquet 首根 bar 的年龄 |

统一资格状态：

| 状态 | 含义 | 可完整评价 |
|------|------|-----------|
| `NOT_LISTED_AS_OF` | 当时尚未上市 | 否 |
| `LISTED_HISTORY_INSUFFICIENT` | 已上市但上市历史不足合同门 | 否 |
| `SOURCE_HISTORY_MISSING` | 已上市但本地无覆盖 | 否，**可补数** |
| `SOURCE_GAP` | 覆盖区间内断裂 | 否，**可修复** |
| `ELIGIBLE` | 全部通过 | 是 |

上市时间注册表：`tests/fixtures/three_early/p38a_instrument_listing_registry.json`

## 2. 三维资格门（不可混用）

```text
target_btc_complete              # 仅 BTCUSDT
core_confirmation_pool_complete  # ETH / SOL / BNB
dynamic_breadth_pool_complete  # alt ≥ 4，不降门槛
```

动态池仅 ETH+SOL 时继续 `BREADTH_INSUFFICIENT`；**不得**把最低 4 币降为 2。

## 3. 时间领先指标（冻结）

```text
confirmation_lead_minutes = operational_breakout_time - confirmation_time
```

| 符号 | 含义 |
|------|------|
| `> 0` | 突破前确认（提前） |
| `= 0` | 同时 |
| `< 0` | 突破后确认（过晚） |

P3.7/P3.8 旧字段 `early_confirmed_lead_minutes = confirmation - breakout` 已标为 `SUPERSEDED_BY_P38A`。若旧值为 **+270**（突破后 270 分钟），新口径为 **-270**，并记 `SIGN_CONVENTION_ERROR`。

在口径关闭前，V2/V3 时间优劣比较状态为 **`TIMING_METRIC_UNVERIFIED`**。

## 4. 晚确认归因（单主因）

每个 DOWN Macro 输出：

- `primary_late_cause`：最先造成不可确认的门（唯一）
- `contributing_late_causes`：其他共同因素
- `marginal_delay_minutes`：单独移除该门可提前的分钟数

`UPDATE_CADENCE_LATE` 记录 `cadence_minutes=15`，边际延迟上限为一个 bar 边界（15 分钟），不把多门总延迟全部归到更新频率。

## 5. 输入溯源

`p38a_input_provenance.json` 记录每个 symbol：

- 来源路径、span 标签（2y/4y）
- `file_sha256`
- 本地首尾时间、缺口样本
- as-of 资格抽样

## 6. 分折（V4 预备）

P3.7 `DEV_VAL` 折永久封存为 `DEV_VALIDATION_LEGACY_P37`，不得用于 V4 选择。

新标签：

```text
DEV_TRAIN
DEV_VALIDATION_NEW   # V4 规则冻结后只读一次
PURGED
EMBARGOED
```

## 7. 运行

```bash
python -m pytest tests/test_three_early_shadow_p38a.py -q
python -m analysis.three_early.run_p38a_asof_repair
```

产物目录：`analysis/three_early_p38a_20260911/`

- `p38a_asof_repair_result.json` — 主报告
- `p38a_gap_matrix.json` — 修复语义后的缺口矩阵
- `p38a_down_late_attribution.json` — 单主因归因
- `p38a_input_provenance.json` — 输入溯源

**P3.8 旧报告哈希保留在 `p38_artifact_hashes_preserved`，不覆盖 `analysis/three_early_p38_20260911/`。**

## 8. 数据补齐

优先符号：BTC、ETH、SOL、BNB。评估见 `data_repair_plan`；同步脚本：`scripts/sync_backtest_data_daily.py`。

完整覆盖门不变：

```text
eligible_full_macro_up   >= 10
eligible_full_macro_down >= 10
```

补数并重跑 P3.8A 后，若仍 FAIL，继续补 alt 广度池历史，**不得**降低 `MIN_BREADTH_ALTS=4`。

## 9. 代码入口

| 模块 | 职责 |
|------|------|
| `p38a_eligibility.py` | 五态资格 + 三维池 |
| `p38a_timing.py` | 冻结领先公式 |
| `p38a_late_attribution.py` | 单主因归因 |
| `p38a_gap_matrix.py` | 修复后缺口矩阵 |
| `p38a_provenance.py` | 输入溯源 |
| `p38a_split.py` | V4 分折标注 |
| `p38a_data_repair.py` | 补数评估 |
