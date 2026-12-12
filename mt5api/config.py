"""Environment-backed configuration helpers."""

from __future__ import annotations

import os
import re

from .constants import (
    DEFAULT_API_HOST,
    DEFAULT_API_LOG_LEVEL,
    DEFAULT_API_PORT,
    DEFAULT_API_ROUTER_PREFIX,
    DEFAULT_MAX_MARKET_BOOK_SUBSCRIPTIONS,
    ENV_MT5API_HOST,
    ENV_MT5API_LOG_LEVEL,
    ENV_MT5API_MAX_MARKET_BOOK_SUBSCRIPTIONS,
    ENV_MT5API_MT5_PATH,
    ENV_MT5API_MT5_TERMINALS,
    ENV_MT5API_PORT,
    ENV_MT5API_ROUTER_PREFIX,
    ENV_MT5API_SECRET_KEY,
    ENV_MT5API_TRUSTED_HOSTS,
    MAX_API_PORT,
)

_VALID_API_ROUTER_PREFIX_PATTERN = re.compile(r"^[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*$")
_VALID_UVICORN_LOG_LEVELS = {"critical", "error", "warning", "info", "debug", "trace"}
_LOGGING_LOG_LEVEL_BY_API_LEVEL = {
    "critical": "CRITICAL",
    "error": "ERROR",
    "warning": "WARNING",
    "info": "INFO",
    "debug": "DEBUG",
    "trace": "DEBUG",
}
_INVALID_MT5API_PORT_ERROR = "Invalid MT5API_PORT"
_INVALID_MT5API_LOG_LEVEL_ERROR = "Invalid MT5API_LOG_LEVEL"
_INVALID_MT5API_ROUTER_PREFIX_ERROR = "Invalid MT5API_ROUTER_PREFIX"
_INVALID_MT5API_MAX_MARKET_BOOK_SUBSCRIPTIONS_ERROR = (
    "Invalid MT5API_MAX_MARKET_BOOK_SUBSCRIPTIONS"
)


def normalize_api_router_prefix(raw_prefix: str | None) -> str:
    """Normalize the API router prefix from environment configuration.

    Args:
        raw_prefix: Raw prefix string from ``MT5API_ROUTER_PREFIX``.

    Returns:
        Prefix suitable for FastAPI router mounting.

    Raises:
        ValueError: If the configured prefix contains invalid path characters.
    """
    if raw_prefix is None:
        return ""

    prefix = raw_prefix.strip().strip("/")
    if not prefix:
        return ""

    if not _VALID_API_ROUTER_PREFIX_PATTERN.fullmatch(prefix):
        raise ValueError(_INVALID_MT5API_ROUTER_PREFIX_ERROR)

    return f"/{prefix}"


def get_configured_api_host() -> str:
    """Get the configured API host.

    Returns:
        Host address for binding the API server.
    """
    return os.getenv(ENV_MT5API_HOST, "").strip() or DEFAULT_API_HOST


def get_configured_api_port() -> int:
    """Get the configured API port.

    Returns:
        Port number for the API server.

    Raises:
        ValueError: If the configured port is not an integer in the TCP port range.
    """
    raw_port = os.getenv(ENV_MT5API_PORT)
    if raw_port is None:
        return DEFAULT_API_PORT

    try:
        port = int(raw_port)
    except ValueError as error:
        raise ValueError(_INVALID_MT5API_PORT_ERROR) from error

    if not 1 <= port <= MAX_API_PORT:
        raise ValueError(_INVALID_MT5API_PORT_ERROR)

    return port


def get_configured_api_log_level() -> str:
    """Get the configured API log level.

    Returns:
        Valid uvicorn log level string from configuration.

    Raises:
        ValueError: If the configured log level is unsupported.
    """
    log_level = os.getenv(ENV_MT5API_LOG_LEVEL, DEFAULT_API_LOG_LEVEL).strip().lower()
    if log_level not in _VALID_UVICORN_LOG_LEVELS:
        raise ValueError(_INVALID_MT5API_LOG_LEVEL_ERROR)
    return log_level


def get_configured_python_log_level() -> str:
    """Get a stdlib logging-compatible log level for the API logger.

    Returns:
        Python logging level name derived from the configured API log level.
    """
    return _LOGGING_LOG_LEVEL_BY_API_LEVEL[get_configured_api_log_level()]


def get_configured_api_router_prefix() -> str:
    """Get the configured API router prefix.

    Returns:
        Normalized router prefix for mounting API routes.
    """
    return normalize_api_router_prefix(
        os.getenv(ENV_MT5API_ROUTER_PREFIX, DEFAULT_API_ROUTER_PREFIX)
    )


def get_configured_max_market_book_subscriptions() -> int:
    """Get the configured market-book subscription limit.

    Returns:
        Positive maximum number of tracked market-book subscriptions.

    Raises:
        ValueError: If the configured limit is not a positive integer.
    """
    raw_limit = os.getenv(
        ENV_MT5API_MAX_MARKET_BOOK_SUBSCRIPTIONS,
        str(DEFAULT_MAX_MARKET_BOOK_SUBSCRIPTIONS),
    )

    try:
        limit = int(raw_limit)
    except ValueError as error:
        raise ValueError(_INVALID_MT5API_MAX_MARKET_BOOK_SUBSCRIPTIONS_ERROR) from error

    if limit < 1:
        raise ValueError(_INVALID_MT5API_MAX_MARKET_BOOK_SUBSCRIPTIONS_ERROR)

    return limit


def get_configured_mt5_path() -> str | None:
    """Get the configured MT5 terminal executable path, if any.

    Returns:
        Terminal path, or ``None`` when unset or empty.
    """
    return os.getenv(ENV_MT5API_MT5_PATH) or None


def get_configured_mt5_terminals() -> dict[str, str]:
    """Parse named terminal paths.

    Returns:
        Mapping of configured terminal names to executable paths.

    Raises:
        ValueError: If any entry is malformed or a name is duplicated.
    """
    raw = os.getenv(ENV_MT5API_MT5_TERMINALS, "").strip()
    if not raw:
        return {}
    terminals: dict[str, str] = {}
    for entry in raw.split(","):
        name, separator, path = entry.partition("=")
        name, path = name.strip(), path.strip()
        if not separator or not name or not path or name in terminals:
            message = "Invalid MT5API_MT5_TERMINALS"
            raise ValueError(message)
        terminals[name] = path
    return terminals


def get_configured_mt5api_secret_key() -> str | None:
    """Get the configured MT5 API secret key, if any.

    Returns:
        MT5 API secret key string, or ``None`` when the key is missing.

    Raises:
        ValueError: If the key is not printable ASCII, so clients could never
            send it in the API-key header.
    """
    key = os.getenv(ENV_MT5API_SECRET_KEY)
    if not key or not key.strip():
        return None
    if not (key.isascii() and key.isprintable()):
        message = "Invalid MT5API_SECRET_KEY: use printable ASCII characters only"
        raise ValueError(message)
    return key


def get_configured_trusted_hosts() -> list[str]:
    """Return allowed Host headers.

    Raises:
        ValueError: If the allowlist is empty or contains a bare wildcard.
    """
    raw = os.getenv(ENV_MT5API_TRUSTED_HOSTS, "localhost,127.0.0.1,[::1]")
    hosts = [host.strip() for host in raw.split(",") if host.strip()]
    if not hosts or "*" in hosts:
        message = "Invalid MT5API_TRUSTED_HOSTS"
        raise ValueError(message)
    return hosts
