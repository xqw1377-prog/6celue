"""OS-level exclusive live-instance lock.

PowerShell live.pid is a hint only. This lock is acquired before any
exchange connection and is keyed by environment + exchange + account +
strategy instance so two repo checkouts cannot trade the same account.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

EXIT_LOCK_HELD = 2

_HELD: "InstanceLock | None" = None


def _env_name(*, demo: bool, testnet: bool, dry_run: bool) -> str:
    if dry_run:
        return "DRY"
    if demo:
        return "DEMO"
    if testnet:
        return "TESTNET"
    return "LIVE"


def account_fingerprint(api_key: str) -> str:
    raw = str(api_key or "").strip()
    if not raw:
        cwd = str(Path.cwd().resolve())
        return "NOKEY" + hashlib.sha256(cwd.encode("utf-8")).hexdigest()[:8].upper()
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12].upper()


def lock_identity(
    *,
    api_key: str,
    demo: bool = False,
    testnet: bool = False,
    dry_run: bool = False,
    exchange: str = "BINANCE",
    strategy_instance: str = "",
) -> str:
    env = _env_name(demo=demo, testnet=testnet, dry_run=dry_run)
    inst = str(strategy_instance or os.environ.get("V5_STRATEGY_INSTANCE", "") or "v5").strip() or "v5"
    inst = "".join(ch for ch in inst if ch.isalnum() or ch in {"_", "-"})[:32]
    fp = account_fingerprint(api_key)
    return f"{env}_{str(exchange or 'BINANCE').upper()}_{fp}_{inst}"


def default_lock_dir() -> Path:
    override = str(os.environ.get("V5_INSTANCE_LOCK_DIR", "") or "").strip()
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_RUNTIME_DIR") or str(Path.home())
    return Path(base) / "v5_instance_locks"


def _cmdline() -> str:
    try:
        return " ".join(str(x) for x in sys.argv)[:800]
    except Exception:
        return "python"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            SYNCHRONIZE = 0x00100000
            handle = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))
            if handle:
                ctypes.windll.kernel32.CloseHandle(handle)
                return True
            return False
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False
    except Exception:
        return False


def _process_cmdline(pid: int) -> str:
    if pid <= 0:
        return ""
    if os.name == "nt":
        try:
            import subprocess

            out = subprocess.check_output(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    f"(Get-CimInstance Win32_Process -Filter \"ProcessId={int(pid)}\").CommandLine",
                ],
                text=True,
                timeout=8,
            )
            return str(out or "").strip()
        except Exception:
            return ""
    try:
        return Path(f"/proc/{int(pid)}/cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "ignore").strip()
    except Exception:
        return ""


class ExclusiveFileLock:
    """Non-blocking OS exclusive lock. Released when the process exits or close()."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._fh: Any = None
        self.held = False

    def try_acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt

                self._fh.seek(0)
                if self._fh.read(1) == b"":
                    self._fh.write(b"\0")
                    self._fh.flush()
                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.held = True
            return True
        except OSError:
            try:
                self._fh.close()
            except Exception:
                pass
            self._fh = None
            self.held = False
            return False

    def close(self) -> None:
        fh = self._fh
        self._fh = None
        self.held = False
        if fh is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            fh.close()
        except Exception:
            pass


class InstanceLock:
    def __init__(self, identity: str, *, lock_dir: Path | None = None):
        self.identity = str(identity or "").strip() or "UNKNOWN"
        self.lock_dir = Path(lock_dir) if lock_dir is not None else default_lock_dir()
        self.lock_path = self.lock_dir / f"{self.identity}.lock"
        self.meta_path = self.lock_dir / f"{self.identity}.json"
        self._excl = ExclusiveFileLock(self.lock_path)
        self.held = False

    def holder_meta(self) -> dict[str, Any]:
        try:
            raw = json.loads(self.meta_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        return raw if isinstance(raw, dict) else {}

    def try_acquire(self, *, pid: int | None = None, cmdline: str = "") -> bool:
        if not self._excl.try_acquire():
            return False
        meta = {
            "identity": self.identity,
            "pid": int(pid if pid is not None else os.getpid()),
            "cmdline": str(cmdline or _cmdline()),
            "acquired_at": time.time(),
        }
        try:
            self.meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
        self.held = True
        return True

    def describe_holder(self) -> str:
        meta = self.holder_meta()
        pid = int(meta.get("pid") or 0)
        cmd = str(meta.get("cmdline") or "")
        alive = _pid_alive(pid)
        live_like = "main_v5.py" in cmd
        return (
            f"identity={self.identity} pid={pid} alive={alive} "
            f"main_v5={live_like} cmdline={cmd[:180]}"
        )

    def close(self) -> None:
        self._excl.close()
        self.held = False
        try:
            if self.meta_path.exists():
                self.meta_path.unlink()
        except Exception:
            pass


def acquire_or_exit(
    *,
    api_key: str,
    demo: bool = False,
    testnet: bool = False,
    dry_run: bool = False,
    lock_dir: Path | None = None,
    exit_on_fail: bool = True,
) -> InstanceLock:
    """Acquire the process lock. Failed acquire logs INSTANCE_LOCK_HELD and exits 2."""
    global _HELD
    if _HELD is not None and _HELD.held:
        return _HELD
    ident = lock_identity(api_key=api_key, demo=demo, testnet=testnet, dry_run=dry_run)
    lock = InstanceLock(ident, lock_dir=lock_dir)
    if lock.try_acquire():
        _HELD = lock
        logger.info("INSTANCE_LOCK_ACQUIRED %s", ident)
        return lock
    detail = lock.describe_holder()
    logger.error("INSTANCE_LOCK_HELD %s", detail)
    if exit_on_fail:
        sys.exit(EXIT_LOCK_HELD)
    raise RuntimeError(f"INSTANCE_LOCK_HELD {detail}")


def held_lock() -> InstanceLock | None:
    return _HELD


def release_held() -> None:
    global _HELD
    if _HELD is not None:
        _HELD.close()
        _HELD = None
