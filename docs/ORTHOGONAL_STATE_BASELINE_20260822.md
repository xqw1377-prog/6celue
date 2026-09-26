# 正交状态机冻结基线（现行规则 vs 目标规则）

状态：正式冻结  
日期：2026-08-22  
范围：市场状态 / 权限 / 趋势快慢路径  
交易代码：当前不执行任何修改  

本文作为后续代码改造、Shadow 对照和验收的统一基线。

---

## 一、总体架构对照

| 维度 | 现行实现 | 冻结后的目标 |
|---|---|---|
| 核心模型 | 单一 regime 标签承担趋势、震荡、情绪、入场和出场 | 拆成 CoinTrend、MarketBreadth、BTCShock、PositionDirective 四个模块 |
| 重算方式 | 每根 3 分钟 K 重算四种市场标签 | 各层按自己的时间尺度更新，Router 只组合权限 |
| 时间尺度 | 4 小时和 3 分钟证据混在同一个标签 | 4 小时管单币趋势，市场广度管共振，3 分钟 BTC 只管冲击和快路径 |
| 策略切换 | 标签变化直接决定趋势 / MR 谁获得控制权 | Router 输出明确的引擎、方向、仓位和入场模式 |
| 状态与持仓 | 市场标签变化可以触发持仓退出 | 市场判断与持仓生命周期彻底解耦 |
| 可解释性 | 下游根据标签自行解释 | 每次权限输出状态快照、证据、原因码和规则版本 |

---

## 二、CoinTrend 对照

| 规则 | 现行实现 | 冻结后的目标 |
|---|---|---|
| 状态 | STRONG_UP、STRONG_DOWN、RANGE、TRANSITION 混合表达 | UP / DOWN / NONE / UNKNOWN |
| 数据周期 | 4 小时结构中混入 3 分钟指标 | 只使用已完成的 4 小时证据 |
| 结构判断 | 高低点结构或 EMA 条件满足其一即可 | 高低点结构、EMA50/200 方向及斜率必须一致；冲突进入 NONE |
| 趋势距离 | 24/48/72 小时任一绝对收益达到 4% | 使用收益/实现波动率、价格离 EMA 的 ATR 倍数等标准化距离 |
| 3 分钟 ADX | 可一票把 STRONG 降为 TRANSITION | 只能决定当前能否入场，不得改变 CoinTrend |
| 3 分钟均距 | 可参与 RANGE/TRANSITION 分类 | 只进入入场条件，不进入 CoinTrend |
| 绝对收益 | 单段 4% 可能制造 STRONG | 不再作为单独趋势成立条件 |
| 进入与维持 | 同一阈值 | 进入严、维持宽，使用双阈值滞回 |
| 最短保持 | 没有 | 软减弱至少保持 1 根 4 小时 K |
| 硬失效 | 与普通指标减弱混在一起 | 结构位有效击穿、保护止损、快路径反转确认可立即失效 |
| 多空转换 | 可以直接切换或直接落到 RANGE | UP↔DOWN 禁止直穿，必须留下 NONE 或快速过渡记录 |
| 数据不足 | 可能被当作非趋势 | 进入 UNKNOWN：禁新开、不主动平旧仓、旧仓保护 |

---

## 三、MarketBreadth 对照

| 规则 | 现行实现 | 冻结后的目标 |
|---|---|---|
| 市场广度 | 基本未进入核心趋势系统 | 成为独立市场共振层 |
| 状态 | 无稳定独立状态 | RISK_ON / MIXED / RISK_OFF / UNKNOWN |
| 快慢表达 | 可能继续增加新标签 | 只用元数据：confirmation_source=SLOW/FAST |
| 确认过程 | 无正式状态机 | OBSERVING → FAST_TRANSITION → CONFIRMED |
| 币种投票 | 简单涨跌家数或未使用 | 每币先形成 UP / NEUTRAL / DOWN 票 |
| 投票口径 | 微涨也可能算上涨 | 按币种自身波动设置中性区 |
| 家数统计 | 可能受个别币影响 | 等权统计有效方向票 |
| 收益统计 | 易受极端收益影响 | 使用截尾后的中位收益 |
| 成交额 | 大币可能完全主导 | 权重封顶，防止少数币控制结果 |
| 极端币 | 可能污染整体判断 | 截尾或剔除后再计算离散度 |
| BTC 处理 | 同时参与方向过滤和市场观察 | BTC 只做冲击源，不在 24 币投票里重复计算 |
| RISK_ON | 未形成正式权限 | 放大同向趋势权限，允许正常多头趋势仓 |
| MIXED | 容易被当作 RANGE | 降仓，只放过结构强、omega 高的独立行情 |
| RISK_OFF | BTC 方向可能一票否决 | 停止反向加仓，已有仓保护，是否退出另行判断 |
| 缺失数据 | 可能回落为中性 | 进入 UNKNOWN 并关闭新开仓 |

---

## 四、BTCShock 与快路径对照

| 规则 | 现行实现 | 冻结后的目标 |
|---|---|---|
| BTC 作用 | 对山寨币统一硬同向过滤 | 短时冲击源，后续相关/Beta 分档 |
| 冲击状态 | 没有独立生命周期 | NORMAL / UP_SHOCK / DOWN_SHOCK |
| 硬触发 | 无明确独立层 | 已完成 3 分钟 K 达到 ±2% |
| 动态触发 | 无 | 3 分钟收益达到自身波动 4～6 倍且量能异常 |
| 价格来源 | 需统一 | 优先指数价或多源中位价 |
| 单所插针 | 可能误触发 | 识别为数据异常，不进入快路径 |
| 内部流程 | 标签立即重算 | NORMAL→SHOCK→OBSERVING→FAST_TRANSITION→CONFIRMED/REJECTED |
| SHOCK 权限 | 可能改变 regime | 只能 PROTECT，禁止砍仓、反手或追单 |
| DOWN_SHOCK | 与其他变化基本对称 | 撤未成交开仓、暂停新增、高 Beta/高杠杆收紧保护 |
| UP_SHOCK | 可能推动追多 | 禁新空、空仓保护，但不立即追多 |
| 持续确认 | 无正式观察窗 | 观察 6～15 分钟，回吐不得超过冲击幅度约 30%～40% |
| 广度确认 | BTC 单独决定 | 24 币约 70%～75% 同向、中位收益同向、同向量能约 65% |
| 连续性 | 单个时点判断 | 连续 2～3 个已完成 3 分钟窗口 |
| BTC 独涨 | 可能抬升全市场趋势 | 不得形成 RISK_ON 快速确认 |
| BTC 与 24 币共振 | 无独立快路径 | 可以通过 FAST 确认市场级趋势改变 |
| 方向转换 | 可能直接多空对穿 | 必须留下 FAST_TRANSITION 记录 |
| 快路径失败 | 状态自然回落 | 明确 REJECTED，广度回 MIXED，试探仓退出 |

上述阈值作为首版可配置参数，最终由历史回放校准，不固化为永久常数。

---

## 五、EntryMode 与快速反转对照

| 组合 | 冻结后的权限 |
|---|---|
| CoinTrend=UP，Breadth=RISK_ON，NORMAL | NORMAL_TREND LONG，允许正常趋势仓 |
| CoinTrend=UP，Breadth=MIXED | 允许 LONG，但提高 omega、降低仓位、限制加仓 |
| CoinTrend=UP，Breadth=RISK_OFF | 停止多头加仓，已有仓进入 PROTECT |
| CoinTrend=NONE，FAST 确认 RISK_ON | 允许极小 FAST_PROBE LONG |
| CoinTrend=DOWN，FAST 确认 RISK_ON | 先执行快速反转退出处理空头，再允许极小 FAST_PROBE LONG |
| CoinTrend 未转 UP | FAST_PROBE 不得冒充正常趋势仓 |
| 15 分钟或 1 小时继续确认 | 允许分阶段增加，但仍受试探仓上限控制 |
| 4 小时正式转 UP | FAST_PROBE 才能升级为 NORMAL_TREND |
| 快路径 REJECTED | 试探仓退出，禁止转交 MR 阶梯 |
| 任意 SHOCK 尚未确认 | BLOCKED，禁止反手和新追单 |

空头方向完全对称。

快路径退出权限：正常只有 4 小时结构破坏才 REDUCE/EXIT。已确认的市场级快速反转是第二条独立退出，可以处理逆向仓。BTCShock 本身只有 PROTECT。

---

## 六、PositionDirective 对照

| 维度 | 现行实现 | 冻结后的目标 |
|---|---|---|
| 定位 | 持仓行为附着在 regime 标签上 | 每币、每方向、每批次独立指令 |
| 指令 | 多处分散判断 | HOLD / PROTECT / REDUCE / EXIT |
| 分类变化 | 离开 STRONG 可能触发退出 | 分类变化本身不得直接平仓 |
| 3 分钟动能下降 | 可能影响趋势持仓 | 只停止新开 |
| 广度转弱 | 可能切换策略 | 停加仓并 PROTECT |
| 4 小时结构破坏 | 与其他退出原因混合 | 正常路径下的 REDUCE/EXIT 依据 |
| 快速市场反转 | 没有正式退出权限 | 第二条独立退出路径，可处理逆向仓 |
| 单纯 BTCShock | 可能误砍仓 | 只能 PROTECT |
| 保护恢复 | 可能随状态放宽 | 已收紧的保护不自动放宽 |
| 快路径失败 | 可能被其他策略接管 | FAST_PROBE 必须退出，不得交给 MR |

保护只能沿 HOLD → PROTECT → REDUCE → EXIT 收紧。

---

## 七、RegimeRouter 输出契约

Router 不再输出新的市场标签，只输出统一权限：

| 输出字段 | 含义 |
|---|---|
| allowed_engine | TREND、MR 或 NONE |
| allowed_direction | LONG、SHORT 或 NONE |
| entry_mode | NORMAL_TREND、FAST_PROBE、BLOCKED |
| max_position_multiplier | 当前组合允许的仓位系数 |
| allow_add | 是否允许继续加仓 |
| position_directive | HOLD、PROTECT、REDUCE、EXIT |
| reason_codes | 哪些证据允许、限制或拒绝交易 |
| state_snapshot_version | 本次决策使用的状态版本和时间点 |

`agent.py`、`trader.py` 和两个策略引擎只能消费这份权限，不得自行解释 RISK_ON 或重新组合规则。

---

## 八、MR 核边界

| 项目 | 冻结规则 |
|---|---|
| 4 小时触边公式 | 不动 |
| omega 公式 | 不动 |
| 反转阶梯公式 | 不动 |
| BTC 处于 SHOCK | 禁止 MR 新开 |
| 快路径确认单边市场 | 禁止反方向 MR 新开 |
| 广度明显一边倒 | 反方向 MR 加严或关闭 |
| 已有 MR 仓 | 原阶梯继续管理，统一风险保护仍拥有更高优先级 |
| FAST_PROBE 失败 | 禁止交给 MR 接管 |

日亏熔断和 KillSwitch 继续作为系统级最高优先级风险层，不并入本次市场状态设计。

---

## 九、实施分期

| 阶段 | 内容 | 交易行为 |
|---|---|---|
| P0 | 四模块、CoinTrend 双阈值、移除 3 分钟污染、PositionDirective、统一 Router、UNKNOWN、时间戳、关闭 BTC 硬同向 | 新旧系统并行，只记录和比较，不切实盘 |
| P1 | 24 币广度、BTCShock 状态机、FAST_TRANSITION、FAST_PROBE、快速反转退出、事件幂等 | 回放与 Shadow 验证后分项启用 |
| P2 | 滚动相关/Beta、分阶段加仓、仓位系数、参数回放校准 | 在稳定状态机上优化收益效率 |

---

## 十、冻结验收不变量

> **2026-08-23 修订：** 组合级引擎选择（`PortfolioRegime` / `PortfolioEngine`、NONE 过桥、单币 EligibilityFilter）见 [PORTFOLIO_REGIME_BASELINE_20260823.md](PORTFOLIO_REGIME_BASELINE_20260823.md)。本节不变量仍有效；该文档 §十二为组合级增补项。

1. 没有新完成 4 小时 K 或硬失效事件，CoinTrend 不得改变。
2. 3 分钟 ADX 不得出现在 CoinTrend 变更原因中。
3. UP 与 DOWN 之间必须留下 NONE 或 FAST_TRANSITION 记录。
4. SHOCK 撤单和保护动作必须幂等。
5. 重启后连续窗口、最短保持和快速过渡状态不得丢失。
6. 数据不足必须进入 UNKNOWN。
7. FAST_PROBE 不得计入正常趋势仓。
8. 快路径失败不得将试探仓交给 MR。
9. 两个引擎不得同时获得相反方向开仓权。
10. 每笔权限必须能追溯状态层、证据、原因码和规则版本。
11. HYPE 不得再因 3 分钟 ADX 下降而改变 CoinTrend 或自动平仓。
12. BTC 单独上涨 2%、24 币不跟，不得形成 FAST 确认的 RISK_ON。
13. BTC 冲击持续且 24 币扩散时，允许 FAST_PROBE，但必须保留完整过渡记录。
14. 近 30 天回放需检查状态切换次数、平均停留时间、退出原因、费用、MAE/MFE 和趋势捕获，不能只看交易笔数。

---

修订：本文件冻结于 2026-08-22 用户确认「这版逻辑已经闭环」之后。更改本基线需重新评审，不得在实现中静默偏移。
