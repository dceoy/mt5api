"""Tests for API request models."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from mt5api.models import (
    CalcMarginRequest,
    HistoryOrdersRequest,
    HistoryTotalRequest,
    OrderSendRequest,
    RatesFromRequest,
    TicksFromRequest,
    TradeRequest,
    get_mt5_copy_ticks_examples,
    get_mt5_order_type_examples,
    get_mt5_timeframe_examples,
)
from tests.mt5_constants import Mt5CopyTicks, Mt5OrderType, Mt5Timeframe


def test_history_request_requires_filters() -> None:
    """History requests must include date range or ticket/position."""
    with pytest.raises(ValueError, match="Either"):
        HistoryOrdersRequest()


def test_history_request_rejects_invalid_date_range() -> None:
    """History requests reject date ranges where start >= end."""
    with pytest.raises(ValueError, match="date_from must be before date_to"):
        HistoryOrdersRequest(
            date_from=datetime(2024, 1, 2, tzinfo=UTC),
            date_to=datetime(2024, 1, 1, tzinfo=UTC),
        )


def test_mt5_constant_example_helpers_return_integer_examples() -> None:
    """MT5 constant helpers expose integer example values for compatibility."""
    assert get_mt5_timeframe_examples() == [
        int(Mt5Timeframe.TIMEFRAME_M1),
        int(Mt5Timeframe.TIMEFRAME_M5),
        int(Mt5Timeframe.TIMEFRAME_M15),
        int(Mt5Timeframe.TIMEFRAME_M30),
        int(Mt5Timeframe.TIMEFRAME_H1),
        int(Mt5Timeframe.TIMEFRAME_H4),
        int(Mt5Timeframe.TIMEFRAME_D1),
        int(Mt5Timeframe.TIMEFRAME_W1),
        int(Mt5Timeframe.TIMEFRAME_MN1),
    ]
    assert get_mt5_copy_ticks_examples() == [
        int(Mt5CopyTicks.COPY_TICKS_INFO),
        int(Mt5CopyTicks.COPY_TICKS_TRADE),
        int(Mt5CopyTicks.COPY_TICKS_ALL),
    ]


@pytest.mark.parametrize(
    ("timeframe", "expected"),
    [
        ("TIMEFRAME_M1", int(Mt5Timeframe.TIMEFRAME_M1)),
        ("M1", int(Mt5Timeframe.TIMEFRAME_M1)),
        (int(Mt5Timeframe.TIMEFRAME_M1), int(Mt5Timeframe.TIMEFRAME_M1)),
        (str(int(Mt5Timeframe.TIMEFRAME_M1)), int(Mt5Timeframe.TIMEFRAME_M1)),
    ],
)
def test_rates_from_request_accepts_mt5_timeframe_inputs(
    timeframe: object,
    expected: int,
) -> None:
    """Rates requests accept official names, aliases, integers, and numeric strings."""
    request = RatesFromRequest.model_validate({
        "symbol": "EURUSD",
        "timeframe": timeframe,
        "date_from": datetime(2024, 1, 1, tzinfo=UTC),
        "count": 10,
    })

    assert request.timeframe == expected


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ("COPY_TICKS_ALL", int(Mt5CopyTicks.COPY_TICKS_ALL)),
        ("ALL", int(Mt5CopyTicks.COPY_TICKS_ALL)),
        (int(Mt5CopyTicks.COPY_TICKS_INFO), int(Mt5CopyTicks.COPY_TICKS_INFO)),
        (str(int(Mt5CopyTicks.COPY_TICKS_TRADE)), int(Mt5CopyTicks.COPY_TICKS_TRADE)),
    ],
)
def test_ticks_from_request_accepts_mt5_copy_ticks_inputs(
    flags: object,
    expected: int,
) -> None:
    """Tick requests accept official names, aliases, integers, and numeric strings."""
    request = TicksFromRequest.model_validate({
        "symbol": "EURUSD",
        "date_from": datetime(2024, 1, 1, tzinfo=UTC),
        "count": 10,
        "flags": flags,
    })

    assert request.flags == expected


@pytest.mark.parametrize(
    "timeframe",
    [True, 1.0, None, [], 99, "BOGUS"],
)
def test_rates_from_request_rejects_invalid_mt5_timeframe_values(
    timeframe: object,
) -> None:
    """Rates requests reject bool, float, None, objects, and unsupported integers."""
    with pytest.raises(ValidationError):
        RatesFromRequest.model_validate({
            "symbol": "EURUSD",
            "timeframe": timeframe,
            "date_from": datetime(2024, 1, 1, tzinfo=UTC),
            "count": 10,
        })


@pytest.mark.parametrize(
    "flags",
    [True, 1.0, None, [], 99, "BOGUS"],
)
def test_ticks_from_request_rejects_invalid_mt5_copy_ticks_values(
    flags: object,
) -> None:
    """Tick requests reject bool, float, None, objects, and unsupported values."""
    with pytest.raises(ValidationError):
        TicksFromRequest.model_validate({
            "symbol": "EURUSD",
            "date_from": datetime(2024, 1, 1, tzinfo=UTC),
            "count": 10,
            "flags": flags,
        })


def test_mt5_order_type_example_helpers_return_integer_examples() -> None:
    """MT5 ORDER_TYPE helpers expose integer example values."""
    assert get_mt5_order_type_examples() == [
        int(Mt5OrderType.ORDER_TYPE_BUY),
        int(Mt5OrderType.ORDER_TYPE_SELL),
    ]


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        ("ORDER_TYPE_BUY", int(Mt5OrderType.ORDER_TYPE_BUY)),
        ("BUY", int(Mt5OrderType.ORDER_TYPE_BUY)),
        (int(Mt5OrderType.ORDER_TYPE_SELL), int(Mt5OrderType.ORDER_TYPE_SELL)),
        (str(int(Mt5OrderType.ORDER_TYPE_SELL)), int(Mt5OrderType.ORDER_TYPE_SELL)),
    ],
)
def test_calc_margin_request_accepts_order_type_inputs(
    action: object,
    expected: int,
) -> None:
    """Calc margin requests accept official names, aliases, integers, and strings."""
    request = CalcMarginRequest.model_validate({
        "action": action,
        "symbol": "EURUSD",
        "volume": 0.1,
        "price": 1.085,
    })

    assert request.action == expected


@pytest.mark.parametrize(
    "action",
    [True, 1.0, None, [], 99, "BOGUS"],
)
def test_calc_margin_request_rejects_invalid_order_type_values(
    action: object,
) -> None:
    """Calc margin requests reject invalid ORDER_TYPE inputs."""
    with pytest.raises(ValidationError):
        CalcMarginRequest.model_validate({
            "action": action,
            "symbol": "EURUSD",
            "volume": 0.1,
            "price": 1.085,
        })


def test_history_total_request_rejects_invalid_date_range() -> None:
    """History total request rejects date ranges where start >= end."""
    with pytest.raises(ValueError, match="date_from must be before date_to"):
        HistoryTotalRequest(
            date_from=datetime(2024, 1, 2, tzinfo=UTC),
            date_to=datetime(2024, 1, 1, tzinfo=UTC),
        )


def test_history_total_request_rejects_equal_dates() -> None:
    """History total request rejects equal start and end timestamps."""
    timestamp = datetime(2024, 1, 1, tzinfo=UTC)

    with pytest.raises(ValueError, match="date_from must be before date_to"):
        HistoryTotalRequest(date_from=timestamp, date_to=timestamp)


def test_trade_request_accepts_supported_optional_fields() -> None:
    """Trade requests should accept explicitly whitelisted optional MT5 fields."""
    request = TradeRequest.model_validate({
        "action": 1,
        "symbol": "EURUSD",
        "volume": 0.1,
        "type": "ORDER_TYPE_BUY",
        "price": 1.085,
        "deviation": 10,
        "type_filling": 1,
        "type_time": 0,
        "position": 123456,
        "comment": "validation-check",
    })

    assert request.deviation == 10
    assert request.type_filling == 1
    assert request.type_time == 0
    assert request.position == 123456
    assert request.comment == "validation-check"


def test_trade_request_rejects_unknown_field() -> None:
    """Trade requests should reject unknown extra fields."""
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        TradeRequest.model_validate({
            "action": 1,
            "symbol": "EURUSD",
            "volume": 0.1,
            "type": 0,
            "price": 1.085,
            "unsupported": True,
        })


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        (
            {
                "action": -1,
                "symbol": "EURUSD",
                "volume": 0.1,
                "type": 0,
                "price": 1.085,
            },
            "greater than or equal to 0",
        ),
        (
            {
                "action": 1,
                "symbol": "",
                "volume": 0.1,
                "type": 0,
                "price": 1.085,
            },
            "at least 1 character",
        ),
        (
            {
                "action": 1,
                "symbol": "EURUSD",
                "volume": 0,
                "type": 0,
                "price": 1.085,
            },
            "greater than 0",
        ),
    ],
)
def test_trade_request_rejects_invalid_core_fields(
    payload: dict[str, object],
    match: str,
) -> None:
    """Trade requests should validate core field constraints."""
    with pytest.raises(ValidationError, match=match):
        TradeRequest.model_validate(payload)


def test_trade_request_rejects_unsupported_order_type() -> None:
    """Trade requests reject unsupported ORDER_TYPE values from pdmt5."""
    with pytest.raises(ValidationError):
        TradeRequest.model_validate({
            "action": 1,
            "symbol": "EURUSD",
            "volume": 0.1,
            "type": 99,
            "price": 1.085,
        })


@pytest.mark.parametrize(
    "payload",
    [
        {"action": 1, "symbol": "EURUSD", "volume": 0.1, "type": 0},
        {"action": 5, "symbol": "EURUSD", "volume": 0.1, "type": 2, "price": 1.05},
        {"action": 6, "symbol": "EURUSD", "sl": 1.0, "tp": 0.0},
        {"action": 6, "position": 1234, "sl": 0.0, "tp": 0.0},
        {
            "action": 7,
            "order": 1234,
            "price": 1.05,
            "sl": 1.0,
            "tp": 1.2,
            "type_time": 0,
        },
        {
            "action": 7,
            "order": 1234,
            "price": 1.05,
            "sl": 1.0,
            "tp": 1.2,
            "type_time": 2,
            "expiration": "2024-01-02T00:00:00Z",
        },
        {"action": 8, "order": 1234},
        {"action": 10, "position": 1234, "position_by": 5678},
    ],
)
def test_trade_request_supports_all_trade_actions(
    payload: dict[str, object],
) -> None:
    """Trade requests support MT5 action-specific fields, including zero-valued SL."""
    request = TradeRequest.model_validate(payload)
    assert request.action == payload["action"]


@pytest.mark.parametrize(
    "payload",
    [
        {"action": 0},
        {"action": 1, "symbol": "EURUSD", "volume": 0.1},
        {"action": 5, "symbol": "EURUSD", "volume": 0.1, "type": 2},
        {"action": 6, "sl": 1.0, "tp": 1.2},
        {"action": 6, "position": 1234},
        {"action": 6, "position": 1234, "sl": 1.0},
        {"action": 6, "position": 1234, "tp": 1.2},
        {"action": 7, "order": 1234},
        {"action": 7, "order": 1234, "price": 1.05},
        {"action": 7, "order": 1234, "price": 1.05, "sl": 1.0, "tp": 1.2},
        {
            "action": 7,
            "order": 1234,
            "price": 1.05,
            "sl": 1.0,
            "tp": 1.2,
            "type_time": 3,
        },
        {"action": 8, "order": 0},
        {"action": 10, "position": 1234},
    ],
)
def test_trade_request_rejects_missing_action_fields(
    payload: dict[str, object],
) -> None:
    """Reject unsupported actions and incomplete action-specific requests."""
    with pytest.raises(ValidationError):
        TradeRequest.model_validate(payload)


def test_trade_request_serializes_expiration_as_utc_epoch() -> None:
    """Timed pending orders need MT5 Unix timestamps, not Python datetime."""
    request = TradeRequest.model_validate({
        "action": 5,
        "symbol": "EURUSD",
        "volume": 0.1,
        "type": 2,
        "price": 1.05,
        "expiration": "2024-01-01T09:00:00+09:00",
    })
    payload = request.to_mt5_dict()
    assert payload["expiration"] == 1704067200
    assert payload["action"] == 5


def test_trade_request_rejects_naive_expiration() -> None:
    """Ambiguous naive datetimes are rejected instead of being localized."""
    with pytest.raises(ValidationError, match="expiration must include a UTC offset"):
        TradeRequest.model_validate({
            "action": 5,
            "symbol": "EURUSD",
            "volume": 0.1,
            "type": 2,
            "price": 1.05,
            "expiration": "2024-01-01T09:00:00",
        })


@pytest.mark.parametrize("model", [HistoryOrdersRequest, HistoryTotalRequest])
def test_history_requests_reject_mixed_naive_and_aware_dates(
    model: type[HistoryOrdersRequest | HistoryTotalRequest],
) -> None:
    """Mixed naive/aware ranges are a validation error, not a TypeError."""
    with pytest.raises(ValidationError, match="both include or both omit"):
        model(
            date_from=datetime(2024, 1, 1, tzinfo=UTC),
            date_to=datetime(2024, 1, 2),  # ruff: ignore[call-datetime-without-tzinfo]
        )


@pytest.mark.parametrize(
    "payload",
    [
        {"action": 6, "position": 123, "sl": False, "tp": True},
        {"action": True, "symbol": "EURUSD", "type": 0, "volume": 1},
        {"action": 8, "order": True},
        {"action": 1, "symbol": "EURUSD", "type": 0, "volume": True},
        {"action": 1, "symbol": "EURUSD", "type": 0, "volume": float("inf")},
        {"action": 1, "symbol": "EURUSD", "type": 0, "volume": float("nan")},
        {"action": 6, "position": 123, "sl": float("inf"), "tp": 0},
    ],
)
def test_trade_request_rejects_boolean_and_non_finite_numbers(
    payload: dict[str, object],
) -> None:
    """Booleans and non-finite values are not coerced into order fields."""
    with pytest.raises(ValidationError):
        TradeRequest.model_validate(payload)


def test_trade_request_keeps_explicit_zero_levels() -> None:
    """Numeric zero still clears SL/TP levels."""
    request = TradeRequest.model_validate({
        "action": 6,
        "position": 123,
        "sl": 0,
        "tp": 0.0,
    })
    assert request.to_mt5_dict() == {"action": 6, "position": 123, "sl": 0.0, "tp": 0.0}


def test_order_send_request_rejects_unknown_and_boolean_fields() -> None:
    """Typos cannot drop the server check and logins must be real integers."""
    with pytest.raises(ValidationError, match="expected_sever"):
        OrderSendRequest.model_validate({
            "expected_login": 42,
            "expected_sever": "B",
            "request": {"action": 8, "order": 23},
        })
    with pytest.raises(ValidationError, match="expected_login"):
        OrderSendRequest.model_validate({
            "expected_login": True,
            "request": {"action": 8, "order": 23},
        })
    request = OrderSendRequest.model_validate({
        "expected_login": 42,
        "request": {"action": 8, "order": 23},
    })
    assert request.expected_server is None
