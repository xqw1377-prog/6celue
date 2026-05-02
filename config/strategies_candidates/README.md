# strategies_candidates

试验用策略 JSON **只放这里**，不要直接覆盖 `config/strategies/*02_golden.json`。

## 命名建议

- 格式：`<coin>02_candidate_<简述>_<YYYYMMDD>.json`（例如 `ada02_candidate_edge_vol_20260429.json`）
- **避免**使用 `*02_golden.json` 后缀，以免与 `engine/v8_mother_catalog.list_strategy_configs` 的扫描规则混淆。

## 流程说明

见仓库文档：`docs/WORKFLOW_V5_V8_STRATEGY_TUNING.md`（口径 v5 / V8、固定入口、入库条件）。
