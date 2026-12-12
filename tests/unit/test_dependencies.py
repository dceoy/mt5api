"""Tests for API dependency utilities."""

from __future__ import annotations

import asyncio
import threading
from operator import add
from typing import TYPE_CHECKING, Annotated, Any

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from mt5api import dependencies
from mt5api.models import ResponseFormat

if TYPE_CHECKING:
    from pytest_mock import MockerFixture


def _request(app: FastAPI) -> Request:
    """Build a minimal request bound to ``app``.

    Returns:
        Starlette request suitable for dependency tests.
    """
    scope: dict[str, Any] = {
        "type": "http",
        "app": app,
        "method": "GET",
        "path": "/health",
        "headers": [(b"user-agent", b"pytest")],
        "client": ("127.0.0.1", 1234),
        "scheme": "http",
        "server": ("testserver", 80),
        "root_path": "",
        "query_string": b"",
    }
    return Request(scope)


def test_get_request_info_extracts_request_data() -> None:
    """Test request info extraction."""
    info = dependencies.get_request_info(_request(FastAPI()))
    assert info == {
        "method": "GET",
        "url": "http://testserver/health",
        "client": "127.0.0.1",
        "user_agent": "pytest",
    }


def test_runtime_state_is_application_scoped() -> None:
    """Runtime state and reconnect lock are owned by one application."""
    app = FastAPI()
    request = _request(app)
    state = dependencies.get_mt5_runtime_state(request)
    assert dependencies.get_mt5_runtime_state(request) is state
    assert dependencies.get_mt5_client_lock(request) is state.client_lock


def test_initialize_runtime_state_accepts_explicit_limit() -> None:
    """Explicit subscription limits are retained in application state."""
    state = dependencies.initialize_mt5_runtime_state(
        FastAPI(), max_market_book_subscriptions=7
    )
    assert state.max_market_book_subscriptions == 7


def test_get_mt5_client_initializes_and_reuses_state_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT5 client initialization is lazy and cached per application."""

    class DummyClient:
        def __init__(self, config: object) -> None:
            self.config = config
            self.initialized = False

        def initialize_and_login_mt5(self) -> None:
            self.initialized = True

        def shutdown(self) -> None:
            self.initialized = False

    monkeypatch.setattr(dependencies, "Mt5DataClient", DummyClient)
    request = _request(FastAPI())
    client = asyncio.run(dependencies.get_mt5_client(request))
    assert isinstance(client, DummyClient)
    assert client.initialized is True
    assert asyncio.run(dependencies.get_mt5_client(request)) is client


def test_get_mt5_client_raises_runtime_error_on_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Failed lazy initialization leaves no cached client."""

    class FailingClient:
        def __init__(self, config: object) -> None:
            self.config = config

        def initialize_and_login_mt5(self) -> None:
            error_message = "boom"
            raise ValueError(error_message)

    monkeypatch.setattr(dependencies, "Mt5DataClient", FailingClient)
    request = _request(FastAPI())
    with pytest.raises(RuntimeError, match="Failed to initialize MT5 client"):
        asyncio.run(dependencies.get_mt5_client(request))
    assert dependencies.get_mt5_runtime_state(request).client is None


def test_named_terminal_switching(
    monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture
) -> None:
    """Headers switch once, clean subscriptions, and reject unknown names."""
    monkeypatch.setenv(
        "MT5API_MT5_TERMINALS", "index=index.exe,commodity=commodity.exe"
    )

    class DummyClient:
        def __init__(self, config: dependencies.Mt5Config) -> None:
            self.config = config

        def initialize_and_login_mt5(self) -> None:
            pass

    monkeypatch.setattr(dependencies, "Mt5DataClient", DummyClient)
    app = FastAPI()

    @app.get("/")
    async def endpoint(
        client: Annotated[
            dependencies.Mt5DataClient, Depends(dependencies.get_mt5_client)
        ],
    ) -> dict[str, str | None]:
        return {"path": client.config.path}

    state = dependencies.initialize_mt5_runtime_state(app)
    cleanup = mocker.Mock()
    state.market_book_cleanup_client = cleanup
    state.market_book_subscriptions.add("EURUSD")
    with TestClient(app) as client:
        assert client.get("/", headers={"X-MT5-Terminal": "commodity"}).json() == {
            "path": "commodity.exe"
        }
        first = state.client
        assert state.active_terminal_name == "commodity"
        assert state.active_terminal_path == "commodity.exe"
        cleanup.market_book_release.assert_called_once_with(symbol="EURUSD")
        assert not state.market_book_subscriptions
        assert (
            client.get("/", headers={"X-MT5-Terminal": "commodity"}).status_code == 200
        )
        assert state.client is first
        assert client.get("/").json() == {"path": "commodity.exe"}
        assert client.get("/", headers={"X-MT5-Terminal": "unknown"}).status_code == 400
        assert state.client is first
        assert client.get("/", headers={"X-MT5-Terminal": "index"}).json() == {
            "path": "index.exe"
        }
        assert state.active_terminal_name == "index"


def test_named_terminal_failed_switch_preserves_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed replacement does not change the active terminal."""
    monkeypatch.setenv("MT5API_MT5_TERMINALS", "index=index.exe")
    request = _request(FastAPI())
    state = dependencies.get_mt5_runtime_state(request)
    old = object()
    state.client = old  # type: ignore[assignment]

    class FailingClient:
        def __init__(self, config: object) -> None:
            pass

        def initialize_and_login_mt5(self) -> None:
            message = "failed"
            raise ValueError(message)

    monkeypatch.setattr(dependencies, "Mt5DataClient", FailingClient)
    with pytest.raises(RuntimeError):
        asyncio.run(dependencies.get_mt5_client(request, "index"))
    assert state.client is old
    assert state.active_terminal_name is None


@pytest.mark.parametrize("succeeds", [True, False])
def test_named_terminal_cancelled_switch(
    monkeypatch: pytest.MonkeyPatch, succeeds: bool
) -> None:
    """Cancellation keeps tracking consistent with native initialization."""
    monkeypatch.setenv("MT5API_MT5_TERMINALS", "index=index.exe")
    request = _request(FastAPI())
    state = dependencies.get_mt5_runtime_state(request)
    started = threading.Event()
    release = threading.Event()

    class SlowClient:
        def __init__(self, config: object) -> None:
            pass

        def initialize_and_login_mt5(self) -> None:
            started.set()
            release.wait(timeout=5)
            if not succeeds:
                message = "failed"
                raise ValueError(message)

    monkeypatch.setattr(dependencies, "Mt5DataClient", SlowClient)

    async def scenario() -> None:
        task = asyncio.create_task(dependencies.get_mt5_client(request, "index"))
        await asyncio.to_thread(started.wait, 5)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert state.active_terminal_name == ("index" if succeeds else None)
    assert state.active_terminal_path == ("index.exe" if succeeds else None)


def test_existing_client_without_header_skips_lock() -> None:
    """An existing client remains available while the replacement lock is held."""
    request = _request(FastAPI())
    state = dependencies.get_mt5_runtime_state(request)
    client = object()
    state.client = client  # type: ignore[assignment]

    async def scenario() -> None:
        async with state.client_lock:
            assert (
                await asyncio.wait_for(dependencies.get_mt5_client(request), 0.5)
                is client
            )

    asyncio.run(scenario())


@pytest.mark.parametrize("fail", [False, True])
def test_switch_releases_on_outgoing_terminal(
    monkeypatch: pytest.MonkeyPatch, fail: bool
) -> None:
    """Release targets the outgoing native connection even if switch fails."""
    monkeypatch.setenv("MT5API_MT5_TERMINALS", "new=new.exe")
    request = _request(FastAPI())
    state = dependencies.get_mt5_runtime_state(request)
    active = ["old.exe"]
    releases: list[str] = []

    class Client:
        def __init__(self, config: dependencies.Mt5Config) -> None:
            self.config = config

        def initialize_and_login_mt5(self) -> None:
            if fail:
                message = "failed"
                raise ValueError(message)
            active[0] = self.config.path or ""

        def market_book_release(self, *, symbol: str) -> None:
            releases.append(f"{active[0]}:{symbol}")

    monkeypatch.setattr(dependencies, "Mt5DataClient", Client)
    old = Client(dependencies.Mt5Config(path="old.exe"))
    state.client = old  # type: ignore[assignment]
    state.market_book_cleanup_client = old  # type: ignore[assignment]
    state.market_book_subscriptions.add("EURUSD")
    if fail:
        with pytest.raises(RuntimeError):
            asyncio.run(dependencies.get_mt5_client(request, "new"))
        assert state.client is old
    else:
        asyncio.run(dependencies.get_mt5_client(request, "new"))
        assert active[0] == "new.exe"
    assert releases == ["old.exe:EURUSD"]
    assert not state.market_book_subscriptions


def test_cancelled_switch_drains_outgoing_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repeated cancellation waits for outgoing cleanup and skips replacement."""
    monkeypatch.setenv("MT5API_MT5_TERMINALS", "new=new.exe")
    request = _request(FastAPI())
    state = dependencies.get_mt5_runtime_state(request)
    started, release = threading.Event(), threading.Event()
    releases: list[str] = []

    class OldClient:
        def market_book_release(self, *, symbol: str) -> None:
            started.set()
            release.wait(timeout=5)
            releases.append(symbol)

    old = OldClient()
    state.client = old  # type: ignore[assignment]
    state.market_book_cleanup_client = old  # type: ignore[assignment]
    state.market_book_subscriptions.add("EURUSD")
    state.active_terminal_name = "old"
    state.active_terminal_path = "old.exe"

    async def scenario() -> None:
        task = asyncio.create_task(dependencies.get_mt5_client(request, "new"))
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0.02)
        task.cancel()
        await asyncio.sleep(0.02)
        assert state.client_lock.locked()
        assert not task.done()
        assert state.market_book_subscriptions == {"EURUSD"}
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not state.client_lock.locked()
        assert not state.market_book_subscriptions
        assert state.market_book_cleanup_client is None
        assert state.client is old
        assert state.active_terminal_name == "old"
        assert state.active_terminal_path == "old.exe"

    asyncio.run(scenario())
    assert releases == ["EURUSD"]


def test_repeated_cancellation_keeps_switch_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repeated cancellation cannot unlock while native initialization runs."""
    monkeypatch.setenv("MT5API_MT5_TERMINALS", "index=index.exe")
    request = _request(FastAPI())
    state = dependencies.get_mt5_runtime_state(request)
    started, release = threading.Event(), threading.Event()

    class SlowClient:
        def __init__(self, config: object) -> None:
            self.config = config

        def initialize_and_login_mt5(self) -> None:
            started.set()
            release.wait(timeout=5)

    monkeypatch.setattr(dependencies, "Mt5DataClient", SlowClient)

    async def scenario() -> None:
        task = asyncio.create_task(dependencies.get_mt5_client(request, "index"))
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0.02)
        task.cancel()
        await asyncio.sleep(0.02)
        assert state.client_lock.locked()
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert isinstance(state.client, SlowClient)
        assert state.active_terminal_name == "index"
        assert state.active_terminal_path == "index.exe"
        assert not state.client_lock.locked()

    asyncio.run(scenario())


def test_shutdown_mt5_client_clears_state() -> None:
    """Shutdown clears and closes the application client."""

    class DummyClient:
        shutdown_called = False

        def shutdown(self) -> None:
            self.shutdown_called = True

    dummy = DummyClient()
    state = dependencies.Mt5RuntimeState(client=dummy)  # type: ignore[arg-type]
    dependencies.shutdown_mt5_client(state)
    assert state.client is None
    assert dummy.shutdown_called is True
    dependencies.shutdown_mt5_client(state)


def test_replace_mt5_client_preserves_old_client_on_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reconnect swaps only after successful initialization."""

    class DummyClient:
        def __init__(self, config: object) -> None:
            self.config = config

        def initialize_and_login_mt5(self) -> None:
            return None

    old_client = object()
    state = dependencies.Mt5RuntimeState(client=old_client)  # type: ignore[arg-type]
    monkeypatch.setattr(dependencies, "Mt5DataClient", DummyClient)
    config = object()
    new_client = asyncio.run(
        dependencies.replace_mt5_client(state, config)  # type: ignore[arg-type]
    )
    assert state.client is new_client
    assert new_client.config is config

    class FailingClient(DummyClient):
        def initialize_and_login_mt5(self) -> None:
            error_message = "secret upstream error"
            raise ValueError(error_message)

    state.client = old_client  # type: ignore[assignment]
    monkeypatch.setattr(dependencies, "Mt5DataClient", FailingClient)
    with pytest.raises(RuntimeError, match=r"^Failed to initialize MT5 client$"):
        asyncio.run(
            dependencies.replace_mt5_client(state, config)  # type: ignore[arg-type]
        )
    assert state.client is old_client


def test_replace_mt5_client_cancellation_waits_and_installs_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cancelled reconnect finishes natively and leaves the state consistent."""
    started = threading.Event()
    release = threading.Event()

    class SlowClient:
        def __init__(self, config: object) -> None:
            self.config = config

        def initialize_and_login_mt5(self) -> None:
            started.set()
            release.wait(timeout=5)

    old_client = object()
    state = dependencies.Mt5RuntimeState(client=old_client)  # type: ignore[arg-type]
    monkeypatch.setattr(dependencies, "Mt5DataClient", SlowClient)

    async def scenario() -> tuple[bool, bool]:
        async def login() -> None:
            async with state.client_lock:
                await dependencies.replace_mt5_client(state, object())  # type: ignore[arg-type]

        task = asyncio.ensure_future(login())
        await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0.05)
        locked_while_running = state.client_lock.locked()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        return locked_while_running, state.client_lock.locked()

    assert asyncio.run(scenario()) == (True, False)
    assert isinstance(state.client, SlowClient)


def test_replace_mt5_client_cancellation_keeps_client_when_init_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cancelled reconnect that fails natively keeps the previous client."""
    started = threading.Event()
    release = threading.Event()

    class FailingSlowClient:
        def __init__(self, config: object) -> None:
            self.config = config

        def initialize_and_login_mt5(self) -> None:
            started.set()
            release.wait(timeout=5)
            error_message = "boom"
            raise ValueError(error_message)

    old_client = object()
    state = dependencies.Mt5RuntimeState(client=old_client)  # type: ignore[arg-type]
    monkeypatch.setattr(dependencies, "Mt5DataClient", FailingSlowClient)

    async def scenario() -> None:
        task = asyncio.ensure_future(
            dependencies.replace_mt5_client(state, object())  # type: ignore[arg-type]
        )
        await asyncio.to_thread(started.wait, 5)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert state.client is old_client


@pytest.mark.parametrize("path", [None, "", r"C:\Program Files\MT5\terminal64.exe"])
def test_ensure_mt5_client_uses_configured_path(
    monkeypatch: pytest.MonkeyPatch, path: str | None
) -> None:
    """Lazy initialization passes the configured terminal path to the client."""
    if path is None:
        monkeypatch.delenv("MT5API_MT5_PATH", raising=False)
    else:
        monkeypatch.setenv("MT5API_MT5_PATH", path)

    class DummyClient:
        def __init__(self, config: dependencies.Mt5Config) -> None:
            self.config = config

        def initialize_and_login_mt5(self) -> None:
            pass

    monkeypatch.setattr(dependencies, "Mt5DataClient", DummyClient)
    state = dependencies.Mt5RuntimeState()
    client = asyncio.run(dependencies.ensure_mt5_client(state))
    assert client.config.path == (path or None)
    assert asyncio.run(dependencies.ensure_mt5_client(state)) is client


def test_ensure_mt5_client_reports_initialization_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lazy initialization failures are wrapped and leave no client installed."""

    class FailingClient:
        def __init__(self, config: object) -> None:
            self.config = config

        def initialize_and_login_mt5(self) -> None:
            error_message = "boom"
            raise ValueError(error_message)

    state = dependencies.Mt5RuntimeState()
    monkeypatch.setattr(dependencies, "Mt5DataClient", FailingClient)
    with pytest.raises(RuntimeError, match="Failed to initialize MT5 client"):
        asyncio.run(dependencies.ensure_mt5_client(state))
    assert state.client is None


def test_release_market_book_subscriptions_cleans_all_state(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Subscription cleanup continues after failures and clears ownership."""

    class CleanupClient:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def market_book_release(self, *, symbol: str) -> None:
            self.calls.append(symbol)
            if symbol == "EURUSD":
                error_message = "boom"
                raise RuntimeError(error_message)

    cleanup = CleanupClient()
    state = dependencies.Mt5RuntimeState(
        market_book_subscriptions={"EURUSD", "GBPUSD"},
        market_book_cleanup_client=cleanup,  # type: ignore[arg-type]
    )
    with caplog.at_level("ERROR"):
        asyncio.run(dependencies.release_market_book_subscriptions(state))
    assert set(cleanup.calls) == {"EURUSD", "GBPUSD"}
    assert state.market_book_subscriptions == set()
    assert state.market_book_cleanup_client is None


def test_release_market_book_subscriptions_handles_missing_or_empty_client() -> None:
    """Missing cleanup ownership is cleared deterministically."""
    state = dependencies.Mt5RuntimeState(market_book_subscriptions={"EURUSD"})
    asyncio.run(dependencies.release_market_book_subscriptions(state))
    assert state.market_book_subscriptions == set()

    state.market_book_cleanup_client = object()  # type: ignore[assignment]
    asyncio.run(dependencies.release_market_book_subscriptions(state))
    assert state.market_book_cleanup_client is None


def test_run_in_threadpool_returns_result() -> None:
    """Threadpool helper forwards positional and keyword arguments."""
    result = asyncio.run(dependencies.run_in_threadpool(add, 2, 3))
    assert result == 5


def test_get_response_format_from_query_parameter() -> None:
    """Query format takes priority during response negotiation."""
    result = dependencies.get_response_format(
        accept="application/json",
        format_param=ResponseFormat.PARQUET,
    )

    assert result == ResponseFormat.PARQUET


def test_get_response_format_from_accept_header() -> None:
    """Parquet Accept headers select Parquet responses."""
    result = dependencies.get_response_format(
        accept="application/parquet",
        format_param=None,
    )

    assert result == ResponseFormat.PARQUET


def test_get_response_format_defaults_to_json() -> None:
    """Response negotiation defaults to JSON without a format hint."""
    result = dependencies.get_response_format(accept=None, format_param=None)

    assert result == ResponseFormat.JSON


def test_get_response_format_from_accept_header_json() -> None:
    """JSON Accept headers select JSON responses."""
    result = dependencies.get_response_format(
        accept="application/json",
        format_param=None,
    )

    assert result == ResponseFormat.JSON


def test_get_response_format_from_unrecognized_accept_header() -> None:
    """Unrecognized Accept headers fall back to JSON."""
    result = dependencies.get_response_format(accept="text/plain", format_param=None)

    assert result == ResponseFormat.JSON


def test_get_response_format_handles_complex_accept_header() -> None:
    """Response negotiation finds Parquet in a weighted Accept header."""
    result = dependencies.get_response_format(
        accept="text/html, application/parquet;q=0.9, */*;q=0.8",
        format_param=None,
    )

    assert result == ResponseFormat.PARQUET


@pytest.mark.parametrize(
    ("accept", "expected"),
    [
        ("application/json, application/parquet;q=0", ResponseFormat.JSON),
        ("application/json;q=1, application/parquet;q=0.1", ResponseFormat.JSON),
        ("application/json, application/parquet", ResponseFormat.PARQUET),
        ("application/parquet;q=0.5, application/*;q=0.4", ResponseFormat.PARQUET),
        ("APPLICATION/PARQUET; Q=0.5, */*;q=0.6", ResponseFormat.JSON),
        ("*/*", ResponseFormat.JSON),
        ("application/parquet;q=abc, application/json;q=0.5", ResponseFormat.JSON),
        ("application/parquet;q=2", ResponseFormat.JSON),
        ("application, /parquet, application/parquet;level=1", ResponseFormat.PARQUET),
        ("application/json;q=0, application/parquet;q=0", ResponseFormat.JSON),
    ],
)
def test_get_response_format_honors_accept_quality(
    accept: str,
    expected: ResponseFormat,
) -> None:
    """Accept negotiation ranks formats by quality and excludes q=0."""
    assert (
        dependencies.get_response_format(accept=accept, format_param=None) == expected
    )


def test_release_market_book_subscriptions_clears_runtime_state(
    mocker: MockerFixture,
) -> None:
    """Shutdown cleanup releases tracked subscriptions and ownership."""
    cleanup_client = mocker.Mock()
    state = dependencies.Mt5RuntimeState(
        market_book_subscriptions={"GBPUSD", "EURUSD"},
        market_book_cleanup_client=cleanup_client,
    )
    asyncio.run(dependencies.release_market_book_subscriptions(state))
    cleanup_client.market_book_release.assert_any_call(symbol="EURUSD")
    cleanup_client.market_book_release.assert_any_call(symbol="GBPUSD")
    assert cleanup_client.market_book_release.call_count == 2
    assert state.market_book_subscriptions == set()
    assert state.market_book_cleanup_client is None


def test_release_market_book_subscriptions_handles_missing_client() -> None:
    """Cleanup clears tracking when no release client is available."""
    state = dependencies.Mt5RuntimeState(market_book_subscriptions={"EURUSD"})
    asyncio.run(dependencies.release_market_book_subscriptions(state))
    assert state.market_book_subscriptions == set()
    assert state.market_book_cleanup_client is None


def test_release_market_book_subscriptions_skips_empty_state(
    mocker: MockerFixture,
) -> None:
    """Cleanup does not call a client when no subscriptions are active."""
    cleanup_client = mocker.Mock()
    state = dependencies.Mt5RuntimeState(market_book_cleanup_client=cleanup_client)
    asyncio.run(dependencies.release_market_book_subscriptions(state))
    cleanup_client.market_book_release.assert_not_called()
    assert state.market_book_cleanup_client is None


def test_release_market_book_subscriptions_continues_after_failure(
    caplog: pytest.LogCaptureFixture,
    mocker: MockerFixture,
) -> None:
    """Cleanup continues after a release failure."""
    cleanup_client = mocker.Mock()
    cleanup_client.market_book_release.side_effect = [RuntimeError("boom"), None]
    state = dependencies.Mt5RuntimeState(
        market_book_subscriptions={"GBPUSD", "EURUSD"},
        market_book_cleanup_client=cleanup_client,
    )
    with caplog.at_level("ERROR"):
        asyncio.run(dependencies.release_market_book_subscriptions(state))
    assert cleanup_client.market_book_release.call_count == 2
    assert "Failed to release market book for" in caplog.text
    assert state.market_book_subscriptions == set()
    assert state.market_book_cleanup_client is None


def test_replace_mt5_client_installs_only_after_success(
    mocker: MockerFixture,
) -> None:
    """Replacement preserves the old client on failure and swaps on success."""

    class DummyClient:
        def __init__(self, config: object) -> None:
            self.config = config

        def initialize_and_login_mt5(self) -> None:
            return None

    old_client = mocker.Mock(name="old_client")
    state = dependencies.Mt5RuntimeState(client=old_client)
    mocker.patch.object(dependencies, "Mt5DataClient", DummyClient)
    config = mocker.Mock(name="config")
    new_client = asyncio.run(dependencies.replace_mt5_client(state, config))
    assert state.client is new_client
    assert new_client.config is config
    old_client.shutdown.assert_not_called()

    class FailingClient(DummyClient):
        def initialize_and_login_mt5(self) -> None:
            error_message = "refused"
            raise ValueError(error_message)

    state.client = old_client
    mocker.patch.object(dependencies, "Mt5DataClient", FailingClient)
    with pytest.raises(RuntimeError, match=r"^Failed to initialize MT5 client$"):
        asyncio.run(dependencies.replace_mt5_client(state, config))
    assert state.client is old_client


def test_get_mt5_client_waits_for_client_lock_before_initializing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cold lazy initialization cannot overlap an account change in progress."""
    started = threading.Event()

    class DummyClient:
        def __init__(self, config: object) -> None:
            self.config = config

        def initialize_and_login_mt5(self) -> None:
            started.set()

    monkeypatch.setattr(dependencies, "Mt5DataClient", DummyClient)
    request = _request(FastAPI())
    state = dependencies.get_mt5_runtime_state(request)

    async def scenario() -> None:
        async with state.client_lock:
            pending = asyncio.ensure_future(dependencies.get_mt5_client(request))
            await asyncio.sleep(0.05)
            assert not started.is_set()
            assert state.client is None
        client = await pending
        assert started.is_set()
        assert state.client is client

    asyncio.run(scenario())
