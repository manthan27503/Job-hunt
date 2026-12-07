"""Logging. Rotating file plus a quiet console handler.

Console stays at WARNING so the Rich output in the CLI is not fighting with
log lines. The file gets everything, which is what you want when a cron run at
6am did something surprising.
"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

_configured = False


def get_logger(log_dir: Path, verbose: bool = False) -> logging.Logger:
    global _configured
    logger = logging.getLogger("jobhunt")
    if _configured:
        return logger

    logger.setLevel(logging.DEBUG)
    log_dir.mkdir(parents=True, exist_ok=True)

    fh = RotatingFileHandler(
        log_dir / "jobhunt.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)-7s %(name)s %(message)s")
    )
    logger.addHandler(fh)

    eh = RotatingFileHandler(
        log_dir / "errors.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8"
    )
    eh.setLevel(logging.ERROR)
    eh.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    logger.addHandler(eh)

    ch = logging.StreamHandler()
    ch.setLevel(logging.DEBUG if verbose else logging.WARNING)
    ch.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    logger.addHandler(ch)

    _configured = True
    return logger
