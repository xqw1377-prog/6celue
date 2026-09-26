"""
异常静默治理 — 结构化记录被吞异常

用法:
    from engine.exception_tracker import safe, EXCEPTION_LOG

    # 替换 except: pass
    with safe("_handle_open.get_account_info"):
        wallet_balance = float(account_info.get("totalWalletBalance", 0.0) or 0.0)

    # 或装饰器形式
    @safe_wrap("my_func")
    def my_func():
        ...

    # 事后查看
    from engine.exception_tracker import EXCEPTION_LOG
    print(EXCEPTION_LOG.summary())
"""

from __future__ import annotations

import contextlib
import functools
import logging
import os
import threading
import time
from collections import defaultdict
from typing import Any, Callable

logger = logging.getLogger(__name__)

# ── 全局异常日志 ──────────────────────────────────────────────


class ExceptionLog:
    """线程安全的异常记录器，记录每个位置的异常次数、最后时间、最后异常。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._records: dict[str, dict[str, Any]] = {}

    def record(self, tag: str, exc: BaseException) -> None:
        now = time.time()
        with self._lock:
            rec = self._records.get(tag)
            if rec is None:
                self._records[tag] = {
                    "count": 1,
                    "first_ts": now,
                    "last_ts": now,
                    "last_exc": f"{type(exc).__name__}: {exc}",
                }
            else:
                rec["count"] += 1
                rec["last_ts"] = now
                rec["last_exc"] = f"{type(exc).__name__}: {exc}"

    def summary(self, min_count: int = 1) -> list[dict[str, Any]]:
        with self._lock:
            rows = []
            for tag, rec in sorted(self._records.items()):
                if rec["count"] >= min_count:
                    rows.append({
                        "tag": tag,
                        "count": rec["count"],
                        "first_ts": rec["first_ts"],
                        "last_ts": rec["last_ts"],
                        "last_exc": rec["last_exc"],
                    })
            return rows

    def get(self, tag: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self._records.get(tag)
            if rec is None:
                return None
            return dict(rec)

    def clear(self) -> None:
        with self._lock:
            self._records.clear()

    def total_count(self) -> int:
        with self._lock:
            return sum(r["count"] for r in self._records.values())


EXCEPTION_LOG = ExceptionLog()

# ── 环境开关 ──────────────────────────────────────────────────

_ENABLED: bool | None = None


def _is_enabled() -> bool:
    global _ENABLED
    if _ENABLED is None:
        _ENABLED = str(os.environ.get("V5_EXCEPTION_TRACKER_ENABLE", "1") or "1").strip().lower() not in {
            "0", "false", "no", "off"
        }
    return _ENABLED


# ── 哨兵值 ────────────────────────────────────────────────────

_UNSET = object()


# ── safe 上下文管理器 ─────────────────────────────────────────


@contextlib.contextmanager
def safe(tag: str, fallback: Any = _UNSET):
    """替换 ``except: pass`` 的上下文管理器。

    自动记录异常到 EXCEPTION_LOG，可选择返回 fallback 值。

    Args:
        tag: 唯一标识，建议格式 "模块.函数.描述"
        fallback: 异常时返回的默认值。不传则 yield None，异常被吞。

    用法:
        with safe("_handle_open.get_account_info"):
            wallet_balance = float(account_info.get("totalWalletBalance", 0.0) or 0.0)

        val = safe("parse_x", fallback=0.0):
            val = float(raw)
    """
    if not _is_enabled():
        # 关闭时退化为原始 except: pass
        try:
            yield
        except Exception:
            pass
        return

    try:
        yield
    except Exception as e:
        EXCEPTION_LOG.record(tag, e)
        if fallback is not _UNSET:
            return fallback


# ── safe_wrap 装饰器 ──────────────────────────────────────────


def safe_wrap(tag: str, fallback: Any = None):
    """装饰器版 safe，用于整个函数级别的异常静默治理。

    用法:
        @safe_wrap("my_module.my_func")
        def my_func():
            ...
    """
    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            if not _is_enabled():
                try:
                    return func(*args, **kwargs)
                except Exception:
                    return fallback
            try:
                return func(*args, **kwargs)
            except Exception as e:
                EXCEPTION_LOG.record(tag, e)
                return fallback
        return wrapper
    return decorator


# ── 异步版 safe_wrap ─────────────────────────────────────────


def safe_wrap_async(tag: str, fallback: Any = None):
    """异步版 safe_wrap。"""
    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            if not _is_enabled():
                try:
                    return await func(*args, **kwargs)
                except Exception:
                    return fallback
            try:
                return await func(*args, **kwargs)
            except Exception as e:
                EXCEPTION_LOG.record(tag, e)
                return fallback
        return wrapper
    return decorator


# ── 批量替换辅助 ──────────────────────────────────────────────


def patch_silent_except(source_path: str, tag_prefix: str, dry_run: bool = True) -> list[tuple[int, str]]:
    """扫描文件中 ``except Exception:\\n            pass`` 模式，生成替换建议。

    这是半自动工具，返回 (行号, 建议的 tag) 列表供人工审核。
    不直接修改文件。
    """
    import re

    suggestions: list[tuple[int, str]] = []
    pattern = re.compile(
        r"except\s+\w*\s*:\s*\n\s+pass",
        re.MULTILINE,
    )

    with open(source_path, "r", encoding="utf-8") as f:
        lines = f.readlines()

    for i, line in enumerate(lines, start=1):
        stripped = line.strip()
        if stripped.startswith("except") and i < len(lines):
            next_line = lines[i].strip() if i < len(lines) else ""
            if next_line == "pass" or next_line.startswith("pass"):
                # 生成建议 tag
                tag = f"{tag_prefix}.L{i}"
                suggestions.append((i, tag))

    if not dry_run:
        logger.warning("dry_run=False not implemented — use apply_diff manually.")

    return suggestions
