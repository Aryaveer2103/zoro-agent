"""Metadata-only JSON events. Arguments and page contents belong in private artifacts."""

import json
import logging
from datetime import UTC, datetime

logger = logging.getLogger("zoro")


def event(name: str, **fields: object) -> None:
    logger.info(json.dumps({"time": datetime.now(UTC).isoformat(), "event": name, **fields}))


def configure_logging() -> None:
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
