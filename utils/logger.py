"""Logging utility module for NanoGPTWin.

This module provides setup operations for local file logging.
The logs are written to the platform-specific user directory inside a rotating file.
"""

import logging
import logging.handlers
from pathlib import Path

import platformdirs

APP_NAME: str = "NanoGPTWin"
_configured: bool = False


def get_app_dir() -> Path:
    """Get the application data directory, creating it if it does not exist.

    Returns:
        Path: The directory path designated for application data.
    """
    app_dir = Path(platformdirs.user_data_dir(APP_NAME, appauthor=False))
    app_dir.mkdir(parents=True, exist_ok=True)
    return app_dir


def setup_logging() -> None:
    """Initialize root logger configured to write to a rotating log file.

    This function is idempotent. It guarantees that duplicate handlers are not added.
    If opening the file log handler fails due to an OSError, it silently falls back
    to logging.NullHandler.
    """
    global _configured
    if _configured:
        return

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)

    formatter = logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")

    try:
        log_file = get_app_dir() / "app.log"
        handler: logging.Handler = logging.handlers.RotatingFileHandler(
            filename=log_file,
            maxBytes=1_000_000,
            backupCount=3,
            encoding="utf-8",
        )
        handler.setLevel(logging.INFO)
        handler.setFormatter(formatter)
    except OSError:
        handler = logging.NullHandler()

    root_logger.addHandler(handler)
    _configured = True


def get_logger(name: str) -> logging.Logger:
    """Configure logging and retrieve a named Logger instance.

    Args:
        name: The name of the logger to retrieve.

    Returns:
        logging.Logger: The configured logger instance.
    """
    setup_logging()
    return logging.getLogger(name)
