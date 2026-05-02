# 标准 Prompt 模板（给其他 AI 用）

复制下面这段直接发给其他 AI：

---

你必须遵守以下规则：

1. 必须先区分当前讨论口径：
   - v5 baseline gate（入口：`run_24_dc_baseline_gate.py --engine v5`）
   - V8 replay（入口：`scripts/build_v8_strategy_library_run24.py`）
   不允许混淆两者结果。

2. 对"接近达标"的判断，默认使用：
   ```
   python run_24_dc_baseline_gate.py --engine v5
   ```

3. 对 V8 live-parity / execution / gate penetration 的分析，默认使用：
   - `scripts/build_v8_strategy_library_run24.py`
   - `engine.strategy_chain.run_strategy_chain`

4. 除非我明确要求，不允许直接覆盖：
   - `config/strategies/*02_golden.json`

5. 所有试验性策略必须写入：
   - `config/strategies_candidates/`

6. 微调时优先只改最小参数：
   - `signal.edge_threshold`
   - `signal.volume_ratio_max`
   如无必要，不要先改 `exit_rules`。

7. 每次实验必须输出：
   - 使用的口径（v5 或 V8）
   - 基线参数
   - 改动参数
   - 回测结果
   - 是否通过 gate
   - 未通过时具体失败项

8. 如果结果未显著改善，必须明确写：
   - "未打穿，不建议入正式库"

9. 不允许凭空编造结果。
   必须基于真实运行输出。

10. 如果要入库：
    - 正式通过才考虑更新 golden
    - 未正式通过时只能保存 candidate 文件

---

## 任务模板

```
任务目标：
对 <币名> 做 XRP 风格的最小参数微调，判断是否能在 v5 baseline gate 下通过。

约束：
- 只允许使用 v5 口径，不要混入 V8 replay 结果
- 不要修改 engine 核心逻辑
- 不要覆盖 config/strategies/<sym>02_golden.json
- 所有候选结果写入 config/strategies_candidates/
- 优先只改：
  - signal.edge_threshold
  - signal.volume_ratio_max

执行步骤：
1. 读取 config/strategies/<sym>02_golden.json
2. 运行 v5 baseline gate 基线确认 fail 项
3. 做小网格微调
4. 输出 top candidates
5. 如果通过，则给出建议是否升级为 golden
6. 如果未通过，则把最优候选存入 strategies_candidates

输出要求：
- 明确写当前口径
- 明确列出最优参数
- 明确列出 gate fail / pass
- 给出结果文件路径
```

---

## 输出格式（必须按此格式回报）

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
