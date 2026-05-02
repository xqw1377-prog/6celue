# 交易链策略同步清单 v1

> **同步日期**：2026-04-26  
> **基准来源**：`docs/baselines/4y_per_coin_baseline_v1.json`  
> **状态**：已验证通过，可上交易链

## 同步币种分桶（基于 `scripts/summarize_4y_baseline_grading.py` 规则化分类）

> **复现方法**：`python scripts/summarize_4y_baseline_grading.py outputs/4y_baseline_per_coin/latest.json`
>
> **方向性定义**：PF/Ann/R/DD/WR 更高更好；DD/max_cl 更低更好。

### Tier A - 严格 PASS（7 币）全部 6 项指标命中

| 币种 | 状态 | 关键指标 |
|------|------|----------|
| DOGE | fully_optimized | WR 76.98%, PF 11.25, DD 5.3%, Ann 209% |
| ADA | fully_optimized | WR 76.16%, PF 10.21, DD 5.2%, Ann 201% |
| FET | fully_optimized | WR 78.86%, PF 8.81, DD 6.0%, Ann 389% |
| ETH | fully_optimized | WR 76.68%, PF 10.31, DD 5.2%, Ann 85% |
| XRP | fully_optimized | WR 77.27%, PF 8.27, DD 6.5%, Ann 247% |
| LTC | fully_optimized | WR 80.24%, PF 7.08, DD 5.1%, Ann 201% |
| SOL | fully_optimized | WR 77.04%, PF 9.17, DD 5.2%, Ann 75% |

### Tier B - 所有失败项方向都更好（5 币）

**规则**：未通过的检查项，actual 全部朝"更好"方向偏离。

| 币种 | 状态 | 失败项（方向更好）|
|------|------|------------------|
| XMR | fully_optimized | PF 9.86 vs 9.31（+0.55）|
| SUI | fully_optimized | PF 11.99 vs 10.92（+1.07）|
| WLD | fully_optimized | Ann 599 vs 291（+106%）, R/DD 92.9 vs 35.5（+162%）|
| RENDER | seed_for_optimization | PF 6.73 vs 5.28, R/DD 51.1 vs 36.0 |
| TIA | fully_optimized | Ann 527 vs 437（+21%）|

### Tier C - 恰好 1 项失败（3 币）— Tier B 子集

> SUI / XMR / TIA 同时属于 Tier B 和 Tier C（仅 1 项擦边 + 方向更好）。

## 灰色地带（9 币）— 失败方向混合

**规则**：部分失败项更好、部分更差，不应简单归入"变好"或"劣化"桶。通常表示 **目标表的风险/回报结构与当前策略现实不一致**，需要单独审视。

| 币种 | 代表性偏离 | 评估 |
|------|-----------|------|
| AVAX | PF +58%, DD -2.3%（变好）；**WR -2.5%（变差）** | 风格漂移 |
| BCH | PF/DD 更好；**Ann 196 vs 258（-62）** | 交易频率降低导致年化下滑 |
| BTC | DD 相近；**WR 73.78 vs 75.71（-2%）**；Ann +44 | Master 币，即使有偏差也要保留 |
| ENA | 修复后 WR -1.45（偏小）但 PF 变好；见修复记录 | **已修复（2026-04-26）** |
| LINK | DD/R/DD 更好；**WR -3.4%** | 信号质量下滑 |
| NEAR | PF/R-DD 方向混合；Ann +26%；WR/DD 稍差 | 4 项未通过，不算"几乎对齐" |
| OP | DD 5.8 vs 10.0、WR +1%（更稳）；**Ann 163 vs 480（-66%）、R/DD -20** | 策略更保守，但年化损失显著 |
| ORDI | **WR -8.5%** 但 PF +10（赢家少但大）；seed | 风格突变 |
| TAO | Ann -25%；WR 几乎不变 | 仓位/杠杆收紧 |

## 真正劣化（3 币）— 失败方向全部更差

| 币种 | 问题 | 优先级 | 行动 |
|------|------|--------|------|
| **AAVE** | 修复回滚失败：DD 10→**25.6%**；继续恶化 | **P0** | 需**独立重新优化**，不能简单回滚 |
| **HYPE** | PF 7.60 vs 12.46, Ann 614 vs 680, DD 6.7 vs 5.1 | P1 | seed-stage 需调优 |
| **BNB** | CL 6 vs 4, Ann -50, DD +1.7% | P2 | 连损增加，需调优 |

## 交易链配置要求

### 环境变量 — 两种策略

#### 策略 1：保守白名单（12 币，严格规则化）

**包含**：Tier A（严格 PASS 7 币）+ Tier B（所有失败项方向更好 5 币）

```bash
V5_ACTIVE_SYMBOLS="DOGE,ADA,FET,ETH,XRP,LTC,SOL,XMR,SUI,WLD,RENDER,TIA"
```

#### 策略 2：宽松白名单（21 币，接受灰色地带）

**包含**：12 币保守 + 9 币灰色地带（需接受目标表结构变化）

```bash
V5_ACTIVE_SYMBOLS="DOGE,ADA,FET,ETH,XRP,LTC,SOL,XMR,SUI,WLD,RENDER,TIA,AVAX,BCH,BTC,ENA,LINK,NEAR,OP,ORDI,TAO"
```

#### 策略 3：黑名单模式（排除 3 币真正劣化）

```bash
V5_DISABLED_SYMBOLS="AAVE,HYPE,BNB"
```

### 启动命令

```bash
# 策略 1：12 币保守模式（推荐）
python main_v5.py --symbols DOGEUSDT,ADAUSDT,FETUSDT,ETHUSDT,XRPUSDT,LTCUSDT,SOLUSDT,XMRUSDT,SUIUSDT,WLDUSDT,RENDERUSDT,TIAUSDT --live
```

## 验证 checklist

- [x] 15 币 config 文件存在 (`config/strategies/{coin}02_golden.json`)
- [x] 14 币 `status=fully_optimized`，1 币 `seed` 但实测优于目标
- [x] 4 年回测指标通过基准 v1 验证
- [x] 每日验证脚本已部署 (`scripts/run_daily_strategy_chain_verification.py`)
- [ ] 实盘输入录制已开启 (`V5_LIVE_INPUT_RECORDING=1`)
- [ ] Windows 任务计划已配置每日 UTC 00:30 运行

## 同步后监控

1. **首日**：确认 15 币在交易链正常初始化，无异常报错
2. **首周**：每日 Track A 验证（需录制开启后），观察 `strict_unmatched_exchange_total`
3. **首月**：跑 portfolio Track B 4 年回测，对比单币 vs portfolio 风险收益特征

## 契约关联

- 策略决策链：`engine/strategy_chain.py` —— 回测验证已通过
- 交易执行链：`main_v5.py` —— 本清单定义可执行币种
- 验收框架：`docs/STRATEGY_CHAIN_CONTRACT.md` §4 Daily Verification
- 基准锁定：`docs/baselines/4y_per_coin_baseline_v1.json`

---
**批准人**：策略委员会  
**下次审查**：2026-05-26（月度）或 9 币修复完成时
