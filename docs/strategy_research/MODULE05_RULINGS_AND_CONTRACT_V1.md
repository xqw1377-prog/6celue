# Module 05 收益与画像研究工作台 — 设计裁定与合同 V1

> 状态：已裁定（产品）| 工程首批：R0 隔离 + 收益账本 + 每日画像  
> 主交易链、生产调度、30d 参数写回：**首期不动**

## 1. 实施顺序（固定）

1. **只读盘点 + R0 隔离**：核验入口、数据来源、写入路径、副作用。  
2. **收益账本最小闭环**：逐笔去重、费用口径、未实现变化、UNALLOCATED、账户对账。  
3. **每日画像 + 收益图谱首版**：先展示可信数值与缺口。  
4. **三图联动 + 三类回放**。  
5. **预注册实验**（不自动上链）。

**不接受**：先恢复旧策略链自动化再补隔离；不把 `trades.jsonl` 直接当作收益主真值。

## 2. 收益三概念（必须先定义再画图）

| 概念 | 定义 |
|------|------|
| **期间已实现净收益** | 该期间已平仓实现的毛盈亏，加上**已明确归属**到该币的手续费、资金费等现金流（符号见 §3）。 |
| **期间总损益** | 期间已实现净收益 ＋ 期末未实现 － 期初未实现（未实现按 §5 估值）。 |
| **累计损益** | 从固定起点累计；**禁止**把每日未实现余额简单相加冒充累计。 |

## 3. 费用符号与是否已含在毛收益中

| 字段 | 符号约定 | 与 REALIZED_PNL 关系 |
|------|----------|----------------------|
| `realized_pnl_gross` | 交易所 REALIZED_PNL 行原值 | 基准毛项 |
| `commission_usd` | 费用为**负**（支出） | **不含**在 REALIZED_PNL 内，单独加总 |
| `funding_usd` | 费用为**负**（支出） | **不含**在 REALIZED_PNL 内，单独加总 |
| `period_realized_net_usd` | — | `realized_pnl_gross + commission_usd + funding_usd`（仅已归属部分） |

出入金、`transfer`：**不计入**策略收益。无法分配到具体币种的金额 → `UNALLOCATED`，不摊给 24 币。

## 4. 多来源与去重

- `exchange_trade_book.jsonl` 与 `wallet_day_ledger` 的 `realized_rows` 是**同一交易所事实**的不同落盘，**禁止相加**。  
- 去重键：`account_scope` + `symbol` + `trade_id` + `tran_id` + `income_type`（及必要时的 `ts`）。  
- `trades.jsonl` = **本地策略成交叙述**，用于 Strict Parity / 门控归因，**待核对**，不得与交易所流水合并为一条“真值”。

## 5. 未实现、认领、R

- **未实现**：固定 `mark_price_type`（如 `EXCHANGE_MARK`）与 `mark_as_of`；记录 `mark_staleness_sec`。  
- **重启认领仓**：初始成本/风险未知时，`pnl_r` 与部分收益标 `UNKNOWN`，不用认领价冒充原入场。  
- **部分成交/减仓**：按实际数量摊成本与费用；保留 `position_lifecycle_id`。  
- **汇总 R**：每笔用冻结 `initial_risk_usd`；**汇总 R 不得冒充账户收益率**。

## 6. BTC 观察角色

- `role=OBSERVER`：界面显示「无策略交易预期」；缺失记录 ≠ 零收益。

## 7. 贡献展示（首期）

- 展示：**贡献美元**、**盈利贡献美元**（仅正 realized 之和）、**亏损贡献美元**（仅负 realized 之和）。  
- **不**使用 `symbol_pnl / portfolio_pnl` 单一百分比（分母近零或亏损时语义爆炸）。  
- 若需比例：分别定义分母（如「盈利币池正贡献之和」），不得混用一个百分数。

## 8. Live vs 离线差异（两类）

| 类型 | 含义 |
|------|------|
| **Strict Parity 差异** | 相同输入、版本、配置、初始状态下决策不一致。 |
| **策略反事实差异** | 不同执行假设/策略/资金条件下的结果差异；**不能**因曲线不同判 Parity 失败。 |

每条收益序列必须带：`source` + `run_id` + `account_scope` + `execution_model_version`。

## 9. 每日画像（首期主线，不等 R4）

| 产物 | 首期内容 |
|------|----------|
| `daily_symbol_profiles` | 价格、量能、BTC 关联、量价响应、结构、数据质量 |
| `daily_symbol_pnl_profile` | 已实现、未实现变化、成本、对账状态、交易/候选归因 |
| `daily_market_profile` | 广度、量能覆盖、领导关系、分化、延伸 |
| `daily_replay_findings` | 做了什么、错过、被挡、尚不能评价 |
| `daily_hypothesis_cards` | 假设与反例，不自动升级策略 |

详细数值可日产；预测性结论需独立样本门，与数值产出**解耦**。

## 10. 研究输出统一头

```json
{
  "research_only": true,
  "generation_mode": "OFFLINE_RESEARCH",
  "grants_entry_permission": false,
  "execution_order_id": null
}
```

## 11. 工程落点

- 包：`strategy_research/iqta_maps/`  
- 产物：`research_state/iqta_maps/`（禁止写入 `state_live` 与生产配置路径）  
- 盘点：`scripts/strategy_research_r0_inventory.py`  
- 账本：`scripts/strategy_research_build_profit_ledger.py`
