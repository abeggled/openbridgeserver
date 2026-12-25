"""Telemetry client: payload, consent state and heartbeat (issue #1237). No test opens a connection."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import pytest_asyncio
from pydantic import ValidationError

from obs.api.v1 import config as config_api
from obs.config import Settings, TelemetrySettings
from obs.db.database import Database
from obs.history import factory
from obs.history.influxdb_plugin import InfluxDBHistoryPlugin
from obs.history.sqlite_plugin import SQLiteHistoryPlugin
from obs.history.timescaledb_plugin import TimescaleDBHistoryPlugin
from obs.telemetry import payload, scheduler
from obs.telemetry.identity import is_installation_id, new_installation_id
from obs.telemetry.scheduler import PING_INTERVAL_SECONDS, PING_JITTER_SECONDS, TelemetryService

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
ENDPOINT = "https://telemetry.example"


class Server:
    """The far end: records requests, answers 204 or whatever ``answer`` says."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.answer = lambda _request: httpx.Response(204)
        self.arrived = asyncio.Event()

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.arrived.set()
        result = self.answer(request)
        return await result if asyncio.iscoroutine(result) else result

    @property
    def calls(self) -> list[tuple[str, str]]:
        return [(r.method, r.url.path) for r in self.requests]


@pytest_asyncio.fixture(loop_scope="function")
async def db():
    database = Database(":memory:")
    await database.connect()
    yield database
    await database.disconnect()


@pytest.fixture
def server():
    return Server()


@pytest_asyncio.fixture(loop_scope="function")
async def make(db, server):
    services = []

    async def factory(*, locked=False, database=db, clock=lambda: NOW, start=True):
        service = TelemetryService(
            database,
            endpoint=ENDPOINT + "/",
            config_locked=locked,
            version="2026.12.0",
            transport=httpx.MockTransport(server.handle),
            rng=random.Random(1),
            clock=clock,
        )
        services.append(service)
        await service.load()
        if start:
            service.start()
        return service

    yield factory
    for service in services:
        await service.stop()


async def _until(condition) -> None:
    async def poll():
        while not condition():
            await asyncio.sleep(0.002)

    await asyncio.wait_for(poll(), timeout=3)


async def _settle() -> None:
    await asyncio.sleep(0.05)


# --- payload and identity ---------------------------------------------------


@pytest.mark.parametrize(
    ("version", "channel"),
    [("2026.12.0", "stable"), ("2026.12.0-RC2", "rc"), ("nightly-20261201-abcdef1", "nightly"), ("dev-version", "dev")],
)
def test_payload_holds_the_allowed_keys_only(version, channel):
    result = payload.build_basic_payload("id", version=version, install_kind="lxc", arch="aarch64", os_id="debian", python="3.14")
    assert set(result) == payload.ALLOWED_KEYS
    assert result == {
        "schema": 1,
        "installation_id": "id",
        "version": version,
        "channel": channel,
        "platform": "lxc",
        "arch": "aarch64",
        "os_id": "debian",
        "python": "3.14",
    }


@pytest.mark.parametrize(
    ("datapoints", "bucket"),
    [(0, "<100"), (99, "<100"), (100, "<1k"), (999, "<1k"), (1_000, "<10k"), (9_999, "<10k"), (10_000, ">=10k")],
)
def test_datapoint_buckets(datapoints, bucket):
    result = payload.build_features_payload(adapter_types=[], datapoints=datapoints, history_backend="sqlite", logic_graphs=0)
    assert result["datapoints_bucket"] == bucket


@pytest.mark.parametrize(("graphs", "bucket"), [(0, "0"), (1, "<10"), (9, "<10"), (10, "<50"), (49, "<50"), (50, ">=50")])
def test_logic_graph_buckets(graphs, bucket):
    result = payload.build_features_payload(adapter_types=[], datapoints=0, history_backend="sqlite", logic_graphs=graphs)
    assert result["logic_graphs_bucket"] == bucket


def test_features_hold_the_allowed_keys_only():
    result = payload.build_features_payload(adapter_types=["MQTT", "KNX", "KNX"], datapoints=1, history_backend="influxdb", logic_graphs=1)
    assert set(result) == payload.ALLOWED_FEATURE_KEYS
    assert result["adapters"] == ["knx", "mqtt"]
    assert result["history_backend"] == "influxdb"


async def test_features_are_collected_from_the_installation(db, monkeypatch):
    monkeypatch.setattr("obs.adapters.registry.all_types", lambda: ["KNX", "MQTT", "SNMP"])
    monkeypatch.setattr(factory, "_plugin", None)
    for number, (adapter_type, enabled) in enumerate([("MQTT", 1), ("MQTT", 1), ("KNX", 1), ("SNMP", 0), ("Müllers Keller", 1)]):
        await db.execute_and_commit(
            "INSERT INTO adapter_instances (id, adapter_type, name, config, enabled, created_at, updated_at) VALUES (?,?,'secret','{}',?,'','')",
            (f"a{number}", adapter_type, enabled),
        )
    await db.execute_and_commit("INSERT INTO logic_graphs (id, name, created_at, updated_at) VALUES ('g','secret','','')")

    result = await payload.collect_features_payload(db)
    assert result == {"adapters": ["knx", "mqtt"], "datapoints_bucket": "<100", "history_backend": "none", "logic_graphs_bucket": "<10"}


@pytest.mark.parametrize(
    ("plugin", "expected"),
    [
        (None, "none"),
        (SQLiteHistoryPlugin(None), "sqlite"),
        (InfluxDBHistoryPlugin(url="http://influx", version=2, token="", org="", bucket="", database="", username="", password=""), "influxdb"),
        (TimescaleDBHistoryPlugin(dsn=""), "timescaledb"),
    ],
)
async def test_history_backend_is_the_running_one(db, monkeypatch, plugin, expected):
    monkeypatch.setattr(factory, "_plugin", plugin)
    # A setting that was imported but not loaded must not be reported.
    await db.execute_and_commit("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('history.plugin', 'imported')")
    assert (await payload.collect_features_payload(db))["history_backend"] == expected


def test_installation_id_is_a_random_uuid4():
    first, second = new_installation_id(), new_installation_id()
    assert first != second
    assert uuid.UUID(first).version == 4
    assert is_installation_id(first)
    assert not is_installation_id(None)
    assert not is_installation_id("nonsense")
    assert not is_installation_id(str(uuid.uuid1()))


# --- settings ---------------------------------------------------------------


def test_settings(monkeypatch):
    assert TelemetrySettings().enabled is None
    assert str(TelemetrySettings().endpoint) == "https://telemetry.open-bridge.io/"
    monkeypatch.setenv("OBS_TELEMETRY__ENABLED", "false")
    assert Settings().telemetry.enabled is False
    monkeypatch.setenv("OBS_TELEMETRY__ENABLED", "")
    assert Settings().telemetry.enabled is None


def test_endpoint_must_use_tls():
    with pytest.raises(ValidationError):
        TelemetrySettings(endpoint="http://telemetry.example")


# --- nothing is sent without consent ----------------------------------------


async def test_default_is_off_and_silent(make, server, caplog):
    caplog.set_level("INFO")
    service = await make()
    await _settle()
    assert server.requests == []
    assert service.state.installation_id is None
    assert service.consent_prompt_due
    assert "Telemetry: disabled (opt-in)" in caplog.text


async def test_hard_off_overrides_a_stored_consent(make, server, caplog):
    caplog.set_level("INFO")
    service = await make()
    await service.set_consent(basic=True, features=False)
    await _until(lambda: service.state.last_sent_at)
    server.requests.clear()

    locked = await make(locked=True)
    await _settle()
    assert locked.state.basic_consent is True
    assert not locked.active
    assert not locked.consent_prompt_due
    assert server.requests == []
    assert "Telemetry: disabled by config" in caplog.text


async def test_unreadable_state_counts_as_no_consent(make, server, caplog):
    broken = SimpleNamespace(fetchall=AsyncMock(side_effect=RuntimeError("db gone")))
    service = await make(database=broken)
    await _settle()
    assert not service.active
    assert server.requests == []
    assert "nothing is sent" in caplog.text


async def test_damaged_rows_are_ignored(make, db):
    for key, value in {
        "basic_consent": "yes",
        "installation_id": "not-a-uuid",
        "last_sent_at": "yesterday",
        "consent_prompt_shown_at": "2026-12-01T00:00:00",
        "pending_deletions": f"not-a-uuid@{NOW.isoformat()},{new_installation_id()}@yesterday,{new_installation_id()}",
    }.items():
        await db.execute_and_commit("INSERT INTO app_settings (key, value) VALUES (?,?)", (f"telemetry.{key}", value))
    service = await make()
    assert service.state == scheduler.TelemetryState()


# --- heartbeat --------------------------------------------------------------


async def test_activation_pings_at_once(make, server, db):
    service = await make()
    await service.set_consent(basic=True, features=False)
    await _until(lambda: service.state.last_sent_at)

    assert server.calls == [("POST", "/v1/ping")]
    request = server.requests[0]
    assert request.headers["user-agent"].startswith("obs/")
    assert str(request.url) == f"{ENDPOINT}/v1/ping"
    assert json.loads(request.content) == await service.build_payload()
    assert service.state.last_sent_at == NOW
    assert service.state.consent_prompt_shown_at == NOW
    assert not service.consent_prompt_due
    # Saving the same consent again sends nothing.
    await service.set_consent(basic=True, features=False)
    await _settle()
    assert len(server.requests) == 1


async def test_state_survives_a_restart_without_a_new_ping(make, server, caplog):
    caplog.set_level("INFO")
    service = await make()
    await service.set_consent(basic=True, features=False)
    await _until(lambda: service.state.last_sent_at)
    await service.stop()

    restarted = await make()
    await _settle()
    assert restarted.state == service.state
    assert len(server.requests) == 1
    assert f"Telemetry: enabled → {ENDPOINT}" in caplog.text


async def test_restart_after_a_missed_interval_pings(make, server):
    service = await make()
    await service.set_consent(basic=True, features=False)
    await _until(lambda: service.state.last_sent_at)
    await service.stop()

    later = NOW + timedelta(days=3)
    restarted = await make(clock=lambda: later)
    await _until(lambda: restarted.state.last_sent_at == later)
    assert server.calls == [("POST", "/v1/ping")] * 2


async def test_schedule(make):
    service = await make(start=False)
    for _ in range(50):
        assert abs(service._interval_seconds() - PING_INTERVAL_SECONDS) <= PING_JITTER_SECONDS
    assert service._initial_delay_seconds() == 0
    service._state = scheduler.TelemetryState(last_sent_at=NOW - timedelta(hours=12))
    assert abs(service._initial_delay_seconds() - PING_INTERVAL_SECONDS / 2) <= PING_JITTER_SECONDS
    # A clock set back a year must not silence the installation for a year.
    service._state = scheduler.TelemetryState(last_sent_at=NOW + timedelta(days=365))
    assert service._initial_delay_seconds() == PING_INTERVAL_SECONDS


async def test_heartbeat_repeats(make, server, monkeypatch):
    monkeypatch.setattr(TelemetryService, "_interval_seconds", lambda _self: 0.01)
    service = await make()
    await service.set_consent(basic=True, features=False)
    await _until(lambda: len(server.requests) >= 3)


def _timeout(request):
    raise httpx.ConnectTimeout("too slow", request=request)


def _unreachable(_request):
    raise OSError("no route")


@pytest.mark.parametrize("answer", [_timeout, _unreachable, lambda _r: httpx.Response(503)])
async def test_a_failed_ping_is_quiet_and_not_retried(make, server, caplog, answer):
    caplog.set_level("DEBUG", logger="obs.telemetry.scheduler")
    server.answer = answer
    service = await make()
    await service.set_consent(basic=True, features=False)
    await _until(lambda: "failed" in caplog.text)
    await _settle()
    assert len(server.requests) == 1
    assert service.state.last_sent_at is None
    assert {r.levelname for r in caplog.records if "failed" in r.message} == {"DEBUG"}


async def test_a_payload_error_does_not_end_the_heartbeat(make, server, monkeypatch):
    service = await make()
    working = service.build_payload
    monkeypatch.setattr(service, "build_payload", AsyncMock(side_effect=RuntimeError("boom")))
    await service.set_consent(basic=True, features=False)
    await _settle()
    assert server.requests == []
    monkeypatch.setattr(service, "build_payload", working)
    await service.reset_id()
    await _until(lambda: ("POST", "/v1/ping") in server.calls)


async def test_last_ping_that_cannot_be_stored_is_logged(make, server, db, monkeypatch, caplog):
    service = await make()
    await service.set_consent(basic=True, features=False)
    await _until(lambda: service.state.last_sent_at)
    monkeypatch.setattr(service, "_save", AsyncMock(side_effect=RuntimeError("disk full")))
    await service._ping()
    assert "could not store the time of the last ping" in caplog.text


# --- feature usage (#1240) ---------------------------------------------------


@pytest.mark.parametrize(
    ("basic", "features", "pings", "with_features"),
    [(False, False, 0, False), (False, True, 0, False), (True, False, 1, False), (True, True, 1, True)],
)
async def test_features_need_both_consents(make, server, basic, features, pings, with_features):
    service = await make()
    await service.set_consent(basic=basic, features=features)
    assert service.state.features_consent is with_features
    if pings:
        await _until(lambda: service.state.last_sent_at)
    await _settle()
    assert len(server.requests) == pings
    assert all(("features" in json.loads(r.content)) is with_features for r in server.requests)
    assert ("features" in await service.build_payload()) is with_features


async def test_withdrawing_features_updates_the_server_at_once(make, server):
    service = await make()
    await service.set_consent(basic=True, features=True)
    await _until(lambda: len(server.requests) == 1)
    await _settle()
    await service.set_consent(basic=True, features=False)
    await _until(lambda: len(server.requests) == 2)
    assert "features" not in json.loads(server.requests[1].content)


async def test_withdrawing_features_while_the_payload_is_collected(make, server, monkeypatch):
    service = await make(start=False)
    await service.set_consent(basic=True, features=True)
    working = service.build_payload

    async def withdrawn_meanwhile():
        result = await working()
        await service.set_consent(basic=True, features=False)
        return result

    monkeypatch.setattr(service, "build_payload", withdrawn_meanwhile)
    await service._ping()
    assert server.requests == []


async def test_preview_of_a_choice_not_saved_yet(make, server):
    service = await make()
    assert "features" in await service.build_payload(True)
    assert "features" not in await service.build_payload(False)
    assert service.state.features_consent is None
    assert server.requests == []


# --- withdrawal and ID reset ------------------------------------------------


async def test_withdrawal_deletes_on_the_server_and_locally(make, server, db):
    service = await make()
    await service.set_consent(basic=True, features=False)
    await _until(lambda: service.state.last_sent_at)
    old_id = service.state.installation_id

    await service.set_consent(basic=False, features=False)
    assert (service.state.installation_id, service.state.last_sent_at) == (None, None)
    row = await db.fetchone("SELECT value FROM app_settings WHERE key='telemetry.installation_id'")
    assert row["value"] == ""
    await _until(lambda: len(server.requests) == 2)
    await _settle()
    assert server.calls[1:] == [("DELETE", f"/v1/installations/{old_id}")]

    await service.set_consent(basic=True, features=False)
    assert service.state.installation_id not in (None, old_id)


@pytest.mark.parametrize("status", [204, 503])
async def test_requests_and_ids_stay_out_of_the_log(make, server, caplog, status):
    caplog.set_level("INFO")
    caplog.set_level("DEBUG", logger="obs.telemetry.scheduler")
    server.answer = lambda _request: httpx.Response(status)
    service = await make()
    await service.set_consent(basic=True, features=False)
    await _until(lambda: len(server.requests) == 1)
    old_id = service.state.installation_id
    await service.set_consent(basic=False, features=False)
    await _until(lambda: len(server.requests) == 2)
    await _settle()
    assert old_id not in caplog.text
    assert not [r for r in caplog.records if r.name == "httpx"]
    # Other requests keep their log line.
    async with httpx.AsyncClient(transport=httpx.MockTransport(server.handle)) as other:
        await other.get("https://api.github.com/")
    logging.getLogger("httpx").info("without arguments")
    assert len([r for r in caplog.records if r.name == "httpx"]) == 2


async def test_withdrawal_during_a_ping_deletes_after_it(make, server):
    release = asyncio.Event()

    async def slow(_request):
        await release.wait()
        return httpx.Response(204)

    server.answer = slow
    service = await make()
    await service.set_consent(basic=True, features=False)
    await asyncio.wait_for(server.arrived.wait(), 3)
    old_id = service.state.installation_id
    await service.set_consent(basic=False, features=False)
    assert server.calls == [("POST", "/v1/ping")]
    release.set()
    await _until(lambda: len(server.requests) == 2)
    assert server.calls[1] == ("DELETE", f"/v1/installations/{old_id}")
    assert service.state.last_sent_at is None


async def test_withdrawal_while_the_payload_is_collected_sends_no_ping(make, server, monkeypatch):
    service = await make(start=False)
    await service.set_consent(basic=True, features=False)
    working = service.build_payload

    async def withdrawn_meanwhile():
        result = await working()
        await service.set_consent(basic=False, features=False)
        return result

    monkeypatch.setattr(service, "build_payload", withdrawn_meanwhile)
    await service._ping()
    assert server.requests == []


async def test_declining_without_a_previous_consent_sends_nothing(make, server):
    service = await make()
    await service.set_consent(basic=False, features=False)
    await _settle()
    assert server.requests == []
    assert not service.consent_prompt_due


async def test_reset_id(make, server):
    service = await make()
    assert (await service.reset_id()).installation_id is None
    await service.set_consent(basic=True, features=False)
    await _until(lambda: service.state.last_sent_at)
    old_id = service.state.installation_id
    await service.reset_id()
    assert service.state.installation_id != old_id
    await _until(lambda: len(server.requests) == 3)
    assert server.calls[1:] == [("DELETE", f"/v1/installations/{old_id}"), ("POST", "/v1/ping")]


async def _withdraw_unconfirmed(service, server) -> str:
    """Withdraw a consent whose DELETE fails; returns the ID left on the server."""
    await service.set_consent(basic=True, features=False)
    await _until(lambda: service.state.last_sent_at)
    old_id = service.state.installation_id
    server.answer = lambda _request: httpx.Response(503)
    await service.set_consent(basic=False, features=False)
    await _until(lambda: len(server.requests) == 2)
    await _settle()
    assert service.state.pending_deletions == ((old_id, NOW),)
    return old_id


async def test_deletion_interrupted_by_a_shutdown_is_sent_after_the_restart(make, server):
    service = await make()
    await service.set_consent(basic=True, features=False)
    await _until(lambda: service.state.last_sent_at)
    old_id = service.state.installation_id
    delete = ("DELETE", f"/v1/installations/{old_id}")
    server.answer = lambda _request: asyncio.Event().wait()
    await service.set_consent(basic=False, features=False)
    await _until(lambda: server.calls[1:] == [delete])
    await service.stop()

    server.answer = lambda _request: httpx.Response(204)
    restarted = await make()
    await _until(lambda: not restarted.state.pending_deletions)
    assert server.calls[1:] == [delete, delete]
    assert restarted.state.basic_consent is False
    # Confirmed and stored: the next start sends nothing.
    await restarted.stop()
    await make()
    await _settle()
    assert len(server.requests) == 3


async def test_a_failed_deletion_is_repeated_at_the_interval(make, server, monkeypatch):
    service = await make()
    old_id = await _withdraw_unconfirmed(service, server)
    await service.stop()
    monkeypatch.setattr(TelemetryService, "_interval_seconds", lambda _self: 0.01)
    restarted = await make()
    await _until(lambda: len(server.requests) >= 5)
    server.answer = lambda _request: httpx.Response(204)
    await _until(lambda: not restarted.state.pending_deletions)
    sent = len(server.requests)
    await _settle()
    assert len(server.requests) == sent
    assert set(server.calls[1:]) == {("DELETE", f"/v1/installations/{old_id}")}


async def test_id_reset_keeps_an_unconfirmed_deletion(make, server):
    service = await make()
    first = await _withdraw_unconfirmed(service, server)
    await service.set_consent(basic=True, features=False)
    second = service.state.installation_id
    await service.reset_id()
    await service.stop()
    restarted = await make(start=False)
    assert restarted.state.pending_deletions == ((first, NOW), (second, NOW))
    assert restarted.state.installation_id not in (None, first, second)


@pytest.mark.parametrize(
    ("age", "status", "still_pending"),
    [
        # The server's daily run may not have dropped the record yet.
        (timedelta(days=90, minutes=10), 204, False),
        (timedelta(days=90, minutes=10), 503, True),
        (scheduler.DELETION_GIVE_UP_AFTER - timedelta(seconds=1), 503, True),
        (scheduler.DELETION_GIVE_UP_AFTER, 503, False),
        # However old: never given up without an attempt.
        (timedelta(days=400), 204, False),
    ],
)
async def test_an_old_deletion_is_tried_before_it_is_given_up(make, server, age, status, still_pending):
    service = await make()
    old_id = await _withdraw_unconfirmed(service, server)
    await service.stop()
    server.answer = lambda _request: httpx.Response(status)
    restarted = await make(clock=lambda: NOW + age)
    await _until(lambda: len(server.requests) == 3)
    await _settle()
    assert server.calls[2:] == [("DELETE", f"/v1/installations/{old_id}")]
    assert bool(restarted.state.pending_deletions) is still_pending


async def test_hard_off_keeps_a_pending_deletion_unsent(make, server):
    service = await make()
    await _withdraw_unconfirmed(service, server)
    await service.stop()
    locked = await make(locked=True)
    await _settle()
    assert len(server.requests) == 2
    assert locked.state.pending_deletions


async def test_a_completed_deletion_that_cannot_be_stored_stays_pending(make, server, monkeypatch, caplog):
    service = await make()
    await _withdraw_unconfirmed(service, server)
    server.answer = lambda _request: httpx.Response(204)
    monkeypatch.setattr(service, "_save", AsyncMock(side_effect=RuntimeError("disk full")))
    await service._send_deletions()
    assert "could not store a finished deletion" in caplog.text
    assert service.state.pending_deletions


async def test_prompt_is_marked_once(make, monkeypatch):
    service = await make()
    await service.mark_prompt_seen()
    assert service.state.consent_prompt_shown_at == NOW
    assert service.state.basic_consent is None
    assert not service.consent_prompt_due
    monkeypatch.setattr(service, "_clock", lambda: NOW + timedelta(days=1))
    await service.mark_prompt_seen()
    assert service.state.consent_prompt_shown_at == NOW


async def test_a_restored_backup_brings_no_consent_back(make, db):
    service = await make()
    await service.set_consent(basic=False, features=False)
    await db.execute_and_commit("UPDATE app_settings SET value='true' WHERE key='telemetry.basic_consent'")
    await db.execute_and_commit("UPDATE app_settings SET value=? WHERE key='telemetry.installation_id'", (new_installation_id(),))
    await service.keep_after_restore()
    reloaded = await make()
    assert (reloaded.state.basic_consent, reloaded.state.installation_id) == (False, None)


@pytest.mark.parametrize("registry_fails", [False, True])
async def test_a_database_restore_never_stores_a_foreign_consent(tmp_path, monkeypatch, registry_fails):
    """Also not when the restore fails after the database has been replaced."""

    def service(database):
        return TelemetryService(database, endpoint=ENDPOINT, config_locked=False, version="2026.12.0", clock=lambda: NOW)

    foreign = Database(str(tmp_path / "foreign.db"))
    await foreign.connect()
    await service(foreign).set_consent(basic=True, features=True)
    await foreign.execute_and_commit("INSERT INTO app_settings (key, value) VALUES ('marker', 'foreign')")
    await foreign.disconnect()

    live_path = tmp_path / "live.db"
    live = Database(str(live_path))
    await live.connect()
    try:
        local = service(live)
        await local.set_consent(basic=True, features=False)
        await local.set_consent(basic=False, features=False)
        assert local.state.pending_deletions

        monkeypatch.setattr(scheduler, "_service", local)
        monkeypatch.setattr("obs.config.get_settings", lambda: SimpleNamespace(database=SimpleNamespace(path=str(live_path))))
        monkeypatch.setattr("obs.adapters.registry.stop_all", AsyncMock())
        monkeypatch.setattr("obs.adapters.registry.start_all", AsyncMock())
        monkeypatch.setattr("obs.core.event_bus.get_event_bus", MagicMock())
        logic = MagicMock(stop=AsyncMock(), start=AsyncMock(), release_countdowns=AsyncMock())
        monkeypatch.setattr("obs.logic.manager.get_logic_manager", lambda: logic)
        monkeypatch.setattr("obs.knx_health.service.suspend_knx_health", AsyncMock())
        monkeypatch.setattr("obs.knx_health.service.resume_knx_health", AsyncMock())
        monkeypatch.setattr("obs.update.service.get_optional_update_service", lambda: None)
        registry = MagicMock(load_from_db=AsyncMock(side_effect=RuntimeError("registry reload failed") if registry_fails else None))
        monkeypatch.setattr(config_api, "get_registry", lambda: registry)

        upload = SimpleNamespace(read=AsyncMock(return_value=(tmp_path / "foreign.db").read_bytes()))
        with pytest.raises(RuntimeError, match="registry reload failed") if registry_fails else nullcontext():
            await config_api.import_db(file=upload, _admin="admin", db=live)

        assert await live.fetchone("SELECT 1 FROM app_settings WHERE key='marker'")
        restarted = service(live)
        await restarted.load()
        assert restarted.state == local.state
    finally:
        await live.disconnect()


@pytest.mark.parametrize(("enabled", "locked"), [(None, False), (True, False), (False, True)])
async def test_init_reads_the_configuration(db, monkeypatch, enabled, locked):
    monkeypatch.setattr(scheduler, "_service", None)
    service = await scheduler.init_telemetry_service(db, TelemetrySettings(enabled=enabled))
    try:
        assert scheduler.get_optional_telemetry_service() is service
        assert service.config_locked is locked
        assert not service.active
        assert service.endpoint == "https://telemetry.open-bridge.io"
    finally:
        await service.stop()
