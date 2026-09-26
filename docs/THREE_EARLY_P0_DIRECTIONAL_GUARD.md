# P0 DIRECTIONAL DEFENSE GUARD

```text
NAME                       = P0 DIRECTIONAL DEFENSE GUARD
NOT A TREND DETECTOR       = YES
P0 CONTRACT DESIGN         = PASS
P0 IMPLEMENTATION         = THIS ROUND
P0 REPLAY ACCEPTANCE       = SYNTHETIC SCENES + PATH PIN
INCIDENT CONTAINMENT      = CONDITIONAL
ROOT CAUSE / EARLY ENTRY  = NOT COMPLETE (continues at P4)
PAPER / LIVE TREND ENGINE  = HOLD / DENIED

KNOWN LATE-BARS PATH       = DISABLED
GENERAL CHASE BLOCK       = NOT VALIDATED
```

职责只有一句：

> 市场明显普涨时先别做空，明显普跌时先别做多。顺势开仓仍由后续结构事件证明。

```text
DIRECTIONAL
= 已经足以停止逆向交易
≠ 已经足以高杠杆顺势开仓
```

18x 不是风险解除。P4 位置门通过前，TREND 临时上限 **5x**；STRONG 不得自动升杠杆；无明确失效位不得开趋势仓。

---

## 1. 权限顺序

```text
第一层 早防守     DIRECTIONAL 关闭逆向 MR；冲突时 TRANSITION_LOCK
第二层 早判断     日线/4H 压力背景（不触发开仓）
第三层 早进场     P4 结构事件（尚未过门）
第四层 趋势确认   位置仍新鲜才提高风险
第五层 已延伸     保留方向，关闭新追单
```

本层只做第一层，外加临时红线：

```text
V5_TREND_LATE_BARS                 = 0     # 已知 late-bars 路径关闭；不是泛化追单证明
V5_TREND_ATTACK_LEV_ENABLE        = 0     # STRONG 不得自动升到 ATTACK
V5_P0_TREND_LEV_CAP               = 5     # TREND 受控档，含 explicit/set_leverage
V5_P0_TREND_REQUIRE_INVALIDATION   = 1     # 趋势仓必须有正确侧失效价
```

---

## 2. 状态与权限

| 状态 | MR | TREND / FAST_PROBE / 加仓 | 高杠杆 |
|------|----|---------------------------|--------|
| `OFF` / 真震荡 | 双向 | 不因本层授予 | 否 |
| `DIRECTIONAL_UP` | 禁空；4H 下沿多仍走原公式；`V5_P0_ALIGNED_MR` 另允许未触上沿的顺势回踩小仓多（最多 2） | 不自动开；逆向禁 | 否（TREND≤5x） |
| `DIRECTIONAL_DOWN` | 禁多；4H 上沿空仍走原公式；`V5_P0_ALIGNED_MR` 另允许未触下沿的顺势回踩小仓空（最多 2） | 不自动开；逆向禁 | 否 |
| `TRANSITION_LOCK` | **双侧禁新开** | 禁新开 | 否 |
| `STALE` | **双侧禁新开** | 禁新开 | 否 |

已有仓：禁止逆向新开/加仓；保留 STOP 与退出梯子；Major Trend `CLOSE_ALL` **不改**。`BTC_SHOCK` 只被只读复用，不改其状态机。

---

## 3. 证据（滚动，不用东八区 0:00）

时钟：BTC 完成的 3m。输入是已有 MarketBreadth 的 **4H/8H 标准化收益**。

硬开 `DIRECTIONAL`：

```text
valid_count >= 16
AND 同向比例 >= 0.70
AND |median_return| >= 0.004
AND 连续 2 个 3m 窗口
AND 数据新鲜
AND BTC 非强烈反向
```

硬关：

```text
同向比例 < 0.55 并连续 2 窗
```

`TRANSITION_LOCK`（不走 55% 迟滞）：已在 `DIRECTIONAL_*` 时出现强力反证，立即双侧冷静。

```text
DIRECTIONAL_DOWN + 强力 UP 反证 → TRANSITION_LOCK → 双向新开暂停 → 等方向重新建立
```

反证（只读，不改 `CLOSE_ALL`）：

- BTC CoinTrend 强烈反向
- ETH/SOL/BNB 多数反向
- BTC_SHOCK `WATCH+` 反向
- BTC_REVERSAL `CONFIRMING/CONFIRMED` 反向
- 4H/8H 中位收益已翻向

BTC：支持增强；横盘不否决；强烈反向暂缓进入 DIRECTIONAL，已进入则升 LOCK。

---

## 4. 临时风险红线

```text
P4位置门未通过前：
STRONG不得自动升杠杆
无明确失效位不得开趋势仓
NORMAL趋势杠杆临时降至受控档（5x）
```

链 B Decision 仍可能写出 20/30/50；消费层（资金层 + `set_leverage`）按 5x 封顶。影子链 B 不因此变成授权。

```text
KNOWN LATE-BARS PATH = DISABLED
GENERAL CHASE BLOCK  = NOT VALIDATED
```

回踩 CONTINUATION 与对齐方向的 FAST_PROBE 仍可能发单；它们必须过 Guard，但**不能**写成所有延伸位置都不会追。

---

## 5. 日志与第一屏

拦截或状态切换时输出：

```text
market_direction
valid_count
direction_ratio
median_return
guard_state
blocked_side
block_reason
lock_reason
```

`DIRECTIONAL_DOWN` 重启第一屏必须是：

```text
市场：方向性下行
动作：停止新多/加多
趋势空：尚未授权
追空：禁止
现有仓位：原退出合同管理
```

心跳写 `p0_directional_guard.json`。看板芯片与交易链第一屏读同一文件。

---

## 6. 验收指标（防守层，不再看比突破提前多少）

```text
guard_before_harmful_entry_minutes
blocked_counter_mr_count
blocked_signal_counterfactual_pnl
false_block_duration_in_range
direction_flip_delay
stale_fail_closed_count
```

合成场景在 `tests/test_p0_replay_acceptance.py`。现网 K 线回放仍未作为过门条件。

代码：`engine/orthogonal/directional_guard.py`。开仓消费：`engine/live/open_quality.py` 与 `SymbolAgent._pre_open_checks`（在 Decision 授权跳过质量闸之前）。
