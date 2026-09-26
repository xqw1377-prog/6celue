"""
V5 状态目录解析（与 dashboard.state.STATE_DIR 一致）。

引擎侧 Hermes 审计 jsonl、脚本与面板必须指向同一物理目录；
未设置 V5_STATE_DIR 时不得使用依赖 cwd 的相对路径 ``state_live``。
"""

from __future__ import annotations

import os
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]


def resolve_v5_state_dir() -> Path:
    """与 ``dashboard/state.py`` 原逻辑对齐：env → 仓库 state_live → LOCALAPPDATA 回退。"""
    _state_dir_env = (os.environ.get("V5_STATE_DIR") or "").strip()
    if _state_dir_env:
        p = Path(_state_dir_env)
        if not p.is_absolute():
            p = (_REPO_ROOT / p).resolve()
        return p
    _repo_state_live = _REPO_ROOT / "state_live"
    if _repo_state_live.is_dir():
        return _repo_state_live.resolve()
    _local_appdata = os.environ.get("LOCALAPPDATA")
    if _local_appdata:
        return Path(_local_appdata) / "6celue" / "dashboard_state"
    return Path.home() / "AppData" / "Local" / "6celue" / "dashboard_state"
