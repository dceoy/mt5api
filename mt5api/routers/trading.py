"""Operational endpoints for order checks and terminal subscriptions."""

from __future__ import annotations

import asyncio
import logging
import os
from typing import TYPE_CHECKING, Annotated, Any, TypeVar

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pdmt5.dataframe import Mt5DataClient  # ruff: ignore[typing-only-third-party-import]

from mt5api.auth import is_auth_enabled, verify_api_key
from mt5api.constants import (
    ENV_MT5API_ENABLE_ORDER_SEND,
    ENV_MT5API_MAX_MARKET_BOOK_SUBSCRIPTIONS,
)
from mt5api.dependencies import (
    get_mt5_client,
    get_mt5_runtime_state,
    get_response_format,
    run_in_threadpool,
    select_mt5_client_locked,
)
from mt5api.formatters import format_response
from mt5api.models import (
    DataResponse,
    ErrorResponse,
    MarketBookSubscriptionRequest,
    OrderCheckRequest,
    OrderSendRequest,
    ResponseFormat,
    SymbolSelectRequest,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi.responses import Response

router = APIRouter(tags=["trading"], dependencies=[Depends(verify_api_key)])
logger = logging.getLogger(__name__)
T = TypeVar("T")


def _build_market_book_subscription_limit_response(
    app_request: Request,
    *,
    limit: int,
) -> JSONResponse:
    """Create a problem-details response for subscription exhaustion.

    Returns:
        HTTP 429 problem-details response.
    """
    error = ErrorResponse(
        type="/errors/subscription-limit",
        title="Subscription Limit Exceeded",
        status=status.HTTP_429_TOO_MANY_REQUESTS,
        detail=(
            "Active market-book subscriptions are limited to "
            f"{limit}. Unsubscribe from an existing symbol or increase "
            f"{ENV_MT5API_MAX_MARKET_BOOK_SUBSCRIPTIONS}."
        ),
        instance=str(app_request.url),
    )
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content=error.model_dump(),
    )


async def _run_native_and_apply(
    func: Callable[..., T],
    apply: Callable[[T], None],
    **kwargs: Any,  # ruff: ignore[any-type]
) -> T:
    """Run a native MT5 call and apply its result to tracking exactly once.

    The native call cannot be interrupted. If the caller is cancelled, this
    waits for the worker thread, applies a successful result, and only then
    propagates the cancellation, so tracked state matches the terminal.

    Returns:
        Result returned by ``func``.
    """
    task = asyncio.ensure_future(run_in_threadpool(func, **kwargs))
    try:
        result = await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.wait({task})
            except asyncio.CancelledError:
                continue
        if task.exception() is None:
            apply(task.result())
        raise
    apply(result)
    return result


def require_order_send_access() -> None:
    """Reject live trading unless explicitly enabled with API-key authentication.

    Raises:
        HTTPException: If the endpoint is disabled or authentication is unconfigured.
    """
    enabled = os.getenv(ENV_MT5API_ENABLE_ORDER_SEND, "").strip().lower()
    if enabled not in {"1", "true"} or not is_auth_enabled():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Live trading is disabled. Set MT5API_ENABLE_ORDER_SEND=true "
                "and configure MT5API_SECRET_KEY to allow order submission."
            ),
        )


def _send_for_expected_account(
    client: Mt5DataClient,
    payload: dict[str, Any],
    *,
    expected_login: int,
    expected_server: str | None,
) -> dict[str, Any]:
    """Send an order only if the connected account is the intended one.

    The account check and the send run back to back in one worker thread, while
    the caller holds ``client_lock``, so the account cannot change in between.

    Returns:
        MT5 order-send result.

    Raises:
        HTTPException: If the connected account differs from the expected one.
    """
    account = client.account_info_as_dict()
    if account.get("login") != expected_login or (
        expected_server is not None and account.get("server") != expected_server
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Connected MT5 account does not match expected_login/"
                "expected_server; the order was not sent."
            ),
        )
    return client.order_send_as_dict(request=payload)


@router.post(
    "/order/send",
    response_model=DataResponse,
    summary="Send live trading order (opt-in)",
    description=(
        "Submit a live MetaTrader5 order. Disabled unless MT5API_ENABLE_ORDER_SEND "
        "is true and API-key authentication is configured. Check the returned "
        "MT5 retcode: HTTP 200 does not imply the order was filled."
    ),
    dependencies=[Depends(require_order_send_access)],
)
async def post_order_send(
    app_request: Request,
    response_format: Annotated[ResponseFormat, Depends(get_response_format)],
    request: OrderSendRequest,
    x_mt5_terminal: Annotated[str | None, Header()] = None,
) -> DataResponse | Response:
    """Send a validated order and preserve the MT5 execution result.

    The send holds the application's client lock so it cannot interleave with
    ``/connection/login``. The active client is resolved (and lazily
    initialized) under the lock, and the lock is retained until the native call
    finishes, even if the request is cancelled. The connected account must match
    ``expected_login`` (and ``expected_server`` when given); otherwise the order
    is rejected with HTTP 409 before ``order_send`` is invoked.

    Returns:
        MT5 order-send result, including retcode, in JSON or Parquet format.

    Cancellation propagates only after the native send ends.
    """
    payload = request.request.to_mt5_dict()
    state = get_mt5_runtime_state(app_request)
    async with state.client_lock:
        active_client = await select_mt5_client_locked(state, x_mt5_terminal)
        send_task = asyncio.ensure_future(
            run_in_threadpool(
                _send_for_expected_account,
                active_client,
                payload,
                expected_login=request.expected_login,
                expected_server=request.expected_server,
            )
        )
        try:
            result: dict[str, Any] = await asyncio.shield(send_task)
        except asyncio.CancelledError:
            while not send_task.done():
                try:
                    await asyncio.wait({send_task})
                except asyncio.CancelledError:
                    continue
            send_task.exception()
            raise
    return format_response(result, response_format)


@router.post(
    "/order/check",
    response_model=DataResponse,
    summary="Check order",
    description="Check funds sufficiency for performing a trading operation",
)
async def post_order_check(
    mt5_client: Annotated[Mt5DataClient, Depends(get_mt5_client)],
    response_format: Annotated[ResponseFormat, Depends(get_response_format)],
    request: OrderCheckRequest,
) -> DataResponse | Response:
    """Check funds sufficiency for a trading operation.

    Returns:
        JSON or Parquet representation of the order-check result.
    """
    result: dict[str, Any] = await run_in_threadpool(
        mt5_client.order_check_as_dict,
        request=request.request.to_mt5_dict(),
    )
    return format_response(result, response_format)


@router.post(
    "/symbols/{symbol}/select",
    response_model=DataResponse,
    summary="Select symbol",
    description=(
        "Select a symbol in the MarketWatch window or remove it from the window"
    ),
)
async def post_symbol_select(
    mt5_client: Annotated[Mt5DataClient, Depends(get_mt5_client)],
    response_format: Annotated[ResponseFormat, Depends(get_response_format)],
    request: Annotated[SymbolSelectRequest, Depends()],
) -> DataResponse | Response:
    """Select or deselect a symbol in the MarketWatch window.

    Returns:
        JSON or Parquet representation of the selection result.
    """
    success = await run_in_threadpool(
        mt5_client.symbol_select,
        symbol=request.symbol,
        enable=request.enable,
    )
    return format_response(
        {"symbol": request.symbol, "enable": request.enable, "success": success},
        response_format,
    )


@router.post(
    "/market-book/{symbol}/subscribe",
    response_model=DataResponse,
    summary="Subscribe to market depth (experimental)",
    description="**Experimental.** Subscribe to Market Depth events for a symbol",
)
async def post_market_book_subscribe(
    app_request: Request,
    response_format: Annotated[ResponseFormat, Depends(get_response_format)],
    request: Annotated[MarketBookSubscriptionRequest, Depends()],
    x_mt5_terminal: Annotated[str | None, Header()] = None,
) -> DataResponse | Response:
    """Subscribe to market depth for a symbol.

    The active client is resolved under the client lock, together with the
    capacity check and the native call, so a concurrent login or terminal
    switch cannot leave the request holding a displaced client.

    Returns:
        Subscription result or an HTTP 429 problem response.
    """
    state = get_mt5_runtime_state(app_request)
    subscriptions = state.market_book_subscriptions
    symbol = request.symbol

    async with state.client_lock:
        mt5_client = await select_mt5_client_locked(state, x_mt5_terminal)
        if (
            symbol not in subscriptions
            and len(subscriptions) >= state.max_market_book_subscriptions
        ):
            logger.warning(
                "Market-book subscription limit reached for %s (%d active)",
                symbol,
                len(subscriptions),
            )
            return _build_market_book_subscription_limit_response(
                app_request,
                limit=state.max_market_book_subscriptions,
            )

        def track_subscription(success: bool) -> None:
            if success:
                subscriptions.add(symbol)
                state.market_book_cleanup_client = mt5_client

        success = await _run_native_and_apply(
            mt5_client.market_book_add, track_subscription, symbol=symbol
        )
    return format_response(
        {"symbol": symbol, "subscribed": success},
        response_format,
    )


@router.post(
    "/market-book/{symbol}/unsubscribe",
    response_model=DataResponse,
    summary="Unsubscribe from market depth (experimental)",
    description="**Experimental.** Cancel Market Depth subscription for a symbol",
)
async def post_market_book_unsubscribe(
    app_request: Request,
    response_format: Annotated[ResponseFormat, Depends(get_response_format)],
    request: Annotated[MarketBookSubscriptionRequest, Depends()],
    x_mt5_terminal: Annotated[str | None, Header()] = None,
) -> DataResponse | Response:
    """Unsubscribe from market depth for a symbol.

    The active client is resolved under the client lock, like subscribe.

    Returns:
        JSON or Parquet representation of the unsubscribe result.
    """
    symbol = request.symbol
    state = get_mt5_runtime_state(app_request)

    def untrack_subscription(success: bool) -> None:
        if success:
            state.market_book_subscriptions.discard(symbol)
            if not state.market_book_subscriptions:
                state.market_book_cleanup_client = None

    async with state.client_lock:
        mt5_client = await select_mt5_client_locked(state, x_mt5_terminal)
        success = await _run_native_and_apply(
            mt5_client.market_book_release, untrack_subscription, symbol=symbol
        )
    return format_response(
        {"symbol": symbol, "unsubscribed": success},
        response_format,
    )
