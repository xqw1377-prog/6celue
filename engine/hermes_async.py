from __future__ import annotations

import os
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable


_lock = threading.RLock()
_executor: ThreadPoolExecutor | None = None
_futures: dict[str, Future] = {}


def _env_int(key: str, default: int) -> int:
    try:
        v = int(float(os.environ.get(key, str(default)) or default))
    except Exception:
        v = int(default)
    return max(1, int(v))


def _get_executor() -> ThreadPoolExecutor:
    global _executor
    if _executor is not None:
        return _executor
    with _lock:
        if _executor is not None:
            return _executor
        workers = _env_int("V5_HERMES_ASYNC_WORKERS", 2)
        _executor = ThreadPoolExecutor(max_workers=int(workers), thread_name_prefix="hermes_async")
        return _executor


def inflight() -> int:
    with _lock:
        return len(_futures)


def submit(audit_id: str, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> bool:
    aid = str(audit_id or "").strip()
    if not aid:
        return False
    with _lock:
        if aid in _futures:
            return False
        max_inflight = _env_int("V5_HERMES_ASYNC_MAX_INFLIGHT", 4)
        if len(_futures) >= max_inflight:
            return False
        ex = _get_executor()
        fut = ex.submit(fn, *args, **kwargs)
        _futures[aid] = fut
        return True


def poll(audit_id: str) -> dict[str, Any] | None:
    aid = str(audit_id or "").strip()
    if not aid:
        return None
    with _lock:
        fut = _futures.get(aid)
    if fut is None:
        return None
    if not fut.done():
        return None
    with _lock:
        fut2 = _futures.pop(aid, None)
    if fut2 is None:
        return None
    try:
        r = fut2.result()
        if isinstance(r, dict):
            return r
        return {"ok": False, "error": "invalid_result_type", "content": "", "raw": r}
    except Exception as e:
        return {"ok": False, "error": f"exception:{type(e).__name__}", "content": "", "detail": str(e)}
