"""Application logging without enabling SDK request-body debug logs."""

from __future__ import annotations

import logging
import os


def configure_logging() -> None:
    level_name = os.getenv("KUBEOPTIX_LOG_LEVEL", "DEBUG").strip().upper()
    levels = {
        "DEBUG": logging.DEBUG,
        "INFO": logging.INFO,
        "WARNING": logging.WARNING,
        "ERROR": logging.ERROR,
        "CRITICAL": logging.CRITICAL,
    }
    if level_name not in levels:
        raise ValueError(f"Invalid KUBEOPTIX_LOG_LEVEL: {level_name!r}")

    logging.basicConfig(
        level=logging.WARNING,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    for name in ("agent", "api"):
        logging.getLogger(name).setLevel(levels[level_name])
