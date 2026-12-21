"""KNX health service: observation, scheduling, checks, events, persistence (#1474)."""

from __future__ import annotations

import asyncio
import json
import random
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from xknx.telegram import GroupAddress, IndividualAddress, Telegram

from obs.db.database import Database
from obs.knx_health import service as service_mod
from obs.knx_health import store
from obs.knx_health.bus_stats import Bucket
from obs.knx_health.models import (
    ActiveState,
    CheckOutcome,
    DeviceMonitoringConfig,
    DiagnosticEventOut,
    GroupAddressMonitoringConfig,
    InstanceSettings,
    MonitoringMethod,
    OutcomeKind,
)
from obs.knx_health.monitoring import CheckState
from obs.knx_health.observer import FrameInfo
from obs.knx_health.service import (
    KnxHealthService,
    forget_all_knx_health,
    forget_knx_health_instance,
    get_knx_health,
    init_knx_health,
    reset_knx_health,
    resume_knx_health,
    suspend_knx_health,
    try_get_knx_health,
)

T0 = datetime(2026, 12, 20, 12, 0, 30, tzinfo=UTC)
D = DeviceMonitoringConfig
G = GroupAddressMonitoringConfig
PA5 = ("pa", "1.1.5")
GA3 = ("ga", "1/2/3")


class Clock:
    def __init__(self, value: datetime = T0) -> None:
        self.value = value

    def __call__(self) -> datetime:
        return self.value

    def advance(self, **delta) -> None:
        self.value += timedelta(**delta)


class FakeChannel:
    def __init__(self, responses: list[list[str]]) -> None:
        self.responses = responses

    async def send(self, payload) -> None:
        return None

    async def receive(self, expected, timeout):
        for source in self.responses.pop(0) if self.responses else []:
            yield SimpleNamespace(source_address=source)


class FakeManagement:
    def __init__(self, responses: list[list[str]] | None = None) -> None:
        self.responses = responses if responses is not None else [["1.1.5"], []]
        self.calls = 0

    @asynccontextmanager
    async def connectionless(self, address):
        self.calls += 1
        yield FakeChannel(self.responses)


def make_xknx(responses=None):
    return SimpleNamespace(cemi_handler=None, management=FakeManagement(responses), telegrams=asyncio.Queue())


def make_adapter(instance_id: str, *, connected: bool = True, name: str = "KNX A"):
    adapter = SimpleNamespace(_instance_id=uuid.UUID(instance_id), _instance_name=name, connected=connected)
    adapter._bus_connected = lambda: adapter.connected
    return adapter


def frame(source="1.1.5", ga="1/2/3", *, apci="GroupValueWrite", repeated=False, secure=False, individual=None) -> FrameInfo:
    return FrameInfo(
        source=source,
        destination_group=None if individual else ga,
        destination_individual=individual,
        broadcast=False,
        apci=apci,
        repeated=repeated,
        hop_count=6,
        priority="low",
        data_secure=secure,
    )


async def send_next(diag, xknx, error=None):
    """Take the next queued telegram and send it the way the cEMI observer reports it."""
    telegram = await xknx.telegrams.get()
    diag.is_diagnostic_outgoing(telegram)
    diag.on_send_done(telegram, error)
    return telegram


def received(diag, telegram):
    """Receive ``telegram`` the way the cEMI observer reports it, before xknx hands it on."""
    diag.on_telegram_received(telegram)
    return telegram


INSTANCE_A = "11111111-1111-1111-1111-111111111111"
INSTANCE_B = "22222222-2222-2222-2222-222222222222"


@pytest.fixture
async def db():
    database = Database(":memory:")
    await database.connect()
    now = T0.isoformat()
    for instance_id, name in ((INSTANCE_A, "KNX A"), (INSTANCE_B, "KNX B")):
        await database.execute(
            "INSERT INTO adapter_instances (id, adapter_type, name, config, enabled, created_at, updated_at) VALUES (?, 'KNX', ?, '{}', 1, ?, ?)",
            (instance_id, name, now, now),
        )
    await database.commit()
    yield database
    await database.disconnect()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
async def service(db, clock):
    svc = KnxHealthService(db, now=clock, rng=random.Random(7))
    await svc.load()
    yield svc
    await svc.stop()


async def drain(svc: KnxHealthService) -> None:
    for _ in range(5):
        await asyncio.sleep(0)
    await asyncio.gather(*svc._check_tasks, *svc._event_tasks, return_exceptions=True)


def attach(svc, instance_id=INSTANCE_A, *, connected=True, responses=None, connection_type="tunneling"):
    adapter = make_adapter(instance_id, connected=connected)
    xknx = make_xknx(responses)
    diag = svc.attach(adapter, xknx, connection_type)
    return diag, adapter, xknx


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------


def test_singleton_helpers(db):
    reset_knx_health()
    assert try_get_knx_health() is None
    with pytest.raises(RuntimeError):
        get_knx_health()
    forget_knx_health_instance(INSTANCE_A)  # no service: nothing to do
    forget_all_knx_health()
    svc = init_knx_health(db)
    assert get_knx_health() is svc and try_get_knx_health() is svc
    svc._settings[INSTANCE_A] = InstanceSettings(maintenance=True)
    forget_knx_health_instance(INSTANCE_A)
    assert INSTANCE_A not in svc._settings
    svc._settings[INSTANCE_B] = InstanceSettings(maintenance=True)
    forget_all_knx_health()
    assert svc._settings == {}
    reset_knx_health()


# ---------------------------------------------------------------------------
# Observation and sink
# ---------------------------------------------------------------------------


async def test_attach_installs_the_observer_and_is_reused(service):
    diag, _adapter, xknx = attach(service)
    assert diag.observer_installed and xknx.cemi_handler.obs_sink is diag
    again, _, _ = attach(service, connection_type="routing")
    assert again is diag and diag.connection_type == "routing"
    assert service.instance(INSTANCE_A) is diag and service.instances() == [diag]
    assert service.capabilities_for(diag)["confirmations"].availability == "unavailable"


async def test_frames_are_observed_per_instance(service, clock):
    diag_a, _, _ = attach(service, INSTANCE_A)
    diag_b, _, _ = attach(service, INSTANCE_B)
    diag_a.on_frame_in(frame("1.1.5", "1/2/3", repeated=True))
    clock.advance(seconds=5)
    diag_b.on_frame_in(frame("1.1.5", individual="1.1.255", apci="DeviceDescriptorResponse", secure=True))
    observations = service.observations_for("1.1.5")
    assert [o.adapter_instance_id for o in observations] == [INSTANCE_B, INSTANCE_A]
    assert observations[0].last_destination_individual == "1.1.255" and observations[0].last_data_secure
    assert observations[1].last_group_address == "1/2/3" and observations[1].last_repeated
    assert observations[1].adapter_instance_name == "KNX A"
    assert diag_a.evidence["frames"] == 1 and diag_a.evidence["repeated_frames"] == 1
    assert diag_b.aggregator.current.counters["frames_in"] == 1
    assert service.observed_addresses() == {"1.1.5"}


async def test_observation_table_is_bounded(service, monkeypatch):
    monkeypatch.setattr(service_mod, "MAX_OBSERVED_SOURCES", 1)
    diag, _, _ = attach(service)
    diag.on_frame_in(frame("1.1.5"))
    diag.on_frame_in(frame("1.1.6"))
    diag.on_frame_in(frame("1.1.5"))
    assert service.observed_addresses() == {"1.1.5"}
    assert service.observations_for("1.1.5")[0].frame_count == 2


async def test_sink_counters(service):
    diag, _, _ = attach(service)
    diag.on_confirmation(False)
    diag.on_confirmation(True)
    diag.on_parse_error(False)
    diag.on_parse_error(True)
    diag.on_secure_undecodable("1.1.5")
    diag.on_frame_out(False)
    diag.on_frame_out(True)
    diag.on_send_failure(True)
    diag.on_send_failure(False)
    counters = diag.aggregator.current.counters
    assert counters["confirmations"] == 2 and counters["confirmation_errors"] == 1
    assert counters["parse_errors"] == 1 and counters["unsupported_frames"] == 1
    assert counters["secure_undecodable"] == 1
    assert counters["frames_out"] == 2 and counters["diagnostic_out"] == 1
    assert counters["confirmation_timeouts"] == 1 and counters["send_errors"] == 1
    assert diag.evidence["confirmation_errors"] == 1


async def test_diagnostic_outgoing_classification(service):
    diag, _, _ = attach(service)
    from obs.knx_health.checks import GroupReadWaiter

    telegram = Telegram(destination_address=GroupAddress("1/2/3"))
    waiter = GroupReadWaiter("1/2/3", None, 0.0)
    diag.diag_telegrams[id(telegram)] = (telegram, waiter, 5.0)
    assert diag.is_diagnostic_outgoing(telegram) is True
    assert waiter.sent.is_set() and diag.ga_waiters["1/2/3"] == [waiter] and diag.diagnostic_response_window("1/2/3")
    assert diag.is_diagnostic_outgoing(telegram) is False  # consumed
    diag.diag_pa_pending.add("1.1.5")
    assert diag.is_diagnostic_outgoing(Telegram(destination_address=IndividualAddress("1.1.5"))) is True
    assert diag.is_diagnostic_outgoing(Telegram(destination_address=IndividualAddress("1.1.6"))) is False
    assert diag.is_diagnostic_outgoing(SimpleNamespace()) is False


async def test_diagnostic_response_window(service, monkeypatch):
    diag, _, _ = attach(service)
    assert diag.diagnostic_response_window("1/2/3") is False
    monkeypatch.setattr(service_mod.time, "monotonic", lambda: 100.0)
    diag.diag_read_until["1/2/3"] = 101.0
    assert diag.diagnostic_response_window("1/2/3") is True
    monkeypatch.setattr(service_mod.time, "monotonic", lambda: 102.0)
    assert diag.diagnostic_response_window("1/2/3") is False
    assert "1/2/3" not in diag.diag_read_until


async def test_bus_connected(service):
    diag, adapter, _ = attach(service)
    assert diag.bus_connected() is True
    adapter.connected = False
    assert diag.bus_connected() is False

    def broken():
        raise RuntimeError("torn down")

    adapter._bus_connected = broken
    assert diag.bus_connected() is False
    service.detach(INSTANCE_A)
    assert diag.bus_connected() is False and diag.xknx is None
    diag.adapter = None
    diag.running = True
    assert diag.bus_connected() is False
    service.detach("unknown")


# ---------------------------------------------------------------------------
# Connection state
# ---------------------------------------------------------------------------


async def test_connection_state_events_and_startup_gate(service, clock, db):
    service.on_connection_state("unknown", True)
    diag, _, _ = attach(service)
    service.on_connection_state(INSTANCE_A, False)  # never connected: nothing to lose
    service.on_connection_state(INSTANCE_A, True)
    assert diag.ready_at == T0 + timedelta(seconds=120)
    service.on_connection_state(INSTANCE_A, False)
    assert diag.ready_at is None and diag.aggregator.current.counters["connection_losses"] == 1
    service.on_connection_state(INSTANCE_A, True)
    await drain(service)
    kinds = [event.kind for event in await store.list_events(db)]
    assert kinds == ["connection_restored", "connection_lost"]


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


async def test_stale_after(service):
    assert service.stale_after_s("1.1.5") == 86400
    diag, _, _ = attach(service)
    await service.set_instance_settings(INSTANCE_A, InstanceSettings(passive_stale_after_s=600))
    assert service.stale_after_s("1.1.5") == 600  # the only instance
    attach(service, INSTANCE_B)
    assert service.stale_after_s("1.1.5") == 86400  # ambiguous, not seen
    diag.on_frame_in(frame("1.1.5"))
    assert service.stale_after_s("1.1.5") == 600  # seen through A
    await service.set_monitoring("1.1.5", D(stale_after_s=120))
    assert service.stale_after_s("1.1.5") == 120


async def test_set_monitoring_resets_the_series_only_for_a_new_method(service, db):
    await service.set_monitoring("1.1.5", D(method="pa_check", enabled=True))
    state = service._check_states[PA5]
    state.consecutive_ok = 4
    await service.set_monitoring("1.1.5", D(method="pa_check", enabled=True, interval_s=900))
    assert service._check_states[PA5] is state and state.consecutive_ok == 4
    await service.set_monitoring("1.1.5", D(method="none"))
    assert service._check_states[PA5].consecutive_ok == 0
    service._check_states.pop(PA5)
    await service.set_monitoring("1.1.5", D(stale_after_s=900))
    assert PA5 in service._check_states
    assert (await store.load_monitoring(db))[PA5].stale_after_s == 900
    assert service.monitoring_for("9.9.9").method is MonitoringMethod.NONE


async def test_set_ga_monitoring_watches_resets_and_removes(service, db):
    await service.set_ga_monitoring("1/2/3", G(method="ga_passive", enabled=True, passive_window_s=600, expected_source="1.1.5"))
    assert service._watched_gas == {"1/2/3"} and service._watched_ga_sources == {("1/2/3", "1.1.5")}
    state = service._check_states[GA3]
    state.consecutive_ok = 3
    await service.set_ga_monitoring("1/2/3", G(method="ga_passive", enabled=True, passive_window_s=600, expected_source="1.1.5", fail_threshold=5))
    assert service._check_states[GA3] is state  # same question: the series goes on
    await service.set_ga_monitoring("1/2/3", G(method="ga_passive", enabled=True, passive_window_s=900, expected_source="1.1.5"))
    assert service._check_states[GA3].consecutive_ok == 0  # another window
    service._check_states[GA3].consecutive_ok = 3
    await service.set_ga_monitoring("1/2/3", G(method="ga_passive", enabled=True, passive_window_s=900))
    assert service._check_states[GA3].consecutive_ok == 0 and service._watched_ga_sources == set()  # another expectation
    service._check_states[GA3].consecutive_ok = 2
    await service.set_ga_monitoring("1/2/3", G(method="ga_read", enabled=True))
    assert service._check_states[GA3].consecutive_ok == 0 and service._watched_gas == set()  # another method
    loaded = await store.load_monitoring(db)
    assert loaded[GA3].method is MonitoringMethod.GA_READ and loaded[GA3].expected_source is None
    assert service.monitored_group_addresses() == ["1/2/3"]
    await service.flush()
    assert GA3 in await store.load_check_states(db)
    await service.set_ga_monitoring("1/2/3", G())  # switched off: removed
    assert service.monitored_group_addresses() == [] and GA3 not in service._check_states
    assert GA3 not in await store.load_monitoring(db) and GA3 not in await store.load_check_states(db)
    assert service.ga_monitoring_for("1/2/3").method is MonitoringMethod.NONE
    await service.set_ga_monitoring("1/2/4", G(method="ga_read"))  # configured but disabled: kept
    assert service.monitored_group_addresses() == ["1/2/4"]


async def test_instance_settings_and_maintenance(service, db, clock):
    await service.set_instance_settings(INSTANCE_B, InstanceSettings(maintenance=True))  # no diagnostics attached
    diag, _, _ = attach(service)
    await service.set_monitoring("1.1.5", D(method="pa_check", enabled=True))
    await service.set_instance_settings(INSTANCE_A, InstanceSettings(max_checks_per_minute=2, maintenance=True))
    assert diag.rate_limiter.max_per_minute == 2
    await service.set_instance_settings(INSTANCE_A, InstanceSettings(max_checks_per_minute=2, maintenance=False))
    assert service._check_states[PA5].next_check_at is not None
    await service.set_instance_settings(INSTANCE_A, InstanceSettings(max_checks_per_minute=3))
    await drain(service)
    kinds = sorted(event.kind for event in await store.list_events(db))
    assert kinds == ["maintenance_off", "maintenance_on", "maintenance_on"]
    assert (await store.load_instance_settings(db))[INSTANCE_A].max_checks_per_minute == 3


async def test_resolve_instance(service):
    config = D()
    assert service.resolve_instance(PA5, config) is None
    diag_a, _, _ = attach(service, INSTANCE_A)
    assert service.resolve_instance(PA5, config) is diag_a
    diag_b, _, _ = attach(service, INSTANCE_B)
    assert service.resolve_instance(PA5, config) is None
    diag_b.on_frame_in(frame("1.1.5"))
    assert service.resolve_instance(PA5, config) is diag_b
    assert service.resolve_instance(PA5, D(adapter_instance_id=INSTANCE_A)) is diag_a
    service.detach(INSTANCE_A)
    assert service.resolve_instance(PA5, D(adapter_instance_id=INSTANCE_A)) is None
    assert service.resolve_instance(PA5, D(adapter_instance_id="nope")) is None


async def test_resolve_instance_of_a_group_address(service):
    attach(service, INSTANCE_A)
    diag_b, _, _ = attach(service, INSTANCE_B)
    assert service.resolve_instance(GA3, G()) is None  # two instances, no expected sender
    diag_b.on_frame_in(frame("1.1.5"))
    assert service.resolve_instance(GA3, G(expected_source="1.1.5")) is diag_b
    assert service.resolve_instance(GA3, G(expected_source="1.1.9")) is None


# ---------------------------------------------------------------------------
# Scheduler
# ---------------------------------------------------------------------------


async def test_scheduler_waits_for_the_startup_delay_and_respects_the_rate_limit(service, clock):
    _diag, _, xknx = attach(service, responses=[["1.1.5"], [], ["1.1.6"], []])
    await service.set_monitoring("1.1.5", D(method="pa_check", enabled=True))
    await service.set_monitoring("1.1.6", D(method="pa_check", enabled=True))
    await service.set_monitoring("1.1.7", D(method="pa_check", enabled=False))
    await service.set_monitoring("1.1.8", D())
    service.schedule_checks(clock())  # not connected yet: no ready_at
    assert service._check_states[PA5].next_check_at is None
    service.on_connection_state(INSTANCE_A, True)
    first_due = service._check_states[PA5].next_check_at
    assert first_due >= T0 + timedelta(seconds=120)
    service.schedule_checks(clock())
    assert xknx.management.calls == 0
    clock.advance(seconds=200)
    service.schedule_checks(clock())
    await drain(service)
    # Rate limit: one active check per spacing (10 s at 6/min).
    assert xknx.management.calls == 1
    clock.advance(seconds=11)
    service.schedule_checks(clock())
    await drain(service)
    assert xknx.management.calls == 2
    assert service._check_states[PA5].state is ActiveState.REACHABLE
    assert service._check_states[("pa", "1.1.6")].state is ActiveState.REACHABLE
    assert service._check_states[PA5].next_check_at >= clock() + timedelta(seconds=3600 - 11)


async def test_scheduler_first_due_and_skips(service, clock):
    diag, adapter, xknx = attach(service)
    await service.set_monitoring("1.1.5", D(method="pa_check", enabled=True))
    service.on_connection_state(INSTANCE_A, True)
    service._check_states[PA5].next_check_at = None
    service.schedule_checks(clock())  # first due computed, nothing started
    assert service._check_states[PA5].next_check_at is not None and xknx.management.calls == 0
    service._check_states[PA5].next_check_at = clock()
    service.schedule_checks(clock())  # inside the startup delay
    assert xknx.management.calls == 0
    clock.advance(seconds=300)
    service._check_states[PA5].next_check_at = clock()
    await diag.check_lock.acquire()
    service.schedule_checks(clock())  # a check is running
    diag.check_lock.release()
    await drain(service)
    assert xknx.management.calls == 0
    await service.set_instance_settings(INSTANCE_A, InstanceSettings(maintenance=True))
    service.schedule_checks(clock())
    await service.set_instance_settings(INSTANCE_A, InstanceSettings())
    adapter.connected = False
    service._check_states[PA5].next_check_at = clock()
    clock.advance(seconds=300)
    service.schedule_checks(clock())
    await drain(service)
    assert xknx.management.calls == 0


async def test_passive_watch_is_evaluated_without_bus_traffic(service, clock, db):
    diag, _, xknx = attach(service)
    await service.set_ga_monitoring("1/2/3", G(method="ga_passive", enabled=True, passive_window_s=600, fail_threshold=1))
    service.on_connection_state(INSTANCE_A, True)
    clock.advance(seconds=120 + 600 + 61)
    diag.on_frame_in(frame("1.1.9", "1/2/3"))  # any sender keeps the address alive
    assert service.ga_last_seen("1/2/3") == (clock().isoformat(), "1.1.9")
    service.schedule_checks(clock())
    assert service._check_states[GA3].state is ActiveState.REACHABLE
    clock.advance(seconds=4000)
    service.schedule_checks(clock())
    assert service._check_states[GA3].state is ActiveState.UNREACHABLE
    assert service._check_states[GA3].last_error_code == "notSeenInWindow"
    assert xknx.management.calls == 0 and xknx.telegrams.empty()
    await drain(service)
    events = await store.list_events(db, group_address="1/2/3")
    assert events[0].kind == "ga_unreachable" and events[0].individual_address is None
    assert events[0].adapter_instance_id == INSTANCE_A  # listed with the instance it was checked through
    assert service.ga_last_seen("4/5/6") is None


async def test_passive_watch_with_an_expected_sender(service, clock):
    diag, _, _ = attach(service)
    diag.observing_since = clock() - timedelta(hours=1)
    config = G(method="ga_passive", passive_window_s=600, expected_source="1.1.5")
    await service.set_ga_monitoring("1/2/3", config)
    diag.on_frame_in(frame("1.1.9", "1/2/3"))
    assert service._passive_outcome("1/2/3", config, diag, clock()).code == "notSeenInWindow"
    diag.on_frame_in(frame("1.1.5", "1/2/3"))
    assert service._passive_outcome("1/2/3", config, diag, clock()).code == "ok"


async def test_passive_watch_bound_to_another_instance(service, clock):
    diag_a, _, _ = attach(service, INSTANCE_A)
    diag_b, _, _ = attach(service, INSTANCE_B)
    diag_b.observing_since = clock() - timedelta(hours=1)
    config = G(method="ga_passive", passive_window_s=600, adapter_instance_id=INSTANCE_B)
    await service.set_ga_monitoring("1/2/3", config)
    diag_a.on_frame_in(frame("1.1.5", "1/2/3"))
    outcome = service._passive_outcome("1/2/3", config, service.instance(INSTANCE_B), clock())
    assert outcome.code == "notSeenInWindow"
    config_a = G(method="ga_passive", passive_window_s=600, adapter_instance_id=INSTANCE_A)
    assert service._passive_outcome("1/2/3", config_a, diag_a, clock()).code == "ok"


async def test_silence_is_only_a_finding_after_one_observed_window(service, clock, db):
    diag, _, _ = attach(service)
    config = G(method="ga_passive", enabled=True, passive_window_s=600)
    await service.set_ga_monitoring("1/2/3", config)
    outcome = service._passive_outcome("1/2/3", config, diag, clock())  # never connected
    assert outcome.kind is OutcomeKind.BLOCKED and outcome.code == "windowNotElapsed" and outcome.params["remaining_s"] == 600
    service.on_connection_state(INSTANCE_A, True)
    assert diag.observing_since == clock()
    clock.advance(seconds=200)
    outcome, check = await service.check_ga_now("1/2/3")
    assert outcome.code == "windowNotElapsed" and outcome.params["remaining_s"] == 400
    assert check.consecutive_fail == 0  # blocked: no failure of the address
    clock.advance(seconds=400)
    assert service._passive_outcome("1/2/3", config, diag, clock()).code == "notSeenInWindow"
    service.on_connection_state(INSTANCE_A, False)
    assert diag.observing_since is None


async def test_a_telegram_wakes_a_watch_that_is_not_known_good(service, clock):
    diag, _, _ = attach(service)
    service.on_connection_state(INSTANCE_A, True)
    await service.set_ga_monitoring("1/2/3", G(method="ga_passive", enabled=True, passive_window_s=600, expected_source="1.1.5"))
    await service.set_ga_monitoring("1/2/4", G(method="ga_passive", enabled=False, passive_window_s=600))
    state = service._check_states[GA3]
    state.state, state.next_check_at = ActiveState.SUSPECT, clock() + timedelta(hours=1)
    diag.on_frame_in(frame("1.1.9", "1/2/3"))  # not the expected sender
    assert state.next_check_at == clock() + timedelta(hours=1)
    diag.on_frame_in(frame("1.1.5", "1/2/3"))
    assert state.next_check_at == clock()
    clock.advance(seconds=200)  # past the startup delay
    service.schedule_checks(clock())
    assert state.state is ActiveState.REACHABLE and state.next_check_at >= clock() + timedelta(seconds=600)
    due = state.next_check_at
    diag.on_frame_in(frame("1.1.5", "1/2/3"))  # known good: no extra evaluation
    assert state.next_check_at == due
    paused = service._check_states[("ga", "1/2/4")]
    paused.next_check_at = None
    diag.on_frame_in(frame("1.1.5", "1/2/4"))  # a paused watch is not woken
    assert paused.next_check_at is None
    diag.on_frame_in(frame("1.1.9", "7/7/7"))  # unwatched addresses are remembered too
    assert service.ga_last_seen("7/7/7") == (clock().isoformat(), "1.1.9")


async def test_scheduled_check_failure_is_blocked(service, monkeypatch):
    diag, _, _ = attach(service)

    async def broken(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(service, "_execute", broken)
    config = D(method="pa_check", enabled=True)
    await service._run_scheduled(PA5, config, diag)
    state = service._check_states[PA5]
    assert state.state is ActiveState.BLOCKED and state.last_error_code == "internalError"


# ---------------------------------------------------------------------------
# Check now
# ---------------------------------------------------------------------------


async def test_check_now_refusals_do_not_touch_the_state(service):
    outcome, check = await service.check_now("1.1.5")
    assert outcome.code == "noInstance" and outcome.kind is OutcomeKind.BLOCKED and check.state is ActiveState.UNKNOWN
    diag, adapter, _ = attach(service)
    await service.set_instance_settings(INSTANCE_A, InstanceSettings(maintenance=True))
    assert (await service.check_now("1.1.5"))[0].code == "maintenance"
    await service.set_instance_settings(INSTANCE_A, InstanceSettings())
    adapter.connected = False
    assert (await service.check_now("1.1.5"))[0].code == "adapterDisconnected"
    adapter.connected = True
    diag.rate_limiter.note(service.now())
    outcome, check = await service.check_now("1.1.5")
    assert outcome.code == "rateLimited" and outcome.params == {"retry_after_s": 10.0}
    assert check.last_checked_at is None


async def test_check_now_pa_check_updates_the_state(service, db):
    diag, _, _ = attach(service, responses=[["1.1.5"], ["1.1.5"]])
    diag.observer_installed = False  # without the repeat flag every response counts
    outcome, check = await service.check_now("1.1.5")
    assert outcome.method is MonitoringMethod.PA_CHECK and outcome.code == "addressConflict"
    assert check.state is ActiveState.REACHABLE and check.last_method is MonitoringMethod.PA_CHECK
    # Not enabled: no next check is scheduled.
    assert check.next_check_at is None
    await drain(service)
    events = await store.list_events(db)
    assert [e.kind for e in events] == ["device_state_changed", "address_conflict"]
    assert {e.adapter_instance_id for e in events} == {INSTANCE_A}
    assert events[1].params == {"responses": 2}


async def test_check_ga_now_uses_the_configured_method(service, clock):
    diag, _, _ = attach(service)
    await service.set_ga_monitoring("1/2/3", G(method="ga_passive", passive_window_s=600))
    diag.on_frame_in(frame("1.1.5", "1/2/3"))
    outcome, check = await service.check_ga_now("1/2/3")
    assert outcome.method is MonitoringMethod.GA_PASSIVE and check.state is ActiveState.REACHABLE


async def test_check_now_of_a_device_is_always_a_pa_check(service):
    attach(service, responses=[["1.1.5"], []])
    await service.set_monitoring("1.1.5", D(method="none"))
    outcome, _ = await service.check_now("1.1.5")
    assert outcome.method is MonitoringMethod.PA_CHECK and outcome.code == "ok"


async def test_execute_while_disconnected_is_not_applied(service):
    diag, _adapter, _ = attach(service)
    diag.xknx = None
    outcome, check = await service.check_now("1.1.5")
    assert outcome.code == "adapterDisconnected" and check.last_checked_at is None


async def test_group_read_check(service, monkeypatch):
    diag, _, xknx = attach(service)
    await service.set_ga_monitoring("1/2/3", G(method="ga_read", timeout_s=1.0, expected_source="1.1.5"))

    async def answer():
        telegram = await xknx.telegrams.get()
        assert diag.is_diagnostic_outgoing(telegram) is True
        diag.on_frame_in(frame("1.1.9", "1/2/3", apci="GroupValueResponse"))
        diag.on_frame_in(frame("1.1.5", "1/2/3", apci="GroupValueWrite"))
        diag.on_frame_in(frame("1.1.5", "1/2/3", apci="GroupValueResponse"))

    responder = asyncio.ensure_future(answer())
    outcome, check = await service.check_ga_now("1/2/3")
    await responder
    assert outcome.kind is OutcomeKind.SUCCESS and [r.individual_address for r in outcome.responders] == ["1.1.9", "1.1.5"]
    assert check.state is ActiveState.REACHABLE
    assert diag.ga_waiters == {} and diag.diag_telegrams == {}
    assert diag.diagnostic_response_window("1/2/3") is True


async def test_group_read_without_expectation_takes_any_answer(service):
    diag, _, xknx = attach(service)

    async def answer():
        await send_next(diag, xknx)
        diag.on_frame_in(frame("1.1.9", "1/2/3", apci="GroupValueResponse"))

    responder = asyncio.ensure_future(answer())
    outcome, check = await service.check_ga_now("1/2/3")  # not configured: a read
    await responder
    assert outcome.method is MonitoringMethod.GA_READ and outcome.code == "ok"
    assert [r.individual_address for r in outcome.responders] == ["1.1.9"] and check.state is ActiveState.REACHABLE


async def test_group_read_check_on_a_secure_address_times_out_blocked(service):
    diag, _, xknx = attach(service)
    await service.set_ga_monitoring("1/2/3", G(method="ga_read", timeout_s=1.0))
    other = GroupReadWaiterHolder()

    async def answer():
        await send_next(diag, xknx)
        diag.ga_waiters.setdefault("1/2/3", []).append(other.waiter)
        diag.on_frame_in(frame("1.1.5", "1/2/3", apci="SecureAPDU", secure=True))

    responder = asyncio.ensure_future(answer())
    outcome, check = await service.check_ga_now("1/2/3")
    await responder
    assert outcome.code == "dataSecure" and check.state is ActiveState.BLOCKED
    # A second waiter on the same address stays registered.
    assert diag.ga_waiters["1/2/3"] == [other.waiter]


class GroupReadWaiterHolder:
    def __init__(self) -> None:
        from obs.knx_health.checks import GroupReadWaiter

        self.waiter = GroupReadWaiter("1/2/3", "1.1.7", 0.0)


async def test_group_read_send_failure_cleans_up(service):
    diag, _, xknx = attach(service)
    await service.set_ga_monitoring("1/2/3", G(method="ga_read", timeout_s=1.0))

    async def broken_put(telegram):
        raise RuntimeError("queue closed")

    xknx.telegrams.put = broken_put
    with pytest.raises(RuntimeError):
        await service.check_ga_now("1/2/3")
    assert diag.ga_waiters == {} and diag.diag_telegrams == {}


# ---------------------------------------------------------------------------
# Events, bus thresholds, tick, persistence
# ---------------------------------------------------------------------------


async def test_alarm_and_recovery_events(service, db, clock):
    config = D(method="pa_check", enabled=True, fail_threshold=2, recover_threshold=1)
    fail = CheckOutcome(kind=OutcomeKind.FAILURE, method=MonitoringMethod.PA_CHECK, code="noResponse")
    ok = CheckOutcome(kind=OutcomeKind.SUCCESS, method=MonitoringMethod.PA_CHECK, code="ok")
    blocked = CheckOutcome(kind=OutcomeKind.BLOCKED, method=MonitoringMethod.PA_CHECK, code="busy")
    for outcome in (ok, fail, fail, ok, blocked, ok):
        service._apply(PA5, config, outcome, clock())
    await drain(service)
    events = list(reversed(await store.list_events(db)))
    assert [(e.kind, e.severity) for e in events] == [
        ("device_state_changed", "info"),
        ("device_state_changed", "warning"),
        ("device_unreachable", "error"),
        ("device_recovered", "info"),
        ("device_state_changed", "warning"),
        ("device_state_changed", "info"),
    ]
    assert events[2].params == {"method": "pa_check", "cause": "noResponse", "failures": 2}
    assert events[2].group_address is None


async def test_group_address_alarm_events_carry_the_group_address(service, db, clock):
    config = G(method="ga_read", enabled=True, fail_threshold=1, recover_threshold=1)
    fail = CheckOutcome(kind=OutcomeKind.FAILURE, method=MonitoringMethod.GA_READ, code="noResponse")
    ok = CheckOutcome(kind=OutcomeKind.SUCCESS, method=MonitoringMethod.GA_READ, code="ok")
    for outcome in (fail, ok, ok):
        service._apply(GA3, config, outcome, clock())
    await drain(service)
    events = list(reversed(await store.list_events(db, group_address="1/2/3")))
    assert [e.kind for e in events] == ["ga_unreachable", "ga_recovered"]
    assert all(e.individual_address is None for e in events)


async def test_tick_rolls_buckets_evaluates_thresholds_flushes_and_prunes(service, db, clock, monkeypatch):
    diag, _, _ = attach(service)
    await service.set_instance_settings(INSTANCE_A, InstanceSettings(repeat_min_frames=10, repeat_ratio_threshold=0.2))
    for _ in range(10):
        diag.on_frame_in(frame("1.1.20", "2/1/14", repeated=True))
    for _ in range(10):
        diag.on_frame_in(frame("1.1.21", individual="1.1.30", repeated=True))
    diag.on_frame_in(frame("1.1.22", "2/1/15"))
    clock.advance(minutes=1)
    await service.tick()
    await drain(service)
    events = await store.list_events(db, kind="bus_repeat_ratio_high")
    assert len(events) == 1
    assert events[0].individual_address in {"1.1.20", "1.1.21"}
    assert events[0].group_address in {"2/1/14", None}
    history = await store.bus_history(db, INSTANCE_A, T0 - timedelta(minutes=5))
    assert history[0].frames_in == 21 and history[0].repeated_in == 20
    assert service.observations_for("1.1.20")  # flushed below
    assert (await store.load_observations(db))[0]["frame_count"] >= 1

    async def broken_prune(db_, now):
        raise RuntimeError("disk full")

    monkeypatch.setattr(store, "prune", broken_prune)
    service._last_prune = -1e12
    await service.tick()  # logged, not raised


async def test_bus_event_with_individual_hotspot_has_no_group_address(service, db, clock):
    diag, _, _ = attach(service)
    await service.set_instance_settings(INSTANCE_A, InstanceSettings(repeat_min_frames=5))
    for _ in range(6):
        diag.on_frame_in(frame("1.1.21", individual="1.1.30", repeated=True))
    clock.advance(minutes=1)
    await service.tick()
    await drain(service)
    event = (await store.list_events(db, kind="bus_repeat_ratio_high"))[0]
    assert event.individual_address == "1.1.21" and event.group_address is None
    assert event.params["destination"] == "1.1.30"


async def test_flush_failure_is_logged(service, monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("locked")

    monkeypatch.setattr(store, "upsert_observations", broken)
    await service.flush()


async def test_event_store_failure_is_logged(service, monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("locked")

    monkeypatch.setattr(store, "insert_event", broken)
    service._emit("maintenance_on", "info")
    await drain(service)


async def test_persistence_round_trip(service, db, clock):
    diag, _, _ = attach(service)
    diag.on_frame_in(frame("1.1.5", "1/2/3", secure=True))
    await service.set_monitoring("1.1.5", D(method="pa_check", enabled=True))
    await service.set_ga_monitoring("1/2/3", G(method="ga_passive", passive_window_s=600, expected_source="1.1.5"))
    service._apply(
        PA5,
        service.monitoring_for("1.1.5"),
        CheckOutcome(kind=OutcomeKind.FAILURE, method=MonitoringMethod.PA_CHECK, code="noResponse", params={"timeout_s": 3}),
        clock(),
    )
    await service.flush()
    fresh = KnxHealthService(db, now=clock)
    await fresh.load()
    # Loaded observations count against the bound of the instance that attaches.
    assert fresh.attach(make_adapter(INSTANCE_A), make_xknx(), "tunneling").observed_sources == 1
    observation = fresh.observations_for("1.1.5")[0]
    assert observation.last_data_secure is True and observation.last_group_address == "1/2/3"
    state = fresh._check_states[PA5]
    assert state.state is ActiveState.SUSPECT and state.last_error_params == {"timeout_s": 3}
    assert state.next_check_at is None  # restarts after the startup delay, no catch-up
    assert fresh.monitoring_for("1.1.5").method is MonitoringMethod.PA_CHECK
    assert fresh.ga_monitoring_for("1/2/3").expected_source == "1.1.5"
    assert fresh._watched_ga_sources == {("1/2/3", "1.1.5")}


async def test_loop_survives_a_failing_tick(service, monkeypatch):
    monkeypatch.setattr(service_mod, "TICK_S", 0)
    calls = []

    async def failing_tick():
        calls.append(1)
        raise RuntimeError("boom")

    monkeypatch.setattr(service, "tick", failing_tick)
    await service.start()
    for _ in range(5):
        await asyncio.sleep(0)
    assert len(calls) >= 2
    await service.stop()
    await service.start()  # restartable
    await service.stop()


async def test_forget_instance_and_all(service, db):
    diag_a, _, _ = attach(service, INSTANCE_A)
    diag_b, _, _ = attach(service, INSTANCE_B)
    await service.set_ga_monitoring("1/2/3", G(method="ga_passive", passive_window_s=600, expected_source="1.1.5"))
    await service.set_ga_monitoring("1/2/4", G(method="ga_passive", passive_window_s=600))
    diag_a.on_frame_in(frame("1.1.5", "1/2/3"))
    diag_b.on_frame_in(frame("1.1.6", "1/2/4"))
    diag_b.on_frame_in(frame("1.1.7", "1/2/4"))
    diag_a.on_frame_in(frame("1.1.7", "1/2/5"))
    service.forget_instance(INSTANCE_A)
    assert service.instance(INSTANCE_A) is None and service.observed_addresses() == {"1.1.6", "1.1.7"}
    assert [o.adapter_instance_id for o in service.observations_for("1.1.7")] == [INSTANCE_B]
    assert set(service._ga_last_seen) == {"1/2/4"} and service._ga_source_last_seen == {}
    service.forget_all()
    assert service.instances() == [] and service.observed_addresses() == set()
    assert service.ga_monitoring_for("1/2/3").method is MonitoringMethod.NONE and service._watched_gas == set()


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


async def test_store_skips_rows_of_deleted_instances(db):
    await store.upsert_observations(
        db,
        [{"adapter_instance_id": "gone", "individual_address": "1.1.5", "first_seen_at": "a", "last_seen_at": "a"}],
    )
    await store.insert_buckets(db, "gone", [Bucket(T0)])
    assert await store.load_observations(db) == []
    assert await store.bus_history(db, "gone", T0 - timedelta(days=1)) == []
    await store.upsert_observations(db, [])
    await store.insert_buckets(db, INSTANCE_A, [])
    await store.save_check_states(db, {}, T0)


async def test_store_invalid_instance_settings_fall_back(db):
    await db.execute(
        "INSERT INTO knx_health_instance_settings (adapter_instance_id, settings, updated_at) VALUES (?, ?, ?)",
        (INSTANCE_A, json.dumps({"max_checks_per_minute": 9999}), T0.isoformat()),
    )
    await db.execute(
        "INSERT INTO knx_health_instance_settings (adapter_instance_id, settings, updated_at) VALUES (?, ?, ?)",
        (INSTANCE_B, "", T0.isoformat()),
    )
    await db.commit()
    settings = await store.load_instance_settings(db)
    assert INSTANCE_A not in settings and settings[INSTANCE_B] == InstanceSettings()


def _event(ts: datetime, *, pa=None, instance=None, kind="k") -> DiagnosticEventOut:
    return DiagnosticEventOut(id=0, ts=ts.isoformat(), adapter_instance_id=instance, kind=kind, severity="info", individual_address=pa, code=kind)


async def test_store_event_filters_and_retention(db, monkeypatch):
    await store.insert_event(db, _event(T0 - timedelta(days=40), pa="1.1.5"))
    await store.insert_event(db, _event(T0, pa="1.1.5", instance=INSTANCE_A, kind="device_unreachable"))
    await store.insert_event(db, _event(T0, instance=INSTANCE_A, kind="connection_lost"))
    await store.insert_event(db, _event(T0, pa="1.1.6", instance=INSTANCE_B))
    assert len(await store.list_events(db)) == 4
    ga_event = DiagnosticEventOut(id=0, ts=T0.isoformat(), kind="ga_unreachable", severity="error", group_address="1/2/3", code="ga")
    ga_id = await store.insert_event(db, ga_event)
    # A group address event is no instance event of a device's list.
    assert all(e.id != ga_id for e in await store.list_events(db, individual_addresses={"1.1.5"}))
    assert [e.id for e in await store.list_events(db, group_address="1/2/3")] == [ga_id]
    await db.execute("DELETE FROM knx_diagnostic_events WHERE id = ?", (ga_id,))
    await db.commit()
    assert len(await store.list_events(db, adapter_instance_id=INSTANCE_A)) == 2
    assert {e.kind for e in await store.list_events(db, individual_addresses={"1.1.5"})} == {"k", "device_unreachable", "connection_lost"}
    assert len(await store.list_events(db, individual_addresses={"1.1.5"}, include_instance_events=False)) == 2
    assert [e.kind for e in await store.list_events(db, individual_addresses=set())] == ["connection_lost"]
    assert await store.list_events(db, individual_addresses=set(), include_instance_events=False) == []
    assert len(await store.list_events(db, kind="device_unreachable")) == 1
    await store.insert_buckets(db, INSTANCE_A, [Bucket(T0 - timedelta(days=8)), Bucket(T0)])
    monkeypatch.setattr(store, "EVENT_MAX_ROWS", 2)
    await store.prune(db, T0)
    remaining = await store.list_events(db)
    assert len(remaining) == 2 and all(e.ts == T0.isoformat() for e in remaining)
    assert [b.bucket_start for b in await store.bus_history(db, INSTANCE_A, T0 - timedelta(days=30))] == [T0.isoformat()]


async def test_store_check_state_round_trip(db):
    state = CheckState(state=ActiveState.REACHABLE, last_method=MonitoringMethod.PA_CHECK, last_checked_at=T0, next_check_at=T0)
    ga_state = CheckState(state=ActiveState.SUSPECT, last_method=MonitoringMethod.GA_READ)
    await store.save_check_states(db, {PA5: state, ("pa", "1.1.6"): CheckState()}, T0)
    await store.save_check_states(db, {GA3: ga_state}, T0)  # only group addresses
    loaded = await store.load_check_states(db)
    assert loaded[PA5].last_method is MonitoringMethod.PA_CHECK and loaded[PA5].last_checked_at == T0
    assert loaded[("pa", "1.1.6")].last_method is None and loaded[("pa", "1.1.6")].last_checked_at is None
    assert loaded[GA3].state is ActiveState.SUSPECT and loaded[GA3].last_method is MonitoringMethod.GA_READ


async def test_group_address_triggers_protect_the_new_columns(db):
    with pytest.raises(Exception, match="interner Schreibweise"):
        await store.save_ga_monitoring(db, "1/515", G(), T0)
    with pytest.raises(Exception, match="interner Schreibweise"):
        await store.save_check_states(db, {("ga", "2563"): CheckState()}, T0)
    with pytest.raises(Exception, match="interner Schreibweise"):
        await store.insert_event(db, DiagnosticEventOut.model_construct(**{**_event(T0).model_dump(), "group_address": "2563"}))


async def test_start_twice_keeps_one_loop(service):
    await service.start()
    task = service._task
    await service.start()
    assert service._task is task
    await service.stop()


async def test_tick_without_due_flush_or_prune(service, monkeypatch):
    calls = []

    async def counting_prune(db_, now):
        calls.append("prune")

    monkeypatch.setattr(store, "prune", counting_prune)
    monkeypatch.setattr(service_mod.time, "monotonic", lambda: 5.0)  # a freshly booted host
    await service.tick()
    await service.tick()
    assert calls == ["prune"]


async def test_resolve_instance_skips_observations_of_stopped_instances(service):
    diag_a, _, _ = attach(service, INSTANCE_A)
    diag_b, _, _ = attach(service, INSTANCE_B)
    diag_a.on_frame_in(frame("1.1.5"))
    service.detach(INSTANCE_A)
    assert service.resolve_instance(PA5, D()) is diag_b


async def test_reschedule_ignores_disabled_devices(service):
    attach(service)
    await service.set_monitoring("1.1.5", D(method="pa_check", enabled=False))
    service.on_connection_state(INSTANCE_A, True)
    assert service._check_states[PA5].next_check_at is None


async def test_reschedule_ignores_devices_of_other_instances(service):
    attach(service, INSTANCE_A)
    attach(service, INSTANCE_B)
    await service.set_monitoring("1.1.5", D(method="pa_check", enabled=True, adapter_instance_id=INSTANCE_B))
    service.on_connection_state(INSTANCE_A, True)
    assert service._check_states[PA5].next_check_at is None


async def test_unchanged_state_emits_no_event(service, db, clock):
    config = D(method="pa_check")
    ok = CheckOutcome(kind=OutcomeKind.SUCCESS, method=MonitoringMethod.PA_CHECK, code="ok")
    service._apply(PA5, config, ok, clock())
    service._apply(PA5, config, ok, clock())
    await drain(service)
    assert len(await store.list_events(db)) == 1


# ---------------------------------------------------------------------------
# Review of #1587
# ---------------------------------------------------------------------------


async def test_suspend_and_resume_rebuild_from_the_database(db):
    reset_knx_health()
    await suspend_knx_health()  # no service: nothing to do
    await resume_knx_health()
    svc = init_knx_health(db)
    await svc.start()
    await svc.set_ga_monitoring("1/2/3", G(method="ga_passive", enabled=True, passive_window_s=600))
    await suspend_knx_health()
    assert svc._task is None
    await db.execute("DELETE FROM knx_ga_monitoring")  # the restored database knows no watch
    await db.commit()
    await resume_knx_health()
    assert svc.ga_monitoring_for("1/2/3").method is MonitoringMethod.NONE and svc._task is not None
    await svc.stop()
    reset_knx_health()


async def test_a_regular_read_ends_the_diagnostic_marking_once_sent(service, monkeypatch):
    from xknx.dpt import DPTBinary
    from xknx.telegram.apci import GroupValueRead, GroupValueWrite

    diag, _, _ = attach(service)
    assert diag.observer_installed
    monkeypatch.setattr(service_mod.time, "monotonic", lambda: 100.0)
    diag.diag_read_until["1/2/3"] = 101.0
    diag.regular_read_queued("1/2/3")  # still in the queue: it cannot have been answered yet
    assert diag.diagnostic_response_window("1/2/3") is True
    assert diag.is_diagnostic_outgoing(Telegram(destination_address=GroupAddress("1/2/4"), payload=GroupValueRead())) is False
    assert diag.is_diagnostic_outgoing(Telegram(destination_address=GroupAddress("1/2/3"), payload=GroupValueWrite(DPTBinary(1)))) is False
    assert diag.diagnostic_response_window("1/2/3") is True  # another address or a write keeps the marking
    read = Telegram(destination_address=GroupAddress("1/2/3"), payload=GroupValueRead())
    assert diag.is_diagnostic_outgoing(read) is False
    assert diag.diagnostic_response_window("1/2/3") is True  # being sent: not out yet
    diag.on_send_done(read, None)
    assert diag.diagnostic_response_window("1/2/3") is False


async def test_without_observer_a_queued_regular_read_ends_the_marking(service, monkeypatch):
    diag, _, _ = attach(service)
    diag.observer_installed = False  # the send is not seen: the marking ends on queueing
    monkeypatch.setattr(service_mod.time, "monotonic", lambda: 100.0)
    diag.diag_read_until["1/2/3"] = 101.0
    diag.regular_read_queued("1/2/3")
    assert diag.diagnostic_response_window("1/2/3") is False


async def test_the_marking_ends_shortly_after_the_check(service, monkeypatch):
    diag, _, xknx = attach(service)
    monkeypatch.setattr(service_mod.time, "monotonic", lambda: 100.0)
    await service.set_ga_monitoring("1/2/3", G(method="ga_read", timeout_s=30.0))

    async def answer():
        await send_next(diag, xknx)
        assert diag.diag_read_until["1/2/3"] == 100.0 + 30.0 + service_mod.DIAGNOSTIC_RESPONSE_GRACE_S
        diag.on_frame_in(frame("1.1.5", "1/2/3", apci="GroupValueResponse"))

    responder = asyncio.ensure_future(answer())
    await service.check_ga_now("1/2/3")
    await responder
    assert diag.diag_read_until["1/2/3"] == 100.0 + service_mod.DIAGNOSTIC_RESPONSE_GRACE_S


async def test_the_marking_is_kept_when_a_regular_read_ended_it_meanwhile(service):
    diag, _, xknx = attach(service)
    await service.set_ga_monitoring("1/2/3", G(method="ga_read", timeout_s=1.0))

    async def answer():
        from xknx.telegram.apci import GroupValueRead

        await send_next(diag, xknx)
        read = Telegram(destination_address=GroupAddress("1/2/3"), payload=GroupValueRead())
        diag.is_diagnostic_outgoing(read)
        diag.on_send_done(read, None)
        diag.on_frame_in(frame("1.1.5", "1/2/3", apci="GroupValueResponse"))

    responder = asyncio.ensure_future(answer())
    outcome, _ = await service.check_ga_now("1/2/3")
    await responder
    assert outcome.code == "ok" and "1/2/3" not in diag.diag_read_until


async def test_passive_uses_the_pinned_interface(service, clock):
    a, _, _ = attach(service, INSTANCE_A)
    b, _, _ = attach(service, INSTANCE_B)
    service.on_connection_state(INSTANCE_A, True)
    service.on_connection_state(INSTANCE_B, True)
    await service.set_ga_monitoring(
        "1/2/3",
        G(method="ga_passive", enabled=True, passive_window_s=600, adapter_instance_id=INSTANCE_A, expected_source="1.1.5", fail_threshold=1),
    )
    clock.advance(seconds=700)
    a.on_frame_in(frame())
    clock.advance(seconds=1)
    b.on_frame_in(frame())  # a telegram through B neither overwrites A's nor wakes A's watch
    await service.tick()
    state = service.check_state_out(GA3)
    assert state.state is ActiveState.REACHABLE, (state.state, state.last_error_code)
    assert service.ga_last_seen("1/2/3") == (clock().isoformat(), "1.1.5")


async def test_passive_waits_a_window_after_reconnect(service, clock):
    diag, _, _ = attach(service)
    service.on_connection_state(INSTANCE_A, True)
    await service.set_ga_monitoring("1/2/3", G(method="ga_passive", enabled=True, passive_window_s=600, fail_threshold=1))
    diag.on_frame_in(frame())
    service.on_connection_state(INSTANCE_A, False)
    clock.advance(seconds=900)
    service.on_connection_state(INSTANCE_A, True)
    outcome, state = await service.check_ga_now("1/2/3")
    assert (outcome.code, state.alarm_active) == ("windowNotElapsed", False)
    clock.advance(seconds=600)
    outcome, _ = await service.check_ga_now("1/2/3")
    assert outcome.code == "notSeenInWindow"


async def test_a_telegram_before_a_short_gap_still_counts_within_the_window(service, clock):
    diag, _, _ = attach(service)
    service.on_connection_state(INSTANCE_A, True)
    await service.set_ga_monitoring("1/2/3", G(method="ga_passive", enabled=True, passive_window_s=600))
    diag.on_frame_in(frame())
    service.on_connection_state(INSTANCE_A, False)
    clock.advance(seconds=10)
    service.on_connection_state(INSTANCE_A, True)
    outcome, _ = await service.check_ga_now("1/2/3")
    assert outcome.code == "ok"


async def test_a_read_does_not_restore_a_removed_watch(service):
    diag, _, xknx = attach(service)
    await service.set_ga_monitoring("1/2/3", G(method="ga_read", enabled=True))
    check = asyncio.create_task(service.check_ga_now("1/2/3"))
    await asyncio.wait_for(send_next(diag, xknx), 1)
    await service.set_ga_monitoring("1/2/3", G())
    diag.on_frame_in(frame(apci="GroupValueResponse"))
    outcome, _ = await asyncio.wait_for(check, 1)
    assert outcome.code == "ok"
    state = service.check_state_out(GA3)
    assert state.state is ActiveState.UNKNOWN and state.next_check_at is None


async def test_a_scheduled_result_of_a_changed_watch_is_dropped(service):
    diag, _, xknx = attach(service)
    config = G(method="ga_read", enabled=True, timeout_s=1.0)
    await service.set_ga_monitoring("1/2/3", config)
    run = asyncio.create_task(service._run_scheduled(GA3, config, diag))
    await asyncio.wait_for(send_next(diag, xknx), 1)
    await service.set_ga_monitoring("1/2/3", G(method="ga_read", enabled=True, timeout_s=2.0))
    diag.on_frame_in(frame(apci="GroupValueResponse"))
    await asyncio.wait_for(run, 1)
    assert service.check_state_out(GA3).last_checked_at is None


async def test_a_repeated_descriptor_response_is_no_conflict(service, clock, monkeypatch):
    from xknx import XKNX
    from xknx.cemi.cemi_handler import CEMIHandler
    from xknx.telegram.apci import DeviceDescriptorResponse
    from xknx.telegram.tpci import TDataIndividual

    from tests.unit.test_knx_health_observer import _raw

    xknx = XKNX()
    service.attach(make_adapter(INSTANCE_A), xknx, "tunneling")
    repeats = {"value": (False, True)}

    async def reply(self, telegram):
        for repeated in repeats["value"]:
            self.handle_raw_cemi(
                _raw(
                    src="1.1.5",
                    dst=xknx.current_address,
                    tpci=TDataIndividual(),
                    payload=DeviceDescriptorResponse(descriptor=0, value=0x07B0),
                    repeated=repeated,
                )
            )

    monkeypatch.setattr(CEMIHandler, "send_telegram", reply)
    outcome, _ = await service.check_now("1.1.5")
    assert outcome.code == "ok" and len(outcome.responders) == 1
    repeats["value"] = (False, False)  # two devices answer on the same address
    clock.advance(seconds=60)  # past the rate limit of the instance
    outcome, _ = await service.check_now("1.1.5")
    assert outcome.code == "addressConflict" and len(outcome.responders) == 2


async def test_a_regular_read_after_a_check_still_propagates(service, monkeypatch):
    from unittest.mock import AsyncMock

    from xknx.dpt import DPTArray
    from xknx.telegram.apci import GroupValueResponse
    from xknx.telegram.telegram import TelegramDirection

    from obs.adapters.knx.adapter import KnxAdapter
    from obs.adapters.knx.dpt_registry import DPTRegistry
    from tests.adapters.conftest import make_binding

    bus = SimpleNamespace(publish=AsyncMock())
    adapter = KnxAdapter(event_bus=bus, config={"host": "127.0.0.1"})
    monkeypatch.setattr(adapter, "_bus_connected", lambda: True)
    dpt = DPTRegistry.get("DPT9.001")
    binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"}, direction="BOTH")
    adapter._ga_source_map["1/2/3"] = [(binding, dpt)]
    adapter._xknx = make_xknx()
    diag = service.attach(adapter, adapter._xknx, "tunneling")
    adapter._health_diag = diag

    def response():
        return Telegram(
            destination_address=GroupAddress("1/2/3"),
            source_address=IndividualAddress("1.1.5"),
            payload=GroupValueResponse(DPTArray(list(dpt.encoder(22.5)))),
            direction=TelegramDirection.INCOMING,
        )

    check = asyncio.create_task(service.check_ga_now("1/2/3"))
    await asyncio.wait_for(send_next(diag, adapter._xknx), 1)
    diag.on_frame_in(frame(apci="GroupValueResponse"))
    answer = received(diag, response())
    outcome, _ = await asyncio.wait_for(check, 1)
    assert outcome.code == "ok"
    await adapter._on_telegram(answer)  # the check's own answer: no logic, no propagation
    event = bus.publish.call_args.args[0]
    assert (event.suppress_action_triggers, event.suppress_write_propagation) == (True, True)

    await adapter._send_group_value_read("1/2/3")
    read = await asyncio.wait_for(adapter._xknx.telegrams.get(), 1)
    assert not diag.is_diagnostic_outgoing(read)
    diag.on_send_done(read, None)
    await adapter._on_telegram(received(diag, response()))
    event = bus.publish.call_args.args[0]
    assert (event.suppress_action_triggers, event.suppress_write_propagation) == (False, False)


async def test_a_queued_poll_does_not_release_the_diagnostic_reply(service, monkeypatch):
    from unittest.mock import AsyncMock

    from xknx.dpt import DPTArray
    from xknx.telegram.apci import GroupValueResponse
    from xknx.telegram.telegram import TelegramDirection

    from obs.adapters.knx.adapter import KnxAdapter
    from obs.adapters.knx.dpt_registry import DPTRegistry
    from tests.adapters.conftest import make_binding

    bus = SimpleNamespace(publish=AsyncMock())
    adapter = KnxAdapter(event_bus=bus, config={"host": "127.0.0.1"})
    monkeypatch.setattr(adapter, "_bus_connected", lambda: True)
    dpt = DPTRegistry.get("DPT9.001")
    binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"}, direction="BOTH")
    adapter._ga_source_map["1/2/3"] = [(binding, dpt)]
    adapter._xknx = make_xknx()
    diag = service.attach(adapter, adapter._xknx, "tunneling")
    adapter._health_diag = diag

    check = asyncio.create_task(service.check_ga_now("1/2/3"))
    first = await asyncio.wait_for(adapter._xknx.telegrams.get(), 1)
    assert diag.is_diagnostic_outgoing(first)
    await adapter._send_group_value_read("1/2/3")
    assert adapter._xknx.telegrams.qsize() == 1  # the regular read has not been sent

    diag.on_frame_in(frame(apci="GroupValueResponse"))
    answer = received(
        diag,
        Telegram(
            destination_address=GroupAddress("1/2/3"),
            source_address=IndividualAddress("1.1.5"),
            payload=GroupValueResponse(DPTArray(list(dpt.encoder(22.5)))),
            direction=TelegramDirection.INCOMING,
        ),
    )
    outcome, _ = await asyncio.wait_for(check, 1)
    assert outcome.code == "ok"
    await adapter._on_telegram(answer)
    event = bus.publish.call_args.args[0]
    assert (event.suppress_action_triggers, event.suppress_write_propagation) == (True, True)


async def test_a_descriptor_response_to_another_recipient_is_no_conflict(service, monkeypatch):
    from xknx import XKNX
    from xknx.cemi.cemi_handler import CEMIHandler
    from xknx.telegram.apci import DeviceDescriptorResponse
    from xknx.telegram.tpci import TDataIndividual

    from tests.unit.test_knx_health_observer import _raw

    xknx = XKNX()
    service.attach(make_adapter(INSTANCE_A), xknx, "tunneling")

    async def reply(self, telegram):
        for recipient, repeated in (
            (xknx.current_address, False),
            (IndividualAddress("1.1.200"), False),
            (xknx.current_address, True),
        ):
            self.handle_raw_cemi(
                _raw(
                    src="1.1.5",
                    dst=recipient,
                    tpci=TDataIndividual(),
                    payload=DeviceDescriptorResponse(descriptor=0, value=0x07B0),
                    repeated=repeated,
                )
            )

    monkeypatch.setattr(CEMIHandler, "send_telegram", reply)
    outcome, _ = await service.check_now("1.1.5")
    assert outcome.code == "ok", (outcome.code, len(outcome.responders))


@pytest.mark.parametrize("case", ["poll_fails", "reply_while_poll_fails", "poll_after_reply", "reply_before_diagnostic_send"])
async def test_responses_are_classified_at_receipt(service, monkeypatch, case):
    """Overlapping diagnostic and regular reads of one address, through the real xknx send and receive path."""
    from unittest.mock import AsyncMock

    from xknx import XKNX
    from xknx.cemi.const import CEMIMessageCode
    from xknx.dpt import DPTArray
    from xknx.exceptions import CommunicationError
    from xknx.telegram.apci import GroupValueResponse

    from obs.adapters.knx.adapter import KnxAdapter
    from obs.adapters.knx.dpt_registry import DPTRegistry
    from tests.adapters.conftest import make_binding
    from tests.unit.test_knx_health_observer import _raw

    bus = SimpleNamespace(publish=AsyncMock())
    adapter = KnxAdapter(event_bus=bus, config={"host": "127.0.0.1"})
    monkeypatch.setattr(adapter, "_bus_connected", lambda: True)
    dpt = DPTRegistry.get("DPT9.001")
    binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"}, direction="BOTH")
    adapter._ga_source_map["1/2/3"] = [(binding, dpt)]
    xknx = XKNX()
    adapter._xknx = xknx
    adapter._health_diag = service.attach(adapter, xknx, "tunneling")

    handler = xknx.cemi_handler
    response = GroupValueResponse(DPTArray(list(dpt.encoder(22.5))))
    sent = 0

    async def send_cemi(_):
        nonlocal sent
        sent += 1
        if sent == 2 and case == "reply_while_poll_fails":
            # The check's response arrives while the poll is still being sent, and that send fails.
            handler.handle_raw_cemi(_raw(payload=response))
        if sent == 2 and case in ("poll_fails", "reply_while_poll_fails"):
            raise CommunicationError("test interface refused to send")
        handler.handle_raw_cemi(_raw(CEMIMessageCode.L_DATA_CON))

    xknx.knxip_interface = SimpleNamespace(send_cemi=send_cemi)
    if case == "reply_before_diagnostic_send":
        await adapter._send_group_value_read("1/2/3")
        regular = await asyncio.wait_for(xknx.telegrams.get(), 1)
        await xknx.telegram_queue.process_telegram_outgoing(regular)
        check = asyncio.create_task(service.check_ga_now("1/2/3"))
        await asyncio.wait_for(xknx.telegrams.get(), 1)  # diagnostic queued, not sent
        handler.handle_raw_cemi(_raw(payload=response))
        incoming = await asyncio.wait_for(xknx.telegrams.get(), 1)
        await adapter._on_telegram(incoming)
        event = bus.publish.call_args.args[0]
        observed = (event.suppress_action_triggers, event.suppress_write_propagation)
        check_done, _ = await asyncio.wait({check}, timeout=0.1)
        check.cancel()
        await asyncio.gather(check, return_exceptions=True)
        assert (observed, bool(check_done)) == ((False, False), False)
        return

    check = asyncio.create_task(service.check_ga_now("1/2/3"))
    diagnostic = await asyncio.wait_for(xknx.telegrams.get(), 1)
    await xknx.telegram_queue.process_telegram_outgoing(diagnostic)

    if case == "poll_after_reply":
        handler.handle_raw_cemi(_raw(payload=response))
        incoming = await asyncio.wait_for(xknx.telegrams.get(), 1)
    await adapter._send_group_value_read("1/2/3")
    poll = await asyncio.wait_for(xknx.telegrams.get(), 1)
    if case in ("poll_fails", "reply_while_poll_fails"):
        with pytest.raises(CommunicationError):
            await xknx.telegram_queue.process_telegram_outgoing(poll)
        if case == "poll_fails":
            handler.handle_raw_cemi(_raw(payload=response))
        incoming = await asyncio.wait_for(xknx.telegrams.get(), 1)
    else:
        await xknx.telegram_queue.process_telegram_outgoing(poll)

    outcome, _ = await asyncio.wait_for(check, 1)
    assert outcome.code == "ok"
    await adapter._on_telegram(incoming)
    event = bus.publish.call_args.args[0]
    assert (event.suppress_action_triggers, event.suppress_write_propagation) == (True, True)


def regular_read(ga="1/2/3"):
    from xknx.telegram.apci import GroupValueRead

    return Telegram(destination_address=GroupAddress(ga), payload=GroupValueRead())


def group_response(ga="1/2/3"):
    from xknx.dpt import DPTBinary
    from xknx.telegram.apci import GroupValueResponse

    return Telegram(destination_address=GroupAddress(ga), payload=GroupValueResponse(DPTBinary(1)))


async def test_only_a_completed_regular_read_ends_the_marking(service):
    diag, _, _ = attach(service)
    diag.diag_read_until["1/2/3"] = until = time_after(30)
    read = regular_read()
    diag.is_diagnostic_outgoing(read)
    assert diag.diag_read_until["1/2/3"] == until  # being sent: the marking stays
    diag.on_send_done(read, "down")
    assert diag.diag_read_until["1/2/3"] == until and diag.regular_reads_sending == {}
    read = regular_read()
    diag.is_diagnostic_outgoing(read)
    diag.on_send_done(read, None)  # it went out: a response answers it too
    assert diag.diag_read_until == {}
    diag.on_send_done(regular_read(), None)  # a telegram never seen going out changes nothing
    diag.diag_read_until["1/2/3"] = until
    diag.on_send_done(regular_read(), None)
    assert diag.diag_read_until["1/2/3"] == until


@pytest.mark.parametrize("error,diagnostic", [("down", True), (None, False)])
async def test_a_response_during_a_regular_send_is_decided_by_its_outcome(service, error, diagnostic):
    diag, _, _ = attach(service)
    diag.diag_read_until["1/2/3"] = time_after(30)
    diag.diag_read_until["1/2/4"] = time_after(30)
    first, second = regular_read(), regular_read()
    diag.is_diagnostic_outgoing(first)
    diag.is_diagnostic_outgoing(second)  # two reads of the address on their way out
    reply = received(diag, group_response())
    other = received(diag, group_response("1/2/4"))  # nothing being sent there: decided at once
    assert id(reply) in diag.undecided_responses and id(other) in diag.diagnostic_responses
    diag.is_diagnostic_outgoing(regular_read("1/2/4"))
    waiting = received(diag, group_response("1/2/4"))
    diag.on_send_done(first, error)
    assert id(reply) in diag.undecided_responses  # the other read is still on its way
    diag.on_send_done(second, error)
    assert list(diag.undecided_responses) == [id(waiting)]  # another address waits for its own read
    assert diag.is_diagnostic_response(reply, "1/2/3") is diagnostic


async def test_a_response_taken_before_the_send_ended_starts_no_logic(service, monkeypatch):
    diag, _, _ = attach(service)
    now = {"value": 100.0}
    monkeypatch.setattr(service_mod.time, "monotonic", lambda: now["value"])
    diag.diag_read_until["1/2/3"] = 1000.0
    read = regular_read()
    diag.is_diagnostic_outgoing(read)
    early = received(diag, group_response())
    assert diag.is_diagnostic_response(early, "1/2/3") is True
    assert diag.is_diagnostic_response(early, "1/2/3") is False  # taken
    stale = received(diag, group_response())
    kept = received(diag, group_response())
    assert set(diag.undecided_responses) == {id(stale), id(kept)}  # both within their lifetime
    del diag.undecided_responses[id(kept)]
    now["value"] += service_mod.CLASSIFIED_RESPONSE_TTL_S + 1
    fresh = received(diag, group_response())  # never taken: the stale one is dropped
    assert list(diag.undecided_responses) == [id(fresh)]


def time_after(seconds: float) -> float:
    return service_mod.time.monotonic() + seconds


async def test_a_failed_check_read_restores_the_marking_and_ends_the_check(service):
    from obs.knx_health.checks import GroupReadWaiter

    diag, _, _ = attach(service)
    for before in (None, time_after(60)):
        if before is not None:
            diag.diag_read_until["1/2/3"] = before
        telegram = regular_read()
        waiter = GroupReadWaiter("1/2/3", None, 0.0)
        diag.diag_telegrams[id(telegram)] = (telegram, waiter, 30.0)
        assert diag.is_diagnostic_outgoing(telegram) is True
        diag.on_send_done(telegram, "down")
        assert diag.diag_read_until.get("1/2/3") == before
        assert waiter.send_error == "down" and waiter.expected_seen.is_set()
    telegram = regular_read()
    waiter = GroupReadWaiter("1/2/3", None, 0.0)
    diag.diag_telegrams[id(telegram)] = (telegram, waiter, 30.0)
    diag.is_diagnostic_outgoing(telegram)
    diag.on_send_done(telegram, None)
    assert waiter.send_error is None and diag.diagnostic_response_window("1/2/3")


async def test_a_check_read_that_fails_to_send_is_blocked(service):
    diag, _, xknx = attach(service)
    await service.set_ga_monitoring("1/2/3", G(method="ga_read", timeout_s=1.0))
    sender = asyncio.ensure_future(send_next(diag, xknx, error="interface down"))
    outcome, check = await service.check_ga_now("1/2/3")
    await sender
    assert (outcome.kind, outcome.code) == (OutcomeKind.BLOCKED, "sendFailed")
    assert outcome.params == {"group_address": "1/2/3", "error": "interface down"}
    assert check.state is ActiveState.BLOCKED and diag.ga_waiters == {}


async def test_a_check_read_never_sent_is_blocked_and_leaves_a_marking_alone(service):
    diag, _, xknx = attach(service)
    await service.set_ga_monitoring("1/2/3", G(method="ga_read", timeout_s=1.0))
    diag.diag_read_until["1/2/3"] = until = time_after(60)  # another check's marking
    outcome, _ = await service.check_ga_now("1/2/3")
    assert outcome.code == "sendFailed" and outcome.params["error"] == "not sent within the timeout"
    assert diag.diag_telegrams == {} and diag.diag_read_until["1/2/3"] == until
    late = await xknx.telegrams.get()
    assert diag.is_diagnostic_outgoing(late) is False  # sent after all: a plain read


async def test_without_observer_a_check_marks_its_address_on_queueing(service):
    diag, _, xknx = attach(service)
    diag.observer_installed = False
    await service.set_ga_monitoring("1/2/3", G(method="ga_read", timeout_s=1.0))

    async def answer():
        await xknx.telegrams.get()
        assert diag.diagnostic_response_window("1/2/3") and diag.ga_waiters["1/2/3"]
        diag.on_frame_in(frame("1.1.5", "1/2/3", apci="GroupValueResponse"))

    responder = asyncio.ensure_future(answer())
    outcome, _ = await service.check_ga_now("1/2/3")
    await responder
    assert outcome.code == "ok"
    reply = group_response()
    assert diag.is_diagnostic_response(reply, "1/2/3") is True  # the time window decides
    diag.diag_read_until.clear()
    assert diag.is_diagnostic_response(reply, "1/2/3") is False


async def test_received_responses_are_classified_once(service, monkeypatch):
    from xknx.dpt import DPTBinary
    from xknx.telegram.apci import GroupValueWrite

    diag, _, _ = attach(service)
    now = {"value": 100.0}
    monkeypatch.setattr(service_mod.time, "monotonic", lambda: now["value"])
    unmarked = received(diag, group_response())
    assert diag.is_diagnostic_response(unmarked, "1/2/3") is False
    diag.diag_read_until["1/2/3"] = 200.0
    write = received(diag, Telegram(destination_address=GroupAddress("1/2/3"), payload=GroupValueWrite(DPTBinary(1))))
    received(diag, Telegram(destination_address=IndividualAddress("1.1.5"), payload=group_response().payload))
    other = received(diag, group_response("1/2/4"))
    assert diag.diagnostic_responses == {}  # a write, an individual frame, another address
    reply = received(diag, group_response())
    assert diag.is_diagnostic_response(reply, "1/2/3") is True
    assert diag.is_diagnostic_response(reply, "1/2/3") is False  # taken
    assert not diag.is_diagnostic_response(write, "1/2/3") and not diag.is_diagnostic_response(other, "1/2/4")
    stale = received(diag, group_response())
    second = received(diag, group_response())  # two pending replies within their lifetime both stay
    assert set(diag.diagnostic_responses) == {id(stale), id(second)}
    del diag.diagnostic_responses[id(second)]
    now["value"] = 100.0 + service_mod.CLASSIFIED_RESPONSE_TTL_S + 1
    diag.diag_read_until["1/2/3"] = now["value"] + 10
    fresh = received(diag, group_response())  # never taken by the adapter: the stale one is dropped
    assert list(diag.diagnostic_responses) == [id(fresh)]
    assert diag.is_diagnostic_response(stale, "1/2/3") is False
