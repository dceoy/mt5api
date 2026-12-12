"""FastAPI dependency injection for MT5 client and format negotiation."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Annotated, Any, TypeVar

from fastapi import Header, HTTPException, Query, Request
from pdmt5.dataframe import Mt5Config, Mt5DataClient

from .config import (
    get_configured_max_market_book_subscriptions,
    get_configured_mt5_path,
    get_configured_mt5_terminals,
)
from .constants import MT5_RUNTIME_STATE_KEY
from .models import ResponseFormat

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi import FastAPI

logger = logging.getLogger(__name__)
T = TypeVar("T")


@dataclass(slots=True)
class Mt5RuntimeState:
    """Application-scoped owner for MT5 connection and subscription state."""

    client: Mt5DataClient | None = None
    active_terminal_name: str | None = None
    active_terminal_path: str | None = None
    client_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    market_book_subscriptions: set[str] = field(default_factory=set[str])
    market_book_cleanup_client: Mt5DataClient | None = None
    max_market_book_subscriptions: int = 0


def initialize_mt5_runtime_state(
    app: FastAPI,
    *,
    max_market_book_subscriptions: int | None = None,
) -> Mt5RuntimeState:
    """Create and install the application-scoped MT5 runtime state.

    Args:
        app: FastAPI application that owns the state.
        max_market_book_subscriptions: Optional explicit subscription limit.

    Returns:
        Newly installed runtime state.
    """
    get_configured_mt5_terminals()  # Validate configuration at startup.
    state = Mt5RuntimeState(
        max_market_book_subscriptions=(
            get_configured_max_market_book_subscriptions()
            if max_market_book_subscriptions is None
            else max_market_book_subscriptions
        )
    )
    setattr(app.state, MT5_RUNTIME_STATE_KEY, state)
    return state


def get_mt5_runtime_state(request: Request) -> Mt5RuntimeState:
    """Return the request application's MT5 runtime state.

    Returns:
        Existing state or a lazily installed state for direct ASGI usage.
    """
    state = getattr(request.app.state, MT5_RUNTIME_STATE_KEY, None)
    if isinstance(state, Mt5RuntimeState):
        return state
    return initialize_mt5_runtime_state(request.app)


def get_mt5_client_lock(request: Request) -> asyncio.Lock:
    """Return the application-scoped MT5 replacement lock.

    Returns:
        Lock guarding client replacement and subscription cleanup.
    """
    return get_mt5_runtime_state(request).client_lock


def shutdown_mt5_client(state: Mt5RuntimeState) -> None:
    """Shutdown and clear the application-scoped MT5 client."""
    client = state.client
    if client is None:
        return
    state.client = None
    state.active_terminal_name = None
    state.active_terminal_path = None
    client.shutdown()


async def _initialize_and_install_client(
    state: Mt5RuntimeState,
    client: Mt5DataClient,
) -> None:
    """Initialize ``client`` in a thread and install it as the active client.

    The native initialization cannot be interrupted and changes MetaTrader5's
    process-global connection. If the caller is cancelled, this waits for the
    thread to finish and installs the client when it succeeded, so
    ``state.client`` always matches the terminal's connected account before the
    caller releases ``state.client_lock``.

    Cancellation propagates only after the native thread finishes.
    """
    init_task = asyncio.ensure_future(
        asyncio.to_thread(client.initialize_and_login_mt5)
    )
    try:
        await asyncio.shield(init_task)
    except asyncio.CancelledError:
        while not init_task.done():
            try:
                await asyncio.wait({init_task})
            except asyncio.CancelledError:
                continue
        if init_task.exception() is None:
            state.client = client
        raise
    state.client = client


async def ensure_mt5_client(state: Mt5RuntimeState) -> Mt5DataClient:
    """Return the active client, initializing the default one if needed.

    Callers must hold ``state.client_lock`` so initialization cannot overlap an
    account change.

    Returns:
        Active initialized MT5 data client.

    Raises:
        RuntimeError: If MT5 client initialization fails.
    """
    if state.client is not None:
        return state.client
    client = Mt5DataClient(config=Mt5Config(path=get_configured_mt5_path()))
    try:
        await _initialize_and_install_client(state, client)
    except Exception as exc:
        error_message = f"Failed to initialize MT5 client: {exc!s}"
        raise RuntimeError(error_message) from exc
    return client


async def get_mt5_client(
    request: Request,
    x_mt5_terminal: Annotated[str | None, Header()] = None,
) -> Mt5DataClient:
    """Resolve the shared client, optionally switching the active terminal.

    Replacement is serialized, but the dependency does not hold the lock for
    the subsequent endpoint call. The active terminal is instance-global.

    Returns:
        Shared initialized MT5 data client.

    Unknown names raise HTTP 400; cancellation propagates after replacement.
    """
    state = get_mt5_runtime_state(request)
    if x_mt5_terminal is None and state.client is not None:
        return state.client
    async with state.client_lock:
        return await select_mt5_client_locked(state, x_mt5_terminal)


async def select_mt5_client_locked(
    state: Mt5RuntimeState, terminal_name: str | None
) -> Mt5DataClient:
    """Select a terminal with the client lock already held.

    Returns:
        The selected client.

    Raises:
        HTTPException: If the terminal name is unknown.
        asyncio.CancelledError: If cancelled during replacement.
    """
    if terminal_name is not None:
        terminals = get_configured_mt5_terminals()
        if terminal_name not in terminals:
            raise HTTPException(status_code=400, detail="Unknown MT5 terminal")
        if state.client is None or state.active_terminal_name != terminal_name:
            path = terminals[terminal_name]
            await release_market_book_subscriptions(state)
            old_client = state.client
            try:
                await replace_mt5_client(state, Mt5Config(path=path))
            except asyncio.CancelledError:
                if state.client is not old_client:
                    state.active_terminal_name = terminal_name
                    state.active_terminal_path = path
                raise
            state.active_terminal_name = terminal_name
            state.active_terminal_path = path
    return await ensure_mt5_client(state)


async def replace_mt5_client(
    state: Mt5RuntimeState,
    config: Mt5Config,
) -> Mt5DataClient:
    """Replace the application's client after successful initialization.

    MetaTrader5 connection state is process-global, so the previous wrapper is
    not shut down after success because doing so could close the new session.
    If the caller is cancelled mid-initialization, the call waits for the native
    thread and keeps ``state.client`` consistent with the connected account.

    Returns:
        Newly initialized and installed client.

    Raises:
        RuntimeError: If the replacement cannot be initialized.
    """
    new_client = Mt5DataClient(config=config)
    try:
        await _initialize_and_install_client(state, new_client)
    except Exception as exc:
        logger.exception("Failed to initialize MT5 client")
        error_message = "Failed to initialize MT5 client"
        raise RuntimeError(error_message) from exc
    return new_client


async def release_market_book_subscriptions(
    state: Mt5RuntimeState,
    *,
    release_client: Mt5DataClient | None = None,
) -> None:
    """Release and clear subscriptions, draining the native worker on cancellation.

    Args:
        state: Runtime state whose tracked subscriptions are released.
        release_client: Client to release with. Defaults to the client that
            created the subscriptions; pass the newly installed client after a
            reconnect, because pdmt5 blocks calls on a displaced client.
    """
    subscriptions = state.market_book_subscriptions
    if not subscriptions:
        state.market_book_cleanup_client = None
        return
    cleanup_client = release_client or state.market_book_cleanup_client
    if cleanup_client is None:
        logger.warning("Active market-book subscriptions found without cleanup client")
        subscriptions.clear()
        return

    def release_subscriptions() -> None:
        for symbol in tuple(subscriptions):
            try:
                cleanup_client.market_book_release(symbol=symbol)
            except Exception:
                logger.exception("Failed to release market book for %s", symbol)

    cleanup_task = asyncio.create_task(asyncio.to_thread(release_subscriptions))
    try:
        await asyncio.shield(cleanup_task)
    except asyncio.CancelledError:
        while not cleanup_task.done():
            try:
                await asyncio.wait({cleanup_task})
            except asyncio.CancelledError:
                continue
        cleanup_task.result()
        subscriptions.clear()
        state.market_book_cleanup_client = None
        raise
    subscriptions.clear()
    state.market_book_cleanup_client = None


async def run_in_threadpool(
    func: Callable[..., T],
    *args: Any,  # ruff: ignore[any-type]
    **kwargs: Any,  # ruff: ignore[any-type]
) -> T:
    """Run a synchronous MT5 function without blocking the event loop.

    Returns:
        Result returned by ``func``.
    """
    return await asyncio.to_thread(func, *args, **kwargs)


def get_response_format(
    accept: Annotated[str | None, Header()] = None,
    format_param: Annotated[ResponseFormat | None, Query(alias="format")] = None,
) -> ResponseFormat:
    """Determine response format from query parameter or Accept header.

    Returns:
        Selected response format, defaulting to JSON.
    """
    if format_param is not None:
        return format_param
    if not accept:
        return ResponseFormat.JSON
    ranges = _parse_accept_header(accept)
    json_quality, _ = _media_type_quality(ranges, "application", "json")
    parquet_quality, parquet_exact = _media_type_quality(
        ranges, "application", "parquet"
    )
    if parquet_quality > json_quality or (
        parquet_quality > 0 and parquet_quality == json_quality and parquet_exact
    ):
        return ResponseFormat.PARQUET
    return ResponseFormat.JSON


def _parse_accept_header(accept: str) -> list[tuple[str, str, float]]:
    """Parse an Accept header into media ranges and quality weights.

    Ranges with a malformed media type or quality value are ignored.

    Returns:
        ``(type, subtype, quality)`` tuples in lowercase.
    """
    ranges: list[tuple[str, str, float]] = []
    for media_range in accept.split(","):
        media_type, *params = (part.strip() for part in media_range.split(";"))
        main_type, separator, subtype = media_type.lower().partition("/")
        if not separator or not main_type or not subtype:
            continue
        quality = 1.0
        for param in params:
            name, _, value = param.partition("=")
            if name.strip().lower() == "q":
                try:
                    quality = float(value.strip())
                except ValueError:
                    quality = -1.0
        if 0 <= quality <= 1:
            ranges.append((main_type, subtype, quality))
    return ranges


def _media_type_quality(
    ranges: list[tuple[str, str, float]],
    main_type: str,
    subtype: str,
) -> tuple[float, bool]:
    """Return the quality of the most specific range matching a media type.

    Returns:
        Quality weight (0 when no range matches) and whether the match was exact.
    """
    best_specificity = -1
    best_quality = 0.0
    for range_type, range_subtype, quality in ranges:
        if (range_type, range_subtype) == (main_type, subtype):
            specificity = 2
        elif (range_type, range_subtype) == (main_type, "*"):
            specificity = 1
        elif (range_type, range_subtype) == ("*", "*"):
            specificity = 0
        else:
            continue
        if specificity > best_specificity:
            best_specificity, best_quality = specificity, quality
    return best_quality, best_specificity == 2  # ruff: ignore[magic-value-comparison]


def get_request_info(request: Request) -> dict[str, Any]:
    """Extract request information for logging.

    Returns:
        Request method, URL, client address, and user agent.
    """
    return {
        "method": request.method,
        "url": str(request.url),
        "client": request.client.host if request.client else None,
        "user_agent": request.headers.get("user-agent"),
    }
