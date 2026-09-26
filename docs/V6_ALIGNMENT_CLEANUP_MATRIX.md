# V6 对齐与清理矩阵

Generated: 2026-06-08

## 1. 单一权威入口

| 主题 | 权威文件 | 说明 |
|---|---|---|
| 产品总览 | `docs/V6_PRODUCT_OVERVIEW.md` | V6 产品定位、分层、关键运行态产物 |
| 分层契约 | `docs/STRATEGY_CHAIN_CONTRACT.md` | 策略链/交易链/Track A/Track B 的核心规则 |
| 上线放行 | `docs/STRICT_PARITY_RELEASE_STANDARD.md` | Strict parity 门禁与放行三态 |
| 币池真源 | `engine/coin_registry.py` + `docs/24coin_manifest.md` | 默认 symbols 顺序与策略配置真源 |
| 仓库首页 | `README.md` | 只做导航，不再承载旧 V4/6 币口径 |

## 2. 已执行清理

### 2.1 已删除重复文档/脚本

- `docs/PRODUCT_DOC_INDEX.md`
- `docs/strategy_rules_final_v1_1.md`
- `docs/SHORT_HORIZON_PARITY_OPS.md`
- `docs/OPTIMIZATION_PLAN_FINAL.md`
- `docs/WORKFLOW_V5_V8_STRATEGY_TUNING.md`
- `docs/live_candidate_16_execution.md`
- `docs/reports/strategy_chain_short_loss_cluster_2026-05-23.md`
- `docs/baselines/*.md` 历史时间戳摘要（已仅保留 `*latest*.md`）
- `safe_start_live.ps1`
- `start_live6.ps1`
- `start_live10.ps1`
- `start_live11.ps1`
- `start_pass3.ps1`
- `start_pass7.ps1`
- `scripts/start_live8.ps1`
- `scripts/start_trade10.ps1`
- `scripts/restart_live8.ps1`
- `scripts/restart_trade10.ps1`
- `scripts/split_main_v5.py`
- `scripts/check_data_freshness.py`
- `scripts/quick_check.py`
- `scripts/quick_system_check.py`
- `scripts/lab/check_*.py` 实验诊断脚本整批
- `main_v5.py.bak`
- `test_stop_loss.log`
- `test_trade_execution.log`
- `test_trade_execution_simple.log`
- `24coins_summary.md`
- `debug-no-trade-trigger.md`
- `scripts/lab/try_*.py` 首批实验脚本（24 个）
- `scripts/lab/quick_*.py` 首批实验脚本（4 个）
- `scripts/lab/verify_*.py` 首批实验脚本（11 个）

### 2.2 已迁移/收口

- 根 README 已从“6 币种 V4 策略”改为 V6/Strict Parity 导航入口。
- `24coins_strategy_params_table.md` 已迁入 `docs/ACTIVE_STRATEGY_PARAMS_20260607.md`。
- parity 日检与验收已收口到 `scripts/compare_live_vs_offline_last24h.py` 与 `scripts/run_consistency_acceptance.py`。
- `strategy_rules_final_v1_1.md` 的 strict comparable / 唯一键 / strategy-only execution 要点已并入 `docs/STRATEGY_CHAIN_CONTRACT.md`。
- `SHORT_HORIZON_PARITY_OPS.md` 的 1m parity-first 运营口径已并入 `docs/STRICT_PARITY_RELEASE_STANDARD.md`。
- `docs/baselines/` 已按“保留 `latest` Markdown 摘要、删除历史 Markdown 摘要、保留 JSON 机器产物”收口。
- 启动入口已明确收口到统一 launcher 思路，不再保留多份写死 symbols 的旧入口脚本。
- docs/ 的产品入口收口到 `V6_PRODUCT_OVERVIEW.md`。

## 3. 当前建议保留

| 类别 | 保留文件 | 原因 |
|---|---|---|
| 产品文档 | `docs/V6_PRODUCT_OVERVIEW.md` | 当前最适合作为单一入口 |
| 契约 | `docs/STRATEGY_CHAIN_CONTRACT.md` | V6 决策/执行边界真源 |
| 放行 | `docs/STRICT_PARITY_RELEASE_STANDARD.md` | Strict parity 放行真源 |
| 币池 | `docs/24coin_manifest.md` | 与 `engine/coin_registry.py` 对齐 |
| 活跃参数表 | `docs/ACTIVE_STRATEGY_PARAMS_20260607.md` | 当前运行参数的人工快照 |
| 实盘入口 | `scripts/start_live14.ps1` | 当前仍在使用的 live 启动脚本 |
| 回测入口 | `run_v5.py` | 标准回测入口 |
| 实盘主程序 | `main_v5.py` | 交易链入口 |
| parity 工具 | `scripts/compare_live_vs_offline_last24h.py` / `scripts/run_consistency_acceptance.py` | 日检与 parity 验收仍在使用 |
| 研究验证 | `scripts/verify_8coin_windows.py` / `scripts/verify_candidates_2y.py` | 仍有研究用途，暂保留 |
| 运维小工具 | `scripts/check_live_trading.ps1` / `scripts/check_streamlit.ps1` | 简单进程检查，暂保留 |
| 基线摘要 | `docs/baselines/*latest*.md` | 仅保留当前人工可读摘要 |
| 基线机器产物 | `docs/baselines/**/*.json` | 保留历史审计与程序消费产物 |

## 4. 下一轮建议处理

| 动作 | 文件/范围 | 备注 |
|---|---|---|
| 评估后处理 | `docs/OPENCODE_DATA_REPLAY_SPEC.md` 等外部交付型说明 | 可能继续并入主契约或归档 |
| 评估后处理 | 根目录剩余历史报告/方案文件 | 继续做“只保留主线入口”的收口 |
| 对齐优化 | `engine/coin_registry.py` / `scripts/start_live14.ps1` / docs | 开始从文档清理转向代码真对齐 |

## 5. 清理边界

本轮只处理 `docs + 脚本 + 明显无用备份/日志`，未触碰：

- `config/strategies/*`
- `data/*`
- 现有实盘运行态目录
- 大量已有未提交实验文件

后续如需继续深清理，建议先按“保留 / 归档 / 删除”表逐批确认，再动根目录实验脚本与历史报告。
