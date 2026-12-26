"""KNX health and bus diagnostics service (#1474).

One singleton (``init_knx_health`` / ``get_knx_health``) next to the adapters.
Every KNX adapter instance attaches on connect; its :class:`InstanceDiagnostics`
is the sink of the cEMI observer and keeps the instance's counters, so several
instances stay completely separate. The service owns:

* the passive observations (last seen per instance and physical address),
* the bus aggregation and its threshold events,
* the monitoring scheduler of devices (PA check) and group addresses (read,
  passive watch) — rate limit, jitter, startup delay, no catch-up, maintenance
  mode — and the manual "check now",
* persistence (batched every :data:`FLUSH_INTERVAL_S`) and retention.

Nothing here publishes a ``DataValueEvent``: diagnostics never travel on the
value path.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from obs.knx_health import store
from obs.knx_health.bus_stats import BusAggregator, ThresholdState, evaluate_thresholds
from obs.knx_health.capabilities import capability_matrix
from obs.knx_health.checks import GroupReadWaiter, discount_repeated_responses, ga_passive_outcome, ga_read_outcome, pa_check
from obs.knx_health.models import (
    ActiveState,
    CheckOutcome,
    CheckStateOut,
    DeviceMonitoringConfig,
    DiagnosticEventOut,
    GroupAddressMonitoringConfig,
    InstanceSettings,
    MonitoringConfig,
    MonitoringMethod,
    ObservationOut,
    OutcomeKind,
)
from obs.knx_health.monitoring import (
    ACTIVE_METHODS,
    DEVICE,
    GROUP_ADDRESS,
    CheckState,
    RateLimiter,
    Target,
    apply_outcome,
    first_due_after_connect,
    next_due,
)
from obs.knx_health.observer import FrameInfo, group_address_text, install_observer

logger = logging.getLogger(__name__)

TICK_S = 1.0
FLUSH_INTERVAL_S = 30.0
PRUNE_INTERVAL_S = 3600.0
# A GroupValueResponse on a group address read by a check is classified as a
# diagnostic response from the moment the check's read is sent until this long
# after the check ended, unless OBS sends a regular read of the address meanwhile.
DIAGNOSTIC_RESPONSE_GRACE_S = 2.0
# How long a response classified on receipt waits for the adapter to take it.
CLASSIFIED_RESPONSE_TTL_S = 60.0
# A check of a group address waits this long after a regular read of it was sent:
# every device on the address may answer that read, so the first response does not
# end the wait, and a late response must not count for the check.
REGULAR_READ_SETTLE_S = 2.0
# A queued regular read not seen going out within this time is given up (xknx dropped it).
QUEUED_READ_MAX_AGE_S = 10.0
# Retry interval while diagnostic and regular reads of one address wait for each other.
READ_COORDINATION_RETRY_S = 0.1
# Bound of the passive observation table held in memory per instance.
MAX_OBSERVED_SOURCES = 4096

# Outcome codes that describe OBS' own situation rather than the device. A
# manual check refused for one of them is returned but not folded into the state.
_PRECHECK_CODES = frozenset({"maintenance", "adapterDisconnected", "rateLimited", "noInstance"})


class InstanceDiagnostics:
    """Diagnostics of one KNX adapter instance; the cEMI observer reports here."""

    def __init__(self, service: KnxHealthService, instance_id: str, name: str, connection_type: str, now: datetime) -> None:
        self.service = service
        self.instance_id = instance_id
        self.name = name
        self.connection_type = connection_type
        self.adapter: Any = None
        self.xknx: Any = None
        self.running = False
        self.observer_installed = False
        # Sources observed through this instance, for the bound of the observation table.
        self.observed_sources = 0
        self.aggregator = BusAggregator(now)
        self.thresholds = ThresholdState()
        self.evidence: Counter = Counter()
        self.was_connected = False
        self.ready_at: datetime | None = None
        # Since when the bus is observed without a gap (the last connect): a passive
        # watch can only call a group address silent after one window from here.
        self.observing_since: datetime | None = None
        self.rate_limiter = RateLimiter(service.settings_for(instance_id).max_checks_per_minute)
        self.check_lock = asyncio.Lock()
        # Diagnostic group reads queued but not yet sent: id → (telegram, waiter, marking duration).
        self.diag_telegrams: dict[int, tuple[Any, GroupReadWaiter, float]] = {}
        # Check reads being sent, with the marking of their address before: restored if the send fails.
        self.diag_reads_sending: dict[int, tuple[Any, GroupReadWaiter, float | None]] = {}
        # Regular reads of OBS queued but not yet sent: id → (telegram, group address, queued at).
        self.regular_reads_queued: dict[int, tuple[Any, str, float]] = {}
        # Group address → when a regular read of it was sent; its responses are awaited for REGULAR_READ_SETTLE_S.
        self.regular_read_sent_at: dict[str, float] = {}
        # Responses classified as diagnostic on receipt, until the adapter takes them: id → (telegram, expiry).
        self.diagnostic_responses: dict[int, tuple[Any, float]] = {}
        self.diag_pa_pending: set[str] = set()
        # Descriptor responses of a pending PA check that are no repetition (cEMI repeat flag).
        self.pa_original_responses: Counter = Counter()
        self.ga_waiters: dict[str, list[GroupReadWaiter]] = {}
        self.diag_read_until: dict[str, float] = {}

    # -- state ---------------------------------------------------------------

    @property
    def settings(self) -> InstanceSettings:
        return self.service.settings_for(self.instance_id)

    def bus_connected(self) -> bool:
        adapter = self.adapter
        if adapter is None or not self.running:
            return False
        try:
            return bool(adapter._bus_connected())
        except Exception:  # noqa: BLE001 -- a half torn-down adapter simply counts as not connected
            return False

    # -- FrameSink -------------------------------------------------------------

    def on_frame_in(self, frame: FrameInfo) -> None:
        now = self.service.now()
        self.aggregator.roll(now)
        destination = frame.destination_group or frame.destination_individual or "broadcast"
        self.aggregator.record_frame(frame.source, destination, repeated=frame.repeated, hop_count=frame.hop_count, priority=frame.priority)
        self.evidence["frames"] += 1
        if frame.repeated:
            self.evidence["repeated_frames"] += 1
        self.service.observe(self, frame, now)
        if frame.apci == "DeviceDescriptorResponse" and not frame.repeated and frame.source in self.diag_pa_pending and self._addressed_to_us(frame):
            self.pa_original_responses[frame.source] += 1
        if frame.destination_group is not None:
            waiters = self.ga_waiters.get(frame.destination_group)
            if waiters:
                loop_now = asyncio.get_running_loop().time()
                for waiter in waiters:
                    if frame.data_secure and frame.apci == "SecureAPDU":
                        waiter.secure_seen = True
                    elif frame.apci == "GroupValueResponse":
                        waiter.offer(frame.source, loop_now)

    def _addressed_to_us(self, frame: FrameInfo) -> bool:
        """True for a frame addressed to the physical address of this instance.

        A device answering another client's descriptor read is no second responder
        of our PA check. Without a known own address every frame counts.
        """
        own = getattr(self.xknx, "current_address", None)
        return own is None or frame.destination_individual == str(own)

    def on_confirmation(self, error: bool) -> None:
        self.aggregator.roll(self.service.now())
        self.aggregator.count("confirmations")
        self.evidence["confirmations"] += 1
        if error:
            self.aggregator.count("confirmation_errors")
            self.evidence["confirmation_errors"] += 1

    def on_parse_error(self, unsupported: bool) -> None:
        self.aggregator.roll(self.service.now())
        self.aggregator.count("unsupported_frames" if unsupported else "parse_errors")

    def on_secure_undecodable(self, source: str | None) -> None:
        self.aggregator.roll(self.service.now())
        self.aggregator.count("secure_undecodable")

    def on_frame_out(self, diagnostic: bool) -> None:
        self.aggregator.roll(self.service.now())
        self.aggregator.count("frames_out")
        if diagnostic:
            self.aggregator.count("diagnostic_out")

    def on_send_failure(self, timeout: bool) -> None:
        self.aggregator.roll(self.service.now())
        self.aggregator.count("confirmation_timeouts" if timeout else "send_errors")

    def is_diagnostic_outgoing(self, telegram: Any) -> bool:
        """Called by the observer right before ``telegram`` is sent."""
        key = id(telegram)
        queued = self.diag_telegrams.pop(key, None)
        if queued is not None and queued[0] is telegram:
            _, waiter, hold_s = queued
            ga = waiter.group_address
            # The check's read goes on the bus now: only from here can a response answer it.
            self.diag_reads_sending[key] = (telegram, waiter, self.diag_read_until.get(ga))
            self.diag_read_until[ga] = time.monotonic() + hold_s
            waiter.started = asyncio.get_running_loop().time()
            self.ga_waiters.setdefault(ga, []).append(waiter)
            waiter.sent.set()
            return True
        destination = getattr(telegram, "destination_address", None)
        if destination is None:
            return False
        if type(destination).__name__ == "GroupAddress":
            if type(getattr(telegram, "payload", None)).__name__ == "GroupValueRead":
                self.regular_reads_queued.pop(key, None)
                self.regular_read_sent_at[group_address_text(destination)] = time.monotonic()
            return False
        return type(destination).__name__ == "IndividualAddress" and str(destination) in self.diag_pa_pending

    def on_send_done(self, telegram: Any, error: str | None) -> None:
        """Called by the observer once the send of ``telegram`` ended; ``error`` if it failed.

        A check read that was never sent cannot be answered: the marking of its
        address goes back to what it was before, and the check ends.
        """
        diagnostic = self.diag_reads_sending.pop(id(telegram), None)
        if diagnostic is not None and diagnostic[0] is telegram and error is not None:
            _, waiter, before = diagnostic
            if before is None:
                self.diag_read_until.pop(waiter.group_address, None)
            else:
                self.diag_read_until[waiter.group_address] = before
            waiter.send_error = error
            waiter.expected_seen.set()

    def on_telegram_received(self, telegram: Any) -> None:
        """Called by the observer for each received telegram, before xknx hands it on.

        A response is classified here, at receipt, and the classification stays
        with the telegram until the adapter takes it (:meth:`is_diagnostic_response`).
        Diagnostic and regular reads of one address never overlap
        (:meth:`regular_read_delay`, :meth:`regular_settle_delay`), so a response
        within the marking answers the check and any other answers a regular read.
        """
        destination = getattr(telegram, "destination_address", None)
        if type(getattr(telegram, "payload", None)).__name__ != "GroupValueResponse" or type(destination).__name__ != "GroupAddress":
            return
        ga = group_address_text(destination)
        if not self.diagnostic_response_window(ga):
            return
        now = time.monotonic()
        for key, (_, expiry) in list(self.diagnostic_responses.items()):
            if expiry < now:  # never taken by the adapter
                del self.diagnostic_responses[key]
        self.diagnostic_responses[id(telegram)] = (telegram, now + CLASSIFIED_RESPONSE_TTL_S)

    # -- coordination of diagnostic and regular reads of one address -------------

    def regular_read_delay(self, group_address: str) -> float:
        """Seconds a regular read of ``group_address`` has to wait for a check of it; 0 to send now.

        While a check's read is queued or its response may still come, a regular
        read would make every response ambiguous (a KNX response does not say
        which read it answers): it goes out after the check.
        """
        if any(waiter.group_address == group_address for _, waiter, _ in self.diag_telegrams.values()):
            return READ_COORDINATION_RETRY_S
        until = self.diag_read_until.get(group_address)
        if until is None:
            return 0.0
        return max(0.0, until - time.monotonic())

    def regular_read_queued(self, telegram: Any, group_address: str) -> None:
        """OBS queued a regular read (binding or periodic read) of ``group_address``.

        A check of the address waits until it was sent and answered
        (:meth:`regular_settle_delay`). Without the observer the send is not
        seen, so the queueing counts as sent.
        """
        now = time.monotonic()
        if self.observer_installed:
            self.regular_reads_queued[id(telegram)] = (telegram, group_address, now)
        else:
            self.regular_read_sent_at[group_address] = now

    def regular_settle_delay(self, group_address: str) -> float:
        """Seconds a check of ``group_address`` has to wait for a regular read of it; 0 to read now.

        The wait lasts the full settle time after the send: several devices may
        answer one read, so a first response says nothing about further ones.
        """
        now = time.monotonic()
        for key, (_, ga, queued_at) in list(self.regular_reads_queued.items()):
            if now - queued_at > QUEUED_READ_MAX_AGE_S:
                del self.regular_reads_queued[key]  # never sent: xknx dropped it
            elif ga == group_address:
                return READ_COORDINATION_RETRY_S
        sent_at = self.regular_read_sent_at.get(group_address)
        if sent_at is None:
            return 0.0
        remaining = sent_at + REGULAR_READ_SETTLE_S - now
        if remaining <= 0:
            self.regular_read_sent_at.pop(group_address, None)
            return 0.0
        return remaining

    # -- diagnostic responses --------------------------------------------------

    def is_diagnostic_response(self, telegram: Any, group_address: str) -> bool:
        """True for a GroupValueResponse that answers a check of OBS (#1474).

        The adapter then publishes the value without write propagation and
        without action triggers, so an active check never starts normal logic.
        With the cEMI observer the response was classified on receipt; without
        it only the time window of the address is known.
        """
        classified = self.diagnostic_responses.pop(id(telegram), None)
        if classified is not None and classified[0] is telegram:
            return True
        if self.observer_installed:
            return False
        return self.diagnostic_response_window(group_address)

    def diagnostic_response_window(self, group_address: str) -> bool:
        """True while a GroupValueResponse on ``group_address`` answers a check of OBS (#1474)."""
        until = self.diag_read_until.get(group_address)
        if until is None:
            return False
        if time.monotonic() <= until:
            return True
        self.diag_read_until.pop(group_address, None)
        return False


class KnxHealthService:
    def __init__(self, db: Any, *, now: Callable[[], datetime] | None = None, rng: random.Random | None = None) -> None:
        self._db = db
        self._now = now or (lambda: datetime.now(UTC))
        self._rng = rng or random.Random()
        self._instances: dict[str, InstanceDiagnostics] = {}
        self._settings: dict[str, InstanceSettings] = {}
        self._observations: dict[tuple[str, str], dict[str, Any]] = {}
        # PA → instance ids with an observation; keeps per-device lookups independent of the table size.
        self._instances_by_pa: dict[str, set[str]] = {}
        self._dirty_observations: set[tuple[str, str]] = set()
        self._monitoring: dict[Target, MonitoringConfig] = {}
        self._check_states: dict[Target, CheckState] = {}
        self._dirty_states: set[Target] = set()
        # Group address → last frame on any instance (time, instance, source), for display.
        self._ga_last_seen: dict[str, tuple[datetime, str, str]] = {}
        # Passive watches are judged per instance: (instance, group address) → last frame;
        # (instance, group address, expected source) → last frame of that source.
        self._watched_gas: set[str] = set()
        self._watched_ga_sources: set[tuple[str, str]] = set()
        self._ga_instance_last_seen: dict[tuple[str, str], datetime] = {}
        self._ga_source_last_seen: dict[tuple[str, str, str], datetime] = {}
        self._task: asyncio.Task | None = None
        self._check_tasks: set[asyncio.Task] = set()
        self._event_tasks: set[asyncio.Task] = set()
        # "Never": the first tick flushes and prunes, however young the monotonic clock is
        # (it starts near 0 on a freshly booted host).
        self._last_flush = float("-inf")
        self._last_prune = float("-inf")
        self._started = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def now(self) -> datetime:
        return self._now()

    async def start(self) -> None:
        await self.load()
        self._started = True
        if self._task is None or self._task.done():
            self._task = asyncio.ensure_future(self._loop())

    async def load(self) -> None:
        self._settings = await store.load_instance_settings(self._db)
        for row in await store.load_observations(self._db):
            key = (row["adapter_instance_id"], row["individual_address"])
            row["last_data_secure"] = bool(row["last_data_secure"])
            row["last_repeated"] = bool(row["last_repeated"])
            self._observations[key] = row
            self._instances_by_pa.setdefault(key[1], set()).add(key[0])
        self._monitoring = await store.load_monitoring(self._db)
        self._check_states = await store.load_check_states(self._db)
        for state in self._check_states.values():
            # Scheduling restarts after the startup delay; nothing is caught up.
            state.next_check_at = None
        self._rebuild_watched()

    async def stop(self) -> None:
        self._started = False
        tasks = [task for task in (self._task, *self._check_tasks, *self._event_tasks) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._task = None
        await self.flush()

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(TICK_S)
            try:
                await self.tick()
            except Exception:
                logger.exception("KNX diagnostics tick failed")

    async def tick(self) -> None:
        now = self.now()
        for diag in list(self._instances.values()):
            if diag.aggregator.roll(now):
                self._evaluate_bus(diag, now)
        self.schedule_checks(now)
        monotonic = time.monotonic()
        if monotonic - self._last_flush >= FLUSH_INTERVAL_S:
            self._last_flush = monotonic
            await self.flush()
        if monotonic - self._last_prune >= PRUNE_INTERVAL_S:
            self._last_prune = monotonic
            try:
                await store.prune(self._db, now)
            except Exception:
                logger.exception("KNX diagnostics: retention pruning failed")

    async def flush(self) -> None:
        """Persist dirty observations, check states and closed bus buckets."""
        now = self.now()
        try:
            dirty_obs, self._dirty_observations = self._dirty_observations, set()
            await store.upsert_observations(self._db, [self._observations[key] for key in dirty_obs if key in self._observations])
            dirty_states, self._dirty_states = self._dirty_states, set()
            await store.save_check_states(
                self._db, {target: self._check_states[target] for target in dirty_states if target in self._check_states}, now
            )
            for diag in list(self._instances.values()):
                await store.insert_buckets(self._db, diag.instance_id, diag.aggregator.take_pending())
        except Exception:
            logger.exception("KNX diagnostics: persisting failed")

    # ------------------------------------------------------------------
    # Adapter hooks
    # ------------------------------------------------------------------

    def settings_for(self, instance_id: str) -> InstanceSettings:
        return self._settings.get(instance_id) or InstanceSettings()

    def instance(self, instance_id: str) -> InstanceDiagnostics | None:
        return self._instances.get(instance_id)

    def attach(self, adapter: Any, xknx: Any, connection_type: str) -> InstanceDiagnostics:
        """Attach a freshly created xknx instance of ``adapter``; installs the cEMI observer."""
        instance_id = str(adapter._instance_id)
        diag = self._instances.get(instance_id)
        if diag is None:
            diag = InstanceDiagnostics(self, instance_id, adapter._instance_name, connection_type, self.now())
            self._instances[instance_id] = diag
            diag.observed_sources = sum(1 for observed_instance, _ in self._observations if observed_instance == instance_id)
        diag.name = adapter._instance_name
        diag.connection_type = connection_type
        diag.adapter = adapter
        diag.xknx = xknx
        diag.running = True
        diag.observer_installed = install_observer(xknx, diag)
        return diag

    def detach(self, instance_id: str) -> None:
        diag = self._instances.get(instance_id)
        if diag is None:
            return
        diag.running = False
        diag.xknx = None
        diag.ready_at = None
        diag.was_connected = False

    def on_connection_state(self, instance_id: str, connected: bool) -> None:
        """Connection state of an instance's bus connection (tunnel up/down, connect done/failed)."""
        diag = self._instances.get(instance_id)
        if diag is None:
            return
        now = self.now()
        if connected:
            diag.ready_at = now + timedelta(seconds=diag.settings.startup_delay_s)
            if not diag.was_connected:
                diag.observing_since = now
                if diag.evidence["connection_losses"]:
                    self._emit("connection_restored", "info", instance_id=instance_id)
            diag.was_connected = True
            self._reschedule_instance(diag)
        elif diag.was_connected:
            diag.was_connected = False
            diag.ready_at = None
            diag.observing_since = None
            diag.aggregator.roll(now)
            diag.aggregator.count("connection_losses")
            diag.evidence["connection_losses"] += 1
            self._emit("connection_lost", "warning", instance_id=instance_id)

    def forget_instance(self, instance_id: str) -> None:
        """Drop the in-memory state of a deleted adapter instance."""
        self._instances.pop(instance_id, None)
        self._settings.pop(instance_id, None)
        for key in [key for key in self._observations if key[0] == instance_id]:
            self._observations.pop(key, None)
            self._dirty_observations.discard(key)
            instance_ids = self._instances_by_pa.get(key[1], set())
            instance_ids.discard(instance_id)
            if not instance_ids:
                self._instances_by_pa.pop(key[1], None)
        self._ga_last_seen = {key: value for key, value in self._ga_last_seen.items() if value[1] != instance_id}
        self._ga_instance_last_seen = {key: value for key, value in self._ga_instance_last_seen.items() if key[0] != instance_id}
        self._ga_source_last_seen = {key: value for key, value in self._ga_source_last_seen.items() if key[0] != instance_id}
        # The database unpins with ON DELETE SET NULL; mirror it so the target falls back to automatic resolution.
        for target, config in self._monitoring.items():
            if config.adapter_instance_id == instance_id:
                self._monitoring[target] = config.model_copy(update={"adapter_instance_id": None})

    def forget_all(self) -> None:
        """Factory reset: drop every in-memory state (the tables were emptied by the caller)."""
        for instance_id in list(self._instances):
            self.forget_instance(instance_id)
        self._settings.clear()
        self._observations.clear()
        self._instances_by_pa.clear()
        self._dirty_observations.clear()
        self._monitoring.clear()
        self._check_states.clear()
        self._dirty_states.clear()
        self._ga_last_seen.clear()
        self._ga_instance_last_seen.clear()
        self._rebuild_watched()

    # ------------------------------------------------------------------
    # Passive observation
    # ------------------------------------------------------------------

    def observe(self, diag: InstanceDiagnostics, frame: FrameInfo, now: datetime) -> None:
        key = (diag.instance_id, frame.source)
        observation = self._observations.get(key)
        ts = now.isoformat()
        if observation is None:
            if diag.observed_sources >= MAX_OBSERVED_SOURCES:
                return
            diag.observed_sources += 1
            self._instances_by_pa.setdefault(frame.source, set()).add(diag.instance_id)
            observation = self._observations[key] = {
                "adapter_instance_id": diag.instance_id,
                "individual_address": frame.source,
                "first_seen_at": ts,
                "frame_count": 0,
            }
        observation.update(
            last_seen_at=ts,
            last_group_address=frame.destination_group,
            last_destination_individual=frame.destination_individual,
            last_apci=frame.apci,
            last_data_secure=frame.data_secure,
            last_repeated=frame.repeated,
            frame_count=int(observation.get("frame_count") or 0) + 1,
        )
        self._dirty_observations.add(key)
        ga = frame.destination_group
        if ga is not None:
            # Every group address, watched or not (bounded: the 16-bit address space), so a
            # new watch knows the last telegram at once and the overview can show it.
            self._ga_last_seen[ga] = (now, diag.instance_id, frame.source)
            self._ga_instance_last_seen[(diag.instance_id, ga)] = now
            if ga in self._watched_gas:
                if (ga, frame.source) in self._watched_ga_sources:
                    self._ga_source_last_seen[(diag.instance_id, ga, frame.source)] = now
                self._wake_passive(ga, frame.source, diag.instance_id, now)

    def _wake_passive(self, group_address: str, source: str, instance_id: str, now: datetime) -> None:
        """A telegram on a watched address settles a watch that is not yet known good at once.

        Without this, a watch that failed would stay failed until its next
        evaluation, a whole window later, although the address is alive again.
        """
        target = (GROUP_ADDRESS, group_address)
        config = self._monitoring[target]
        expected = getattr(config, "expected_source", None)
        if not config.active or (expected and expected != source) or config.adapter_instance_id not in (None, instance_id):
            return
        state = self._check_states.setdefault(target, CheckState())
        if state.state is not ActiveState.REACHABLE:
            state.next_check_at = now
            self._dirty_states.add(target)

    def observations_for(self, individual_address: str) -> list[ObservationOut]:
        result = []
        for instance_id in self._instances_by_pa.get(individual_address, ()):
            pa = individual_address
            row = self._observations[(instance_id, pa)]
            diag = self._instances.get(instance_id)
            result.append(
                ObservationOut(
                    adapter_instance_id=instance_id,
                    adapter_instance_name=diag.name if diag else None,
                    individual_address=pa,
                    first_seen_at=row["first_seen_at"],
                    last_seen_at=row["last_seen_at"],
                    last_group_address=row.get("last_group_address"),
                    last_destination_individual=row.get("last_destination_individual"),
                    last_apci=row.get("last_apci") or "",
                    last_data_secure=bool(row.get("last_data_secure")),
                    last_repeated=bool(row.get("last_repeated")),
                    frame_count=int(row.get("frame_count") or 0),
                )
            )
        result.sort(key=lambda item: item.last_seen_at, reverse=True)
        return result

    def observed_addresses(self) -> set[str]:
        return set(self._instances_by_pa)

    def stale_after_s(self, individual_address: str) -> int:
        config = self._monitoring.get((DEVICE, individual_address))
        if isinstance(config, DeviceMonitoringConfig) and config.stale_after_s:
            return int(config.stale_after_s)
        observations = self.observations_for(individual_address)
        instance_id = (config.adapter_instance_id if config else None) or (observations[0].adapter_instance_id if observations else None)
        if instance_id is None and len(self._instances) == 1:
            instance_id = next(iter(self._instances))
        return self.settings_for(instance_id).passive_stale_after_s if instance_id else InstanceSettings().passive_stale_after_s

    # ------------------------------------------------------------------
    # Monitoring configuration and state
    # ------------------------------------------------------------------

    def monitoring_for(self, individual_address: str) -> DeviceMonitoringConfig:
        config = self._monitoring.get((DEVICE, individual_address))
        return config if isinstance(config, DeviceMonitoringConfig) else DeviceMonitoringConfig()

    def ga_monitoring_for(self, group_address: str) -> GroupAddressMonitoringConfig:
        config = self._monitoring.get((GROUP_ADDRESS, group_address))
        return config if isinstance(config, GroupAddressMonitoringConfig) else GroupAddressMonitoringConfig()

    def monitored_group_addresses(self) -> list[str]:
        return sorted(address for kind, address in self._monitoring if kind == GROUP_ADDRESS)

    def ga_last_seen(self, group_address: str) -> tuple[str, str] | None:
        """Last frame seen on a group address since OBS started: (ISO time, source)."""
        seen = self._ga_last_seen.get(group_address)
        return (seen[0].isoformat(), seen[2]) if seen is not None else None

    def check_state_out(self, target: Target) -> CheckStateOut:
        state = self._check_states.get(target)
        if state is None:
            return CheckStateOut()
        return CheckStateOut(
            state=state.state,
            alarm_active=state.alarm_active,
            last_checked_at=state.last_checked_at.isoformat() if state.last_checked_at else None,
            last_success_at=state.last_success_at.isoformat() if state.last_success_at else None,
            response_ms=state.response_ms,
            consecutive_ok=state.consecutive_ok,
            consecutive_fail=state.consecutive_fail,
            last_method=state.last_method,
            last_error_code=state.last_error_code,
            last_error_params=state.last_error_params,
            next_check_at=state.next_check_at.isoformat() if state.next_check_at else None,
        )

    async def set_monitoring(self, individual_address: str, config: DeviceMonitoringConfig) -> DeviceMonitoringConfig:
        await store.save_device_monitoring(self._db, individual_address, config, self.now())
        self._remember(
            (DEVICE, individual_address),
            config,
            lambda previous: previous.method is not config.method,
        )
        return config

    async def set_ga_monitoring(self, group_address: str, config: GroupAddressMonitoringConfig) -> GroupAddressMonitoringConfig:
        target = (GROUP_ADDRESS, group_address)
        if not config.enabled and config.method is MonitoringMethod.NONE:
            # Switched off completely: nothing left to show in the overview.
            await store.delete_ga_monitoring(self._db, group_address)
            self._monitoring.pop(target, None)
            self._check_states.pop(target, None)
            self._dirty_states.discard(target)
            self._rebuild_watched()
            return config
        await store.save_ga_monitoring(self._db, group_address, config, self.now())
        self._remember(
            target,
            config,
            # Another method, expectation or window asks another question: its old answer would mislead.
            lambda previous: (
                previous.method is not config.method
                or getattr(previous, "expected_source", None) != config.expected_source
                or getattr(previous, "passive_window_s", None) != config.passive_window_s
            ),
        )
        return config

    def _remember(self, target: Target, config: MonitoringConfig, starts_new_series: Callable[[MonitoringConfig], bool]) -> None:
        previous = self._monitoring.get(target)
        self._monitoring[target] = config
        state = self._check_states.get(target)
        if state is None or previous is None or starts_new_series(previous):
            # A new method or expectation starts a fresh series; the old one described something else.
            state = self._check_states[target] = CheckState()
        state.next_check_at = None
        self._dirty_states.add(target)
        self._rebuild_watched()

    async def set_instance_settings(self, instance_id: str, settings: InstanceSettings) -> InstanceSettings:
        previous = self.settings_for(instance_id)
        await store.save_instance_settings(self._db, instance_id, settings, self.now())
        self._settings[instance_id] = settings
        diag = self._instances.get(instance_id)
        if diag is not None:
            diag.rate_limiter.max_per_minute = settings.max_checks_per_minute
        if previous.maintenance != settings.maintenance:
            self._emit("maintenance_on" if settings.maintenance else "maintenance_off", "info", instance_id=instance_id)
            if not settings.maintenance and diag is not None:
                # Leaving maintenance: no burst of everything that was due meanwhile.
                self._reschedule_instance(diag)
        return settings

    def _rebuild_watched(self) -> None:
        passive = [
            (address, config)
            for (kind, address), config in self._monitoring.items()
            if kind == GROUP_ADDRESS and isinstance(config, GroupAddressMonitoringConfig) and config.method is MonitoringMethod.GA_PASSIVE
        ]
        self._watched_gas = {address for address, _ in passive}
        self._watched_ga_sources = {(address, config.expected_source) for address, config in passive if config.expected_source}
        self._ga_source_last_seen = {key: value for key, value in self._ga_source_last_seen.items() if key[1:] in self._watched_ga_sources}

    def resolve_instance(self, target: Target, config: MonitoringConfig) -> InstanceDiagnostics | None:
        """Instance a target is checked through.

        Configured instance, else where the device (or the expected sender of a
        group address) was seen last, else the only running one.
        """
        if config.adapter_instance_id:
            diag = self._instances.get(config.adapter_instance_id)
            return diag if diag is not None and diag.running else None
        kind, address = target
        source = address if kind == DEVICE else getattr(config, "expected_source", None)
        if source:
            for observation in self.observations_for(source):
                diag = self._instances.get(observation.adapter_instance_id)
                if diag is not None and diag.running:
                    return diag
        running = [diag for diag in self._instances.values() if diag.running]
        return running[0] if len(running) == 1 else None

    def _reschedule_instance(self, diag: InstanceDiagnostics) -> None:
        ready_at = diag.ready_at or self.now()
        for target, config in self._monitoring.items():
            if not config.active:
                continue
            if self.resolve_instance(target, config) is not diag:
                continue
            state = self._check_states.setdefault(target, CheckState())
            state.next_check_at = first_due_after_connect(ready_at, config, self._rng, observing_since=diag.observing_since)
            self._dirty_states.add(target)

    # ------------------------------------------------------------------
    # Scheduler
    # ------------------------------------------------------------------

    def schedule_checks(self, now: datetime) -> None:
        """Start every due check the rate limit allows. Runs once per tick."""
        due: list[tuple[datetime, Target, MonitoringConfig, InstanceDiagnostics]] = []
        for target, config in self._monitoring.items():
            if not config.active:
                continue
            diag = self.resolve_instance(target, config)
            if diag is None or diag.settings.maintenance or diag.ready_at is None or not diag.bus_connected():
                continue
            state = self._check_states.setdefault(target, CheckState())
            if state.next_check_at is None:
                state.next_check_at = first_due_after_connect(max(diag.ready_at, now), config, self._rng, observing_since=diag.observing_since)
                self._dirty_states.add(target)
                continue
            if now < diag.ready_at or now < state.next_check_at:
                continue
            due.append((state.next_check_at, target, config, diag))
        due.sort(key=lambda item: (item[0], item[1]))
        for _, target, config, diag in due:
            if config.method is MonitoringMethod.GA_PASSIVE:
                self._apply(target, config, self._passive_outcome(target[1], config, diag, now), now, diag.instance_id)
                continue
            if diag.check_lock.locked() or not diag.rate_limiter.allows(now):
                continue
            diag.rate_limiter.note(now)
            task = asyncio.ensure_future(self._run_scheduled(target, config, diag))
            self._check_tasks.add(task)
            task.add_done_callback(self._check_tasks.discard)

    async def _run_scheduled(self, target: Target, config: MonitoringConfig, diag: InstanceDiagnostics) -> None:
        started_with = self._monitoring.get(target)
        outcome = await self._execute_guarded(target, config.method, config, diag)
        if self._monitoring.get(target) is started_with:
            self._apply(target, config, outcome, self.now(), diag.instance_id)

    def _passive_outcome(self, group_address: str, config: MonitoringConfig, diag: InstanceDiagnostics, now: datetime) -> CheckOutcome:
        """Judge a passive watch by what the instance it runs through has seen.

        A telegram within the window settles it at once. Silence is only a
        finding after one full window of observation on the current
        connection: a telegram from before a reconnect proves nothing about the
        gap, so until then the outcome is ``windowNotElapsed`` (blocked).
        """
        expected = getattr(config, "expected_source", None)
        last_seen = (
            self._ga_source_last_seen.get((diag.instance_id, group_address, expected))
            if expected
            else self._ga_instance_last_seen.get((diag.instance_id, group_address))
        )
        window_s = int(getattr(config, "passive_window_s", None) or 0)
        seen_in_window = last_seen is not None and (now - last_seen).total_seconds() <= window_s
        observed_s = (now - diag.observing_since).total_seconds() if diag.observing_since is not None else 0.0
        if not seen_in_window and observed_s < window_s:
            return CheckOutcome(
                kind=OutcomeKind.BLOCKED,
                method=MonitoringMethod.GA_PASSIVE,
                code="windowNotElapsed",
                params={"group_address": group_address, "window_s": window_s, "remaining_s": round(window_s - observed_s)},
            )
        return ga_passive_outcome(last_seen, window_s, now, group_address)

    def _apply(self, target: Target, config: MonitoringConfig, outcome: CheckOutcome, now: datetime, instance_id: str | None = None) -> None:
        """Fold an outcome into the target's state; events name the instance the check ran through."""
        kind, address = target
        state = self._check_states.setdefault(target, CheckState())
        transition = apply_outcome(state, outcome, config, now)
        if config.active:
            state.next_check_at = next_due(now, config, self._rng)
        self._dirty_states.add(target)
        # Device events carry the physical address, group address events the group address.
        prefix = "device" if kind == DEVICE else "ga"
        where: dict[str, Any] = {"individual_address": address} if kind == DEVICE else {"group_address": address}
        where["instance_id"] = instance_id
        if outcome.code == "addressConflict":
            self._emit("address_conflict", "warning", **where, params={"responses": len(outcome.responders)})
        if transition.alarm_raised:
            self._emit(
                f"{prefix}_unreachable",
                "error",
                **where,
                params={"method": outcome.method.value, "cause": outcome.code, "failures": state.consecutive_fail},
            )
        elif transition.alarm_cleared:
            self._emit(f"{prefix}_recovered", "info", **where, params={"method": outcome.method.value})
        elif transition.changed:
            self._emit(
                f"{prefix}_state_changed",
                "warning" if transition.current in (ActiveState.SUSPECT, ActiveState.BLOCKED, ActiveState.UNSUPPORTED) else "info",
                **where,
                params={"previous": transition.previous.value, "current": transition.current.value, "cause": outcome.code},
            )

    # ------------------------------------------------------------------
    # Checks
    # ------------------------------------------------------------------

    async def check_now(self, individual_address: str) -> tuple[CheckOutcome, CheckStateOut]:
        """Manual PA check of a device, whatever its scheduled monitoring is."""
        config = self.monitoring_for(individual_address)
        return await self._check_target((DEVICE, individual_address), config, MonitoringMethod.PA_CHECK)

    async def check_ga_now(self, group_address: str) -> tuple[CheckOutcome, CheckStateOut]:
        """Manual check of a group address: its configured method, a read by default."""
        config = self.ga_monitoring_for(group_address)
        method = config.method if config.method is not MonitoringMethod.NONE else MonitoringMethod.GA_READ
        return await self._check_target((GROUP_ADDRESS, group_address), config, method)

    async def _check_target(self, target: Target, config: MonitoringConfig, method: MonitoringMethod) -> tuple[CheckOutcome, CheckStateOut]:
        """Refusals for OBS' own situation are returned without touching the state."""
        diag = self.resolve_instance(target, config)
        now = self.now()
        refusal: str | None = None
        params: dict[str, Any] = {}
        if diag is None:
            refusal = "noInstance"
        elif diag.settings.maintenance:
            refusal = "maintenance"
        elif not diag.bus_connected():
            refusal = "adapterDisconnected"
        elif method in ACTIVE_METHODS and (diag.check_lock.locked() or not diag.rate_limiter.allows(now)):
            refusal = "rateLimited"
            params = {"retry_after_s": round(max(diag.rate_limiter.wait_s(now), 1.0), 1)}
        if refusal is not None:
            return CheckOutcome(kind=OutcomeKind.BLOCKED, method=method, code=refusal, params=params), self.check_state_out(target)
        assert diag is not None
        started_with = self._monitoring.get(target)
        if method is MonitoringMethod.GA_PASSIVE:
            outcome = self._passive_outcome(target[1], config, diag, now)
        else:
            diag.rate_limiter.note(now)
            outcome = await self._execute_guarded(target, method, config, diag)
        # A result is only taken over while it still answers the current configuration:
        # monitoring changed or removed during the wait asks another question.
        if outcome.code not in _PRECHECK_CODES and self._monitoring.get(target) is started_with:
            self._apply(target, config, outcome, self.now(), diag.instance_id)
        return outcome, self.check_state_out(target)

    async def _execute_guarded(self, target: Target, method: MonitoringMethod, config: MonitoringConfig, diag: InstanceDiagnostics) -> CheckOutcome:
        """Run a check; an unexpected failure is a blocked ``internalError``, never an exception for the caller."""
        try:
            return await self._execute(target, method, config, diag)
        except Exception as exc:
            logger.exception("KNX diagnostics: check of %s %s failed", *target)
            return CheckOutcome(kind=OutcomeKind.BLOCKED, method=method, code="internalError", params={"error": str(exc)})

    async def _execute(self, target: Target, method: MonitoringMethod, config: MonitoringConfig, diag: InstanceDiagnostics) -> CheckOutcome:
        async with diag.check_lock:
            if diag.xknx is None or not diag.bus_connected():
                return CheckOutcome(kind=OutcomeKind.BLOCKED, method=method, code="adapterDisconnected")
            address = target[1]
            if method is MonitoringMethod.PA_CHECK:
                diag.diag_pa_pending.add(address)
                diag.pa_original_responses.pop(address, None)
                try:
                    outcome = await pa_check(diag.xknx, address, config.timeout_s)
                finally:
                    diag.diag_pa_pending.discard(address)
                originals = diag.pa_original_responses.pop(address, 0)
                # Only the observer sees the repeat flag; without it every response counts.
                return discount_repeated_responses(outcome, originals) if diag.observer_installed else outcome
            return await self._ga_read(address, config, diag)

    async def _ga_read(self, ga: str, config: MonitoringConfig, diag: InstanceDiagnostics) -> CheckOutcome:
        from xknx.telegram import GroupAddress, Telegram
        from xknx.telegram.apci import GroupValueRead

        loop = asyncio.get_running_loop()
        # A regular read of the address still queued or awaiting its response goes first.
        deadline = loop.time() + config.timeout_s
        while (delay := diag.regular_settle_delay(ga)) > 0:
            if loop.time() >= deadline:
                return CheckOutcome(kind=OutcomeKind.BLOCKED, method=MonitoringMethod.GA_READ, code="busy", params={"group_address": ga})
            await asyncio.sleep(min(delay, READ_COORDINATION_RETRY_S))
        waiter = GroupReadWaiter(ga, getattr(config, "expected_source", None), loop.time())
        telegram = Telegram(destination_address=GroupAddress(ga), payload=GroupValueRead())
        hold_s = config.timeout_s + DIAGNOSTIC_RESPONSE_GRACE_S
        if diag.observer_installed:
            # Waiter and marking start once the read is sent (is_diagnostic_outgoing):
            # a check still in the queue takes no response.
            diag.diag_telegrams[id(telegram)] = (telegram, waiter, hold_s)
        else:
            diag.ga_waiters.setdefault(ga, []).append(waiter)
            diag.diag_read_until[ga] = time.monotonic() + hold_s
            waiter.sent.set()
        try:
            await diag.xknx.telegrams.put(telegram)
            try:
                await asyncio.wait_for(waiter.sent.wait(), timeout=config.timeout_s)
            except TimeoutError:
                waiter.send_error = "not sent within the timeout"
            else:
                try:
                    await asyncio.wait_for(waiter.expected_seen.wait(), timeout=config.timeout_s)
                except TimeoutError:
                    pass
        finally:
            remaining = [other for other in diag.ga_waiters.get(ga, []) if other is not waiter]
            if remaining:
                diag.ga_waiters[ga] = remaining
            else:
                diag.ga_waiters.pop(ga, None)
            queued = diag.diag_telegrams.get(id(telegram))
            if queued is not None and queued[0] is telegram:
                # Never sent: should it go out later, it is a plain read.
                diag.diag_telegrams.pop(id(telegram), None)
            # The check is over: only responses already on their way to the adapter stay marked.
            until = diag.diag_read_until.get(ga)
            if until is not None and waiter.sent.is_set():
                diag.diag_read_until[ga] = min(until, time.monotonic() + DIAGNOSTIC_RESPONSE_GRACE_S)
        return ga_read_outcome(waiter, config.timeout_s)

    # ------------------------------------------------------------------
    # Bus thresholds and events
    # ------------------------------------------------------------------

    def _evaluate_bus(self, diag: InstanceDiagnostics, now: datetime) -> None:
        settings = diag.settings
        summary = diag.aggregator.summary(now, 5)
        for kind, severity, params in evaluate_thresholds(
            summary,
            diag.thresholds,
            repeat_ratio_threshold=settings.repeat_ratio_threshold,
            repeat_min_frames=settings.repeat_min_frames,
            confirmation_error_threshold=settings.confirmation_error_threshold,
        ):
            destination = params.get("destination")
            self._emit(
                kind,
                severity,
                instance_id=diag.instance_id,
                individual_address=params.get("source"),
                group_address=destination if destination and "/" in str(destination) else None,
                params=params,
            )

    def _emit(
        self,
        kind: str,
        severity: str,
        *,
        instance_id: str | None = None,
        individual_address: str | None = None,
        group_address: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> None:
        event = DiagnosticEventOut(
            id=0,
            ts=self.now().isoformat(),
            adapter_instance_id=instance_id,
            kind=kind,
            severity=severity,  # type: ignore[arg-type]
            individual_address=individual_address,
            group_address=group_address,
            code=kind,
            params=params or {},
        )
        # Routine transitions are persisted and shown in the diagnostics; at INFO they flood the log (#1622).
        log = logger.warning if severity != "info" else logger.debug
        log("KNX diagnostics event %s instance=%s pa=%s ga=%s %s", kind, instance_id, individual_address, group_address, params or {})
        task = asyncio.ensure_future(self._store_event(event))
        self._event_tasks.add(task)
        task.add_done_callback(self._event_tasks.discard)

    async def _store_event(self, event: DiagnosticEventOut) -> None:
        try:
            await store.insert_event(self._db, event)
        except Exception:
            logger.exception("KNX diagnostics: storing event %s failed", event.kind)

    # ------------------------------------------------------------------
    # Read models
    # ------------------------------------------------------------------

    def instances(self) -> list[InstanceDiagnostics]:
        return list(self._instances.values())

    def capabilities_for(self, diag: InstanceDiagnostics) -> dict:
        return capability_matrix(diag.connection_type)


_service: KnxHealthService | None = None


def init_knx_health(db: Any) -> KnxHealthService:
    global _service
    _service = KnxHealthService(db)
    return _service


def get_knx_health() -> KnxHealthService:
    if _service is None:
        raise RuntimeError("KNX health service not initialized")
    return _service


def try_get_knx_health() -> KnxHealthService | None:
    return _service


def forget_knx_health_instance(instance_id: str) -> None:
    """Drop the in-memory diagnostics of a deleted adapter instance, if the service runs."""
    if _service is not None:
        _service.forget_instance(instance_id)


def forget_all_knx_health() -> None:
    """Factory reset: drop every in-memory diagnostics state, if the service runs."""
    if _service is not None:
        _service.forget_all()


async def suspend_knx_health() -> None:
    """Before a database restore: stop the service and persist what is pending."""
    if _service is not None:
        await _service.stop()


async def resume_knx_health() -> None:
    """After a database restore: rebuild every state from the restored database and start again."""
    if _service is not None:
        _service.forget_all()
        await _service.start()


def reset_knx_health() -> None:
    """Test helper: forget the singleton."""
    global _service
    _service = None
