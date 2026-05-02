"""已弃用：原依赖 V4 专用回放脚本（已从仓库移除）。"""

from __future__ import annotations

import sys


def main() -> None:
    print(
        "run_gate_bypass_matrix 已停用：V4 replay 链路已移除。\n"
        "请改用 run_v5 / strategy_chain 相关脚本做门控实验。",
        file=sys.stderr,
    )
    raise SystemExit(2)


if __name__ == "__main__":
    main()
