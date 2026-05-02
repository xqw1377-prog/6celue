"""
Logging configuration for the 6-strategy trading system.

Uses Python standard logging with per-symbol log files.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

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

    # File handler (main log)
    file_handler = logging.FileHandler(
        log_path / "trading_system.log", encoding="utf-8"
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
        fh = logging.FileHandler(
            log_path / f"agent_{symbol.lower()}.log", encoding="utf-8"
        )
        fh.setFormatter(formatter)
        logger.addHandler(fh)

    return logger
