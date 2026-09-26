# TREND ENTRY VALIDITY PROGRAM

> 日期：2026-09-12  
> 状态：`PRE-REGISTERED / NOT-STARTED`  
> 冻结件：`tests/fixtures/trend_entry_validity/tev0_preregistration.json`

## 1. 裁定

```text
TREND ENTRY VALIDITY PROGRAM = PRE-REGISTERED / NOT-STARTED

研究问题：
“当前 TREND entry 还剩多少可交易趋势？”
≠
“当前是不是 DOWN？”

THREE EARLY
= OBSERVATION ONLY
= NO ENTRY AUTHORITY

TEV
= NO ENTRY AUTHORITY
= NO LIVE AUTHORITY

V5_REGIME_ROUTER_TREND_OPENS
= 1 / UNCHANGED

P0 EXISTING PRODUCTION AUTHORITY
= UNCHANGED
```

`TEV LIVE = DENIED` **不是**整个 P0 实盘被关掉。准确说法：

```text
TEV 没有任何生产权限
现网原有 P0 / TREND 权限维持原状
```

## 2. 已知风险，未被 TEV 修复

现网 TREND 仍然可以开仓，但目前没有证据证明这些开仓发生在有效趋势窗口内。

`V5_REGIME_ROUTER_TREND_OPENS=1` 只能写成 **existing production behavior**，不能写成 TEV-approved。

## 3. 若之后启动：第一刀只重建事实，不碰门

```text
T_regime     = 第一次有效识别趋势
T_candidate  = 原策略第一次具备 TREND 开仓条件
T_actual     = 实际开仓
T_extreme    = 该趋势段后续极值
```

只测：

```text
move_before_entry
move_after_entry
fraction_already_consumed
remaining_favorable_excursion
post_entry_adverse_excursion
delay_from_T_regime
distance_from_recent_extreme
```

真正要证：

> 亏损 TREND 单是不是系统性集中在「趋势已经走掉大半以后才获得开仓权」。

证不出来 → TEV 停止。  
证出来了 → 才有资格研究入场窗口，而不是把 THREE EARLY 接成 SHORT 权限。

## 4. 纪律

不再奖励「更早判断对方向」。只奖励「更早且仍有剩余收益空间的可交易入场」。

```text
P0-1 LATE TREND ENTRY   = 下一研究对象 = TEV 尚未启动
P0-2 SLOW-DRIFT REVERSE  = 风险预算 = 逆向最多 1
JQ                      = CLOSED
MP                      = CLOSED
```
