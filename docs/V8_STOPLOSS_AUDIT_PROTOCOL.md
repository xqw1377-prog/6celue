# V8 动态止亏审计协议（Hermes Stoploss Audit）v0.1

## 目标

- 在不取消 80% 兜底硬止损的前提下，在 10%~80% 区间引入 Hermes 动态审计，决定 KEEP / TIGHTEN / EXIT。
- 保证“策略链决策可追溯、交易链纯执行可回执、回放只读存证”。

## 触发规则

- 亏损口径：按保证金亏损比例（margin_loss_pct）计算，适配杠杆与隔离模式。
  - `margin_loss_pct = abs(mark_price - entry_price) * leverage / entry_price`
- 审计档位：`10% / 20% / 35% / 50% / 70%`
- 兜底硬止损：`>= 80%` 强制退出，不依赖 Hermes。

## 档位间复审（前密后疏）

- `35%~50%`：冷却默认 600s（可配 `V5_HERMES_STOPLOSS_COOLDOWN_35_50_SEC`）
- `50%~70%`：冷却默认 300s（可配 `V5_HERMES_STOPLOSS_COOLDOWN_50_70_SEC`）
- 其余档位默认不冷却（档位上跳会立即触发审计）

## 输出动作

- KEEP：不改止损
- TIGHTEN：收紧止损到当前价附近，并保证单调性
  - LONG：`new_stop = max(old_stop, mark_price * (1 - tighten_pct))`
  - SHORT：`new_stop = min(old_stop, mark_price * (1 + tighten_pct))`
- EXIT：立即触发平仓事件

## 分数阈值（越亏越严）

- 10%：KEEP if score>=40，否则 TIGHTEN if score>=25，否则 EXIT
- 20%：KEEP if score>=55，否则 TIGHTEN if score>=35，否则 EXIT
- 35%：强制 EXIT
- 50%：禁止 KEEP，仅 TIGHTEN if score>=60，否则 EXIT
- 70%：强制 EXIT

## 深度区“反弹复位”

- 若处于 50% 及以上深度亏损区，且价格从最坏点反弹超过 15%，则清空深度区复审冷却并重新进入更高频监控流程（下一根 bar 允许重新触发审计）。

## 审计存证与回执

- 每次触发审计会写入 JSONL 存证（含 snapshot、score、decision、tighten_pct、reason、model_used）：
  - `<V5_STATE_DIR>/hermes_audit/stoploss_audit.jsonl`
- TIGHTEN 通过 `TRAIL_UPDATE` 下发止损改单；交易链改单成功后写 ACK（execution_event）并回写到持仓状态（pending_id 清空）。

## 开关（环境变量）

- `V5_HERMES_STOPLOSS_ENABLE=1` 启用动态止亏审计（默认关闭）
- `V5_HERMES_STOPLOSS_USE_LLM=1` 启用 LLM 审计（否则使用规则评分）
- `V5_HERMES_STOPLOSS_TIMEOUT_SEC=15` LLM 超时秒数
- `V5_HERMES_STOPLOSS_MODEL` 指定模型（可为空，按任务类型自动选择）
