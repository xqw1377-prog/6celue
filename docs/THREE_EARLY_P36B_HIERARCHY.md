# THREE EARLY TREND ENGINE V1.1 — P3.6B 趋势过程分层与历史扩展

> 日期：2026-09-11  
> 范围：Macro Trend Regime / Entry Episode 双层、聚类过度合并诊断、动态合格池、BTC 最长可用历史。  
> 边界：开发/验证材料。不调 Build、Persistence、Arm、Extension、阈值。

## 1. 裁定

```text
P3.6 LABEL CONTRACT          = PASS
P3.6A CLUSTERING ENGINEERING = PASS
P3.6A CROSS SPLIT LEAKAGE    = PASS
P3.6A INDEPENDENT COVERAGE   = FAIL
P3.6B HIERARCHY AND HISTORY  = COMPLETE
P3.6B MACRO COVERAGE         = PASS
P3.6B CLUSTERING VERDICT     = COVERAGE_OK
P3.6A ENTRY EVENT COVERAGE   = FAIL
P3.7 STRENGTH/PERSISTENCE    = 可开始（见 P37 文档）
STRENGTH / PERSISTENCE       = IN_P37
EXTENSION                    = HOLD
FORMAL OOS                   = HOLD
PAPER                        = HOLD
LIVE                         = DENIED
```

P3.6A 结果可信：独立化规则已落地，跨折泄漏为零，但独立趋势簇不足是**已证明的事实**，不是“尚未验证”。

不能通过放宽结构登记来凑趋势簇。应先判断聚类是否过度合并，再扩展历史。

## 2. 两层事件模型

| 层级 | 含义 | 用途 |
| --- | --- | --- |
| **Macro Trend Regime** | 一轮日线/4H 方向过程 | 校准趋势形成、Direction Strength、Persistence |
| **Entry Episode** | 同一大趋势内的初次释放、回撤后延续、压缩后释放 | 校准 Entry Arm、Extension、入场位置 |

同一 Macro Regime 内多个 Entry Episode **不能**当作独立大趋势；统计拆分时，同一 Macro 的所有 Episode 必须进入同一训练/验证折。

新增字段：

```text
macro_regime_id
entry_episode_id
episode_parent_regime_id
reset_event
reset_observed_at
```

允许建立新 Entry Episode 的重置事件（冻结）：

```text
confirmed_pullback
confirmed_compression
confirmed_chop
new_registered_structure
```

新高/新低、同一结构位反复穿越 **不产生** 新 Episode。

## 3. 聚类过度合并诊断

对每个 Macro 趋势簇输出：

- 起止时间与持续天数
- 原始趋势路径事件数
- 合并边及原因
- 是否出现已确认回撤/压缩/CHOP
- 是否登记过新结构
- 候选 Entry Episode 切分点
- 4H 波段跨度与是否跨多周

若簇跨数周、内部已有因果重置但 `entry_episode_count == 1`，标记为 **A_CLUSTERING_OVER_MERGE** 信号。

## 4. 动态合格池（无幸存者偏差）

固定 24 币交集会被最晚上线币限制历史。P3.6B 改为 as-of 动态池：

```text
symbol 已上市 ≥ min_history_days
AND 过去窗口成交额 ≥ 流动性门
AND 数据连续性通过
AND 资格仅使用 as_of 以前数据
```

稳定核心池：`BTC ETH SOL BNB`

输出：`core_pool_sync`、`dynamic_market_breadth`、`eligible_symbol_count`、`universe_version`

历史扩展：使用本地最长 BTC 永续切片（当前 `btc_futures_3m_2y.parquet` ≈ 730 天），横截面广度按每个结构登记时点的动态池重建。

## 5. 覆盖门

**Macro Trend Regime**（独立门，不降低）：

```text
TREND_UP macro regimes   ≥ 10
TREND_DOWN macro regimes ≥ 10
```

Entry Episode 另行报告，**不得**用同一大趋势内的回撤机会补足 Macro 门槛。

## 6. P3.6A 50 条代表样本

保留为回归集，**不能**承担强度模型验证（独立趋势仅 6 簇）。

描述性指标分母必须是**完整连续监测天数**：

```text
candidate precision 0.80
false candidate rate 0.0066/day
EARLY_CONFIRMED → EARLY_ENTRY 0/2
```

## 7. P3.6B 完成后两种路径

```text
A 聚类过度 → 修复层级与重置规则 → 重新计算独立覆盖
B 聚类合理但历史过程不足 → 扩展历史或等待新数据 → 不启动 P3.7
```

只有 Macro 多空覆盖门满足且跨折泄漏仍为零，才可进入 P3.7 校准 `persistence_axis`。

## 8. 首轮运行结果（2026-09-11）

扫描区间：BTC 最长本地切片 **730.5 天**（2024-08-20 → 2026-08-21），动态合格池 `p36b-dynamic-v1-20260911`。

| 指标 | 452 天交集（P3.6A） | 730 天扩展（P3.6B） |
| --- | ---: | ---: |
| 原始 TREND_UP | 18 | 32 |
| 原始 TREND_DOWN | 14 | 21 |
| P3.6A 独立簇 TREND_UP | 2 | 6 |
| P3.6A 独立簇 TREND_DOWN | 4 | 6 |
| **Macro TREND_UP** | — | **31** |
| **Macro TREND_DOWN** | — | **21** |
| Entry Episode UP / DOWN | — | 304 / 263 |

结论：

1. **Macro 层未过度合并**：32 原始多头趋势 → 31 个 Macro Regime（几乎 1:1），不是「4H 未翻转就吞并数周」。
2. **452 天窗口的 18→2 是 P3.6A `event_cluster_id` 泄漏防护过严 + 历史不足**，不是 Macro 定义错误。
3. **Macro 覆盖门在扩展历史上 PASS**；P3.6A 独立簇门仍 FAIL（趋势 6/6，SIPHON 4/5）。
4. `cross_split_leakage = 0`（Macro + cluster 双层分组均保持）。
5. P3.7 `persistence_axis` **仍 HOLD**——需另开裁定：Macro 门已通过，但强度校准须用 Macro 单元而非 P3.6A 50 条回归集。

```text
python -m analysis.three_early.run_p36b_hierarchy
python -m pytest tests/test_three_early_shadow_p36b.py tests/test_three_early_shadow_p36a.py -q
```
