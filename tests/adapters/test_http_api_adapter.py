"""Runtime of the HTTP_API adapter (#1615): polling, cache, limits, commands and status."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest

import obs.adapters.http_api.adapter as http_api
from obs.adapters.http_api.adapter import (
    FetchError,
    HttpApiAdapter,
    HttpApiAdapterConfig,
    HttpApiBindingConfig,
    PollGroup,
    _retry_after,
    check_binding,
    coerce,
    error_label,
    secret_value_fields,
)
from obs.adapters.http_api.cache import CachedResponse, ResponseCache
from obs.adapters.http_api.profile import MAX_POLL_INTERVAL_S, ProfileError, parse_profile
from obs.core.event_bus import ORIGIN_HTTP_API_CAPABILITY, AdapterStatusEvent, DataValueEvent
from tests.adapters.conftest import make_binding

SECRET = "s3cr3t/key"

TIBBER_ANSWER = {"data": {"viewer": {"homes": [{"currentSubscription": {"priceInfo": {"current": {"total": 0.2734}}}}]}}}


def profile(**capabilities):
    return {
        "schema": 1,
        "name": "Tibber",
        "version": "1",
        "instance_fields": {"token": {"secret": True}},
        "auth": {"type": "bearer", "token": "${instance.token}"},
        "binding_fields": {"relay": {"type": "integer", "required": False}},
        "capabilities": capabilities
        or {
            "price": {
                "kind": "poll",
                "request": {
                    "method": "POST",
                    "path": "/v1-beta/gql",
                    "body": {"query": "{ viewer { homes { currentSubscription { priceInfo { current { total } } } } } }"},
                },
                "value": "data.viewer.homes[0].currentSubscription.priceInfo.current.total",
                "interval_s": 900,
                "data_type": "FLOAT",
            },
            "relay": {"kind": "command", "request": {"method": "POST", "path": "/relay/${binding.relay}", "body": {"on": "${value}"}}},
        },
    }


def config(**changes):
    return {"base_url": "https://api.example", "profile": profile(), "values": {"token": SECRET}, **changes}


class Server:
    """A mock HTTP API: answers in order, records every request."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if callable(answer):
            answer = answer()
        if isinstance(answer, Exception):
            raise answer
        return answer


async def chunks(chunk, count):
    for _ in range(count):
        yield chunk


def ok(payload=TIBBER_ANSWER):
    return httpx.Response(200, json=payload)


class Stop(Exception):
    """Ends a poll loop after the sleeps a test wants to see."""


@pytest.fixture
def sleeps(monkeypatch):
    """Records every sleep and moves a fake clock on by it; the loop stops after *limit* sleeps."""
    recorded: list[float] = []
    clock = [1_800_000_000.0]
    monkeypatch.setattr(http_api, "_now", lambda: clock[0])

    def make(limit):
        async def fake_sleep(delay):
            recorded.append(delay)
            if len(recorded) >= limit:
                raise Stop
            clock[0] += delay

        monkeypatch.setattr(http_api, "_sleep", fake_sleep)
        return recorded

    return make


@pytest.fixture
def server(monkeypatch):
    holder = {}

    def install(*answers):
        holder["server"] = Server(*answers)
        transport = httpx.MockTransport(holder["server"])
        monkeypatch.setattr(http_api, "_client_factory", lambda **kw: httpx.AsyncClient(transport=transport, **kw))
        monkeypatch.setattr(http_api, "build_pinned_url_targets", lambda url, **kw: ([url], {"Host": "api.example"}, {}))
        return holder["server"]

    return install


def statuses(bus):
    return [call.args[0] for call in bus.publish.call_args_list if isinstance(call.args[0], AdapterStatusEvent)]


def errors(adapter):
    """The adapter's errors by the capability the status names (the keys also carry the parameters)."""
    return {error_label(key): error for key, error in adapter._errors.items()}


def values(bus):
    return [call.args[0] for call in bus.publish.call_args_list if isinstance(call.args[0], DataValueEvent)]


async def started(bus, cfg=None, bindings=()):
    adapter = HttpApiAdapter(bus, cfg or config(), instance_id=None, name="Tibber")
    await adapter.connect()
    adapter._bindings = list(bindings)
    return adapter


def group_of(adapter, capability="price", params=None):
    profile_ = adapter._cfg.parsed_profile
    return PollGroup(capability, profile_.capabilities[capability], params or {})


# ── polling ───────────────────────────────────────────────────────────────


async def test_a_poll_publishes_the_value_and_waits_the_interval(mock_bus, server, sleeps):
    api = server(ok())
    delays = sleeps(1)
    binding = make_binding({"capability": "price"})
    adapter = await started(mock_bus, bindings=[binding])
    group = group_of(adapter)
    group.bindings.append(binding)
    with pytest.raises(Stop):
        await adapter._poll_loop(group)
    request = api.requests[0]
    assert request.method == "POST"
    assert str(request.url) == "https://api.example/v1-beta/gql"
    assert request.headers["authorization"] == f"Bearer {SECRET}"
    assert json.loads(request.content)["query"].startswith("{ viewer")
    event = values(mock_bus)[0]
    assert (event.value, event.quality, event.datapoint_id) == (0.2734, "good", binding.datapoint_id)
    assert event.origin.kind == ORIGIN_HTTP_API_CAPABILITY and event.origin.address == "api.example#price"
    assert delays == [900.0]
    assert await adapter.read(binding) is None  # not part of a running group
    other = group_of(adapter, params={"relay": 1})
    other.bindings.append(make_binding({"capability": "price"}))
    adapter._groups = {other.key: other, group.key: group}
    assert await adapter.read(binding) == 0.2734


async def test_bindings_on_one_capability_share_one_request(mock_bus, server, monkeypatch):
    api = server(ok())
    first, second = make_binding({"capability": "price"}), make_binding({"capability": "price"}, value_formula="x * 100")
    adapter = await started(mock_bus)
    gate = asyncio.Event()

    async def hold(_delay):
        await gate.wait()

    monkeypatch.setattr(http_api, "_sleep", hold)
    await adapter.reload_bindings([first, second])
    assert len(adapter._groups) == 1 and len(adapter._tasks) == 1
    for _ in range(50):
        if len(values(mock_bus)) == 2:
            break
        await asyncio.sleep(0.01)
    assert len(api.requests) == 1
    assert sorted(event.value for event in values(mock_bus)) == pytest.approx([0.2734, 27.34])
    await adapter.disconnect()
    assert adapter._tasks == []
    assert statuses(mock_bus)[-1].detail_code == "disconnected"


async def test_a_fresh_cached_answer_spares_the_request(mock_bus, server, sleeps, monkeypatch):
    api = server(ok())
    delays = sleeps(1)
    monkeypatch.setattr(http_api, "_now", lambda: 10_000.0)
    adapter = await started(mock_bus)
    group = group_of(adapter)
    group.bindings.append(make_binding({"capability": "price"}))
    fingerprint = adapter._render(group.capability, {}).fingerprint()
    await adapter._cache.store(group.key, CachedResponse(fingerprint, 10_000.0 - 300, json.dumps(TIBBER_ANSWER).encode()))
    with pytest.raises(Stop):
        await adapter._poll_loop(group)
    assert api.requests == []
    assert values(mock_bus)[0].value == 0.2734
    assert delays == [600.0]


async def test_a_cached_answer_of_another_request_is_fetched_anew(mock_bus, server, sleeps):
    api = server(ok())
    sleeps(1)
    adapter = await started(mock_bus)
    group = group_of(adapter)
    await adapter._cache.store(group.key, CachedResponse("other", 0.0, b"{}"))
    with pytest.raises(Stop):
        await adapter._poll_loop(group)
    assert len(api.requests) == 1


async def test_a_stale_cached_answer_is_delivered_and_refetched_at_once(mock_bus, server, sleeps, monkeypatch):
    api = server(ok())
    delays = sleeps(1)
    monkeypatch.setattr(http_api, "_now", lambda: 10_000.0)
    adapter = await started(mock_bus)
    group = group_of(adapter)
    group.bindings.append(make_binding({"capability": "price"}))
    fingerprint = adapter._render(group.capability, {}).fingerprint()
    await adapter._cache.store(group.key, CachedResponse(fingerprint, 0.0, json.dumps(TIBBER_ANSWER).encode()))
    with pytest.raises(Stop):
        await adapter._poll_loop(group)
    assert len(api.requests) == 1 and len(values(mock_bus)) == 2
    assert delays == [900.0]


# ── limits and errors ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (httpx.Response(401), "httpApiUnauthorized"),
        (httpx.Response(403), "httpApiUnauthorized"),
        (httpx.Response(500), "httpApiHttpError"),
        (httpx.Response(302, headers={"location": "https://evil.example/"}), "httpApiRedirect"),
        (httpx.Response(200, headers={"content-length": str(http_api.MAX_RESPONSE_BYTES + 1)}, content=b"{}"), "httpApiResponseTooLarge"),
        (httpx.Response(200, content=b"x" * (http_api.MAX_RESPONSE_BYTES + 1)), "httpApiResponseTooLarge"),
        (lambda: httpx.Response(200, content=chunks(b"x" * 400_000, 3)), "httpApiResponseTooLarge"),  # no Content-Length
        (httpx.ConnectError(f"cannot reach {SECRET}"), "httpApiUnreachable"),
    ],
)
async def test_a_failure_backs_off_and_shows_in_the_status(mock_bus, server, sleeps, answer, code):
    api = server(answer)
    delays = sleeps(4)
    adapter = await started(mock_bus)
    with pytest.raises(Stop):
        await adapter._poll_loop(group_of(adapter))
    assert delays == [60.0, 120.0, 240.0, 480.0]
    assert len(api.requests) == 4
    assert values(mock_bus) == []  # a failed refetch keeps the last value
    status = statuses(mock_bus)[-1]
    assert (status.severity, status.detail_code) == ("warning", "httpApiCapabilityErrors")
    assert errors(adapter)["price"].code == code
    assert SECRET not in status.detail and "s3cr3t%2Fkey" not in status.detail


async def test_backoff_never_exceeds_the_interval(mock_bus, server, sleeps):
    server(httpx.Response(500))
    delays = sleeps(6)
    cfg = config()
    cfg["profile"]["capabilities"]["price"]["interval_s"] = 120
    adapter = await started(mock_bus, cfg)
    with pytest.raises(Stop):
        await adapter._poll_loop(group_of(adapter))
    assert delays == [60.0, 120.0, 120.0, 120.0, 120.0, 120.0]


async def test_the_backoff_exponent_is_capped_before_the_power(mock_bus, server, sleeps, monkeypatch):
    """2 ** 1024 overflows a float: after 1024 failures in a row the loop must not die (review #1618)."""
    server(httpx.Response(503))
    monkeypatch.setattr(http_api, "BACKOFF_MAX_EXPONENT", 2)
    delays = sleeps(5)
    cfg = config()
    cfg["profile"]["capabilities"]["price"]["interval_s"] = 3600
    adapter = await started(mock_bus, cfg)
    with pytest.raises(Stop):
        await adapter._poll_loop(group_of(adapter))
    assert delays == [60.0, 120.0, 240.0, 240.0, 240.0]


def test_the_capped_backoff_still_reaches_the_longest_interval():
    assert http_api.BACKOFF_BASE_S * 2**http_api.BACKOFF_MAX_EXPONENT >= MAX_POLL_INTERVAL_S


async def test_a_rate_limit_waits_for_retry_after_and_at_least_the_interval(mock_bus, server, sleeps):
    server(httpx.Response(429, headers={"retry-after": "7200"}), httpx.Response(429, headers={"retry-after": "5"}), httpx.Response(429), ok())
    delays = sleeps(4)
    adapter = await started(mock_bus)
    with pytest.raises(Stop):
        await adapter._poll_loop(group_of(adapter))
    assert delays == [7200.0, 900.0, 900.0, 900.0]
    assert "price" not in errors(adapter)
    assert statuses(mock_bus)[-1].detail_code == "httpApiReady"


def test_retry_after_forms(monkeypatch):
    monkeypatch.setattr(http_api, "_now", lambda: 1_000_000.0)
    later = datetime.fromtimestamp(1_000_000.0 + 90, UTC)
    assert _retry_after(None) is None
    assert _retry_after("") is None
    assert _retry_after("120") == 120.0
    assert _retry_after(format_datetime(later, usegmt=True)) == pytest.approx(90.0)
    assert _retry_after(format_datetime(later - timedelta(days=1), usegmt=True)) == 0.0
    assert _retry_after("999999999") == http_api.MAX_RETRY_AFTER_S
    assert _retry_after("soon") is None


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (b"not json", "httpApiInvalidJson"),
        (json.dumps({"data": {}}).encode(), "httpApiValueNotFound"),
        (
            json.dumps({"data": {"viewer": {"homes": [{"currentSubscription": {"priceInfo": {"current": {"total": "n/a"}}}}]}}}).encode(),
            "httpApiValueType",
        ),
    ],
)
async def test_an_unusable_answer_marks_the_value_bad(mock_bus, server, sleeps, body, code):
    server(httpx.Response(200, content=body))
    sleeps(1)
    binding = make_binding({"capability": "price"})
    adapter = await started(mock_bus)
    group = group_of(adapter)
    group.bindings.append(binding)
    with pytest.raises(Stop):
        await adapter._poll_loop(group)
    event = values(mock_bus)[0]
    assert (event.value, event.quality) == (None, "bad")
    assert errors(adapter)["price"].code == code


async def test_a_text_answer_is_the_value(mock_bus, server, sleeps):
    server(httpx.Response(200, content=b"Firmware 1.2"))
    sleeps(1)
    cfg = config()
    cfg["profile"]["capabilities"] = {"status": {"kind": "poll", "request": {"path": "/status"}, "response": "text", "interval_s": 60}}
    adapter = await started(mock_bus, cfg)
    group = group_of(adapter, "status")
    group.bindings.append(make_binding({"capability": "status"}))
    with pytest.raises(Stop):
        await adapter._poll_loop(group)
    assert values(mock_bus)[0].value == "Firmware 1.2"


async def test_a_text_answer_that_is_no_number_marks_the_value_bad_and_polling_goes_on(mock_bus, server, monkeypatch):
    server(httpx.Response(200, content=b"temporarily unavailable"), httpx.Response(200, content=b"42"))
    clock = [1000.0]
    slept = []

    async def sleep(delay):
        # Time passes only here, so the second poll gets no shared answer of the first
        if slept:  # the second poll is done
            raise Stop
        slept.append(delay)
        clock[0] += delay

    monkeypatch.setattr(http_api, "_now", lambda: clock[0])
    monkeypatch.setattr(http_api, "_sleep", sleep)
    cfg = config()
    cfg["profile"]["capabilities"] = {
        "count": {"kind": "poll", "request": {"path": "/count"}, "response": "text", "data_type": "INTEGER", "interval_s": 60}
    }
    adapter = await started(mock_bus, cfg)
    group = group_of(adapter, "count")
    group.bindings.append(make_binding({"capability": "count"}))
    with pytest.raises(Stop):
        await adapter._poll_loop(group)
    assert [(event.value, event.quality) for event in values(mock_bus)] == [(None, "bad"), (42, "good")]
    assert "count" not in errors(adapter)


async def test_each_binding_transforms_the_shared_value(mock_bus, server, sleeps):
    server(ok())
    sleeps(1)
    mapped, broken = make_binding({"capability": "price"}, value_map={"0.2734": "cheap"}), make_binding({"capability": "price"}, value_formula="x +")
    adapter = await started(mock_bus)
    group = group_of(adapter)
    group.bindings.extend([mapped, broken])
    with pytest.raises(Stop):
        await adapter._poll_loop(group)
    by_binding = {event.binding_id: event for event in values(mock_bus)}
    assert (by_binding[mapped.id].value, by_binding[mapped.id].quality) == ("cheap", "good")
    assert (by_binding[broken.id].value, by_binding[broken.id].quality) == (0.2734, "good")  # a failing formula keeps the value


async def test_a_request_that_cannot_be_rendered_stops_its_loop(mock_bus, server):
    api = server(ok())
    cfg = config()
    cfg["profile"]["capabilities"]["price"]["request"]["path"] = "/x/${binding.relay}"
    adapter = await started(mock_bus, cfg)
    await adapter._poll_loop(group_of(adapter, params={"relay": ".."}))
    assert api.requests == []
    assert errors(adapter)["price"].code == "httpApiInvalidRequest"


async def test_a_value_path_that_cannot_be_rendered_sends_nothing_and_marks_the_value_bad(mock_bus, server):
    """Review #1618: ${instance.channel} of an optional field left empty must not end the poll unseen."""
    api = server(ok())
    cfg = config()
    cfg["profile"]["instance_fields"]["channel"] = {"required": False}
    cfg["profile"]["capabilities"]["price"]["value"] = "${instance.channel}.total"
    adapter = await started(mock_bus, cfg)
    group = group_of(adapter)
    group.bindings.append(make_binding({"capability": "price"}))
    await adapter._poll_loop(group)
    assert api.requests == []
    assert errors(adapter)["price"].code == "httpApiInvalidRequest"
    assert [(event.value, event.quality) for event in values(mock_bus)] == [(None, "bad")]


async def test_an_answer_that_does_not_decode_marks_the_value_bad_and_polling_goes_on(mock_bus, server, monkeypatch):
    """Review #1618: a broken gzip answer raised httpx.DecodingError past the error path."""
    # A stream, not content=: the Response would decode content= at once, in the test
    server(httpx.Response(200, headers={"content-encoding": "gzip"}, stream=httpx.ByteStream(b"no gzip")), ok())
    clock = [1000.0]
    slept = []

    async def sleep(delay):
        if slept:
            raise Stop
        slept.append(delay)
        clock[0] += delay

    monkeypatch.setattr(http_api, "_now", lambda: clock[0])
    monkeypatch.setattr(http_api, "_sleep", sleep)
    adapter = await started(mock_bus)
    group = group_of(adapter)
    group.bindings.append(make_binding({"capability": "price"}))
    with pytest.raises(Stop):
        await adapter._poll_loop(group)
    assert slept == [http_api.BACKOFF_BASE_S]  # the failure went through the backoff
    assert [event.quality for event in values(mock_bus)] == ["good"]
    assert "price" not in errors(adapter)


async def test_a_blocked_target_is_never_contacted(mock_bus, monkeypatch, sleeps):
    """The real URL guard: a loopback target that is not allowlisted is refused."""
    sleeps(1)
    calls = []
    monkeypatch.setattr(http_api, "_client_factory", lambda **kw: calls.append(kw))
    adapter = await started(mock_bus, config(base_url="http://127.0.0.1:9"))
    with pytest.raises(Stop):
        await adapter._poll_loop(group_of(adapter))
    assert calls == []
    assert errors(adapter)["price"].code == "httpApiTargetBlocked"
    assert errors(adapter)["price"].params == {"host": "127.0.0.1"}


async def test_a_target_that_cannot_be_resolved_is_refused(mock_bus, monkeypatch, sleeps):
    sleeps(1)

    def unresolved(url, **kw):
        raise ValueError("Blocked unresolved URL target")

    monkeypatch.setattr(http_api, "build_pinned_url_targets", unresolved)
    adapter = await started(mock_bus)
    with pytest.raises(Stop):
        await adapter._poll_loop(group_of(adapter))
    assert errors(adapter)["price"].params == {"host": "api.example"}


async def test_the_next_resolved_address_is_tried(mock_bus, monkeypatch, sleeps):
    sleeps(1)
    seen = []

    def handler(request):
        seen.append(request.url.host)
        if request.url.host == "192.0.2.1":
            raise httpx.ConnectError("down")
        return ok()

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(http_api, "_client_factory", lambda **kw: httpx.AsyncClient(transport=transport, **kw))
    monkeypatch.setattr(
        http_api,
        "build_pinned_url_targets",
        lambda url, **kw: (
            ["https://192.0.2.1/v1-beta/gql", "https://192.0.2.2/v1-beta/gql"],
            {"Host": "api.example"},
            {"sni_hostname": "api.example"},
        ),
    )
    adapter = await started(mock_bus)
    group = group_of(adapter)
    group.bindings.append(make_binding({"capability": "price"}))
    with pytest.raises(Stop):
        await adapter._poll_loop(group)
    assert seen == ["192.0.2.1", "192.0.2.2"]
    assert values(mock_bus)[0].value == 0.2734


@pytest.mark.parametrize(
    ("error", "hosts", "code"),
    [
        # Not connected: the POST cannot have arrived, the next address gets it.
        (httpx.ConnectError("down"), ["192.0.2.1", "192.0.2.2"], None),
        # Sent, answer lost: the device may have carried it out, so it is not sent twice (review #1618).
        (httpx.ReadTimeout("lost"), ["192.0.2.1"], "httpApiUnreachable"),
    ],
)
async def test_a_command_goes_to_the_next_address_only_when_it_cannot_have_arrived(mock_bus, monkeypatch, error, hosts, code):
    seen = []

    def handler(request):
        seen.append(request.url.host)
        if request.url.host == "192.0.2.1":
            raise error
        return httpx.Response(204)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(http_api, "_client_factory", lambda **kw: httpx.AsyncClient(transport=transport, **kw))
    monkeypatch.setattr(
        http_api,
        "build_pinned_url_targets",
        lambda url, **kw: (["https://192.0.2.1/relay/1", "https://192.0.2.2/relay/1"], {"Host": "api.example"}, {}),
    )
    adapter = await started(mock_bus)
    binding = make_binding({"capability": "relay", "params": {"relay": 1}}, direction="DEST")
    if code:
        with pytest.raises(FetchError):
            await adapter.write(binding, True)
    else:
        await adapter.write(binding, True)
    assert seen == hosts
    assert (errors(adapter)["command:relay"].code if code else errors(adapter)) == (code or {})


async def test_a_get_command_is_not_sent_twice_either(mock_bus, monkeypatch):
    """Review #1618: a device that switches on a GET must not get it again after a lost answer."""
    seen = []

    def handler(request):
        seen.append((request.method, request.url.host))
        raise httpx.ReadTimeout("lost")

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(http_api, "_client_factory", lambda **kw: httpx.AsyncClient(transport=transport, **kw))
    monkeypatch.setattr(
        http_api,
        "build_pinned_url_targets",
        lambda url, **kw: ([url.replace("api.example", "192.0.2.1"), url.replace("api.example", "192.0.2.2")], {}, {}),
    )
    cfg = config()
    cfg["profile"]["capabilities"]["relay"]["request"] = {"method": "GET", "path": "/relay/${binding.relay}", "query": {"on": "${value}"}}
    adapter = await started(mock_bus, cfg)
    with pytest.raises(FetchError):
        await adapter.write(make_binding({"capability": "relay", "params": {"relay": 1}}, direction="DEST"), True)
    assert seen == [("GET", "192.0.2.1")]


async def test_a_poll_tries_the_next_address_after_a_lost_answer(mock_bus, monkeypatch, sleeps):
    seen = []

    def handler(request):
        seen.append(request.url.host)
        if request.url.host == "192.0.2.1":
            raise httpx.ReadTimeout("lost")
        return httpx.Response(200, json={"data": {"price": 0.3}})

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(http_api, "_client_factory", lambda **kw: httpx.AsyncClient(transport=transport, **kw))
    monkeypatch.setattr(
        http_api,
        "build_pinned_url_targets",
        lambda url, **kw: ([url.replace("api.example", "192.0.2.1"), url.replace("api.example", "192.0.2.2")], {}, {}),
    )
    sleeps(1)
    adapter = await started(mock_bus)
    group = group_of(adapter, "price")
    with pytest.raises(Stop):
        await adapter._poll_loop(group)
    assert seen == ["192.0.2.1", "192.0.2.2"]


async def test_the_client_never_follows_redirects_and_verifies_tls(mock_bus, monkeypatch, sleeps):
    sleeps(1)
    seen = {}

    def factory(**kw):
        seen.update(kw)
        return httpx.AsyncClient(transport=httpx.MockTransport(lambda request: ok()), **kw)

    monkeypatch.setattr(http_api, "_client_factory", factory)
    monkeypatch.setattr(http_api, "build_pinned_url_targets", lambda url, **kw: ([url], {}, {}))
    adapter = await started(mock_bus, config(verify_tls=False))
    with pytest.raises(Stop):
        await adapter._poll_loop(group_of(adapter))
    assert seen == {"verify": False, "timeout": http_api.HTTP_TIMEOUT_S, "follow_redirects": False}


# ── one request at a time, shared answers ─────────────────────────────────


def status_file_config(**paths):
    """A device with a status file: several capabilities read values of the same answer."""
    capabilities = {
        name: {"kind": "poll", "request": {"path": path}, "value": name, "interval_s": 60, "data_type": "INTEGER"} for name, path in paths.items()
    }
    capabilities["relay"] = {"kind": "command", "request": {"method": "POST", "path": "/relay", "body": {"on": "${value}"}}}
    cfg = config(base_url="http://device.local")
    cfg["profile"] = {"schema": 1, "name": "Device", "version": "1", "capabilities": capabilities}
    cfg["values"] = {}
    return cfg


class Device:
    """An async mock device that holds each answer until released and counts open connections."""

    def __init__(self, payload):
        self.payload = payload
        self.requests: list[str] = []
        self.open = 0
        self.most_open = 0
        self.release = asyncio.Event()

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request.url.path)
        self.open += 1
        self.most_open = max(self.most_open, self.open)
        try:
            await self.release.wait()
        finally:
            self.open -= 1
        return httpx.Response(200, json=self.payload)


@pytest.fixture
def device(monkeypatch):
    def install(payload):
        handler = Device(payload)
        transport = httpx.MockTransport(handler)
        monkeypatch.setattr(http_api, "_client_factory", lambda **kw: httpx.AsyncClient(transport=transport, **kw))
        monkeypatch.setattr(http_api, "build_pinned_url_targets", lambda url, **kw: ([url], {}, {}))
        return handler

    return install


async def until(condition):
    for _ in range(200):
        if condition():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("condition not reached")


async def test_capabilities_reading_one_status_file_share_one_request(mock_bus, device, monkeypatch):
    """The AC THOR case: ten values of one data.jsn need one request, not ten (a busy device refuses the rest)."""
    api = device({"a": 1, "b": 2, "c": 3})
    gate = asyncio.Event()

    async def hold(_delay):
        await gate.wait()

    monkeypatch.setattr(http_api, "_sleep", hold)
    adapter = await started(mock_bus, status_file_config(a="/data.jsn", b="/data.jsn", c="/data.jsn"))
    await adapter.reload_bindings([make_binding({"capability": name}) for name in "abc"])
    await until(lambda: api.requests)
    await asyncio.sleep(0.02)
    assert api.requests == ["/data.jsn"]  # the other two wait for this answer
    api.release.set()
    await until(lambda: len(values(mock_bus)) == 3)
    assert api.requests == ["/data.jsn"]
    assert sorted(event.value for event in values(mock_bus)) == [1, 2, 3]
    assert adapter._in_flight == {}
    await adapter.disconnect()


async def test_an_instance_sends_one_request_at_a_time(mock_bus, device, monkeypatch):
    """Different requests and a command wait for each other instead of opening a second connection."""
    api = device({"a": 1, "b": 2})
    gate = asyncio.Event()

    async def hold(_delay):
        await gate.wait()

    monkeypatch.setattr(http_api, "_sleep", hold)
    adapter = await started(mock_bus, status_file_config(a="/a.jsn", b="/b.jsn"))
    await adapter.reload_bindings([make_binding({"capability": "a"}), make_binding({"capability": "b"})])
    command = asyncio.create_task(adapter.write(make_binding({"capability": "relay"}, direction="DEST"), True))
    await until(lambda: api.requests)
    await asyncio.sleep(0.02)
    assert len(api.requests) == 1  # the others wait for the open connection
    api.release.set()
    await command
    await until(lambda: len(values(mock_bus)) == 2)
    assert sorted(api.requests) == ["/a.jsn", "/b.jsn", "/relay"]
    assert api.most_open == 1
    await adapter.disconnect()


async def test_a_poll_shortly_after_a_shared_answer_takes_it(mock_bus, server, monkeypatch):
    api = server(ok(), ok({"other": 1}))
    clock = [1000.0]
    monkeypatch.setattr(http_api, "_now", lambda: clock[0])
    adapter = await started(mock_bus)
    rendered = adapter._render(adapter._cfg.parsed_profile.capabilities["price"], {})
    fingerprint = rendered.fingerprint()
    first = await adapter._fetch(rendered, fingerprint)
    clock[0] += http_api.SHARED_ANSWER_WINDOW_S - 1
    assert await adapter._fetch(rendered, fingerprint) == first
    assert len(api.requests) == 1
    clock[0] += 1  # the window has passed: a request of its own
    assert await adapter._fetch(rendered, fingerprint) == b'{"other":1}'
    assert len(api.requests) == 2


async def test_old_shared_answers_are_dropped(mock_bus, server, monkeypatch):
    server(ok())
    monkeypatch.setattr(http_api, "_now", lambda: 1000.0)
    adapter = await started(mock_bus)
    adapter._recent = {"old": (1000.0 - http_api.SHARED_ANSWER_WINDOW_S, b"x"), "young": (999.0, b"y")}
    rendered = adapter._render(adapter._cfg.parsed_profile.capabilities["price"], {})
    await adapter._fetch(rendered, "fp")
    assert sorted(adapter._recent) == ["fp", "young"]


async def test_a_failed_shared_request_fails_every_waiting_poll(mock_bus, device, monkeypatch):
    api = device({})
    adapter = await started(mock_bus, status_file_config(a="/data.jsn"))
    rendered = adapter._render(adapter._cfg.parsed_profile.capabilities["a"], {})

    async def refuse(_rendered, **_kw):
        await api.release.wait()
        raise FetchError("httpApiUnreachable", "ConnectError: All connection attempts failed")

    monkeypatch.setattr(adapter, "_send", refuse)
    waiting = [asyncio.create_task(adapter._fetch(rendered, "fp")) for _ in range(3)]
    await until(lambda: "fp" in adapter._in_flight)
    api.release.set()
    results = await asyncio.gather(*waiting, return_exceptions=True)
    assert all(isinstance(result, FetchError) and result.code == "httpApiUnreachable" for result in results)
    assert adapter._in_flight == {} and adapter._recent == {}  # a failure is never shared later


async def test_a_stopping_poll_does_not_cancel_the_shared_request(mock_bus, device):
    api = device({"a": 1})
    adapter = await started(mock_bus, status_file_config(a="/data.jsn"))
    rendered = adapter._render(adapter._cfg.parsed_profile.capabilities["a"], {})
    leaving, staying = (asyncio.create_task(adapter._fetch(rendered, "fp")) for _ in range(2))
    await until(lambda: api.requests)
    leaving.cancel()
    with pytest.raises(asyncio.CancelledError):
        await leaving
    api.release.set()
    assert json.loads(await staying) == {"a": 1}


async def test_stopping_cancels_a_shared_request_and_tolerates_its_failure(mock_bus, device, monkeypatch):
    api = device({"a": 1})
    adapter = await started(mock_bus, status_file_config(a="/data.jsn", b="/b.jsn"))
    capabilities = adapter._cfg.parsed_profile.capabilities
    hanging = adapter._render(capabilities["a"], {})
    waiter = asyncio.create_task(adapter._fetch(hanging, "hanging"))
    await until(lambda: api.requests)

    async def fails_on_cancel(_rendered, **_kw):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise FetchError("httpApiUnreachable", "gone") from None

    monkeypatch.setattr(adapter, "_send", fails_on_cancel)
    failing = asyncio.create_task(adapter._fetch(adapter._render(capabilities["b"], {}), "failing"))
    await until(lambda: len(adapter._in_flight) == 2)
    await adapter._stop_tasks()
    assert adapter._in_flight == {}
    waiter.cancel()
    failing.cancel()
    await asyncio.gather(waiter, failing, return_exceptions=True)


# ── status ────────────────────────────────────────────────────────────────


async def test_an_invalid_configuration_is_an_error_without_tasks(mock_bus):
    adapter = HttpApiAdapter(mock_bus, {"base_url": "https://api.example", "profile": {"schema": 1}}, name="Broken")
    await adapter.connect()
    status = statuses(mock_bus)[-1]
    assert (status.connected, status.severity, status.detail_code) == (False, "error", "httpApiInvalidConfig")
    await adapter.reload_bindings([make_binding({"capability": "price"})])
    assert adapter._tasks == []
    await adapter.write(make_binding({"capability": "relay"}, direction="DEST"), True)  # nothing to send with


async def test_the_secret_never_reaches_an_invalid_configuration_status(mock_bus):
    cfg = config()
    cfg["values"] = {"token": SECRET, "unknown": SECRET}
    adapter = HttpApiAdapter(mock_bus, cfg, name="Broken")
    await adapter.connect()
    assert "unknown" in statuses(mock_bus)[-1].detail


async def test_invalid_bindings_are_skipped_and_reported(mock_bus, monkeypatch):
    adapter = await started(mock_bus)
    gate = asyncio.Event()

    async def hold(_delay):
        await gate.wait()

    monkeypatch.setattr(http_api, "_sleep", hold)
    await adapter.reload_bindings(
        [
            make_binding({"capability": "missing"}),
            make_binding({"capability": "price"}, direction="DEST"),
            make_binding({"capability": "relay"}, direction="SOURCE"),
            make_binding({"capability": "relay", "params": {"relay": "one"}}, direction="DEST"),
            make_binding({"capability": "Bad"}),
            make_binding({"capability": "relay", "params": {"relay": 1}}, direction="DEST"),
        ]
    )
    assert len(adapter._binding_issues) == 5
    assert adapter._tasks == []
    status = statuses(mock_bus)[-1]
    assert (status.severity, status.detail_code, status.detail_params["count"]) == ("warning", "httpApiBindingIssues", 5)


async def test_ready_status_names_the_profile(mock_bus):
    await started(mock_bus)
    status = statuses(mock_bus)[-1]
    assert (status.connected, status.detail_code, status.detail_params) == (True, "httpApiReady", {"profile": "Tibber", "version": "1"})


async def test_status_changes_only_when_an_error_changes(mock_bus):
    adapter = await started(mock_bus)
    before = len(statuses(mock_bus))
    error = FetchError("httpApiHttpError", "HTTP 500", {"status": 500})
    await adapter._set_error("price", error)
    await adapter._set_error("price", FetchError("httpApiHttpError", "HTTP 502"))
    assert len(statuses(mock_bus)) == before + 1
    await adapter._set_error("price", FetchError("httpApiUnauthorized", "HTTP 401"))
    await adapter._set_error("price", None)
    await adapter._set_error("price", None)
    assert len(statuses(mock_bus)) == before + 3
    adapter._running = False
    await adapter._set_error("price", error)
    assert len(statuses(mock_bus)) == before + 3


# ── commands ──────────────────────────────────────────────────────────────


async def test_a_command_sends_the_written_value(mock_bus, server):
    api = server(httpx.Response(204))
    adapter = await started(mock_bus)
    await adapter.write(make_binding({"capability": "relay", "params": {"relay": 2}}, direction="DEST"), True)
    request = api.requests[0]
    assert (request.method, str(request.url), json.loads(request.content)) == ("POST", "https://api.example/relay/2", {"on": True})
    assert errors(adapter) == {}


async def test_a_failed_command_shows_in_the_status_and_recovers(mock_bus, server):
    server(httpx.Response(500), httpx.Response(204))
    adapter = await started(mock_bus)
    binding = make_binding({"capability": "relay", "params": {"relay": 1}}, direction="DEST")
    # The failure reaches the WriteRouter too, so it does not take the value as sent (review #1618)
    with pytest.raises(FetchError) as failed:
        await adapter.write(binding, False)
    assert failed.value.code == "httpApiHttpError"
    assert errors(adapter)["command:relay"].code == "httpApiHttpError"
    await adapter.write(binding, False)
    assert errors(adapter) == {}


@pytest.mark.parametrize(
    "binding_config",
    [{"capability": "price"}, {"capability": "relay", "params": {"relay": "x"}}, {"capability": "nope!"}, {"params": {}}],
)
async def test_an_invalid_command_binding_sends_nothing(mock_bus, server, binding_config):
    api = server(httpx.Response(204))
    adapter = await started(mock_bus)
    with pytest.raises(FetchError):
        await adapter.write(make_binding(binding_config, direction="DEST"), 1)
    assert api.requests == []
    assert next(iter(errors(adapter).values())).code == "httpApiInvalidRequest"


async def test_a_command_with_a_non_dict_config_is_reported(mock_bus, server):
    server(httpx.Response(204))
    adapter = await started(mock_bus)
    binding = make_binding({}, direction="DEST")
    binding.config = None
    with pytest.raises(FetchError):
        await adapter.write(binding, 1)
    assert "command:?" in errors(adapter)


# ── helpers and validation hooks ──────────────────────────────────────────


@pytest.mark.parametrize(
    ("value", "data_type", "expected"),
    [
        ({"a": 1}, "auto", {"a": 1}),
        (None, "FLOAT", None),
        ("x", "STRING", "x"),
        ({"a": 1}, "STRING", '{"a":1}'),
        (True, "BOOLEAN", True),
        (0, "BOOLEAN", False),
        (" On ", "BOOLEAN", True),
        ("no", "BOOLEAN", False),
        ("21.5", "FLOAT", 21.5),
        (3, "FLOAT", 3.0),
        (4.0, "INTEGER", 4),
        ("7", "INTEGER", 7),
        ("4.0", "INTEGER", 4),
        # Exact: through float these would lose their last digit (review #1618)
        (9007199254740993, "INTEGER", 9007199254740993),
        (" -9007199254740993 ", "INTEGER", -9007199254740993),
        # Integer texts written as a decimal or with an exponent stay exact too (review #1618)
        ("9007199254740993.0", "INTEGER", 9007199254740993),
        ("1e3", "INTEGER", 1000),
        ("-0.0", "INTEGER", 0),
    ],
)
def test_coerce(value, data_type, expected):
    assert coerce(value, data_type) == expected


@pytest.mark.parametrize(
    ("value", "data_type"),
    [
        ([1], "FLOAT"),
        ("maybe", "BOOLEAN"),
        (True, "FLOAT"),
        (1.5, "INTEGER"),
        ("x", "INTEGER"),
        ("4.5", "INTEGER"),
        ("nan", "INTEGER"),
        ("inf", "INTEGER"),
        ("1e999999999", "INTEGER"),  # refused before int() builds a billion digits
        # Beyond the float range, or no finite number: a bad answer, not a stopped poll (review #1618)
        (10**309, "FLOAT"),
        ("1e999", "FLOAT"),
        (float("nan"), "FLOAT"),
        (float("inf"), "INTEGER"),
    ],
)
def test_coerce_rejects(value, data_type):
    with pytest.raises((TypeError, ValueError)):
        coerce(value, data_type)


def test_check_binding_and_the_instance_hook():
    parsed = parse_profile(profile())
    capability, params = check_binding(HttpApiBindingConfig(capability="relay", params={"relay": 1}), "DEST", parsed)
    assert capability.kind == "command" and params == {"relay": 1}
    with pytest.raises(ProfileError, match="direction SOURCE"):
        check_binding(HttpApiBindingConfig(capability="price"), "BOTH", parsed)
    HttpApiAdapter.validate_binding_for_instance(HttpApiBindingConfig(capability="price"), "SOURCE", config())
    with pytest.raises(ValueError, match="no valid profile"):
        HttpApiAdapter.validate_binding_for_instance(HttpApiBindingConfig(capability="price"), "SOURCE", {"profile": {"schema": 1}})
    with pytest.raises(ValueError, match="no valid profile"):
        HttpApiAdapter.validate_binding_for_instance(HttpApiBindingConfig(capability="price"), "SOURCE", {})
    with pytest.raises(ProfileError, match="no capability"):
        HttpApiAdapter.validate_binding_for_instance(HttpApiBindingConfig(capability="gone"), "SOURCE", config())


@pytest.mark.parametrize(
    ("base_url", "match"),
    [
        ("ftp://api.example", "http:// or https://"),
        ("https://", "http:// or https://"),
        ("https://user:pw@api.example", "instance fields"),
        ("https://api.example/?a=1", "no query"),
        ("https://api.example/#x", "no query"),
        ("https://api.example:99999", "Invalid base URL"),
    ],
)
def test_the_base_url_names_only_the_target(base_url, match):
    with pytest.raises(ValueError, match=match):
        HttpApiAdapterConfig(**config(base_url=base_url))


def test_the_base_url_may_carry_a_path_prefix():
    assert HttpApiAdapterConfig(**config(base_url=" https://api.example/v1/ ")).base_url == "https://api.example/v1"


def test_redact_secret_values():
    redacted = http_api.redact_secret_values(config(), "[x]")
    assert redacted["values"] == {"token": "[x]"}
    assert redacted["profile"] == profile()
    assert http_api.redact_secret_values({"profile": profile()}, "[x]") == {"profile": profile()}


def test_secret_value_fields():
    assert secret_value_fields(config()) == {"token"}
    assert secret_value_fields({"profile": None}) == set()
    assert secret_value_fields({"profile": {"instance_fields": []}}) == set()
    assert secret_value_fields({"profile": {"instance_fields": {"a": {"secret": "yes"}, "b": 1, "c": {"secret": True}}}}) == {"c"}


# ── cache ─────────────────────────────────────────────────────────────────


async def test_the_column_of_the_read_time_is_added_once(tmp_path):
    """V63 runs again on a database that has the column, like every migration may (review #1629)."""
    from obs.db import database

    db = database.Database(str(tmp_path / "obs.db"))
    await db.connect()
    try:
        await database._migration_v63_http_api_cache_evaluated_at(db.conn)
        columns = [row["name"] for row in await db.fetchall("PRAGMA table_info(http_api_response_cache)")]
    finally:
        await db.disconnect()
    assert columns.count("evaluated_at") == 1


async def test_the_cache_survives_a_restart(monkeypatch):
    from obs.db import database

    db = database.Database(":memory:")
    await db.connect()
    instance_id = str(uuid.uuid4())
    await db.execute(
        "INSERT INTO adapter_instances (id, adapter_type, name, config, enabled, created_at, updated_at) VALUES (?, 'HTTP_API', 'x', '{}', 1, 'now', 'now')",
        (instance_id,),
    )
    await db.commit()
    monkeypatch.setattr(database, "_db", db)
    try:
        await ResponseCache(instance_id).store("price:1", CachedResponse("fp", 12.5, b'{"a":1}'))
        await ResponseCache(instance_id).store("price:1", CachedResponse("fp2", 13.5, b'{"a":2}'))
        restarted = ResponseCache(instance_id)
        assert await restarted.load("price:1") == CachedResponse("fp2", 13.5, b'{"a":2}')
        assert await restarted.load("price:1") == CachedResponse("fp2", 13.5, b'{"a":2}')  # from memory now
        assert await ResponseCache(instance_id).load("other") is None
        # The time an answer was read for survives the restart as well (review #1629).
        await ResponseCache(instance_id).store("price:2", CachedResponse("fp3", 14.5, b"{}", 15.5))
        assert await ResponseCache(instance_id).load("price:2") == CachedResponse("fp3", 14.5, b"{}", 15.5)
        # A later read of the stored answer, e.g. at a slot boundary, is kept as well; the same time writes nothing.
        cache = ResponseCache(instance_id)
        await cache.store("price:3", CachedResponse("fp4", 20.0, b"{}"))
        await cache.mark_read("price:3", 20.0)
        assert await ResponseCache(instance_id).load("price:3") == CachedResponse("fp4", 20.0, b"{}")
        await cache.mark_read("price:3", 80.0)
        await cache.mark_read("price:3", 80.0)
        assert await ResponseCache(instance_id).load("price:3") == CachedResponse("fp4", 20.0, b"{}", 80.0)
        await cache.mark_read("unknown", 80.0)  # no stored answer: nothing to note
        assert await ResponseCache(instance_id).load("unknown") is None
        await db.execute("DELETE FROM adapter_instances WHERE id=?", (instance_id,))
        await db.commit()
        assert await ResponseCache(instance_id).load("price:1") is None  # deleted with its instance
    finally:
        await db.disconnect()


async def test_the_cache_works_without_a_database(monkeypatch):
    from obs.db import database

    monkeypatch.setattr(database, "_db", None)
    cache = ResponseCache("some-instance")
    assert await cache.load("k") is None
    await cache.store("k", CachedResponse("fp", 1.0, b"x"))
    assert await cache.load("k") == CachedResponse("fp", 1.0, b"x")
    await cache.mark_read("k", 2.0)
    assert await cache.load("k") == CachedResponse("fp", 1.0, b"x", 2.0)
    assert await ResponseCache(None).load("k") is None


async def test_cache_failures_are_logged_not_raised(monkeypatch, caplog):
    from obs.db import database

    class Broken:
        async def fetchone(self, *args):
            raise RuntimeError("disk gone")

        def transaction(self):
            raise RuntimeError("disk gone")

    monkeypatch.setattr(database, "_db", Broken())
    cache = ResponseCache("instance")
    assert await cache.load("k") is None
    await cache.store("k", CachedResponse("fp", 1.0, b"x"))
    await cache.mark_read("k", 2.0)
    assert "could not be read" in caplog.text and "could not be cached" in caplog.text
    assert "read time of k could not be cached" in caplog.text


# ── errors per request, Retry-After across reloads (review #1618) ─────────


def channel_config():
    cfg = config()
    cfg["profile"]["binding_fields"] = {"channel": {"type": "integer"}, "relay": {"type": "integer", "required": False}}
    cfg["profile"]["instance_fields"]["room"] = {"required": False, "default": "hall"}
    cfg["profile"]["capabilities"]["power"] = {
        "kind": "poll",
        "interval_s": 60,
        "value": "power",
        "request": {"path": "/power", "query": {"channel": "${binding.channel}"}, "headers": {"X-Room": "${instance.room}"}},
    }
    return cfg


def channel(number):
    return make_binding({"capability": "power", "params": {"channel": number}})


@pytest.fixture
def parked(monkeypatch):
    """Every poll sleeps forever; the queue gets each delay it asked for."""
    delays: asyncio.Queue[float] = asyncio.Queue()

    async def park(delay):
        delays.put_nowait(delay)
        await asyncio.Future()

    monkeypatch.setattr(http_api, "_sleep", park)
    return delays


async def test_a_reload_keeps_the_wait_of_retry_after(mock_bus, server, parked):
    api = server(httpx.Response(429, headers={"Retry-After": "1800"}))
    adapter = await started(mock_bus, channel_config())
    try:
        await adapter.reload_bindings([channel(0)])
        assert await asyncio.wait_for(parked.get(), 3) == pytest.approx(1800.0)
        # A second binding for the same request restarts the poll: it keeps waiting, and says why.
        await adapter.reload_bindings([channel(0), channel(0)])
        assert await asyncio.wait_for(parked.get(), 3) == pytest.approx(1800.0, abs=5)
        assert [request.url.params["channel"] for request in api.requests] == ["0"]
        assert statuses(mock_bus)[-1].detail_code == "httpApiCapabilityErrors"
        assert errors(adapter)["power"].code == "httpApiRateLimited"
    finally:
        await adapter.disconnect()


async def test_a_reload_after_retry_after_ran_out_asks_again(mock_bus, server, parked, monkeypatch):
    api = server(httpx.Response(429, headers={"Retry-After": "1800"}), httpx.Response(200, json={"power": 7}))
    adapter = await started(mock_bus, channel_config())
    try:
        await adapter.reload_bindings([channel(0)])
        assert await asyncio.wait_for(parked.get(), 3) == pytest.approx(1800.0)
        later = http_api._now() + 1801
        monkeypatch.setattr(http_api, "_now", lambda: later)
        await adapter.reload_bindings([channel(0)])
        assert await asyncio.wait_for(parked.get(), 3) == pytest.approx(60.0)
        assert len(api.requests) == 2
        assert [event.value for event in values(mock_bus)] == [7]
        assert adapter._holds == {}
        assert statuses(mock_bus)[-1].detail_code == "httpApiReady"
    finally:
        await adapter.disconnect()


async def test_an_answering_channel_does_not_clear_the_error_of_another(mock_bus, server, parked):
    def answer():
        return httpx.Response(503) if api.requests[-1].url.params["channel"] == "0" else httpx.Response(200, json={"power": 42})

    api = server(answer)
    adapter = await started(mock_bus, channel_config())
    try:
        await adapter.reload_bindings([channel(0), channel(1)])
        for _ in range(2):
            await asyncio.wait_for(parked.get(), 3)
        assert sorted(request.url.params["channel"] for request in api.requests) == ["0", "1"]
        assert [event.value for event in values(mock_bus)] == [42]
        status = statuses(mock_bus)[-1]
        assert status.detail_code == "httpApiCapabilityErrors"
        # The text names the capability once, however many of its requests fail.
        assert (status.detail_params["count"], status.detail_params["capabilities"]) == (1, "power")
        assert len(adapter._errors) == 1
    finally:
        await adapter.disconnect()


async def test_a_header_value_outside_ascii_is_an_invalid_request(mock_bus, server, parked):
    api = server(httpx.Response(200, json={"power": 1}))
    cfg = channel_config()
    cfg["values"]["room"] = "K\u00fcche"
    binding = channel(0)
    adapter = await started(mock_bus, cfg)
    try:
        await adapter.reload_bindings([binding])
        (task,) = adapter._tasks
        await asyncio.wait_for(task, 3)
        assert api.requests == []
        assert errors(adapter)["power"].code == "httpApiInvalidRequest"
        assert statuses(mock_bus)[-1].detail_code == "httpApiCapabilityErrors"
        assert [(event.value, event.quality) for event in values(mock_bus)] == [(None, "bad")]
    finally:
        await adapter.disconnect()


async def test_a_command_that_works_does_not_clear_the_error_of_another_relay(mock_bus, server):
    def answer():
        return httpx.Response(500) if api.requests[-1].url.path.endswith("/1") else httpx.Response(204)

    api = server(answer)
    adapter = await started(mock_bus)
    with pytest.raises(FetchError):
        await adapter.write(make_binding({"capability": "relay", "params": {"relay": 1}}, direction="DEST"), True)
    await adapter.write(make_binding({"capability": "relay", "params": {"relay": 2}}, direction="DEST"), True)
    assert errors(adapter)["command:relay"].code == "httpApiHttpError"
    assert statuses(mock_bus)[-1].detail_params == {"count": 1, "capabilities": "command:relay", "error": "HTTP 500"}


async def test_a_number_beyond_the_float_range_is_a_bad_answer_and_the_poll_goes_on(mock_bus, server, monkeypatch):
    # Review #1618: float() raised OverflowError out of the polling task, which then stopped.
    api = server(ok({"v": 10**309}), ok({"v": 42}))
    clock, delays = [1_000_000.0], []

    async def sleep(delay):
        delays.append(delay)
        if len(delays) == 2:
            raise Stop
        clock[0] += delay

    monkeypatch.setattr(http_api, "_now", lambda: clock[0])
    monkeypatch.setattr(http_api, "_sleep", sleep)
    capability = {"kind": "poll", "request": {"path": "/v"}, "value": "v", "interval_s": 60, "data_type": "FLOAT"}
    adapter = await started(mock_bus, config(profile=profile(price=capability)))
    group = group_of(adapter)
    group.bindings.append(make_binding({"capability": "price"}))
    with pytest.raises(Stop):
        await adapter._poll_loop(group)
    assert len(api.requests) == 2
    assert [(event.value, event.quality) for event in values(mock_bus)] == [(None, "bad"), (42.0, "good")]
    assert delays == [60.0, 60.0]
    assert errors(adapter) == {}
