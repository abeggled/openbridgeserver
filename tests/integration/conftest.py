"""Integration Test Fixtures — Ebene 2

Session-scoped setup:
  1. mosquitto  — Eclipse Mosquitto in Docker (anonymous, dynamic localhost port)
  2. app        — FastAPI app with lifespan, SQLite file DB, test MQTT port
  3. client     — httpx.AsyncClient via ASGITransport
  4. auth_headers — Bearer token from the explicitly seeded test owner

Requirements (install alongside regular deps):
  pip install pytest-asyncio asgi-lifespan httpx
"""

from __future__ import annotations

import os
import socket
import subprocess
import tempfile
import time

import pytest
import pytest_asyncio
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

import obs.ringbuffer.persisted_config as _rb_config

# ---------------------------------------------------------------------------
# Mosquitto Docker fixture (sync — subprocess only)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def mosquitto_port():
    """Start eclipse-mosquitto in Docker with anonymous access enabled.
    Yields the host port. Stops/removes the container on teardown.
    """
    image = os.environ.get("OBS_TEST_MOSQUITTO_IMAGE", "eclipse-mosquitto:2")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    # Write a minimal mosquitto config that allows anonymous connections
    with tempfile.NamedTemporaryFile(mode="w", suffix=".conf", delete=False, prefix="obs_test_mosquitto_") as cfg:
        cfg.write("listener 1883\nallow_anonymous true\n")
        cfg.flush()

    cid = (
        subprocess.check_output(
            [
                "docker",
                "run",
                "-d",
                "-p",
                f"127.0.0.1:{port}:1883",
                "-v",
                f"{cfg.name}:/mosquitto/config/mosquitto.conf:ro",
                image,
            ],
        )
        .decode()
        .strip()
    )

    try:
        deadline = time.monotonic() + 15
        while True:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    break
            except OSError:
                if time.monotonic() >= deadline:
                    logs = subprocess.run(["docker", "logs", cid], check=False, capture_output=True, text=True)
                    raise RuntimeError(f"Mosquitto test broker did not become ready on port {port}: {logs.stderr or logs.stdout}")
                time.sleep(0.1)

        yield port
    finally:
        subprocess.run(["docker", "stop", cid], check=False, capture_output=True)
        subprocess.run(["docker", "rm", cid], check=False, capture_output=True)
        try:
            os.unlink(cfg.name)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# App + Client (async session fixtures)
# ---------------------------------------------------------------------------


# This suite alternates between the session loop and one loop per test. A batch-window timer
# (#1484) that started on one loop stops with it in the middle of a write and keeps the write
# lock; record() on the next loop then waits forever. A real server has one loop. So the tests
# in this directory write through; the unit tests cover the window. The hooks run for the
# tests of this directory only, so a later unit test sees the real default again.
_BATCH_WINDOW_DEFAULT = _rb_config.DEFAULT_BATCH_WINDOW_SECONDS


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    _rb_config.DEFAULT_BATCH_WINDOW_SECONDS = 0


@pytest.hookimpl(trylast=True)
def pytest_runtest_teardown(item):
    _rb_config.DEFAULT_BATCH_WINDOW_SECONDS = _BATCH_WINDOW_DEFAULT


@pytest_asyncio.fixture(scope="session")
async def app(mosquitto_port):
    """Create the FastAPI app with:
      - SQLite file DB (fresh temp file for this test session)
      - MQTT pointing at the test Mosquitto container
      - JWT secret long enough to pass validation
      - Mosquitto passwd file in /tmp (no reload needed in tests)

    Lifespan is managed by asgi_lifespan.LifespanManager so startup/shutdown
    hooks run exactly once for the whole test session.
    """
    # Isolate the test from any host config.yaml in the CWD — the fixture
    # constructs Settings explicitly and must not merge external config.
    _orig_obs_config = os.environ.get("OBS_CONFIG")
    os.environ["OBS_CONFIG"] = os.path.join(tempfile.gettempdir(), "obs_nonexistent_test_config.yaml")

    from obs.config import (
        DatabaseSettings,
        MosquittoSettings,
        MqttSettings,
        SecuritySettings,
        Settings,
        TelemetrySettings,
        UpdateCheckSettings,
        override_settings,
        reset_settings,
    )

    with tempfile.NamedTemporaryFile(mode="w", suffix=".db", delete=False, prefix="obs_test_db_") as db_file:
        pass
    db_path = db_file.name
    allowlist_path = db_path.replace(".db", "_url_targets.yaml")

    override_settings(
        Settings(
            database=DatabaseSettings(
                path=db_path,
                history_plugin="sqlite",
            ),
            mqtt=MqttSettings(
                host="localhost",
                port=mosquitto_port,
                username=None,
                password=None,
            ),
            security=SecuritySettings(
                jwt_secret="integration-test-secret-32-chars-xx",
                jwt_expire_minutes=60,
                url_target_allowlist_path=allowlist_path,
            ),
            mosquitto=MosquittoSettings(
                passwd_file="/tmp/obs_integration_test_passwd",
                reload_pid=None,
                reload_command=None,
                service_username="obs",
                service_password="test",
            ),
            # No requests to GitHub from the test session (#1370).
            update_check=UpdateCheckSettings(enabled=False),
            # Hard-off: no telemetry either, whatever a test consents to (#1235).
            telemetry=TelemetrySettings(enabled=False),
        ),
    )

    from obs.admin_cli import create_first_owner
    from obs.db.database import Database
    from obs.main import create_app

    bootstrap_db = Database(db_path)
    await bootstrap_db.connect()
    await bootstrap_db.disconnect()
    create_first_owner(db_path, username="admin", password="integration-test-password", backup=False)

    _app = create_app()

    async with LifespanManager(_app):
        yield _app

    # Reset all singletons so the test session ends in a clean state.
    # Each import is attempted individually so that a missing reset helper
    # (e.g. on a server whose code is slightly behind) does not abort the
    # teardown and cause a noisy ERROR report for every other test.
    _reset_targets = [
        ("obs.update.service", "reset_update_service"),
        ("obs.knx_health.service", "reset_knx_health"),
        ("obs.api.v1.websocket", "reset_ws_manager"),
        ("obs.core.write_router", "reset_write_router"),
        ("obs.core.mqtt_client", "reset_mqtt_client"),
        ("obs.history.factory", "reset_history_plugin"),
        ("obs.message_archive", "reset_message_archive_store"),
        ("obs.ringbuffer.ringbuffer", "reset_ringbuffer"),
        ("obs.core.registry", "reset_registry"),
        ("obs.core.event_bus", "reset_event_bus"),
        ("obs.db.database", "reset_db"),
    ]
    for module_path, fn_name in _reset_targets:
        try:
            import importlib

            mod = importlib.import_module(module_path)
            getattr(mod, fn_name)()
        except Exception:  # noqa: S110, BLE001 -- best-effort teardown across many optional modules, must never fail the test
            pass

    cleanup_paths = [
        db_path,
        f"{db_path}-wal",
        f"{db_path}-shm",
        db_path.replace(".db", "_ringbuffer.db"),
        db_path.replace(".db", "_ringbuffer.db-wal"),
        db_path.replace(".db", "_ringbuffer.db-shm"),
        os.path.join(os.path.dirname(db_path), "archives", "messages.sqlite3"),
        os.path.join(os.path.dirname(db_path), "archives", "messages.sqlite3-wal"),
        os.path.join(os.path.dirname(db_path), "archives", "messages.sqlite3-shm"),
        allowlist_path,
    ]
    for cleanup_path in cleanup_paths:
        try:
            os.unlink(cleanup_path)
        except OSError:
            pass

    # Restore settings singleton and OBS_CONFIG env var so unit tests that run
    # after the integration suite (in a full `pytest tests/` run) see a clean state.
    reset_settings()
    if _orig_obs_config is None:
        os.environ.pop("OBS_CONFIG", None)
    else:
        os.environ["OBS_CONFIG"] = _orig_obs_config


@pytest_asyncio.fixture(scope="session")
async def client(app):
    """httpx.AsyncClient wired to the in-process FastAPI app."""
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
    ) as c:
        yield c


@pytest_asyncio.fixture(scope="session")
async def auth_headers(client):
    """Login once as the explicitly seeded test owner."""
    resp = await client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "integration-test-password"},
    )
    assert resp.status_code == 200, f"Login failed: {resp.text}"
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Response shape assertion helpers
# ---------------------------------------------------------------------------
# These catch regressions where a FastAPI/Pydantic upgrade silently drops or
# renames a field from a serialized response model.


_DATAPOINT_OUT_FIELDS = {
    "id",
    "name",
    "data_type",
    "unit",
    "tags",
    "mqtt_topic",
    "mqtt_alias",
    "persist_value",
    "record_history",
    "control_class",
    "external_write_enabled",
    "created_at",
    "updated_at",
    "value",
    "quality",
}

_DATAPOINT_PAGE_FIELDS = {"items", "total", "page", "size", "pages"}

_VALUE_OUT_FIELDS = {"id", "value", "unit", "quality", "ts"}

_AUTH_TOKEN_FIELDS = {"access_token", "refresh_token", "token_type"}


def assert_datapoint_shape(body: dict) -> None:
    """Assert that a DataPointOut response body contains all expected fields."""
    missing = _DATAPOINT_OUT_FIELDS - set(body.keys())
    assert not missing, (
        f"DataPointOut response is missing fields: {missing}. A FastAPI or Pydantic upgrade may have changed the serialization of DataPointOut."
    )


def assert_datapoint_page_shape(body: dict) -> None:
    """Assert that a DataPointPage response body contains all expected fields."""
    missing = _DATAPOINT_PAGE_FIELDS - set(body.keys())
    assert not missing, (
        f"DataPointPage response is missing fields: {missing}. A FastAPI or Pydantic upgrade may have changed the serialization of DataPointPage."
    )


def assert_value_out_shape(body: dict) -> None:
    """Assert that a ValueOut response body contains all expected fields."""
    missing = _VALUE_OUT_FIELDS - set(body.keys())
    assert not missing, (
        f"ValueOut response is missing fields: {missing}. A FastAPI or Pydantic upgrade may have changed the serialization of ValueOut."
    )


def assert_auth_token_shape(body: dict) -> None:
    """Assert that a login response body contains all expected token fields."""
    missing = _AUTH_TOKEN_FIELDS - set(body.keys())
    assert not missing, (
        f"Auth token response is missing fields: {missing}. A FastAPI or Pydantic upgrade may have changed the serialization of the login response."
    )
