"""
Logging configuration for the 6-strategy trading system.

Uses Python standard logging with per-symbol log files.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from logging.handlers import RotatingFileHandler

LOG_DIR = Path("logs")
LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


class SafeStreamHandler(logging.StreamHandler):
    def flush(self) -> None:
        try:
            super().flush()
        except OSError:
            return


def setup_logging(
    level: str = "INFO",
    log_dir: Path | None = None,
    console: bool = False,
) -> None:
    """
    Configure logging with console and optional file output.

    Args:
        level: Log level (DEBUG, INFO, WARNING, ERROR)
        log_dir: Directory for log files
        console: Whether to also log to console
    """
    log_path = log_dir or LOG_DIR
    log_path.mkdir(parents=True, exist_ok=True)

    root_logger = logging.getLogger()
    root_logger.setLevel(getattr(logging, level.upper(), logging.INFO))

    # Remove existing handlers
    root_logger.handlers.clear()

    formatter = logging.Formatter(LOG_FORMAT, datefmt=DATE_FORMAT)

    # Console handler
    if console:
        console_handler = SafeStreamHandler(sys.stdout)
        console_handler.setFormatter(formatter)
        root_logger.addHandler(console_handler)

    max_mb = 100
    backup_count = 5
    try:
        max_mb = max(1, int(float((__import__("os").environ.get("LOG_ROTATE_MAX_MB", "") or "").strip() or max_mb)))
    except Exception:
        max_mb = 100
    try:
        backup_count = max(1, int(float((__import__("os").environ.get("LOG_ROTATE_BACKUPS", "") or "").strip() or backup_count)))
    except Exception:
        backup_count = 5
    file_handler = RotatingFileHandler(
        log_path / "trading_system.log",
        encoding="utf-8",
        maxBytes=int(max_mb) * 1024 * 1024,
        backupCount=int(backup_count),
    )
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)


def get_agent_logger(symbol: str, log_dir: Path | None = None) -> logging.Logger:
    """
    Get a logger for a specific trading agent.

    Creates a separate log file for each symbol.
    """
    log_path = log_dir or LOG_DIR
    log_path.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger(f"agent.{symbol}")

    # Add symbol-specific file handler if not already present
    has_file_handler = any(
        isinstance(h, logging.FileHandler)
        and symbol.lower() in str(getattr(h, "baseFilename", ""))
        for h in logger.handlers
    )

    if not has_file_handler:
        formatter = logging.Formatter(LOG_FORMAT, datefmt=DATE_FORMAT)
        max_mb = 50
        backup_count = 3
        try:
            max_mb = max(1, int(float((__import__("os").environ.get("LOG_ROTATE_AGENT_MAX_MB", "") or "").strip() or max_mb)))
        except Exception:
            max_mb = 50
        try:
            backup_count = max(1, int(float((__import__("os").environ.get("LOG_ROTATE_AGENT_BACKUPS", "") or "").strip() or backup_count)))
        except Exception:
            backup_count = 3
        fh = RotatingFileHandler(
            log_path / f"agent_{symbol.lower()}.log",
            encoding="utf-8",
            maxBytes=int(max_mb) * 1024 * 1024,
            backupCount=int(backup_count),
        )
        fh.setFormatter(formatter)
        logger.addHandler(fh)

    return logger
