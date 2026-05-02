"""已弃用：原依赖 V4 专用回放脚本（已从仓库移除）。请使用 run_v5 与 REPLAY_FEED_PATH 等 V5 工具链。"""

from __future__ import annotations

import sys


def main() -> None:
    print(
        "gate_trace_alignment 已停用：V4 replay 链路已移除。\n"
        "请改用: python run_v5.py ... 或 scripts/capture_live_feed_snapshot.py + REPLAY_FEED_PATH。",
        file=sys.stderr,
    )
    raise SystemExit(2)


if __name__ == "__main__":
    main()
