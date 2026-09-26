# V5 量化交易系统 — 全面审计报告

> 生成日期: 2026-06-11 | 基于 commit: live_20260610_233231 日志分析

---

## 目录

1. [P0 — 生产阻断级问题](#p0--生产阻断级问题)
2. [P1 — 高优先级问题](#p1--高优先级问题)
3. [P2 — 中优先级问题](#p2--中优先级问题)
4. [P3 — 低优先级/结构债](#p3--低优先级结构债)
5. [运行态真源一致性分析](#运行态真源一致性分析)
6. [测试覆盖分析](#测试覆盖分析)
7. [代码规模统计](#代码规模统计)
8. [亮点](#亮点)

---

## P0 — 生产阻断级问题

### P0-1: Live 启动时 4 个 NameError 导致所有 Agent 不可用

**日志证据**: [`state_live/logs/live_20260610_233231.out.log`](state_live/logs/live_20260610_233231.out.log)

| 错误 | 首次出现 | 影响 |
|------|----------|------|
| `name 'hashlib' is not defined` | 23:32:39 | Initial flush 失败 |
| `name 'Bar' is not defined` | 23:32:39 | 24/24 币种历史加载失败 |
| `name '_ensure_entry_time' is not defined` | 23:32:55 | 所有 Agent Heartbeat 快照失败 |
| `name 'LIVE_ENABLE_GRM' is not defined` | 23:32:54 | 持仓对账失败 |

**根因分析**:

1. **`hashlib`**: [`orchestrator.py`](engine/live/orchestrator.py) 使用了 `hashlib` 但未 import。`bootstrap.py` 有 `import hashlib`，但 `orchestrator.py` 没有。
2. **`Bar`**: [`agent.py:33`](engine/live/agent.py:33) 有 `from engine.trader import Bar`，但 `orchestrator.py` 调用 `agent.initialize()` 时，如果 `_load_local_klines()` 返回空列表，异常路径中 `Bar` 可能不在作用域内。
3. **`_ensure_entry_time`**: [`heartbeat.py`](engine/live/heartbeat.py) 在行 1242 调用 `_ensure_entry_time()`，但未从 `engine.live.helpers` 导入。
4. **`LIVE_ENABLE_GRM`**: [`orchestrator.py:84`](engine/live/orchestrator.py:84) 使用 `global LIVE_ENABLE_GRM` 声明，但该变量在 `constants.py` 中定义为模块级常量，`from ... import` 导入的变量不能通过 `global` 重新赋值。

**修复状态**: ✅ 已修复（见 [`orchestrator.py`](engine/live/orchestrator.py)、[`heartbeat.py`](engine/live/heartbeat.py)、[`constants.py`](engine/live/constants.py)）

**预防措施**:
- 添加启动时 import 完整性检查（`_verify_imports()`）
- CI 中添加 `python -c "from engine.live.orchestrator import ..."` 冒烟测试

---

### P0-2: 运行态真源漂移 — `open_allow_symbols.json` / `strategy_paths.json` / `run_env.json` 不一致

**风险等级**: 🔴 高 — 已多次导致实盘异常

**问题描述**:
三个关键运行态文件可能在不同时间点被不同脚本写入，导致状态不一致：

| 文件 | 写入者 | 更新时机 |
|------|--------|----------|
| `open_allow_symbols.json` | 策略链门控/人工 | 每日门控后 |
| `strategy_paths.json` | `sync_strategy_paths_from_summary()` | 优化后同步 |
| `run_env.json` | `_write_run_env_snapshot()` | 每次启动 |

**风险场景**:
- `strategy_paths.json` 指向的策略文件已被删除或重命名
- `open_allow_symbols.json` 允许的币种在 `strategy_paths.json` 中无对应策略
- `run_env.json` 的指纹与当前运行环境不匹配

**建议**:
1. 在启动时增加三文件一致性校验（`_verify_runtime_consistency()`）
2. 统一写入入口，避免多个脚本同时修改
3. 每次写入时附带时间戳和写入者标识

---

### P0-3: 调试代码混入生产路径

**位置**: [`trader.py`](engine/trader.py) 多处

| 行号 | 代码片段 | 风险 |
|------|----------|------|
| 1671-1736 | `import json as _j, urllib.request as _ur` 发送 HTTP 请求 | 延迟、异常泄露 |
| 1809-1839 | 同上模式 | 同上 |
| 1848-1878 | 同上模式 | 同上 |
| 1935-1965 | 同上模式 | 同上 |

**影响**: 每次信号检查/开仓评估都执行 HTTP 调用，调试服务器不可用时可能抛出异常。

**建议**: 移除所有生产路径中的 HTTP 调试代码，或通过 `V5_DEBUG_HTTP` 环境变量严格控制启用。

---

## P1 — 高优先级问题

### P1-1: API 密钥明文存储

**位置**: [`.env`](.env)

```
BINANCE_API_KEY=...
BINANCE_SECRET_KEY=...
ANTHROPIC_API_KEY=...
DEEPSEEK_API_KEY=...
BAI_API_KEY=...
```

**风险**: 如果 `.env` 被提交到 Git 或泄露，所有密钥暴露。

**建议**:
- ✅ 已确认 `.gitignore` 包含 `.env`
- 考虑使用 Windows Credential Manager 或环境变量注入
- 定期轮换密钥

### P1-2: [`trader.py`](engine/trader.py) — 巨型文件 (4,254 行)

**问题**: 单个文件包含 `V4LiveTrader` 完整实现，`_manage_position()` ~1,200 行，`_check_signal()` ~400 行。

**建议**: 拆分为：
- `trader_core.py` — 核心交易逻辑
- `trader_signal.py` — 信号检查（14 层门控）
- `trader_position.py` — 持仓管理（止损/追踪/止盈/超时）
- `trader_hermes.py` — Hermes 审计集成

### P1-3: [`backtest.py`](engine/backtest.py) — 7 个 Numba 变体高度重复 (2,526 行)

**问题**: 7 个 `@njit(cache=True)` 回测函数存在约 **80% 代码重复**。

| 函数 | 行范围 | 增量功能 |
|------|--------|----------|
| `bt_v4` | 27-160 | 基础 |
| `bt_v4_entrybars` | 163-268 | + entrybars |
| `bt_v4_entrybars_trace` | 271-390 | + trace |
| `bt_v4_entrybars_trace_atr` | 515-625 | + ATR |
| `bt_v4_entrybars_trace_typed` | 628-753 | + typed |
| `bt_v4_entrybars_trace_typed_atr` | 756-872 | + typed + ATR |
| `bt_v4_entrybars_trace_typed_regime_exit` | 875-1077 | + regime exit |

**建议**: 使用**配置驱动**单一回测函数，通过参数控制功能开关。Numba JIT 编译时条件分支会被优化，不影响性能。

### P1-4: 代码重复 — 跨模块重复函数

| 重复函数 | 文件 1 | 文件 2 |
|----------|--------|--------|
| `compute_run_fingerprint()` | [`strategy_chain_automation.py:371`](engine/strategy_chain_automation.py:371) | [`strategy_chain_gate.py:147`](engine/strategy_chain_gate.py:147) |
| `build_run_env_fingerprint()` | [`strategy_chain_automation.py:394`](engine/strategy_chain_automation.py:394) | [`strategy_chain_gate.py:166`](engine/strategy_chain_gate.py:166) |
| `enrich_latest_with_fingerprint()` | [`strategy_chain_automation.py:408`](engine/strategy_chain_automation.py:408) | [`strategy_chain_gate.py:585`](engine/strategy_chain_gate.py:585) |
| `classify_vpe()` / `_classify_vpe_simple()` | [`decision_chain.py:110`](engine/decision_chain.py:110) | [`decision_chain.py:145`](engine/decision_chain.py:145) |
| `hermes_chat_completion*()` | [`hermes_auditor.py:435`](engine/hermes_auditor.py:435) | [`hermes_auditor.py:552`](engine/hermes_auditor.py:552) |

**建议**: 共享函数移至 `strategy_chain_automation.py`，gate 模块导入；`decision_chain.py` 统一为单一函数；`hermes_auditor.py` 提取公共 HTTP 请求逻辑。

### P1-5: [`risk_manager.py`](engine/risk_manager.py) — 废弃代码未清理

**问题**: 122 行的旧 `RiskManager` 已被 [`global_risk_manager.py`](engine/global_risk_manager.py)（695 行）完全取代。

**建议**: 确认无引用后删除。

---

## P2 — 中优先级问题

### P2-1: 环境变量管理混乱 (~50+ 变量)

**问题**: 环境变量分散在多个模块中硬编码引用，无集中管理。例如：
- `V5_HERMES_STOPLOSS_ENABLE` / `V5_HERMES_TAKEPROFIT_ENABLE` / `V5_HERMES_ENTRY_AUDIT_ENABLE`
- `VPE_DECISION_ENABLE` / `VPE_ENABLED`
- `V5_LEVERAGE` / `LEVERAGE`
- `V5_GRINDER_OMEGA_MAX` / `GRINDER_OMEGA_MAX`

**建议**: 创建 `settings.py` 集中管理所有配置项，提供类型安全和默认值。

### P2-2: 测试覆盖严重不足

| 模块 | 行数 | 测试文件 | 覆盖 |
|------|------|----------|------|
| `backtest.py` | 2,526 | ❌ 无 | 0% |
| `trader.py` | 4,254 | ❌ 无 | 0% |
| `strategy_chain.py` | 1,081 | ❌ 无 | 0% |
| `direction_fuse.py` | 400 | ❌ 无 | 0% |
| `decision_chain.py` | 374 | ❌ 无 | 0% |
| `hermes_*.py` | 1,709 | ❌ 无 | 0% |
| `physics.py` | 84 | ❌ 无 | 0% |
| `global_risk_manager.py` | 695 | `test_grm_leverage_cap.py` (3 tests) | ~5% |
| `governance.py` | 407 | `test_governance.py` (3 tests) | ~10% |
| `config_resolver.py` | 275 | `test_config_resolver.py` | ✅ 良好 |
| `coin_registry.py` | 139 | `test_coin_registry.py` | ✅ 良好 |

**建议**: 优先为 `backtest.py`、`trader.py`、`strategy_chain.py` 添加核心路径测试。

### P2-3: [`governance.py`](engine/governance.py) — 正则解析大文件

**问题**: `_extract_btc_regime_from_state_file()`（行 65-84）使用正则 `r'"regume"\s*:\s*"([^"]+)"'` 扫描整个 `state.json`。

**建议**: 使用 JSON 解析器替代正则表达式。

### P2-4: [`alpha_override.py`](engine/alpha_override.py) — 返回非类型安全字典

**问题**: `check_alpha_override()`（行 447-595）返回普通 `dict`。

**建议**: 定义 `@dataclass` 返回类型。

---

## P3 — 低优先级/结构债

### P3-1: 硬编码常量

| 文件 | 常量 | 建议 |
|------|------|------|
| [`physics.py`](engine/physics.py) | `OMEGA_VACUUM_TRUTH=2.8`, `GRINDER_OMEGA_MAX=0.4` | 移至配置 |
| [`direction_fuse.py`](engine/direction_fuse.py) | `WINDOW_BARS=20`, `FAIL_R_THRESHOLD=-0.5` | 移至配置 |
| [`breadth_manager.py`](engine/breadth_manager.py) | `BULLISH_THRESHOLD=0.9` | 移至配置 |

### P3-2: 异常处理不一致

部分模块使用 `try/except` 静默吞异常（如 `hermes_auditor.py` 中的 `_safe_float`），部分模块未做异常处理。

**建议**: 统一异常处理策略，关键路径至少记录日志。

### P3-3: Numba 缓存文件未清理

`.numba_cache/` 目录存在于项目根目录。

**建议**: 已确认在 `.gitignore` 中，CI/CD 中应添加清理步骤。

### P3-4: 启动脚本过多

`scripts/` 目录下 50+ 脚本，入口分散。

**建议**: 统一 CLI 入口，使用 `click` 或 `argparse` 子命令。

---

## 运行态真源一致性分析

### 三文件一致性校验协议

建议在 [`orchestrator.py`](engine/live/orchestrator.py) 的 `run_v5_trading_system()` 启动时增加：

```python
def _verify_runtime_consistency(state_dir: Path) -> list[str]:
    """Verify open_allow_symbols.json / strategy_paths.json / run_env.json consistency."""
    issues = []
    
    # 1. strategy_paths.json 中的路径必须存在
    sp = _read_json(state_dir / "strategy_paths.json")
    for sym, path in sp.items():
        if not Path(path).exists():
            issues.append(f"strategy_paths.json: {sym} -> {path} not found")
    
    # 2. open_allow_symbols.json 的币种必须在 strategy_paths.json 中有对应
    oas = _read_json(state_dir / "open_allow_symbols.json")
    for sym in oas.get("symbols", []):
        if sym not in sp:
            issues.append(f"open_allow_symbols: {sym} not in strategy_paths.json")
    
    # 3. run_env.json 指纹与当前环境匹配
    re = _read_json(state_dir / "run_env.json")
    current_fp = compute_run_fingerprint(dict(os.environ))
    if re.get("fingerprint") != current_fp:
        issues.append("run_env.json fingerprint mismatch")
    
    return issues
```

### 状态文件写入时序

```
[策略链门控] → 写入 open_allow_symbols.json
[优化脚本]   → sync_strategy_paths_from_summary() → 写入 strategy_paths.json
[启动]       → _write_run_env_snapshot() → 写入 run_env.json
```

**风险窗口**: 如果 `open_allow_symbols.json` 在 `strategy_paths.json` 之后更新，或 `run_env.json` 在策略链门控之前写入，就会产生不一致。

---

## 测试覆盖分析

### 现有测试 (16 个 test_*.py)

| 测试文件 | 测试内容 | 行数 | 质量 |
|----------|----------|------|------|
| `test_coin_registry.py` | 币种注册表 | ✅ | 良好 |
| `test_config_resolver.py` | 配置解析器 | ✅ | 良好 |
| `test_governance.py` | 治理模块 | 🟡 | 仅 3 个测试 |
| `test_grm_leverage_cap.py` | GRM 杠杆上限 | 🟡 | 仅 3 个测试 |
| `test_hermes_async.py` | Hermes 异步 | 🟡 | 需检查 |
| `test_live_package.py` | Live 包 | 🟡 | 需检查 |
| `test_live_runtime_smoke.py` | Live 冒烟 | 🟡 | 需检查 |
| `test_optimize_30d_rescue.py` | 优化救援 | 🟡 | 需检查 |
| `test_optimizer_guardrails.py` | 优化护栏 | 🟡 | 需检查 |
| `test_order_reconcile.py` | 订单对账 | 🟡 | 需检查 |
| `test_regime_trace.py` | 制度追踪 | 🟡 | 需检查 |
| `test_reopt_ops.py` | 重新优化 | 🟡 | 需检查 |
| `test_risk_manager.py` | 旧风控 | 🟡 | 仅 2 个测试 |
| `test_run_env_snapshot.py` | 运行环境快照 | 🟡 | 需检查 |
| `test_runtime_contracts.py` | 运行时合约 | 🟡 | 需检查 |
| `test_tail_risk_controls.py` | 尾部风险控制 | 🟡 | 需检查 |

### 关键缺失

| 模块 | 行数 | 风险 |
|------|------|------|
| `backtest.py` | 2,526 | 🔴 回测引擎无测试 |
| `trader.py` | 4,254 | 🔴 核心交易逻辑无测试 |
| `strategy_chain.py` | 1,081 | 🔴 策略链无测试 |
| `direction_fuse.py` | 400 | 🔴 方向熔断无测试 |
| `decision_chain.py` | 374 | 🔴 决策链无测试 |
| `hermes_*.py` | 1,709 | 🔴 Hermes 审计无测试 |
| `physics.py` | 84 | 🔴 κ/Ω 物理层无测试 |

---

## 代码规模统计

| 模块 | 文件 | 行数 | 评估 |
|------|------|------|------|
| 核心交易引擎 | [`trader.py`](engine/trader.py) | **4,254** | 🔴 巨型文件 |
| 回测引擎 | [`backtest.py`](engine/backtest.py) | **2,526** | 🔴 7 变体重复 |
| 策略链 | [`strategy_chain.py`](engine/strategy_chain.py) | 1,081 | 🟡 可优化 |
| Live Orchestrator | [`live/orchestrator.py`](engine/live/orchestrator.py) | 1,419 | 🟡 可优化 |
| Live Heartbeat | [`live/heartbeat.py`](engine/live/heartbeat.py) | 1,334 | 🟡 可优化 |
| Live Agent | [`live/agent.py`](engine/live/agent.py) | 4,019 | 🔴 巨型文件 |
| 全局风控 | [`global_risk_manager.py`](engine/global_risk_manager.py) | 695 | 🟢 设计良好 |
| Hermes 审计器 | [`hermes_auditor.py`](engine/hermes_auditor.py) | 691 | 🟡 有重复 |
| 策略链门控 | [`strategy_chain_gate.py`](engine/strategy_chain_gate.py) | 675 | 🟡 有重复 |
| Alpha 覆盖 | [`alpha_override.py`](engine/alpha_override.py) | 596 | 🟡 非类型安全 |
| 策略链自动化 | [`strategy_chain_automation.py`](engine/strategy_chain_automation.py) | 444 | 🟡 有重复 |
| 止损审计 | [`hermes_stoploss_audit.py`](engine/hermes_stoploss_audit.py) | 441 | 🟢 设计良好 |
| 治理模块 | [`governance.py`](engine/governance.py) | 407 | 🟡 正则风险 |
| 方向熔断 | [`direction_fuse.py`](engine/direction_fuse.py) | 400 | 🟢 设计良好 |
| 订单对账 | [`order_reconcile.py`](engine/order_reconcile.py) | 393 | 🟢 设计良好 |
| 决策链 | [`decision_chain.py`](engine/decision_chain.py) | 374 | 🟡 有重复 |
| 配置解析器 | [`config_resolver.py`](engine/config_resolver.py) | 275 | 🟢 设计良好 |
| V8 母版目录 | [`v8_mother_catalog.py`](engine/v8_mother_catalog.py) | 219 | 🟢 清晰 |
| 执行状态机 | [`execution_state_machine.py`](engine/execution_state_machine.py) | 190 | 🟢 简洁 |
| 动量管理器 | [`momentum_manager.py`](engine/momentum_manager.py) | 168 | 🟢 设计良好 |
| 策略包 | [`strategy_pack.py`](engine/strategy_pack.py) | 156 | 🟢 清晰 |
| 币种注册表 | [`coin_registry.py`](engine/coin_registry.py) | 139 | 🟢 单一职责 |
| 风险管理器(旧) | [`risk_manager.py`](engine/risk_manager.py) | 122 | 🔴 应废弃 |
| 广度管理器 | [`breadth_manager.py`](engine/breadth_manager.py) | 102 | 🟢 简洁 |
| V8 策略定义 | [`v8_strategy.py`](engine/v8_strategy.py) | 88 | 🟢 清晰 |
| κ/Ω 物理层 | [`physics.py`](engine/physics.py) | 84 | 🟢 简洁 |

---

## 亮点

尽管存在上述问题，系统在以下方面设计优秀：

1. **`direction_fuse.py`** — 线程安全单例、MAE 跟踪、自动过期、强信号豁免、慢恢复机制，设计完整
2. **`global_risk_manager.py`** — 结构画像（ANCHOR/CORE/QUALITY/TACTICAL）、质量评级（A1/B1/C2）、动态规模缩放，风控体系完善
3. **`config_resolver.py`** — 5 层配置优先级（CLI > env > strategy_pack > global_config > defaults），设计清晰
4. **`order_reconcile.py`** — 市价单对账逻辑完善，处理超时假阴性、clientOrderId 回读、持仓推断
5. **`coin_registry.py`** — 单一职责，24 币种统一管理
6. **`breadth_manager.py`** / **`momentum_manager.py`** — 简洁、线程安全、职责明确
7. **Hermes 审计系统** — 规则评分 + LLM 双决策机制、步进式触发、冷却管理，设计创新

---

## 优先级总表

| 优先级 | 项目 | 影响 | 工作量 |
|--------|------|------|--------|
| **P0** | 修复 Live 启动 NameError（4 个） | 生产阻断 | 小 ✅ 已修复 |
| **P0** | 运行态真源一致性校验 | 生产稳定 | 中 |
| **P0** | 移除生产路径调试代码 | 安全/性能 | 小 |
| **P1** | API 密钥安全存储 | 安全 | 小 |
| **P1** | 拆分 `trader.py` (4,254行) | 可维护性 | 大 |
| **P1** | 重构 `backtest.py` 7 变体 | 可维护性 | 大 |
| **P1** | 消除跨模块代码重复 | 可维护性 | 中 |
| **P1** | 删除废弃 `risk_manager.py` | 清理 | 小 |
| **P2** | 创建 `settings.py` 集中管理环境变量 | 可维护性 | 中 |
| **P2** | 为核心模块添加测试 | 质量 | 大 |
| **P2** | `governance.py` 改用 JSON 解析 | 性能 | 小 |
| **P2** | `alpha_override.py` 返回类型化对象 | 类型安全 | 小 |
| **P3** | 硬编码常量移至配置 | 灵活性 | 中 |
| **P3** | 统一异常处理策略 | 可靠性 | 中 |
| **P3** | Numba 缓存 CI 清理 | 构建 | 小 |
| **P3** | 统一 CLI 入口 | 可维护性 | 中 |
