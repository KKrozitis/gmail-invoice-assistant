from __future__ import annotations

import logging


def configure_logging(level: str) -> None:
    """Configure app-wide logging with a compact structured format."""
    normalized = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(
        level=normalized,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
