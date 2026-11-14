"""隔离的影子退出层。

不导入 engine / exchange，不发单，不写账户。
实盘入场与原生退出只作为对照输入，本包不改它们的行为。
"""

from __future__ import annotations

__version__ = "shadow_exit_overlay_v1"

from shadow_exit_overlay.config import load_config
from shadow_exit_overlay.overlay import evaluate

__all__ = ["__version__", "evaluate", "load_config"]
