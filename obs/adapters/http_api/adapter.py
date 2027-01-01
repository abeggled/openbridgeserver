"""HTTP_API adapter (#1615, RFC #1503): HTTP APIs described by a declarative profile.

An instance is a profile plus instance data (``base_url``, credentials). A
binding names a capability of the profile:

* ``poll`` reads a value, direction ``SOURCE``. Bindings on the same capability
  with the same parameters share one request; polls that send the same request
  at the same time share one answer, e.g. several values of one status file.
* ``command`` sends a request when its DataPoint is written, direction ``DEST``.

Guardrails of the RFC:

* The host comes from the instance only; redirects are not followed and every
  target passes ``obs/security/url_targets.py`` with a pinned address.
* Every poll interval is at least ``MIN_POLL_INTERVAL_S``; errors back off,
  ``429`` respects ``Retry-After``; answers are limited in size and time.
* An instance sends one request at a time: small devices on the local network
  often refuse a second connection while one is open.
* Secrets of the instance never reach a log line or a status text.
* The last answer of every poll is cached across restarts, so a restart does not
  spend the target's rate limit.

Time series (#1616): a poll with ``current_slot`` reads the entry whose slot
holds the current time. The stored answer is evaluated again at every slot
boundary and, for value paths with ``${date.*}``, at local midnight; a new
request still follows only ``interval_s`` and the limits above.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import date, tzinfo
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, Field, PrivateAttr, ValidationError, field_validator, model_validator

from obs.adapters.base import AdapterBase, AdapterDelegationCapability
from obs.adapters.http_api.cache import CachedResponse, ResponseCache
from obs.adapters.http_api.catalog import ProfileOrigin
from obs.adapters.http_api.profile import (
    IDENTIFIER_PATTERN,
    MIN_POLL_INTERVAL_S,
    Capability,
    CurrentSlot,
    HttpApiProfile,
    ProfileError,
    Scalar,
    check_values,
    parse_profile,
)
from obs.adapters.http_api.render import Context, RenderedRequest, mask, render_request, render_text, secret_values
from obs.adapters.http_api.series import (
    SeriesError,
    Slot,
    current_slot,
    local_date,
    next_boundary,
    next_midnight,
    read_slots,
)
from obs.adapters.registry import register
from obs.core.event_bus import ORIGIN_HTTP_API_CAPABILITY, DataValueEvent, EventOrigin, endpoint_address
from obs.core.json_path import extract_json_path
from obs.security.url_targets import UrlTargetBlockedError, build_pinned_url_targets

logger = logging.getLogger(__name__)

ADAPTER_TYPE = "HTTP_API"
HTTP_TIMEOUT_S = 15.0
MAX_RESPONSE_BYTES = 1_000_000
BACKOFF_BASE_S = 60.0
#: 60 s · 2**16 is far beyond the longest poll interval, so the backoff ends at the interval anyway.
BACKOFF_MAX_EXPONENT = 16
MAX_RETRY_AFTER_S = 86400.0
#: The time zone OBS assumes when none is configured, as the time switch and cron do.
DEFAULT_TIMEZONE = "Europe/Zurich"
# A poll whose request was answered this recently takes that answer instead of sending it again.
SHARED_ANSWER_WINDOW_S = 5.0

# Module seams: tests run the loop without waiting and against a mock transport.
_sleep = asyncio.sleep
_now = time.time
_client_factory = httpx.AsyncClient


class HttpApiAdapterConfig(BaseModel):
    base_url: str = Field(min_length=1, max_length=512)
    verify_tls: bool = True
    profile: dict[str, Any]
    values: dict[str, Scalar | None] = Field(default_factory=dict)
    #: The catalog entry the profile was taken from (#1627); None for a profile from a file or typed in.
    profile_origin: ProfileOrigin | None = None

    _parsed: HttpApiProfile = PrivateAttr()
    _values: dict[str, Any] = PrivateAttr()

    @field_validator("base_url")
    @classmethod
    def _base_url(cls, url: str) -> str:
        url = url.strip()
        try:
            parts = urlsplit(url)
            parts.port  # noqa: B018 - raises on an invalid port
        except ValueError as exc:
            raise ValueError(f"Invalid base URL: {exc}") from None
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("The base URL starts with http:// or https:// and names a host")
        if parts.username is not None or parts.password is not None:
            raise ValueError("Credentials go into the instance fields, not into the base URL")
        if parts.query or parts.fragment:
            raise ValueError("The base URL has no query or fragment")
        return url.rstrip("/")

    @model_validator(mode="after")
    def _profile_and_values(self) -> HttpApiAdapterConfig:
        self._parsed = parse_profile(self.profile)
        self._values = check_values(self._parsed.instance_fields, self.values, "values")
        return self

    @property
    def parsed_profile(self) -> HttpApiProfile:
        return self._parsed

    @property
    def resolved_values(self) -> dict[str, Any]:
        """Instance values with the profile's defaults filled in."""
        return self._values


class HttpApiBindingConfig(BaseModel):
    capability: str = Field(pattern=IDENTIFIER_PATTERN)
    params: dict[str, Scalar | None] = Field(default_factory=dict)


def secret_value_fields(config: dict[str, Any]) -> set[str]:
    """Names in ``config["values"]`` the stored profile marks secret; empty for an unreadable profile."""
    profile = config.get("profile")
    fields = profile.get("instance_fields") if isinstance(profile, dict) else None
    if not isinstance(fields, dict):
        return set()
    return {name for name, spec in fields.items() if isinstance(spec, dict) and spec.get("secret") is True}


def redact_secret_values(config: dict[str, Any], replacement: str) -> dict[str, Any]:
    """*config* with every secret instance value replaced; the profile says which are secret."""
    from obs.api.v1.redaction import redact_sensitive_fields

    values = config.get("values")
    if not isinstance(values, dict):
        return dict(config)
    return {**config, "values": redact_sensitive_fields(values, secret_value_fields(config), replacement)}


def check_binding(config: HttpApiBindingConfig, direction: str, profile: HttpApiProfile) -> tuple[Capability, dict[str, Any]]:
    """The capability a binding names, fitting its direction, and its resolved parameters."""
    capability = profile.capabilities.get(config.capability)
    if capability is None:
        raise ProfileError(f"The profile has no capability {config.capability!r}")
    expected = "SOURCE" if capability.kind == "poll" else "DEST"
    if direction != expected:
        raise ProfileError(f"{config.capability!r} is a {capability.kind}: direction {expected}")
    return capability, check_values(profile.binding_fields, config.params, "params")


#: Larger integer texts are refused: int() of "1e999999999" would build a billion-digit number.
MAX_INTEGER_TEXT_DIGITS = 308


def _integer_of_text(value: str) -> int:
    """An integer text exactly, also written as a decimal (``"9007199254740993.0"``) or with an exponent."""
    try:
        number = Decimal(value.strip())
    except InvalidOperation:
        raise ValueError(f"{value!r} is no number") from None
    if not number.is_finite() or number.adjusted() >= MAX_INTEGER_TEXT_DIGITS:
        raise ValueError(f"{value!r} is no integer in range")
    if number != number.to_integral_value():
        raise ValueError(f"{value!r} is no integer")
    return int(number)


def coerce(value: Any, data_type: str) -> Any:
    """The extracted value as the capability's data type; ``auto`` keeps the JSON value."""
    if data_type == "auto" or value is None:
        return value
    if data_type == "STRING":
        return value if isinstance(value, str) else json.dumps(value, separators=(",", ":"))
    if isinstance(value, (dict, list)):
        raise TypeError(f"A JSON {type(value).__name__} is no {data_type}")
    if data_type == "BOOLEAN":
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return value != 0
        text = str(value).strip().lower()
        if text in ("true", "on", "1", "yes"):
            return True
        if text in ("false", "off", "0", "no"):
            return False
        raise ValueError(f"{value!r} is no boolean")
    if isinstance(value, bool):
        raise TypeError(f"{value!r} is no number")
    if data_type == "INTEGER":
        # An integer stays exact: through float, 9007199254740993 would become ...992.
        if isinstance(value, int):
            return value
        if isinstance(value, str):
            return _integer_of_text(value)
    try:
        number = float(value)
    except OverflowError:
        # The message leaves the value out: str() of an int fails beyond 4300 digits.
        raise ValueError("The value is beyond the range of a number") from None
    if not math.isfinite(number):
        raise ValueError("The value is no finite number")
    if data_type == "FLOAT":
        return number
    if not number.is_integer():
        raise ValueError(f"{value!r} is no integer")
    return int(number)


class FetchError(Exception):
    """A request or its answer failed; ``code`` is the key under ``adapters.statusDetail``."""

    def __init__(self, code: str, detail: str, params: dict[str, Any] | None = None, *, retry_after: float | None = None) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.params = params or {}
        self.retry_after = retry_after


async def server_timezone() -> tzinfo:
    """The time zone configured under Settings (``app_settings.timezone``)."""
    from obs.db.database import get_db

    try:
        row = await get_db().fetchone("SELECT value FROM app_settings WHERE key='timezone'")
        return ZoneInfo(row["value"] if row else DEFAULT_TIMEZONE)
    # No database yet (RuntimeError), an unreadable row, an unknown zone name (ZoneInfoNotFoundError is a KeyError).
    except (RuntimeError, sqlite3.Error, KeyError, ValueError, TypeError) as exc:
        logger.warning("HTTP_API: time zone not readable (%s), using %s", exc, DEFAULT_TIMEZONE)
        return ZoneInfo(DEFAULT_TIMEZONE)


def _retry_after(header: str | None) -> float | None:
    if not header:
        return None
    header = header.strip()
    if header.isdigit():
        seconds = float(header)
    else:
        try:
            seconds = parsedate_to_datetime(header).timestamp() - _now()
        except (TypeError, ValueError, OverflowError):
            return None
    return min(max(seconds, 0.0), MAX_RETRY_AFTER_S)


def parse_answer(capability: Capability, body: bytes) -> Any:
    """The answer as the capability reads it: the text itself, or the parsed JSON."""
    if capability.response == "text":
        return body.decode("utf-8", errors="replace")
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        raise FetchError("httpApiInvalidJson", "The answer is no JSON") from None


def series_slots(selector: CurrentSlot, data: Any, context: Context, tz: tzinfo) -> list[Slot]:
    """The slots of the series a ``current_slot`` capability reads (#1616)."""
    spec = selector.slot
    rendered_spec = spec.model_copy(
        update={name: render_text(path, context) for name in ("start", "end", "duration_field") if (path := getattr(spec, name))}
    )
    try:
        return read_slots(data, [render_text(path, context) for path in selector.series_paths()], rendered_spec, tz)
    except SeriesError as exc:
        raise FetchError("httpApiSeriesInvalid", str(exc), {"error": str(exc)}) from None


def value_at(capability: Capability, data: Any, context: Context, slots: list[Slot], now: float) -> Any:
    """The value a parsed answer gives at *now*; *slots* are its series' slots, if it reads one."""
    if capability.response == "text":
        try:
            return coerce(data, capability.data_type)
        except (TypeError, ValueError) as exc:
            raise FetchError("httpApiValueType", str(exc), {"path": "", "type": capability.data_type}) from None
    if capability.current_slot is not None:
        slot = current_slot(slots, now)
        if slot is None:
            raise FetchError("httpApiNoCurrentData", "No entry of the series covers the current time: no current data")
        data, path = slot.entry, render_text(capability.current_slot.value, context)
    else:
        path = render_text(capability.value, context)
    try:
        raw = extract_json_path(data, path)
    except (KeyError, IndexError, TypeError, ValueError):
        raise FetchError("httpApiValueNotFound", f"No value at {path!r}", {"path": path}) from None
    try:
        return coerce(raw, capability.data_type)
    except (TypeError, ValueError) as exc:
        raise FetchError("httpApiValueType", str(exc), {"path": path, "type": capability.data_type}) from None


def evaluate_answer(capability: Capability, body: bytes, context: Context, tz: tzinfo, now: float) -> Any:
    """The value an answer gives at *now*, as a poll would deliver it; raises ``FetchError``."""
    data = parse_answer(capability, body)
    slots = series_slots(capability.current_slot, data, context, tz) if capability.current_slot is not None else []
    return value_at(capability, data, context, slots, now)


def group_key(capability_id: str, params: dict[str, Any]) -> str:
    """``<capability>:<hash of the parameters>``: one key per request a capability sends."""
    text = json.dumps(params, sort_keys=True, separators=(",", ":"))
    return f"{capability_id}:{hashlib.sha256(text.encode()).hexdigest()[:16]}"


def error_label(key: str) -> str:
    """The capability an error key of ``_errors`` names, as the status shows it."""
    return key.rsplit(":", 1)[0]


@dataclass
class PollGroup:
    """All bindings on one capability with the same parameters: one request for all of them."""

    capability_id: str
    capability: Capability
    params: dict[str, Any]
    bindings: list[Any] = field(default_factory=list)
    value: Any = None
    #: The last answer, evaluated again at slot boundaries and midnight (#1616).
    body: bytes | None = None
    #: The date the request of ``body`` named, None when it named none. Every evaluation of that
    #: answer reads it for this date, also at a later slot boundary or midnight (review #1619).
    body_date: float | None = None
    slots: list[Slot] = field(default_factory=list)
    #: The failure of the last fetch, until a fetch succeeds. An answer evaluated from the stored body
    #: keeps it as the status: a good value from the cache says nothing about the API (review #1619).
    fetch_error: FetchError | None = None

    @property
    def key(self) -> str:
        return group_key(self.capability_id, self.params)


@register
class HttpApiAdapter(AdapterBase):
    adapter_type = ADAPTER_TYPE
    # Delegated users may create the objects of a profile and link bindings (#1617);
    # changing the profile itself stays an admin's instance configuration.
    delegation_capabilities = frozenset({AdapterDelegationCapability.CREATE_DATAPOINT, AdapterDelegationCapability.LINK_BINDING})
    config_schema: type[BaseModel] = HttpApiAdapterConfig
    binding_config_schema: type[BaseModel] = HttpApiBindingConfig

    def __init__(self, event_bus: Any, config: dict | None = None, **kwargs: Any) -> None:
        super().__init__(event_bus, config, **kwargs)
        self._cfg: HttpApiAdapterConfig | None = None
        self._config_error = ""
        try:
            self._cfg = HttpApiAdapterConfig(**(config or {}))
        except (ValidationError, ProfileError, TypeError) as exc:
            self._config_error = str(exc)
        self._secrets = secret_values(self._cfg.parsed_profile, self._cfg.resolved_values) if self._cfg else []
        self._cache = ResponseCache(str(self._instance_id) if self._instance_id else None)
        self._tasks: list[asyncio.Task] = []
        self._groups: dict[str, PollGroup] = {}
        # One entry per poll group and per command with its parameters (see group_key): a channel that
        # answers must not clear the error of another channel of the same capability (review #1618).
        self._errors: dict[str, FetchError] = {}
        # Retry-After of a request, by fingerprint: a reload of the bindings must not send it early.
        self._holds: dict[str, tuple[float, FetchError]] = {}
        self._binding_issues: list[str] = []
        self._running = False
        self._tz: tzinfo = ZoneInfo(DEFAULT_TIMEZONE)
        # One request at a time per instance; polls with the same request share one answer.
        self._request_lock = asyncio.Lock()
        self._in_flight: dict[str, asyncio.Task[bytes]] = {}
        self._recent: dict[str, tuple[float, bytes]] = {}

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def connect(self) -> None:
        if self._cfg is None:
            logger.error("HTTP_API %s: invalid profile or configuration: %s", self._instance_name, self._mask(self._config_error))
            await self._publish_status(False, self._mask(self._config_error), "error", code="httpApiInvalidConfig")
            return
        self._tz = await server_timezone()
        self._running = True
        await self._refresh_status()

    async def disconnect(self) -> None:
        self._running = False
        await self._stop_tasks()
        await self._publish_status(False, "Getrennt", code="disconnected")

    async def _stop_tasks(self) -> None:
        tasks, self._tasks = [*self._tasks, *self._in_flight.values()], []
        for task in tasks:
            task.cancel()
        # A shared request may end in a FetchError before it sees the cancellation; nobody waits for it any more.
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _on_bindings_reloaded(self) -> None:
        await self._stop_tasks()
        self._groups = {}
        self._errors = {}
        self._binding_issues = []
        if self._cfg is None or not self._running:
            return
        profile = self._cfg.parsed_profile
        for binding in self._bindings:
            try:
                config = HttpApiBindingConfig(**binding.config)
                capability, params = check_binding(config, binding.direction, profile)
            except (ValidationError, ProfileError, TypeError) as exc:
                self._binding_issues.append(f"{binding.id}: {exc}")
                logger.warning("HTTP_API %s: binding %s skipped: %s", self._instance_name, binding.id, exc)
                continue
            if capability.kind != "poll":
                continue
            group = PollGroup(config.capability, capability, params)
            self._groups.setdefault(group.key, group).bindings.append(binding)
        for group in self._groups.values():
            self._tasks.append(asyncio.create_task(self._poll_loop(group), name=f"http-api-poll-{group.key}"))
        await self._refresh_status()

    # ------------------------------------------------------------------
    # Status
    # ------------------------------------------------------------------

    def _mask(self, text: str) -> str:
        return mask(text, self._secrets)

    async def _set_error(self, key: str, error: FetchError | None) -> None:
        before = self._errors.pop(key, None)
        if error is not None:
            self._errors[key] = error
        if (before.code if before else None) != (error.code if error else None):
            await self._refresh_status()

    async def _refresh_status(self) -> None:
        if not self._running:
            return
        if self._errors:
            labels = sorted({error_label(key) for key in self._errors})
            names = ", ".join(labels)
            first = self._errors[min(self._errors)]
            await self._publish_status(
                True,
                f"{len(labels)} Fähigkeit(en) mit Fehler: {names} — {first.detail}",
                "warning",
                code="httpApiCapabilityErrors",
                params={"count": len(labels), "capabilities": names, "error": first.detail},
            )
        elif self._binding_issues:
            await self._publish_status(
                True,
                f"{len(self._binding_issues)} ungültige Verknüpfung(en)",
                "warning",
                code="httpApiBindingIssues",
                params={"count": len(self._binding_issues), "examples": "; ".join(self._binding_issues[:3])},
            )
        else:
            profile = self._cfg.parsed_profile if self._cfg else None
            name = profile.name if profile else ""
            version = profile.version if profile else ""
            await self._publish_status(True, f"Profil {name} {version}", code="httpApiReady", params={"profile": name, "version": version})

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------

    def _today(self, now: float | None = None) -> date:
        return local_date(_now() if now is None else now, self._tz)

    def _context(self, params: dict[str, Any], now: float | None = None, **value: Any) -> Context:
        assert self._cfg is not None
        return Context(self._cfg.resolved_values, params, today=self._today(now), **value)

    def _render(self, capability: Capability, params: dict[str, Any], now: float | None = None, **value: Any) -> RenderedRequest:
        assert self._cfg is not None
        return render_request(self._cfg.base_url, self._cfg.parsed_profile, capability, self._context(params, now, **value))

    async def _send(self, rendered: RenderedRequest, *, repeatable: bool) -> bytes:
        """Send *rendered* to the pinned target and return the body of a 2xx answer.

        *repeatable*: the request only reads (a poll), so it may go to the next resolved address after
        it might have arrived. A command never does, whatever its method: devices that switch on a GET
        exist, and a lost answer must not trigger an increment or a pulse twice.
        """
        assert self._cfg is not None
        try:
            pinned_urls, host_headers, extensions = await asyncio.to_thread(build_pinned_url_targets, rendered.url, preserve_userinfo=False)
        except UrlTargetBlockedError as exc:
            raise FetchError("httpApiTargetBlocked", self._mask(exc.decision.reason), {"host": exc.decision.host}) from None
        except ValueError as exc:
            raise FetchError("httpApiTargetBlocked", self._mask(str(exc)), {"host": urlsplit(rendered.url).hostname or ""}) from None
        headers = {**rendered.headers, **host_headers}
        last_error: Exception | None = None
        async with self._request_lock, _client_factory(verify=self._cfg.verify_tls, timeout=HTTP_TIMEOUT_S, follow_redirects=False) as client:
            for url in pinned_urls:
                try:
                    return await self._exchange(client, rendered, url, headers, extensions)
                except httpx.DecodingError as exc:
                    # The answer arrived, but its encoding (e.g. a broken gzip) does not decode.
                    detail = self._mask(f"{type(exc).__name__}: {exc}")
                    raise FetchError("httpApiUndecodable", detail, {"error": detail}) from None
                except httpx.TransportError as exc:
                    last_error = exc
                    # The next resolved address may answer: always when the request cannot have arrived.
                    if not repeatable and not isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
                        break
        detail = self._mask(f"{type(last_error).__name__}: {last_error}")
        raise FetchError("httpApiUnreachable", detail, {"error": detail})

    async def _exchange(self, client: Any, rendered: RenderedRequest, url: str, headers: dict[str, str], extensions: dict[str, str]) -> bytes:
        async with client.stream(
            rendered.method,
            url,
            params=rendered.query,
            headers=headers,
            content=rendered.content,
            auth=rendered.basic_auth,
            extensions=extensions,
        ) as response:
            status = response.status_code
            if status == 429:
                raise FetchError("httpApiRateLimited", "HTTP 429", {"status": status}, retry_after=_retry_after(response.headers.get("retry-after")))
            if 300 <= status < 400:
                raise FetchError("httpApiRedirect", f"HTTP {status}: redirects are not followed", {"status": status})
            if status in (401, 403):
                raise FetchError("httpApiUnauthorized", f"HTTP {status}", {"status": status})
            if not 200 <= status < 300:
                raise FetchError("httpApiHttpError", f"HTTP {status}", {"status": status})
            declared = response.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > MAX_RESPONSE_BYTES:
                raise FetchError("httpApiResponseTooLarge", f"> {MAX_RESPONSE_BYTES} bytes", {"limit": MAX_RESPONSE_BYTES})
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise FetchError("httpApiResponseTooLarge", f"> {MAX_RESPONSE_BYTES} bytes", {"limit": MAX_RESPONSE_BYTES})
            return bytes(body)

    # ------------------------------------------------------------------
    # Poll
    # ------------------------------------------------------------------

    async def _fetch(self, rendered: RenderedRequest, fingerprint: str) -> bytes:
        """The answer to a poll's request: polls sending the same request at the same time share one."""
        recent = self._recent.get(fingerprint)
        if recent is not None and _now() - recent[0] < SHARED_ANSWER_WINDOW_S:
            return recent[1]
        task = self._in_flight.get(fingerprint)
        if task is None:
            task = asyncio.create_task(self._send_shared(rendered, fingerprint), name=f"http-api-fetch-{fingerprint[:16]}")
            self._in_flight[fingerprint] = task
        # Shielded: a poll that stops must not cancel the request the other polls wait for.
        return await asyncio.shield(task)

    async def _send_shared(self, rendered: RenderedRequest, fingerprint: str) -> bytes:
        try:
            body = await self._send(rendered, repeatable=True)
        finally:
            self._in_flight.pop(fingerprint, None)
        now = _now()
        self._recent = {key: entry for key, entry in self._recent.items() if now - entry[0] < SHARED_ANSWER_WINDOW_S}
        self._recent[fingerprint] = (now, body)
        return body

    async def _poll_loop(self, group: PollGroup) -> None:
        interval = float(max(group.capability.interval_s or MIN_POLL_INTERVAL_S, MIN_POLL_INTERVAL_S))
        try:
            rendered = self._render(group.capability, group.params)
            # The value and series paths depend on the same values as the request: e.g. ${instance.channel}
            # of an optional field left empty fails here once, not on every answer (review #1618).
            # ${date.*} always renders, so today's date stands for every later one.
            context = self._context(group.params)
            for text in group.capability.value_paths():
                if text:
                    render_text(text, context)
        except ProfileError as exc:
            await self._set_error(group.key, FetchError("httpApiInvalidRequest", self._mask(str(exc)), {"error": self._mask(str(exc))}))
            await self._publish_bindings(group, None, "bad")
            return
        next_fetch = _now()
        cached = await self._cache.load(group.key)
        if cached is not None and cached.fingerprint == rendered.fingerprint():
            group.body = cached.body
            group.body_date = cached.fetched_at if group.capability.request_uses_date() else None
            await self._deliver(group)
            next_fetch += min(max(0.0, interval - (next_fetch - cached.fetched_at)), interval)
        hold = self._holds.get(rendered.fingerprint())
        if hold is not None and hold[0] > _now():
            await self._set_error(group.key, hold[1])
            next_fetch = max(next_fetch, hold[0])
        failures = 0
        # The time the last value was evaluated for. A sleep may end a moment before it: the next
        # boundary counts from there, or the slot just delivered would come again (review #1619).
        evaluated_for = _now()
        while True:
            now = _now()
            boundary = self._next_reevaluation(group, max(now, evaluated_for))
            wake = next_fetch if boundary is None else min(boundary, next_fetch)
            refetch = wake >= next_fetch
            if wake > now:
                await _sleep(wake - now)
            if not refetch:
                # The stored answer, at a slot boundary or midnight. Evaluated for the boundary itself:
                # a sleep that ends a moment early must not deliver the slot that just ended again.
                evaluated_for = max(_now(), wake)
                await self._deliver(group, evaluated_for)
                continue
            # The templates rendered once already; only ${date.*} can move, and that never fails.
            # Rendered for the time the fetch was due: a sleep that ends a moment before midnight must
            # not ask for the day that just ended again (review #1619).
            due = max(_now(), wake)
            rendered = self._render(group.capability, group.params, due)
            fingerprint = rendered.fingerprint()
            try:
                body = await self._fetch(rendered, fingerprint)
            except FetchError as exc:
                failures += 1
                logger.warning("HTTP_API %s: %s failed: %s", self._instance_name, group.capability_id, exc.detail)
                group.fetch_error = exc
                # A slot boundary that was due with the fetch, or passed while it ran: the stored answer
                # still knows the new slot (review #1619).
                if boundary is not None and boundary <= max(wake, _now()):
                    evaluated_for = max(_now(), boundary)
                    await self._deliver(group, evaluated_for)
                await self._set_error(group.key, exc)
                if exc.retry_after is not None or exc.code == "httpApiRateLimited":
                    delay = max(interval, exc.retry_after or 0.0)
                    self._holds[fingerprint] = (_now() + delay, exc)
                else:
                    # Capped before the power: 2 ** 1024 no longer fits a float.
                    delay = min(interval, BACKOFF_BASE_S * 2 ** min(failures - 1, BACKOFF_MAX_EXPONENT))
                next_fetch = _now() + delay
                continue
            failures = 0
            group.fetch_error = None
            self._holds.pop(fingerprint, None)
            evaluated_for = max(_now(), due)
            # An answer to a request that named a date is read for that date, also when it arrives after
            # midnight and at every later evaluation (review #1619). Without a date in the request, the
            # answer is read for the time it is evaluated.
            group.body = body
            group.body_date = due if group.capability.request_uses_date() else None
            # Stored for the date its values were read for. A request with ${date.*} renders from it as it
            # was sent; one without renders the same at any time. The time of the slot just delivered goes
            # beside it when it differs. So the test data export reads the answer as the poll did (review #1629).
            if group.body_date is None or group.body_date == evaluated_for:
                stored = CachedResponse(fingerprint, evaluated_for, body)
            else:
                stored = CachedResponse(fingerprint, group.body_date, body, evaluated_for)
            await self._cache.store(group.key, stored)
            await self._deliver(group, evaluated_for)
            next_fetch = _now() + interval

    def _next_reevaluation(self, group: PollGroup, now: float) -> float | None:
        """When the stored answer can give another value without a request: a slot boundary or midnight."""
        if group.body is None:
            return None
        times = [next_midnight(now, self._tz)] if group.capability.uses_date() else []
        boundary = next_boundary(group.slots, now)
        if boundary is not None:
            times.append(boundary)
        return min(times, default=None)

    def _evaluate(self, group: PollGroup, body: bytes, now: float, date_at: float | None = None) -> Any:
        capability = group.capability
        data = parse_answer(capability, body)
        context = self._context(group.params, now if date_at is None else date_at)
        if capability.current_slot is not None:
            try:
                group.slots = series_slots(capability.current_slot, data, context, self._tz)
            except FetchError:
                group.slots = []
                raise
        return value_at(capability, data, context, group.slots, now)

    async def _deliver(self, group: PollGroup, now: float | None = None) -> None:
        assert group.body is not None
        at = _now() if now is None else now
        try:
            value = self._evaluate(group, group.body, at, group.body_date)
        except FetchError as exc:
            await self._set_error(group.key, exc)
            if exc.code == "httpApiNoCurrentData":
                return  # nothing is made up: the DataPoint keeps its last value
            group.value = None
            await self._publish_bindings(group, None, "bad")
            return
        await self._set_error(group.key, group.fetch_error)
        group.value = value
        # The test data export reads the stored answer for this time, e.g. after a slot boundary (review #1629).
        await self._cache.mark_read(group.key, at)
        await self._publish_bindings(group, value, "good")

    async def _publish_bindings(self, group: PollGroup, value: Any, quality: str) -> None:
        assert self._cfg is not None
        origin = EventOrigin(kind=ORIGIN_HTTP_API_CAPABILITY, address=endpoint_address(urlsplit(self._cfg.base_url).netloc, group.capability_id))
        for binding in group.bindings:
            # The shared transformations never raise: a failing formula keeps the value and logs it.
            binding_value = self._transform(binding, value) if quality == "good" else value
            await self._bus.publish(
                DataValueEvent(
                    datapoint_id=binding.datapoint_id,
                    value=binding_value,
                    quality=quality,
                    source_adapter=self.adapter_type,
                    binding_id=binding.id,
                    origin=origin,
                )
            )

    @staticmethod
    def _transform(binding: Any, value: Any) -> Any:
        if binding.value_formula:
            from obs.core.formula import apply_formula

            value = apply_formula(binding.value_formula, value)
        if binding.value_map:
            from obs.core.transformation import apply_value_map

            value = apply_value_map(value, binding.value_map)
        return value

    # ------------------------------------------------------------------
    # Read / Write
    # ------------------------------------------------------------------

    async def read(self, binding: Any) -> Any:
        for group in self._groups.values():
            if any(member.id == binding.id for member in group.bindings):
                return group.value
        return None

    async def write(self, binding: Any, value: Any) -> None:
        if self._cfg is None:
            return
        raw = binding.config if isinstance(binding.config, dict) else {}
        # Until the parameters are known, the key carries a placeholder hash; error_label() still names the capability.
        key = f"command:{raw.get('capability', '?')}:-"
        try:
            config = HttpApiBindingConfig(**binding.config)
            # Only DEST bindings are written; check_binding rejects any other capability than a command.
            capability, params = check_binding(config, "DEST", self._cfg.parsed_profile)
            key = "command:" + group_key(config.capability, params)
            rendered = self._render(capability, params, value=value)
            await self._send(rendered, repeatable=False)
        except (ValidationError, ProfileError, TypeError) as exc:
            error = FetchError("httpApiInvalidRequest", self._mask(str(exc)), {"error": self._mask(str(exc))})
        except FetchError as exc:
            error = exc
        else:
            await self._set_error(key, None)
            return
        logger.warning("HTTP_API %s: command of binding %s failed: %s", self._instance_name, binding.id, error.detail)
        await self._set_error(key, error)
        # The WriteRouter must not take the value as sent: with send_on_change it would drop the next
        # write of the same value, even after the device answers again.
        raise error

    # ------------------------------------------------------------------
    # Validation hooks of the binding API
    # ------------------------------------------------------------------

    @staticmethod
    def validate_binding_for_instance(binding_config: HttpApiBindingConfig, direction: str, instance_config: dict[str, Any]) -> None:
        """The capability exists in the instance's profile, fits the direction and gets valid parameters."""
        try:
            profile = parse_profile(instance_config.get("profile"))
        except (ValidationError, ProfileError) as exc:
            raise ValueError(f"The instance has no valid profile: {exc}") from None
        check_binding(binding_config, direction, profile)
