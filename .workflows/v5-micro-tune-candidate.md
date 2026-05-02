# V5 策略微调 Workflow（候选不入库）

## 硬性规则

1. **口径必须先声明**
   - 讨论 v5 baseline gate 时，必须标注 `[v5]`
   - 讨论 V8 replay 时，必须标注 `[V8]`
   - 不允许混淆两者结果

2. **先跑后改**
   - 读取现有 `config/strategies/*02_golden.json`
   - 跑基线确认 fail 项
   - 只做最小改动
   - 重新跑验证
   - 结论清楚才考虑入库

3. **候选不覆盖 golden**
   - 正式策略：`config/strategies/*02_golden.json`（只读）
   - 候选策略：`config/strategies_candidates/`（可写）
   - `engine/v8_mother_catalog.py` 只扫 `*02_golden.json`

4. **最小改动优先**
   - 第一优先级：`signal.edge_threshold`、`signal.volume_ratio_max`
   - 第二优先级：`signal.omega_range`
   - 第三优先级：`exit_rules.trailing_step`、`exit_rules.max_rr`、`exit_rules.cooldown_bars`、`exit_rules.confirm_bars`
   - 默认不允许改：`engine/strategy_chain.py`、`engine/trader.py`、`engine/backtest.py`

## 标准流程

### 步骤1：确认口径和基线
```bash
# v5 baseline gate（判断接近达标/已达标）
python run_24_dc_baseline_gate.py --engine v5

# V8 replay（检查 live-parity/execution）
python scripts/build_v8_strategy_library_run24.py --symbols <SYM>USDT
```

### 步骤2：读取当前策略
```bash
cat config/strategies/<sym>02_golden.json
```

### 步骤3：微调参数（网格搜索）
- 只改 `signal.edge_threshold` 和 `signal.volume_ratio_max`
- 网格范围：edge ±20%，vol_max ±20%
- 每次改动记录基线 vs 候选

### 步骤4：验证候选
```bash
# v5 口径验证
python run_24_dc_baseline_gate.py --engine v5 --symbols <SYM>

# 或 V8 口径验证（按需）
python scripts/build_v8_strategy_library_run24.py --symbols <SYM>USDT
```

### 步骤5：输出结果
必须包含：
- 使用的口径（v5 或 V8）
- 基线参数 + 结果
- 改动参数 + 结果
- Gate 结论（PASS/FAIL）
- 失败项（若 FAIL）
- 产物路径

### 步骤6：保存候选
```bash
# 保存到候选目录（不覆盖 golden）
cp config/strategies/<sym>02_golden.json config/strategies_candidates/<sym>02_candidate_<timestamp>.json
# 然后修改候选文件中的参数
```

### 步骤7：结论
- 若 PASS：建议是否升级 golden
- 若 FAIL：明确写"未打穿，不建议入正式库"，保留候选文件供后续分析

## 禁止事项

1. **混淆口径**
   - ❌ "XRP 已经达标，所以 V8 也应该差不多"
   - ✅ "XRP 在 v5 baseline gate 下达标；XRP 在当前 V8 replay 下未达标"

2. **直接覆盖 golden**
   - ❌ 改完 near-miss 直接写回 `config/strategies/*.json`
   - ✅ 先落 `config/strategies_candidates/`，确认后再升级

3. **一次改太多参数**
   - ❌ 同时改 edge/vol/atr/trail/cooldown/confirm/hold
   - ✅ 第一轮只动 signal，第二轮再考虑 exit_rules

4. **只看 WR，不看全套指标**
   - ❌ 只看 WR 是否达标
   - ✅ 必须看 WR、PF、CL、DD、Ann、R/DD 全套

5. **凭空编造结果**
   - ❌ 没有真实运行输出就下结论
   - ✅ 必须基于真实运行输出

## 输出格式模板

```
口径：[v5 baseline gate] 或 [V8 replay]
对象：<SYM>

基线参数：
- edge_threshold=...
- volume_ratio_max=...

基线结果：
- WR=...
- PF=...
- CL=...
- DD=...
- Ann=...
- R/DD=...
Gate结论：FAIL
失败项：...

最优候选：
- edge_threshold=...
- volume_ratio_max=...
候选结果：
- WR=...
- PF=...
- CL=...
- DD=...
- Ann=...
- R/DD=...
Gate结论：PASS / FAIL

产物：
- config/strategies_candidates/<sym>02_candidate_<timestamp>.json
- outputs/<sym>_candidate_report.json

建议：
- 是否值得继续
- 下一步该改 signal 还是 exit
```
