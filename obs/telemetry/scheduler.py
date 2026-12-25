"""Consent state and heartbeat of the opt-in usage statistics (issue #1237).

Requests go out only while the basic consent is given and the configuration
does not switch telemetry off (``telemetry.enabled: false``). One background
task sends everything, strictly one request after the other: a ``DELETE`` after
a withdrawn consent can therefore never be overtaken by a ping still in flight,
which would store the installation again.

A ping goes out right after activation and then every 24 h ± 2 h. A failed one
is logged on DEBUG and not repeated before the next regular one.

A deletion the server has not confirmed yet is stored together with the
withdrawal or ID reset that caused it. It is tried again after a restart and at
the ping interval until it succeeds. It is given up only after a failed attempt at
a time when the server has dropped the record itself.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

import obs
from obs.telemetry.identity import is_installation_id, new_installation_id
from obs.telemetry.payload import collect_basic_payload, collect_features_payload

logger = logging.getLogger(__name__)

SETTING_PREFIX = "telemetry."

PING_INTERVAL_SECONDS = 24 * 60 * 60
PING_JITTER_SECONDS = 2 * 60 * 60
REQUEST_TIMEOUT_SECONDS = 5.0
# The server drops a record by itself in the first daily run after 90 days without
# a ping. The extra week covers runs that failed.
DELETION_GIVE_UP_AFTER = timedelta(days=90 + 7)


@dataclass(frozen=True)
class TelemetryState:
    """The persisted part; every field is one ``telemetry.*`` row in ``app_settings``."""

    basic_consent: bool | None = None  # None: not asked yet
    features_consent: bool | None = None
    installation_id: str | None = None
    last_sent_at: datetime | None = None
    consent_prompt_shown_at: datetime | None = None
    # IDs the server still has to forget, each with the time that was asked for.
    pending_deletions: tuple[tuple[str, datetime], ...] = ()


_BOOLS = {"true": True, "false": False}


def _parse_datetime(raw: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _parse_deletions(raw: str) -> tuple[tuple[str, datetime], ...]:
    """``<id>@<time>`` entries separated by commas; damaged ones are skipped."""
    deletions = []
    for entry in raw.split(","):
        installation_id, _, since = entry.partition("@")
        requested_at = _parse_datetime(since)
        if is_installation_id(installation_id) and requested_at is not None:
            deletions.append((installation_id, requested_at))
    return tuple(deletions)


def _state_to_rows(state: TelemetryState) -> list[str]:
    """Alternating key and value; an unset field is stored as an empty string."""
    rows: list[str] = []
    for name, value in vars(state).items():
        if value is None:
            text = ""
        elif isinstance(value, bool):
            text = str(value).lower()
        elif isinstance(value, datetime):
            text = value.isoformat()
        elif isinstance(value, tuple):
            text = ",".join(f"{installation_id}@{since.isoformat()}" for installation_id, since in value)
        else:
            text = value
        rows += [SETTING_PREFIX + name, text]
    return rows


def _state_from_rows(rows: dict[str, str]) -> TelemetryState:
    installation_id = rows.get(SETTING_PREFIX + "installation_id")
    return TelemetryState(
        basic_consent=_BOOLS.get(rows.get(SETTING_PREFIX + "basic_consent", "")),
        features_consent=_BOOLS.get(rows.get(SETTING_PREFIX + "features_consent", "")),
        installation_id=installation_id if is_installation_id(installation_id) else None,
        last_sent_at=_parse_datetime(rows.get(SETTING_PREFIX + "last_sent_at", "")),
        consent_prompt_shown_at=_parse_datetime(rows.get(SETTING_PREFIX + "consent_prompt_shown_at", "")),
        pending_deletions=_parse_deletions(rows.get(SETTING_PREFIX + "pending_deletions", "")),
    )


class TelemetryService:
    def __init__(
        self,
        db: Any,
        *,
        endpoint: str,
        config_locked: bool,
        version: str,
        transport: httpx.AsyncBaseTransport | None = None,
        rng: random.Random | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._db = db
        self.endpoint = endpoint.rstrip("/")
        self.config_locked = config_locked
        self._version = version
        self._transport = transport
        self._rng = rng or random.Random()
        self._clock = clock
        self._state = TelemetryState()
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None

    @property
    def state(self) -> TelemetryState:
        return self._state

    @property
    def active(self) -> bool:
        return not self.config_locked and self._state.basic_consent is True

    @property
    def consent_prompt_due(self) -> bool:
        """Whether administrators still have to be asked — once, and not under a hard-off."""
        return not self.config_locked and self._state.basic_consent is None and self._state.consent_prompt_shown_at is None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def load(self) -> None:
        """Read the persisted state. An unreadable one counts as "no consent"."""
        try:
            rows = await self._db.fetchall("SELECT key, value FROM app_settings WHERE key LIKE 'telemetry.%'")
            self._state = _state_from_rows({row["key"]: row["value"] for row in rows})
        except Exception:
            logger.exception("Telemetry: could not read the persisted state — nothing is sent")

    def start(self) -> None:
        if self.config_locked:
            logger.info("Telemetry: disabled by config")
            return
        if self.active:
            logger.info("Telemetry: enabled → %s", self.endpoint)
        else:
            logger.info("Telemetry: disabled (opt-in)")
        logging.getLogger("httpx").addFilter(self._keep_log_record)
        self._task = asyncio.create_task(self._run(), name="telemetry")

    def _keep_log_record(self, record: logging.LogRecord) -> bool:
        """Drop httpx's INFO line per request: it would log the heartbeat and, for a DELETE, the ID."""
        return not any(str(arg).startswith(self.endpoint) for arg in record.args or ())

    async def stop(self) -> None:
        logging.getLogger("httpx").removeFilter(self._keep_log_record)
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._task = None

    async def keep_after_restore(self) -> None:
        """Write this installation's state back after a database restore.

        Neither a consent nor an ID may come from a backup: it can be older than
        a withdrawal, or come from another installation.
        """
        async with self._lock:
            await self._save(self._state)

    async def _save(self, state: TelemetryState) -> None:
        """Persist first, then switch over: a state that could not be stored never takes effect."""
        rows = _state_to_rows(state)
        placeholders = ",".join(["(?,?)"] * (len(rows) // 2))
        await self._db.execute_and_commit(f"INSERT OR REPLACE INTO app_settings (key, value) VALUES {placeholders}", rows)
        self._state = state

    # ------------------------------------------------------------------
    # Changes from the Admin GUI
    # ------------------------------------------------------------------

    async def set_consent(self, *, basic: bool, features: bool) -> TelemetryState:
        async with self._lock:
            before = self._state
            after = replace(
                before,
                basic_consent=basic,
                # Feature usage builds on the basic consent and falls with it (#1240).
                features_consent=basic and features,
                consent_prompt_shown_at=before.consent_prompt_shown_at or self._clock(),
            )
            if not basic:
                after = replace(after, installation_id=None, last_sent_at=None, pending_deletions=self._deletions_with_current_id())
            elif after.installation_id is None:
                after = replace(after, installation_id=new_installation_id())
            await self._save(after)
            if (before.installation_id, before.features_consent) != (after.installation_id, after.features_consent):
                self._wake.set()
            return after

    def _deletions_with_current_id(self) -> tuple[tuple[str, datetime], ...]:
        state = self._state
        if state.installation_id is None:
            return state.pending_deletions
        return (*state.pending_deletions, (state.installation_id, self._clock()))

    async def reset_id(self) -> TelemetryState:
        """Replace the ID; the server forgets the old one. Without consent there is none to replace."""
        async with self._lock:
            before = self._state
            if before.installation_id is None:
                return before
            await self._save(
                replace(before, installation_id=new_installation_id(), last_sent_at=None, pending_deletions=self._deletions_with_current_id())
            )
            self._wake.set()
            return self._state

    async def mark_prompt_seen(self) -> TelemetryState:
        async with self._lock:
            if self._state.consent_prompt_shown_at is None:
                await self._save(replace(self._state, consent_prompt_shown_at=self._clock()))
            return self._state

    # ------------------------------------------------------------------
    # Requests
    # ------------------------------------------------------------------

    async def build_payload(self, features: bool | None = None) -> dict[str, Any]:
        """The next ping. ``features`` previews a choice not saved yet; ``None`` is the stored one."""
        if features is None:
            features = self._state.basic_consent is True and self._state.features_consent is True
        payload = await asyncio.to_thread(collect_basic_payload, self._state.installation_id, self._version)
        if features:
            payload["features"] = await collect_features_payload(self._db)
        return payload

    def _interval_seconds(self) -> float:
        return PING_INTERVAL_SECONDS + self._rng.uniform(-PING_JITTER_SECONDS, PING_JITTER_SECONDS)

    def _initial_delay_seconds(self) -> float:
        """Continues the schedule across restarts, so a restart loop does not ping each time."""
        last = self._state.last_sent_at
        if last is None:
            return 0.0
        due = last + timedelta(seconds=self._interval_seconds())
        # The upper bound covers a clock that has been set back since the last ping.
        return min(max(0.0, (due - self._clock()).total_seconds()), PING_INTERVAL_SECONDS)

    async def _run(self) -> None:
        await self._send_deletions()  # left over from before the restart
        delay = self._initial_delay_seconds() if self.active else self._interval_seconds()
        while True:
            waiting = self.active or self._state.pending_deletions
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=delay if waiting else None)
            except TimeoutError:
                pass
            self._wake.clear()
            await self._send_deletions()
            if self.active:
                await self._ping()
            delay = self._interval_seconds()

    async def _send_deletions(self) -> None:
        for deletion in self._state.pending_deletions:
            installation_id, since = deletion
            deleted = await self._request("DELETE", f"/v1/installations/{installation_id}")
            if not deleted and self._clock() - since < DELETION_GIVE_UP_AFTER:
                continue
            async with self._lock:
                remaining = tuple(d for d in self._state.pending_deletions if d != deletion)
                try:
                    await self._save(replace(self._state, pending_deletions=remaining))
                except Exception:
                    # Still pending, so it is sent again: deleting twice does no harm.
                    logger.exception("Telemetry: could not store a finished deletion")

    async def _ping(self) -> None:
        try:
            payload = await self.build_payload()
        except Exception:
            logger.debug("Telemetry: could not build the payload", exc_info=True)
            return
        # A consent may have been withdrawn while the payload was collected. Every
        # such change wakes the loop, which then starts over with the new state.
        if not self.active or payload["installation_id"] != self._state.installation_id:
            return
        if "features" in payload and not self._state.features_consent:
            return
        if not await self._request("POST", "/v1/ping", json=payload):
            return
        async with self._lock:
            if payload["installation_id"] != self._state.installation_id:
                return
            try:
                await self._save(replace(self._state, last_sent_at=self._clock()))
            except Exception:
                logger.exception("Telemetry: could not store the time of the last ping")

    async def _request(self, method: str, path: str, json: dict[str, Any] | None = None) -> bool:
        try:
            async with httpx.AsyncClient(
                timeout=REQUEST_TIMEOUT_SECONDS, transport=self._transport, headers={"User-Agent": f"obs/{obs.__version__}"}
            ) as client:
                response = await client.request(method, f"{self.endpoint}{path}", json=json)
                response.raise_for_status()
        except (httpx.HTTPError, OSError) as exc:
            # Not str(exc): it can contain the URL and with it the installation ID.
            reason = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
            logger.debug("Telemetry: %s %s failed: %s", method, self.endpoint, reason)
            return False
        return True


# ---------------------------------------------------------------------------
# Application singleton
# ---------------------------------------------------------------------------

_service: TelemetryService | None = None


def get_optional_telemetry_service() -> TelemetryService | None:
    return _service


async def init_telemetry_service(db: Any, settings: Any) -> TelemetryService:
    global _service
    from obs.update.service import resolve_installed_version

    _service = TelemetryService(
        db,
        endpoint=str(settings.endpoint),
        config_locked=settings.enabled is False,
        version=resolve_installed_version(),
    )
    await _service.load()
    _service.start()
    return _service
