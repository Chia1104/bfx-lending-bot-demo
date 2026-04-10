"""
Logging — console + rotating log file.
"""

import logging
import logging.handlers
import os
from config.settings import LendingConfig


def setup_logger(config: LendingConfig) -> logging.Logger:
    """
    Configure logging.

    - Console: colorized, at configured level (default INFO)
    - File: rotating, DEBUG and above
    """
    os.makedirs(os.path.dirname(config.log_file), exist_ok=True)

    logger = logging.getLogger()
    logger.setLevel(logging.DEBUG)

    fmt = logging.Formatter(
        "[%(asctime)s] %(levelname)-8s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console = logging.StreamHandler()
    console.setLevel(getattr(logging, config.log_level, logging.INFO))
    console.setFormatter(ColorFormatter(fmt))
    logger.addHandler(console)

    file_handler = logging.handlers.RotatingFileHandler(
        config.log_file,
        maxBytes=config.log_rotation_mb * 1024 * 1024,
        backupCount=config.log_backup_count,
        encoding="utf-8",
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(fmt)
    logger.addHandler(file_handler)

    return logger


class ColorFormatter(logging.Formatter):
    """ANSI colors for console."""

    COLORS = {
        "DEBUG": "\033[36m",
        "INFO": "\033[32m",
        "WARNING": "\033[33m",
        "ERROR": "\033[31m",
        "CRITICAL": "\033[35m",
    }
    RESET = "\033[0m"

    def __init__(self, base_formatter: logging.Formatter):
        super().__init__()
        self._base = base_formatter

    def format(self, record: logging.LogRecord) -> str:
        color = self.COLORS.get(record.levelname, "")
        formatted = self._base.format(record)
        return f"{color}{formatted}{self.RESET}"
