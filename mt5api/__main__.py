"""Module entrypoint for running the MT5 REST API."""

from __future__ import annotations

import logging

import uvicorn

from .config import (
    get_configured_api_host,
    get_configured_api_log_level,
    get_configured_api_port,
)
from .constants import API_APP_IMPORT


def main() -> None:
    """Run the MT5 REST API with uvicorn."""
    host = get_configured_api_host()
    port = get_configured_api_port()
    log_level = get_configured_api_log_level()

    logging.getLogger(__name__).info("Starting MT5 REST API on %s:%s", host, port)
    uvicorn.run(
        API_APP_IMPORT,
        host=host,
        port=port,
        log_level=log_level,
    )


if __name__ == "__main__":
    main()
