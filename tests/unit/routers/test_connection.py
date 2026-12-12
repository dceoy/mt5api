"""Focused tests for the MT5 connection management endpoint."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mt5api import dependencies
from mt5api.constants import API_KEY_HEADER_NAME, MT5_RUNTIME_STATE_KEY
from mt5api.main import app
from mt5api.models import LoginRequest
from mt5api.routers.connection import post_connection_login

if TYPE_CHECKING:
    from collections.abc import Generator

    import httpx2
    from fastapi import Request
    from pytest_mock import MockerFixture


def _runtime_state() -> dependencies.Mt5RuntimeState:
    """Return the lifespan-owned application runtime state.

    Returns:
        Current application-scoped MT5 runtime state.
    """
    return cast(
        "dependencies.Mt5RuntimeState",
        getattr(app.state, MT5_RUNTIME_STATE_KEY),
    )


@pytest.fixture
def connection_client(
    mocker: MockerFixture,
) -> Generator[tuple[TestClient, dict[str, Any]], None, None]:
    """Create a test client with patched reconnect initialization.

    Yields:
        Test client and a recorder containing replacement configs.
    """
    recorder: dict[str, Any] = {"configs": []}
    new_client = mocker.Mock(name="new_mt5_client")
    recorder["new_client"] = new_client

    def fake_replace(
        state: dependencies.Mt5RuntimeState,
        config: object,
    ) -> object:
        recorder["configs"].append(config)
        state.client = new_client
        return new_client

    mocker.patch(
        "mt5api.routers.connection.replace_mt5_client",
        side_effect=fake_replace,
    )
    app.dependency_overrides.clear()
    with TestClient(app, base_url="http://localhost") as test_client:
        yield test_client, recorder
    app.dependency_overrides.clear()


def _login(
    test_client: TestClient,
    *,
    login: int = 12345,
    password: str | None = None,
    server: str = "MetaQuotes-Demo",
    timeout: int | None = None,
    terminal: str | None = None,
) -> httpx2.Response:
    """Submit a valid authenticated login request.

    Returns:
        HTTP response from the login endpoint.
    """
    request_password = "s3cret" if password is None else password
    request_body: dict[str, object] = {
        "login": login,
        "password": request_password,
        "server": server,
    }
    if timeout is not None:
        request_body["timeout"] = timeout
    headers = {API_KEY_HEADER_NAME: "test-api-key-12345"}
    if terminal is not None:
        headers["X-MT5-Terminal"] = terminal
    return test_client.post(
        "/connection/login",
        json=request_body,
        headers=headers,
    )


def test_post_connection_login_reconnects(
    connection_client: tuple[TestClient, dict[str, Any]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """POST /connection/login installs the replacement and returns metadata."""
    test_client, recorder = connection_client
    with caplog.at_level("INFO"):
        response = _login(test_client, timeout=60000)
    assert response.status_code == 200
    assert response.json() == {
        "login": 12345,
        "server": "MetaQuotes-Demo",
        "timeout": 60000,
        "connected": True,
    }
    config = recorder["configs"][0]
    assert config.login == 12345
    assert config.server == "MetaQuotes-Demo"
    assert config.password.get_secret_value() == "s3cret"
    assert _runtime_state().client is recorder["new_client"]
    assert all("s3cret" not in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize("path", [None, "", r"C:\Program Files\MT5\terminal64.exe"])
def test_post_connection_login_preserves_configured_path(
    connection_client: tuple[TestClient, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    path: str | None,
) -> None:
    """Reconnect uses the instance's configured terminal path."""
    if path is None:
        monkeypatch.delenv("MT5API_MT5_PATH", raising=False)
    else:
        monkeypatch.setenv("MT5API_MT5_PATH", path)
    test_client, recorder = connection_client
    assert _login(test_client).status_code == 200
    assert recorder["configs"][0].path == (path or None)


def test_post_connection_login_preserves_active_terminal_path(
    connection_client: tuple[TestClient, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A named active terminal takes precedence over the default path."""
    monkeypatch.setenv("MT5API_MT5_PATH", "default.exe")
    state = _runtime_state()
    state.active_terminal_name = "commodity"
    state.active_terminal_path = "commodity.exe"
    test_client, recorder = connection_client
    assert _login(test_client).status_code == 200
    assert recorder["configs"][0].path == "commodity.exe"


@pytest.mark.parametrize(
    ("terminal", "expected_status"),
    [(None, 200), ("commodity", 200), ("index", 400), ("unknown", 400)],
)
def test_post_connection_login_terminal_header(
    connection_client: tuple[TestClient, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    terminal: str | None,
    expected_status: int,
) -> None:
    """Login only accepts absent or explicitly active terminal selectors."""
    monkeypatch.setenv(
        "MT5API_MT5_TERMINALS", "index=index.exe,commodity=commodity.exe"
    )
    state = _runtime_state()
    state.active_terminal_name = "commodity"
    state.active_terminal_path = "commodity.exe"
    old_client = state.client
    test_client, recorder = connection_client
    response = _login(test_client, terminal=terminal)
    assert response.status_code == expected_status
    if expected_status == 200:
        assert recorder["configs"][0].path == "commodity.exe"
    else:
        assert recorder["configs"] == []
        assert state.client is old_client


def test_post_connection_login_releases_market_book_after_success(
    connection_client: tuple[TestClient, dict[str, Any]],
    mocker: MockerFixture,
) -> None:
    """Successful reconnect releases subscriptions through the new client.

    pdmt5 blocks calls on a displaced client, so the previous owner is not used.
    """
    test_client, recorder = connection_client
    cleanup_client = mocker.Mock(name="cleanup_client")
    new_client = recorder["new_client"]
    state = _runtime_state()
    state.market_book_subscriptions.update({"EURUSD", "GBPUSD"})
    state.market_book_cleanup_client = cleanup_client
    response = _login(test_client, login=7, password="p", server="Demo")
    assert response.status_code == 200
    new_client.market_book_release.assert_any_call(symbol="EURUSD")
    new_client.market_book_release.assert_any_call(symbol="GBPUSD")
    assert new_client.market_book_release.call_count == 2
    cleanup_client.market_book_release.assert_not_called()
    assert state.market_book_subscriptions == set()
    assert state.market_book_cleanup_client is None


def test_post_connection_login_preserves_subscriptions_on_failure(
    connection_client: tuple[TestClient, dict[str, Any]],
    mocker: MockerFixture,
) -> None:
    """Failed replacement does not clear pre-existing subscription ownership."""
    test_client, recorder = connection_client
    cleanup_client = mocker.Mock(name="cleanup_client")
    state = _runtime_state()
    state.market_book_subscriptions.add("EURUSD")
    state.market_book_cleanup_client = cleanup_client

    def fail_replace(
        runtime_state: dependencies.Mt5RuntimeState,
        config: object,
    ) -> None:
        del runtime_state
        recorder["configs"].append(config)
        error_message = "connection unavailable"
        raise RuntimeError(error_message)

    mocker.patch(
        "mt5api.routers.connection.replace_mt5_client",
        side_effect=fail_replace,
    )
    response = _login(test_client, login=7, password="p", server="Demo")
    assert response.status_code == 503
    cleanup_client.market_book_release.assert_not_called()
    assert state.market_book_subscriptions == {"EURUSD"}
    assert state.market_book_cleanup_client is cleanup_client


def test_post_connection_login_requires_api_key(
    connection_client: tuple[TestClient, dict[str, Any]],
) -> None:
    """The login endpoint rejects unauthenticated requests."""
    test_client, recorder = connection_client
    response = test_client.post(
        "/connection/login",
        json={"login": 1, "password": "p", "server": "S"},
    )
    assert response.status_code == 401
    assert recorder["configs"] == []


@pytest.mark.parametrize(
    "body",
    [
        {"password": "p", "server": "S"},
        {"login": 1, "server": "S"},
        {"login": 1, "password": "p"},
        {"login": 0, "password": "p", "server": "S"},
        {"login": 1, "password": "", "server": "S"},
        {"login": 1, "password": "p", "server": ""},
        {"login": 1, "password": "p", "server": "S", "timeout": 0},
        {"login": 1, "password": "p", "server": "S", "extra": "nope"},
    ],
)
def test_post_connection_login_validates_fields(
    connection_client: tuple[TestClient, dict[str, Any]],
    body: dict[str, Any],
) -> None:
    """The login endpoint rejects malformed payloads before reconnecting."""
    test_client, recorder = connection_client
    response = test_client.post(
        "/connection/login",
        json=body,
        headers={API_KEY_HEADER_NAME: "test-api-key-12345"},
    )
    assert response.status_code == 422
    assert recorder["configs"] == []


def test_post_connection_login_failure_does_not_leak_password(
    mocker: MockerFixture,
) -> None:
    """Upstream exceptions containing credentials are not reflected to clients."""
    password = "very-secret-pa55word-XYZ"  # ruff: ignore[hardcoded-password-string]

    class LeakyClient:
        def __init__(self, config: object) -> None:
            self.config = config

        def initialize_and_login_mt5(self) -> None:
            message = f"upstream MT5 error referencing config {self.config!r}"
            raise ValueError(message)

    mocker.patch.object(dependencies, "Mt5DataClient", LeakyClient)
    app.dependency_overrides.clear()
    with TestClient(app, base_url="http://localhost") as test_client:
        response = _login(test_client, password=password)
    assert response.status_code == 503
    assert password not in response.text
    assert "upstream MT5 error" not in response.text


def test_post_connection_login_serializes_concurrent_reconnects(
    mocker: MockerFixture,
) -> None:
    """Application-scoped lock serializes concurrent reconnect requests."""
    active_count = 0
    max_active_count = 0
    login_values: list[int] = []

    async def fake_replace(
        state: dependencies.Mt5RuntimeState,
        config: object,
    ) -> None:
        nonlocal active_count, max_active_count
        del state
        active_count += 1
        max_active_count = max(max_active_count, active_count)
        login_values.append(cast("Any", config).login)
        await asyncio.sleep(0.01)
        active_count -= 1

    mocker.patch(
        "mt5api.routers.connection.replace_mt5_client",
        side_effect=fake_replace,
    )
    app.dependency_overrides.clear()
    dependencies.initialize_mt5_runtime_state(app, max_market_book_subscriptions=100)

    async def post_login(test_client: httpx.AsyncClient, login: int) -> httpx.Response:
        return await test_client.post(
            "/connection/login",
            json={
                "login": login,
                "password": "s3cret",
                "server": "MetaQuotes-Demo",
            },
            headers={API_KEY_HEADER_NAME: "test-api-key-12345"},
        )

    async def run_requests() -> list[httpx.Response]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://localhost",
        ) as test_client:
            return list(
                await asyncio.gather(
                    post_login(test_client, 12345),
                    post_login(test_client, 23456),
                )
            )

    responses = asyncio.run(run_requests())
    assert [response.status_code for response in responses] == [200, 200]
    assert max_active_count == 1
    assert sorted(login_values) == [12345, 23456]


@pytest.mark.parametrize("init_succeeds", [True, False])
def test_cancelled_login_reconciles_subscriptions(
    mocker: MockerFixture,
    init_succeeds: bool,
) -> None:
    """Cancellation releases old subscriptions only when the new client is live."""
    test_app = FastAPI()
    state = dependencies.initialize_mt5_runtime_state(
        test_app, max_market_book_subscriptions=1
    )
    old_client = mocker.Mock(name="old_client")
    state.client = old_client
    state.market_book_subscriptions.add("EURUSD")
    state.market_book_cleanup_client = old_client
    started = threading.Event()
    release = threading.Event()
    new_client = mocker.Mock(name="new_client")

    def initialize_and_login_mt5() -> None:
        started.set()
        release.wait(timeout=5)
        if not init_succeeds:
            error_message = "refused"
            raise ValueError(error_message)

    new_client.initialize_and_login_mt5.side_effect = initialize_and_login_mt5
    mocker.patch("mt5api.dependencies.Mt5DataClient", return_value=new_client)
    login_request = LoginRequest.model_validate({
        "login": 7,
        "password": "p",
        "server": "Demo",
    })

    async def scenario() -> None:
        task = asyncio.ensure_future(
            post_connection_login(
                cast("Request", SimpleNamespace(app=test_app)), login_request
            )
        )
        await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0.05)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert not state.client_lock.locked()
    if init_succeeds:
        assert state.client is new_client
        new_client.market_book_release.assert_called_once_with(symbol="EURUSD")
        old_client.market_book_release.assert_not_called()
        assert state.market_book_subscriptions == set()
        assert state.market_book_cleanup_client is None
    else:
        assert state.client is old_client
        old_client.market_book_release.assert_not_called()
        assert state.market_book_subscriptions == {"EURUSD"}
        assert state.market_book_cleanup_client is old_client
