# 策略微调与门禁：固定 workflow（给其他 AI / 协作者）

> **目的**：让后续工作**不跑偏、不乱改、不把口径搞混**。核心不是「自由发挥」，而是 **硬规则 + 固定入口 + 固定产物**。

---

## 四层边界（必须遵守）

| 层级 | 内容 |
|------|------|
| **任务边界** | 任务写的是「调 v5 表门禁」还是「调 V8 replay / 执行语义」？一次任务只选其一，除非用户明确写「两步对照」。 |
| **口径边界** | 至少两套口径（见下），**每次回答、每个产物 JSON 的第一段必须先声明口径**。 |
| **代码改动边界** | 默认只动策略 JSON 里的允许字段；**禁止**改 `engine/strategy_chain.py`、`engine/trader.py`、`engine/backtest.py` 等，除非任务标题明确为「修 replay / 撮合 / 指标口径」。 |
| **输出边界** | 必须写清：命令、窗口、参数 diff、指标表、gate 结论、**产物路径**；禁止编造未运行的数字。 |

---

## 两套口径（锁死，禁止混用）

### A) v5 baseline gate（旧表 / 全样本 run_v5 链）

- **入口**：`python run_24_dc_baseline_gate.py --engine v5`（可 `--coin ADA` 子集）
- **含义**：与 `run_v5.py` 管线一致；用于「接近达标 / 已达标」、与 `run_24_dc_baseline_gate.py` 内 `BASELINE` 对照。
- **例子**：某币在 **v5 baseline gate** 下 PASS，**不**推出其在 V8 下 PASS。

### B) V8 replay（live-parity / strategy_chain）

- **入口**：`engine.strategy_chain.run_strategy_chain` 或 `python scripts/build_v8_strategy_library_run24.py`
- **含义**：检查 V8 回放链上的指标、gate penetration、执行相关字段；与 v5 表 **不是同一物理世界**。
- **例子**：某币在 **v5** 下 PASS，在 **V8 replay** 下仍可全面 FAIL。

**强制话术模板**（每次任务开头写一句）：

```text
当前口径：v5 baseline gate  （或：V8 replay）
本结论不适用于另一口径，除非另行跑通并声明。
```

---

## 执行顺序（先跑、后改、再入库）

1. **读取**当前正式策略：`config/strategies/<coin>02_golden.json`（只读）
2. **跑基线**（对应口径的固定入口），记录 **fail 项**
3. **只做最小改动**（见下节「允许改动范围」）
4. **再跑**同口径、同窗口（或任务规定的窗口）
5. **只有**结果更好、结论可解释、且用户明确要求时，才考虑更新正式 golden；否则一律 **candidate**

---

## 文件与目录（禁止直接覆盖 golden）

| 类型 | 路径 | 说明 |
|------|------|------|
| **正式策略（golden）** | `config/strategies/*02_golden.json` | 主流程、`engine/v8_mother_catalog.py` 的 `list_strategy_configs` **只扫**此类文件。 |
| **试验候选** | `config/strategies_candidates/*.json` | 文件名**不要**用 `*02_golden.json`，避免被误扫；建议 `ada02_candidate_<简述>_<YYYYMMDD>.json`。 |

**硬规则**：除非用户明文「允许写回 golden」，否则 **禁止** 覆盖 `config/strategies/*02_golden.json`。

---

## 允许改动范围（减少「一次改太多」）

**第一轮（默认）**：只动 signal，且优先两项：

- `signal.edge_threshold`
- `signal.volume_ratio_max`

**第二轮（用户允许或第一轮无效）**：

- `signal.omega_range`（上下界成对考虑）

**第三轮（仍无效再考虑）**：

- `exit_rules.trailing_step`
- `exit_rules.max_rr`
- `exit_rules.cooldown_bars`
- `exit_rules.confirm_bars`

**默认不动**：`engine/*`、核心回测内核（除非任务即「修引擎」）。

---

## 固定入口速查

```powershell
# v5：单币或全表 vs BASELINE
python run_24_dc_baseline_gate.py --engine v5 --coin ADA

# v5：随机/近界微调（示例脚本，注意仍只代表 v5 口径）
python scripts/tune_near_pass_coins.py --coin ADA --iters 120 --report outputs/per_coin_opt/ada_tune.json

# V8：RUN24 风格逐币库构建（读 strategy_pack 等）
python scripts/build_v8_strategy_library_run24.py --symbols ADAUSDT --out-dir outputs/v8_library_build

# V8：单币演示短窗（仅用于链路/脚本验证，不等价 RUN24 全窗门禁）
python scripts/demo_v8_one_coin_gate.py ADAUSDT --start 2025-01-01 --end 2025-04-01
```

---

## 每次实验必须输出的字段（防胡说）

- **口径**：v5 或 V8（二选一或分两段写清）
- **基线参数**（至少列出本轮动过的键）
- **改动参数**（diff）
- **回测结果**：WR、PF、CL、DD、Ann、R/DD（与当前口径脚本一致字段名）
- **Gate 结论**：PASS / FAIL；FAIL 时列出 **严格层** 与 **利润层** 失败项（与 `evaluate_gates_two_layer` 输出一致）
- **产物路径**：如 `outputs/...json`、`config/strategies_candidates/...json`

若 **未显著改善** 或未打穿，必须写：

```text
未打穿，不建议入正式库；仅保留 candidate 供人工审阅。
```

---

## 禁止清单（最易错）

1. **混淆 v5 与 V8**（例如：「v5 PASS 所以 V8 差不多」）
2. **未跑通就写回** `config/strategies/*02_golden.json`
3. **第一轮就同时改** edge + vol + atr + trail + cooldown + confirm + hold
4. **只看 WR** 不看 PF / DD / CL / Ann / R/DD（near miss 常是多指标拉扯）

---

## 给用户下任务时的推荐模板（复制改占位符）

```markdown
任务目标：
对 <COIN> 做 XRP 风格的最小参数微调，判断是否能在 **v5 baseline gate** 下通过。

约束：
- 只允许 **v5** 口径，不要混入 V8 replay 结论
- 不要修改 engine 核心逻辑
- 不要覆盖 `config/strategies/<coin>02_golden.json`
- 候选写入 `config/strategies_candidates/`
- 第一轮只改：`signal.edge_threshold`、`signal.volume_ratio_max`

执行步骤：
1. 读取 `config/strategies/<coin>02_golden.json`
2. `python run_24_dc_baseline_gate.py --engine v5 --coin <COIN>` 确认基线 fail 项
3. 小网格或 `tune_near_pass_coins.py` 微调
4. 输出 top candidates 与指标
5. PASS 则建议是否升级 golden（默认仍只落 candidate，由人确认）
6. 未 PASS 则最优候选仅存 `strategies_candidates`

输出要求：
- 文首声明口径
- 表格列出 WR PF CL DD Ann R/DD
- Gate PASS/FAIL 与失败项列表
- 给出产物 JSON 路径
```

---

## 一句话规则（转发给协作者）

**先分清 v5 和 V8；先跑基线再微调；候选只写 `config/strategies_candidates/`，不准直接覆盖 golden；每次必须给出真实回测输出与 gate fail 项。**

---

## 与仓库现状的对齐说明

- `engine/v8_mother_catalog.py` 中 `list_strategy_configs` 使用 `*02_golden.json`，因此 **候选文件放在 `strategies_candidates/` 且不用 golden 后缀** 即可与主库扫描隔离。
- 若需 **WindSurf / 其他工具** 的 workflow 路径，可将本文件同步或软链到工具约定目录；仓库权威以 `docs/WORKFLOW_V5_V8_STRATEGY_TUNING.md` 为准。
