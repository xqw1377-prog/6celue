#!/usr/bin/env python3
"""
check_config_consistency.py
验证所有策略配置文件的一致性
"""

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).absolute().parent
CONFIG_DIR = ROOT / "config" / "strategies"
GLOBAL_CONFIG = ROOT / "config" / "global_config.json"

EXPECTED_FIELDS = [
    "strategy_id",
    "display_name",
    "version",
    "status",
    "description",
    "lineage",
    "cost_model",
    "signal",
    "exit_rules",
]

EXPECTED_EXIT_FIELDS = [
    "atr_sl_multiplier",
    "atr_period",
    "trailing_step",
    "max_rr",
    "cooldown_bars",
    "confirm_bars",
    "max_hold_bars",
    "risk_pct",
]

EXPECTED_SIGNAL_FIELDS = [
    "omega_range",
    "edge_threshold",
    "kappa_direction_filter",
    "volume_ratio_max",
]

UNWANTED_FIELDS = ["exit", "risk"]


def load_json(path: Path) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def check_file(filepath: Path) -> list[str]:
    errors = []
    config = load_json(filepath)
    coin = config.get("strategy_id", "").replace("02_golden", "").upper()

    if "status" not in config:
        errors.append(f"  [WARN] {coin}: 缺少 'status' 字段")

    if "needs_optimization" in config.get("status", ""):
        errors.append(f"  [INFO] {coin}: 标记为待优化")

    if "exit" in config:
        errors.append(f"  [ERROR] {coin}: 包含废弃字段 'exit'")

    if "risk" in config:
        errors.append(f"  [ERROR] {coin}: 包含废弃字段 'risk'")

    exit_rules = config.get("exit_rules", {})
    if "atr_sl_multiplier" not in exit_rules:
        errors.append(f"  [ERROR] {coin}: exit_rules 缺少 atr_sl_multiplier")
    elif exit_rules["atr_sl_multiplier"] not in [10.0, 12.0]:
        errors.append(f"  [WARN] {coin}: atr_sl_multiplier = {exit_rules['atr_sl_multiplier']} (期望 10.0 或 12.0)")

    for field in EXPECTED_EXIT_FIELDS:
        if field not in exit_rules:
            errors.append(f"  [WARN] {coin}: exit_rules 缺少 {field}")

    signal = config.get("signal", {})
    for field in EXPECTED_SIGNAL_FIELDS:
        if field not in signal:
            errors.append(f"  [WARN] {coin}: signal 缺少 {field}")

    omega_range = signal.get("omega_range", [])
    if len(omega_range) != 2:
        errors.append(f"  [ERROR] {coin}: omega_range 格式错误")
    elif omega_range[0] >= omega_range[1]:
        errors.append(f"  [ERROR] {coin}: omega_range 下限 >= 上限")

    return errors


def main():
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
    
    print("=" * 60)
    print("6celue v5 策略配置一致性检查")
    print("=" * 60)

    if not CONFIG_DIR.exists():
        print(f"[ERROR] 配置文件目录不存在: {CONFIG_DIR}")
        sys.exit(1)

    strategy_files = [
        filepath
        for filepath in sorted(CONFIG_DIR.glob("*02_golden.json"))
        if not filepath.name.endswith("_02_golden.json")
    ]

    if not strategy_files:
        print(f"[ERROR] 未找到策略配置文件")
        sys.exit(1)

    print(f"\n检查 {len(strategy_files)} 个策略文件...\n")

    all_errors = []
    needs_optimization = []
    fully_optimized = []
    schema_issues = []

    for filepath in strategy_files:
        coin = filepath.stem.replace("02_golden", "").upper()
        errors = check_file(filepath)

        config = load_json(filepath)
        status = config.get("status", "")

        if "needs_optimization" in status:
            needs_optimization.append(coin)
        elif "borrowed" in status:
            needs_optimization.append(coin + "*")
        elif "schema" in status:
            schema_issues.append(coin)
        else:
            fully_optimized.append(coin)

        if errors:
            all_errors.extend(errors)

    print("\n" + "=" * 60)
    print("检查结果汇总")
    print("=" * 60)

    print(f"\n[OK] 完全优化 ({len(fully_optimized)}): {', '.join(fully_optimized) if fully_optimized else '无'}")

    print(f"\n[OPT] 待优化 ({len(needs_optimization)}): {', '.join(needs_optimization) if needs_optimization else '无'}")

    print(f"\n[SCHEMA] Schema待清理 ({len(schema_issues)}): {', '.join(schema_issues) if schema_issues else '无'}")

    error_errors = [e for e in all_errors if "[ERROR]" in e]
    if error_errors:
        print("\n" + "=" * 60)
        print("发现的问题")
        print("=" * 60)
        for err in error_errors:
            print(err)
        print("\n" + "=" * 60)
        print("检查未通过")
        print("=" * 60)
        sys.exit(1)
    else:
        print("\n" + "=" * 60)
        print("[PASS] 所有检查通过！")
        print("=" * 60)

    if needs_optimization:
        print(f"\n建议运行优化: python optimize_v5.py --coin {' '.join(needs_optimization)}")


if __name__ == "__main__":
    main()
