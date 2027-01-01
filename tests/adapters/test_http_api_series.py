"""Time series of the HTTP_API adapter (#1616): current slot, date placeholders, re-evaluation.

The answers under ``tests/fixtures/http_api/`` are recorded (BKW, forecast.solar)
or built in the documented shape (Solcast, Tibber); see the README there. Every
case runs on a fixed clock: the loop's sleeps move it on.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest
from pydantic import ValidationError

import obs.adapters.http_api.adapter as http_api
from obs.adapters.http_api.adapter import HttpApiAdapter, PollGroup, server_timezone
from obs.adapters.http_api.cache import CachedResponse
from obs.adapters.http_api.profile import ProfileError, parse_profile
from obs.adapters.http_api.render import Context
from obs.adapters.http_api.series import (
    SeriesError,
    Slot,
    current_slot,
    local_date,
    next_boundary,
    next_midnight,
    parse_duration,
    parse_time,
    read_slots,
)
from obs.core.event_bus import AdapterStatusEvent, DataValueEvent
from tests.adapters.conftest import make_binding
from tests.adapters.test_http_api_adapter import errors

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "http_api"
ZURICH = ZoneInfo("Europe/Zurich")


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def at(text):
    return datetime.fromisoformat(text).timestamp()


def spec(**slot):
    return SimpleNamespace(**{"start": None, "end": None, "duration": None, "duration_field": None, "keys": False, **slot})


# ── times and durations ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-12-25T23:00:00+00:00", at("2026-12-25T23:00:00+00:00")),
        ("2026-12-25T12:30:00.0000000Z", at("2026-12-25T12:30:00+00:00")),  # Solcast: seven fraction digits
        ("2026-12-25 08:19:16", at("2026-12-25T08:19:16+01:00")),  # forecast.solar: no offset, server time zone
        (1_798_239_600, 1_798_239_600.0),
        (1_798_239_600_000, 1_798_239_600.0),  # milliseconds
        ("1798239600", 1_798_239_600.0),
        (" 1798239600000 ", 1_798_239_600.0),
    ],
)
def test_time_forms(value, expected):
    assert parse_time(value, ZURICH) == expected


# 10**309 and -10**309: JSON integers beyond the float range (review #1619).
@pytest.mark.parametrize("value", [True, None, {"t": 1}, "yesterday", float("nan"), "2026-13-01T00:00:00", 10**309, -(10**309)])
def test_what_is_no_time(value):
    with pytest.raises(SeriesError):
        parse_time(value, ZURICH)


@pytest.mark.parametrize(
    ("value", "seconds"),
    [("PT30M", 1800), ("PT15M", 900), ("PT1H30M", 5400), ("P1D", 86400), ("P1W", 604800), ("PT0.5S", 0.5), (900, 900), (1.5, 1.5)],
)
def test_duration_forms(value, seconds):
    assert parse_duration(value) == seconds


@pytest.mark.parametrize("value", [True, None, ["PT1H"], "30m", "P", "PT", "PT0S", 0, -60, "P40D", float("inf"), 10**309])
def test_what_is_no_duration(value):
    with pytest.raises(SeriesError):
        parse_duration(value)


# ── slots ────────────────────────────────────────────────────────────────


def test_start_and_end_fields_bkw():
    slots = read_slots(fixture("bkw_tariffs.json"), ["prices"], spec(start="start_timestamp", end="end_timestamp"), ZURICH)
    assert len(slots) == 96
    assert slots[0].start == at("2026-12-25T23:00:00+00:00") and slots[0].end == at("2026-12-25T23:15:00+00:00")
    assert all(a.end == b.start for a, b in pairwise(slots))


def test_end_and_duration_field_solcast():
    slots = read_slots(fixture("solcast_forecasts.json"), ["forecasts"], spec(end="period_end", duration_field="period"), ZURICH)
    assert slots[0].start == at("2026-12-25T07:30:00+00:00") and slots[0].end == at("2026-12-25T08:00:00+00:00")


def test_start_and_fixed_duration_over_two_lists_tibber():
    base = "data.viewer.homes[0].currentSubscription.priceInfo."
    slots = read_slots(fixture("tibber_price_info.json"), [base + "today", base + "tomorrow"], spec(start="startsAt", duration="PT1H"), ZURICH)
    assert len(slots) == 48
    assert slots[24].start == at("2026-12-26T00:00:00+01:00") and slots[23].end == slots[24].start


def test_timestamp_keys_forecast_solar():
    slots = read_slots(fixture("forecast_solar_estimate.json"), ["result.watts"], spec(keys=True), ZURICH)
    # 20 keys: the last one opens no slot; the night between the two days is one slot.
    assert len(slots) == 19
    night = slots[9]
    assert (night.start, night.end, night.entry) == (at("2026-12-25T16:04:47+01:00"), at("2026-12-26T08:19:32+01:00"), 0)


def test_keys_are_ordered_by_time_and_equal_times_open_no_slot():
    series = {"b": {"1798243200": 2, "1798239600": 1, "1798239600000": 9}}
    slots = read_slots(series, ["b"], spec(keys=True), ZURICH)
    assert [(slot.start, slot.end, slot.entry) for slot in slots] == [(1_798_239_600.0, 1_798_243_200.0, 9)]


def triples(slots):
    return [(slot.start, slot.end, slot.entry) for slot in slots]


def test_keys_of_two_objects_do_not_bridge_a_gap():
    """The last key of today must not hold until tomorrow's first one (review #1619)."""
    series = {"today": {"1000": 100, "1100": 250}, "tomorrow": {"3000": 10, "3100": 0}}
    assert triples(read_slots(series, ["today", "tomorrow"], spec(keys=True), ZURICH)) == [(1000, 1100, 100), (3000, 3100, 10)]


def test_keys_of_two_objects_without_a_gap_run_on():
    """Tibber-like today and tomorrow: the last hour of today reaches into tomorrow, in any order of the paths."""
    series = {"today": {"1000": 1, "1100": 2}, "tomorrow": {"1200": 3, "1300": 4}}
    assert triples(read_slots(series, ["tomorrow", "today"], spec(keys=True), ZURICH)) == [(1000, 1100, 1), (1100, 1200, 2), (1200, 1300, 3)]


def test_keys_of_overlapping_empty_or_single_key_objects():
    series = {"empty": {}, "one": {"900": 0}, "a": {"1000": 1, "1100": 2}, "b": {"1100": 3, "1200": 4}}
    # "one" has no step to measure a gap by, "a" ends where "b" starts: neither bridges anything.
    assert triples(read_slots(series, ["empty", "one", "a", "b"], spec(keys=True), ZURICH)) == [(1000, 1100, 1), (1100, 1200, 3)]


def test_an_object_series_without_keys_reads_its_values():
    series = {"x": {"one": {"s": 0, "e": 60, "v": 1}, "two": {"s": 60, "e": 120, "v": 2}}}
    slots = read_slots(series, ["x"], spec(start="s", end="e"), ZURICH)
    assert [slot.entry["v"] for slot in slots] == [1, 2]


@pytest.mark.parametrize(
    ("data", "slot", "message"),
    [
        ({"x": [1]}, spec(keys=True), "JSON object"),
        ({"x": 5}, spec(start="s", end="e"), "list or object"),
        ({}, spec(start="s", end="e"), "No series at 'x'"),
        ({"x": [{"s": 0}]}, spec(start="s", end="e"), "no 'e'"),
        ({"x": [{"s": 60, "e": 60}]}, spec(start="s", end="e"), "ends before"),
        ({"x": [{"s": 0, "d": "soon"}]}, spec(start="s", duration_field="d"), "no duration"),
    ],
)
def test_an_unreadable_series_is_an_error(data, slot, message):
    with pytest.raises(SeriesError, match=message):
        read_slots(data, ["x"], slot, ZURICH)


def test_a_missing_series_is_skipped_while_another_is_there():
    """Review #1619: at midnight ${date.tomorrow} names a day the stored answer does not hold yet."""
    data = {"days": {"d26": [{"s": 0, "e": 600, "v": 2}]}}
    slots = read_slots(data, ["days.d26", "days.d27"], spec(start="s", end="e"), ZURICH)
    assert [(slot.start, slot.end, slot.entry["v"]) for slot in slots] == [(0, 600, 2)]
    with pytest.raises(SeriesError, match="No series at 'days.d27' or 'days.d28'"):
        read_slots(data, ["days.d27", "days.d28"], spec(start="s", end="e"), ZURICH)


def test_the_start_belongs_to_the_slot_the_end_does_not():
    slots = [Slot(0, 60, "a"), Slot(60, 120, "b"), Slot(180, 240, "c")]
    assert current_slot(slots, 0).entry == "a"
    assert current_slot(slots, 59.999).entry == "a"
    assert current_slot(slots, 60).entry == "b"
    assert current_slot(slots, 150) is None  # a gap
    assert current_slot(slots, 240) is None  # end of the series
    assert next_boundary(slots, 60) == 120
    assert next_boundary(slots, 150) == 180
    assert next_boundary(slots, 240) is None


def test_offsets_carry_a_series_across_the_clock_change():
    entries = [
        {"s": "2026-10-25T02:45:00+02:00", "e": "2026-10-25T02:00:00+01:00"},  # the last slot of summer time
        {"s": "2026-10-25T02:00:00+01:00", "e": "2026-10-25T02:15:00+01:00"},
    ]
    slots = read_slots({"x": entries}, ["x"], spec(start="s", end="e"), ZURICH)
    assert [slot.end - slot.start for slot in slots] == [900, 900]


def test_local_keys_across_the_clock_change():
    autumn = {"2026-10-25 01:00:00": 1, "2026-10-25 02:00:00": 2, "2026-10-25 03:00:00": 3, "2026-10-25 04:00:00": 4}
    spring = {"2026-03-29 01:00:00": 1, "2026-03-29 03:00:00": 3, "2026-03-29 04:00:00": 4}
    # The repeated hour of autumn belongs to the slot from 02:00 (summer time) on: two hours long.
    assert [slot.end - slot.start for slot in read_slots({"x": autumn}, ["x"], spec(keys=True), ZURICH)] == [3600, 7200, 3600]
    # The skipped hour of spring is no slot: 01:00 to 03:00 is one hour.
    assert [slot.end - slot.start for slot in read_slots({"x": spring}, ["x"], spec(keys=True), ZURICH)] == [3600, 3600]


def test_midnight_and_local_date():
    assert local_date(at("2026-12-25T23:30:00+00:00"), ZURICH) == date(2026, 12, 26)
    assert next_midnight(at("2026-12-25T23:30:00+01:00"), ZURICH) == at("2026-12-26T00:00:00+01:00")
    assert next_midnight(at("2026-12-26T00:00:00+01:00"), ZURICH) == at("2026-12-27T00:00:00+01:00")
    assert next_midnight(at("2026-03-29T00:00:00+01:00"), ZURICH) - at("2026-03-29T00:00:00+01:00") == 23 * 3600


# ── profile ──────────────────────────────────────────────────────────────


def profile(capability=None, **top):
    return {
        "schema": 1,
        "name": "Series",
        "version": "1",
        "capabilities": {"now": {"kind": "poll", "request": {"path": "/x"}, "interval_s": 3600, **(capability or {})}},
        **top,
    }


BKW_SLOT = {"series": "prices", "value": "feed_in[0].value", "slot": {"start": "start_timestamp", "end": "end_timestamp"}}


@pytest.mark.parametrize(
    "slot",
    [
        {"start": "a", "end": "b"},
        {"start": "a", "duration": "PT15M"},
        {"end": "a", "duration_field": "p"},
        {"keys": True},
    ],
)
def test_slot_forms_a_profile_accepts(slot):
    parse_profile(profile({"current_slot": {"series": ["x", "y"], "slot": slot}}))


@pytest.mark.parametrize(
    ("capability", "message"),
    [
        ({"current_slot": {"series": "x", "slot": {"keys": True, "start": "a"}}}, "keys takes no start"),
        ({"current_slot": {"series": "x", "slot": {"keys": True, "duration": "PT1H"}}}, "keys takes no start"),
        ({"current_slot": {"series": "x", "slot": {"start": "a", "duration": "PT1H", "duration_field": "d"}}}, "not both"),
        ({"current_slot": {"series": "x", "slot": {"duration": "PT1H"}}}, "needs start, end or keys"),
        ({"current_slot": {"series": "x", "slot": {"start": "a"}}}, "start\\+end, start\\+duration"),
        ({"current_slot": {"series": "x", "slot": {"start": "a", "end": "b", "duration": "PT1H"}}}, "start\\+end, start\\+duration"),
        ({"current_slot": {"series": "x", "slot": {"start": "a", "duration": "half an hour"}}}, "no duration"),
        ({"current_slot": {"series": ["a", "b", "c", "d", "e"], "slot": {"keys": True}}}, "at most 4"),
        ({"current_slot": {"series": [], "slot": {"keys": True}}}, "at least 1"),
        ({"current_slot": BKW_SLOT, "value": "x"}, "either 'value' or 'current_slot'"),
        ({"current_slot": BKW_SLOT, "response": "text"}, "leave 'value' and 'current_slot' empty"),
        ({"current_slot": {"series": "x", "slot": {"keys": True}, "extra": 1}}, "Extra inputs"),
    ],
)
def test_slot_rules(capability, message):
    with pytest.raises((ProfileError, ValidationError), match=message):
        parse_profile(profile(capability))


def test_a_command_has_no_current_slot():
    raw = profile()
    raw["capabilities"]["now"] = {"kind": "command", "request": {"path": "/x"}, "current_slot": BKW_SLOT}
    with pytest.raises(ValidationError, match="A command has no current_slot"):
        parse_profile(raw)


def test_date_placeholders_in_query_and_value_paths():
    parsed = parse_profile(
        profile(
            {"request": {"path": "/x", "query": {"day": "${date.tomorrow}"}}, "value": "watt_hours_day.${date.today}"},
        )
    )
    assert parsed.capabilities["now"].uses_date()
    slot = parse_profile(profile({"current_slot": {"series": "days.${date.today}", "slot": {"keys": True}}}))
    assert slot.capabilities["now"].uses_date()
    assert not parse_profile(profile({"current_slot": BKW_SLOT})).capabilities["now"].uses_date()


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (profile({"request": {"path": "/day/${date.today}"}}), "only allowed in query values and value paths"),
        (profile({"request": {"path": "/x", "headers": {"X-Day": "${date.today}"}}}), "only allowed in query values"),
        (profile({"request": {"method": "POST", "path": "/x", "body": {"day": "${date.today}"}}}), "only allowed in query values"),
        (
            profile(instance_fields={"key": {"secret": True}}, auth={"type": "bearer", "token": "${instance.key}${date.today}"}),
            "cannot sign in",
        ),
        (profile({"value": "x.${date.yesterday}"}), "Unknown placeholder"),
        (
            profile({"current_slot": {"series": "x", "value": "${instance.key}", "slot": {"keys": True}}}, instance_fields={"key": {"secret": True}}),
            "a secret has no place in the value path",
        ),
        (profile({"current_slot": {"series": "x", "slot": {"start": "${binding.gone}", "end": "e"}}}), "not a binding field"),
    ],
)
def test_date_and_reference_rules(raw, message):
    with pytest.raises((ProfileError, ValidationError), match=message):
        parse_profile(raw)


def test_context_dates():
    context = Context({}, today=date(2026, 12, 31))
    assert context.lookup("date.today") == "2026-12-31"
    assert context.lookup("date.tomorrow") == "2027-01-01"
    with pytest.raises(ProfileError, match="has no date"):
        Context({}).lookup("date.today")


# ── adapter ──────────────────────────────────────────────────────────────


class Stop(Exception):
    pass


@pytest.fixture
def clock(monkeypatch):
    """A fixed clock; each sleep is recorded and moves it on, the loop ends after *limit* sleeps."""
    state = SimpleNamespace(now=0.0, delays=[], limit=1)

    async def fake_sleep(delay):
        state.delays.append(delay)
        if len(state.delays) >= state.limit:
            raise Stop
        state.now += delay

    monkeypatch.setattr(http_api, "_now", lambda: state.now)
    monkeypatch.setattr(http_api, "_sleep", fake_sleep)
    return state


@pytest.fixture
def api(monkeypatch):
    requests: list[httpx.Request] = []
    answers: list = []

    def handler(request):
        requests.append(request)
        return answers.pop(0) if len(answers) > 1 else answers[0]

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(http_api, "_client_factory", lambda **kw: httpx.AsyncClient(transport=transport, **kw))
    monkeypatch.setattr(http_api, "build_pinned_url_targets", lambda url, **kw: ([url], {}, {}))
    return SimpleNamespace(requests=requests, answers=answers)


async def poll(bus, capability, *, path="/x", query=None):
    raw = profile({"request": {"path": path, "query": query or {}}, **capability})
    adapter = HttpApiAdapter(bus, {"base_url": "https://api.example", "profile": raw}, instance_id=None, name="Series")
    await adapter.connect()
    group = PollGroup("now", adapter._cfg.parsed_profile.capabilities["now"], {})
    group.bindings.append(make_binding({"capability": "now"}))
    adapter._groups[group.key] = group
    return adapter, group


async def run(adapter, group):
    with pytest.raises(Stop):
        await adapter._poll_loop(group)


def published(bus):
    return [(call.args[0].value, call.args[0].quality) for call in bus.publish.call_args_list if isinstance(call.args[0], DataValueEvent)]


def last_status(bus):
    return [call.args[0] for call in bus.publish.call_args_list if isinstance(call.args[0], AdapterStatusEvent)][-1]


def bkw_value(start):
    return next(entry["feed_in"][0]["value"] for entry in fixture("bkw_tariffs.json")["prices"] if entry["start_timestamp"] == start)


async def test_the_current_bkw_slot_and_a_new_value_at_its_end_without_a_request(mock_bus, clock, api):
    api.answers.append(httpx.Response(200, json=fixture("bkw_tariffs.json")))
    clock.now, clock.limit = at("2026-12-26T09:07:00+00:00"), 3
    adapter, group = await poll(mock_bus, {"current_slot": BKW_SLOT, "data_type": "FLOAT"})
    await run(adapter, group)
    assert clock.delays == [480.0, 900.0, 900.0]  # 09:15 and 09:30: slot ends, before the hourly fetch
    assert len(api.requests) == 1
    assert published(mock_bus) == [
        (pytest.approx(bkw_value("2026-12-26T09:00:00+00:00")), "good"),
        (pytest.approx(bkw_value("2026-12-26T09:15:00+00:00")), "good"),
        (pytest.approx(bkw_value("2026-12-26T09:30:00+00:00")), "good"),
    ]
    assert last_status(mock_bus).detail_code == "httpApiReady"


async def test_a_sleep_that_ends_early_still_delivers_the_new_slot(mock_bus, clock, api, monkeypatch):
    api.answers.append(httpx.Response(200, json={"x": [{"s": 0, "e": 600, "v": 1}, {"s": 600, "e": 1200, "v": 2}]}))
    clock.now, clock.limit = 300.0, 2

    async def early_sleep(delay):
        clock.delays.append(delay)
        if len(clock.delays) >= clock.limit:
            raise Stop
        clock.now += delay - 0.004  # the event loop's clock woke a moment before the boundary

    monkeypatch.setattr(http_api, "_sleep", early_sleep)
    adapter, group = await poll(mock_bus, {"current_slot": {"series": "x", "value": "v", "slot": {"start": "s", "end": "e"}}})
    await run(adapter, group)
    assert published(mock_bus) == [(1, "good"), (2, "good")]


async def test_forecast_solar_keys_until_the_next_key(mock_bus, clock, api):
    api.answers.append(httpx.Response(200, json=fixture("forecast_solar_estimate.json")))
    clock.now, clock.limit = at("2026-12-25T12:30:00+01:00"), 2
    adapter, group = await poll(mock_bus, {"current_slot": {"series": "result.watts", "slot": {"keys": True}}})
    await run(adapter, group)
    assert clock.delays == [1800.0, 1800.0]  # 13:00 the next key, 13:30 the next fetch
    assert published(mock_bus) == [(404, "good"), (370, "good")]


async def test_solcast_counts_the_slot_back_from_its_end(mock_bus, clock, api):
    api.answers.append(httpx.Response(200, json=fixture("solcast_forecasts.json")))
    clock.now = at("2026-12-25T10:00:00+00:00")  # the slot 10:00-10:30 ends at period_end 10:30
    selector = {"series": "forecasts", "value": "pv_estimate", "slot": {"end": "period_end", "duration_field": "period"}}
    adapter, group = await poll(mock_bus, {"current_slot": selector})
    await run(adapter, group)
    assert published(mock_bus) == [(1.44, "good")]
    assert clock.delays == [1800.0]


async def test_tibber_today_and_tomorrow_across_midnight(mock_bus, clock, api):
    api.answers.append(httpx.Response(200, json=fixture("tibber_price_info.json")))
    clock.now, clock.limit = at("2026-12-25T23:40:00+01:00"), 2
    base = "data.viewer.homes[0].currentSubscription.priceInfo."
    selector = {"series": [base + "today", base + "tomorrow"], "value": "total", "slot": {"start": "startsAt", "duration": "PT1H"}}
    adapter, group = await poll(mock_bus, {"current_slot": selector})
    await run(adapter, group)
    price_info = fixture("tibber_price_info.json")["data"]["viewer"]["homes"][0]["currentSubscription"]["priceInfo"]
    assert published(mock_bus) == [(price_info["today"][23]["total"], "good"), (price_info["tomorrow"][0]["total"], "good")]
    assert len(api.requests) == 1


async def test_a_gap_keeps_the_last_value_and_says_so(mock_bus, clock, api):
    series = {"x": [{"s": 0, "e": 600, "v": 1}, {"s": 1200, "e": 1800, "v": 2}]}
    api.answers.append(httpx.Response(200, json=series))
    clock.now, clock.limit = 300.0, 3
    adapter, group = await poll(mock_bus, {"current_slot": {"series": "x", "value": "v", "slot": {"start": "s", "end": "e"}}})
    await run(adapter, group)
    assert clock.delays == [300.0, 600.0, 600.0]
    assert published(mock_bus) == [(1, "good"), (2, "good")]  # nothing at 600: the gap made up no value
    assert len(api.requests) == 1


THREE_SLOTS = {"x": [{"s": 1000, "e": 1900, "v": 1}, {"s": 1900, "e": 2800, "v": 2}, {"s": 2800, "e": 3700, "v": 3}]}


async def test_a_failed_fetch_at_a_slot_boundary_still_delivers_the_new_slot(mock_bus, clock, api):
    """Review #1619: the fetch due at 1900 fails, but the stored answer knows the slot that starts then."""
    api.answers.extend([httpx.Response(200, json=THREE_SLOTS), httpx.Response(429, headers={"Retry-After": "1800"})])
    clock.now, clock.limit = 1000.0, 2
    adapter, group = await poll(mock_bus, {"current_slot": {"series": "x", "value": "v", "slot": {"start": "s", "end": "e"}}, "interval_s": 900})
    await run(adapter, group)
    assert len(api.requests) == 2
    assert published(mock_bus) == [(1, "good"), (2, "good")]
    assert last_status(mock_bus).detail_code == "httpApiCapabilityErrors"  # the failure stays visible
    assert errors(adapter)["now"].code == "httpApiRateLimited"


async def test_a_fetch_that_fails_after_a_slot_boundary_still_delivers_the_new_slot(mock_bus, clock, monkeypatch):
    """Review #1619: the fetch starts at 1890, the boundary is 1900, the 429 comes back at 1905."""
    answers = [httpx.Response(200, json=THREE_SLOTS), httpx.Response(429, headers={"Retry-After": "1800"})]
    requests = []

    def handler(request):
        requests.append(clock.now)
        if len(requests) == 2:
            clock.now = 1905.0  # the answer takes a while
        return answers.pop(0)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(http_api, "_client_factory", lambda **kw: httpx.AsyncClient(transport=transport, **kw))
    monkeypatch.setattr(http_api, "build_pinned_url_targets", lambda url, **kw: ([url], {}, {}))
    clock.now, clock.limit = 1000.0, 2
    adapter, group = await poll(mock_bus, {"current_slot": {"series": "x", "value": "v", "slot": {"start": "s", "end": "e"}}, "interval_s": 890})
    await run(adapter, group)
    assert requests == [1000.0, 1890.0]
    assert published(mock_bus) == [(1, "good"), (2, "good")]


async def test_a_value_from_the_stored_answer_keeps_the_fetch_failure_as_the_status(mock_bus, clock, api):
    """Review #1619: after a 429 the cache gives the next slot, but the API is no more ready than before."""
    api.answers.extend([httpx.Response(200, json=THREE_SLOTS), httpx.Response(429, headers={"Retry-After": "1800"})])
    clock.now, clock.limit = 1000.0, 3
    adapter, group = await poll(mock_bus, {"current_slot": {"series": "x", "value": "v", "slot": {"start": "s", "end": "e"}}, "interval_s": 800})
    await run(adapter, group)
    assert len(api.requests) == 2  # at 1000 and 1800, none at 1900
    assert published(mock_bus) == [(1, "good"), (2, "good")]
    assert last_status(mock_bus).detail_code == "httpApiCapabilityErrors"
    assert errors(adapter)["now"].code == "httpApiRateLimited"


async def test_a_failed_fetch_before_a_slot_boundary_delivers_nothing_new(mock_bus, clock, api):
    api.answers.extend([httpx.Response(200, json={"x": [{"s": 0, "e": 10000, "v": 1}]}), httpx.Response(500)])
    clock.now, clock.limit = 0.0, 2
    adapter, group = await poll(mock_bus, {"current_slot": {"series": "x", "value": "v", "slot": {"start": "s", "end": "e"}}, "interval_s": 900})
    await run(adapter, group)
    assert len(api.requests) == 2
    assert published(mock_bus) == [(1, "good")]
    assert errors(adapter)["now"].code == "httpApiHttpError"


async def test_data_out_of_date_shows_in_the_status_and_keeps_the_value(mock_bus, clock, api):
    api.answers.append(httpx.Response(200, json={"x": [{"s": 0, "e": 600, "v": 1}]}))
    clock.now, clock.limit = 300.0, 2
    adapter, group = await poll(mock_bus, {"current_slot": {"series": "x", "value": "v", "slot": {"start": "s", "end": "e"}}})
    await run(adapter, group)
    # 600: the series ended; then the next fetch at 300 + 3600 gives the same stale answer.
    assert clock.delays == [300.0, 3300.0]
    assert published(mock_bus) == [(1, "good")]
    assert errors(adapter)["now"].code == "httpApiNoCurrentData"
    status = last_status(mock_bus)
    assert (status.severity, status.detail_code) == ("warning", "httpApiCapabilityErrors")
    assert "no current data" in status.detail
    assert await adapter.read(group.bindings[0]) == 1


async def test_an_unreadable_series_is_a_bad_value(mock_bus, clock, api):
    api.answers.append(httpx.Response(200, json={"x": [{"s": "later", "e": 600}]}))
    clock.now = 300.0
    adapter, group = await poll(mock_bus, {"current_slot": {"series": "x", "slot": {"start": "s", "end": "e"}}})
    await run(adapter, group)
    assert published(mock_bus) == [(None, "bad")]
    assert errors(adapter)["now"].code == "httpApiSeriesInvalid"
    assert clock.delays == [3600.0]  # no slot to wait for


async def test_a_missing_value_in_the_current_entry_is_a_bad_value(mock_bus, clock, api):
    api.answers.append(httpx.Response(200, json={"x": [{"s": 0, "e": 600}]}))
    clock.now = 300.0
    adapter, group = await poll(mock_bus, {"current_slot": {"series": "x", "value": "v", "slot": {"start": "s", "end": "e"}}})
    await run(adapter, group)
    assert published(mock_bus) == [(None, "bad")]
    assert errors(adapter)["now"].code == "httpApiValueNotFound"


async def test_placeholders_in_the_entry_paths(mock_bus, clock, api):
    api.answers.append(httpx.Response(200, json={"days": {"1970-01-01": [{"from": 0, "len": 3600, "v": 7}]}}))
    clock.now = 1800.0  # 1970-01-01 01:30 in Zurich: the series of that day
    selector = {"series": "days.${date.today}", "value": "v", "slot": {"start": "from", "duration_field": "len"}}
    adapter, group = await poll(mock_bus, {"current_slot": selector})
    await run(adapter, group)
    assert published(mock_bus) == [(7, "good")]
    assert clock.delays == [1800.0]  # the slot ends before midnight


async def test_the_day_total_moves_on_at_midnight_without_a_request(mock_bus, clock, api):
    api.answers.append(httpx.Response(200, json=fixture("forecast_solar_estimate.json")))
    clock.now, clock.limit = at("2026-12-25T23:50:00+01:00"), 2
    adapter, group = await poll(mock_bus, {"value": "result.watt_hours_day.${date.today}", "interval_s": 7200})
    await run(adapter, group)
    assert clock.delays == [600.0, 7200.0 - 600.0]
    assert published(mock_bus) == [(2036, "good"), (2048, "good")]
    assert len(api.requests) == 1


async def test_a_date_in_the_query_is_rendered_per_fetch(mock_bus, clock, api):
    api.answers.append(httpx.Response(200, json={"v": 1}))
    clock.now, clock.limit = at("2026-12-25T23:30:00+01:00"), 2
    adapter, group = await poll(mock_bus, {"value": "v"}, query={"date": "${date.tomorrow}"})
    await run(adapter, group)
    assert [request.url.params["date"] for request in api.requests] == ["2026-12-26", "2026-12-27"]


def early_by(clock, monkeypatch, seconds):
    """The event loop's clock wakes *seconds* before every requested time."""

    async def early_sleep(delay):
        clock.delays.append(delay)
        if len(clock.delays) >= clock.limit:
            raise Stop
        clock.now += delay - seconds

    monkeypatch.setattr(http_api, "_sleep", early_sleep)


async def test_a_fetch_due_at_midnight_asks_for_the_new_day_also_when_the_sleep_ends_early(mock_bus, clock, api, monkeypatch):
    """Review #1619: woken 4 ms before midnight, the query still named the day that just ended."""
    api.answers.extend([httpx.Response(200, json={"v": 25}), httpx.Response(200, json={"v": 26})])
    clock.now, clock.limit = at("2026-12-25T23:00:00+01:00"), 2
    early_by(clock, monkeypatch, 0.004)
    adapter, group = await poll(mock_bus, {"value": "v", "interval_s": 3600}, query={"day": "${date.today}"})
    await run(adapter, group)
    assert [request.url.params["day"] for request in api.requests] == ["2026-12-25", "2026-12-26"]
    assert published(mock_bus) == [(25, "good"), (26, "good")]


async def test_a_fetch_due_at_midnight_reads_the_new_day_s_value_also_when_the_sleep_ends_early(mock_bus, clock, api, monkeypatch):
    """The value path of the same fetch reads the day the request was due for, not the one that ended."""
    api.answers.append(httpx.Response(200, json={"day": {"2026-12-25": 25, "2026-12-26": 26}}))
    clock.now, clock.limit = at("2026-12-25T23:00:00+01:00"), 2
    early_by(clock, monkeypatch, 0.004)
    adapter, group = await poll(mock_bus, {"value": "day.${date.today}", "interval_s": 3600})
    await run(adapter, group)
    assert len(api.requests) == 2
    assert published(mock_bus) == [(25, "good"), (26, "good")]


async def test_a_cached_answer_of_yesterday_s_query_is_fetched_anew(mock_bus, clock, api):
    api.answers.append(httpx.Response(200, json={"v": 2}))
    clock.now = at("2026-12-25T23:30:00+01:00")
    adapter, group = await poll(mock_bus, {"value": "v"}, query={"date": "${date.today}"})
    yesterday = adapter._render(group.capability, {}).fingerprint()
    await adapter._cache.store(group.key, CachedResponse(yesterday, clock.now, b'{"v": 1}'))
    clock.now += 3600  # past midnight: today is another date, the request another one
    await run(adapter, group)
    assert published(mock_bus) == [(2, "good")]
    assert len(api.requests) == 1


async def test_the_whole_series_as_one_value(mock_bus, clock, api):
    api.answers.append(httpx.Response(200, json=fixture("forecast_solar_estimate.json")))
    clock.now = at("2026-12-25T12:30:00+01:00")
    adapter, group = await poll(mock_bus, {"value": "result.watts"})
    await run(adapter, group)
    assert published(mock_bus) == [(fixture("forecast_solar_estimate.json")["result"]["watts"], "good")]
    adapter, group = await poll(mock_bus, {"value": "result.watt_hours_day", "data_type": "STRING"})
    await run(adapter, group)
    assert published(mock_bus)[-1] == ('{"2026-12-25":2036,"2026-12-26":2048}', "good")


# ── server time zone ─────────────────────────────────────────────────────


async def test_the_server_time_zone_comes_from_the_settings(monkeypatch, caplog):
    from obs.db import database

    db = database.Database(":memory:")
    await db.connect()
    monkeypatch.setattr(database, "_db", db)
    try:
        assert await server_timezone() == ZoneInfo("Europe/Zurich")  # nothing configured
        await db.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('timezone', 'America/New_York')")
        await db.commit()
        assert await server_timezone() == ZoneInfo("America/New_York")
        await db.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('timezone', 'Mars/Olympus')")
        await db.commit()
        assert await server_timezone() == ZoneInfo("Europe/Zurich")
        assert "time zone not readable" in caplog.text
    finally:
        await db.disconnect()


async def test_connect_takes_the_server_time_zone(mock_bus, monkeypatch):
    async def new_york():
        return ZoneInfo("America/New_York")

    monkeypatch.setattr(http_api, "server_timezone", new_york)
    adapter, _ = await poll(mock_bus, {"value": "v"})
    assert adapter._tz == ZoneInfo("America/New_York")
    assert adapter._today() == datetime.now(UTC).astimezone(ZoneInfo("America/New_York")).date()


# ── review #1619, round 4 ────────────────────────────────────────────────


TWO_SLOTS = {"x": [{"s": 0, "e": 600, "v": 1}, {"s": 600, "e": 7200, "v": 2}]}
SLOTS = {"current_slot": {"series": "x", "value": "v", "slot": {"start": "s", "end": "e"}}, "interval_s": 3600}


async def test_a_sleep_that_ends_early_delivers_the_new_slot_only_once(mock_bus, clock, api, monkeypatch):
    api.answers.append(httpx.Response(200, json=TWO_SLOTS))
    clock.now, clock.limit = 300.0, 2
    early_by(clock, monkeypatch, 0.004)
    adapter, group = await poll(mock_bus, SLOTS)
    await run(adapter, group)
    # Woken 4 ms before 600: slot 2 once, then the wait for the next fetch, not 4 ms for slot 2 again.
    assert published(mock_bus) == [(1, "good"), (2, "good")]
    assert clock.delays == [300.0, pytest.approx(3300.004)]
    assert len(api.requests) == 1


async def test_a_failed_fetch_that_delivered_a_boundary_does_not_deliver_it_again(mock_bus, clock, api, monkeypatch):
    api.answers.extend([httpx.Response(200, json={"x": [{"s": 0, "e": 3600, "v": 1}, {"s": 3600, "e": 9000, "v": 2}]}), httpx.Response(500)])
    clock.now, clock.limit = 0.0, 2
    early_by(clock, monkeypatch, 0.004)
    adapter, group = await poll(mock_bus, SLOTS)
    await run(adapter, group)
    # Fetch and boundary both fall on 3600: the failed fetch delivers slot 2 once and backs off.
    assert published(mock_bus) == [(1, "good"), (2, "good")]
    assert clock.delays == [3600.0, pytest.approx(60.0)]


def late(clock, monkeypatch, body, seconds):
    """The answer arrives *seconds* after the request was sent."""
    requests = []

    def handler(request):
        requests.append(request)
        clock.now += seconds
        return httpx.Response(200, json=body)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(http_api, "_client_factory", lambda **kw: httpx.AsyncClient(transport=transport, **kw))
    monkeypatch.setattr(http_api, "build_pinned_url_targets", lambda url, **kw: ([url], {}, {}))
    return requests


async def test_an_answer_after_midnight_is_read_for_the_date_its_request_named(mock_bus, clock, monkeypatch):
    clock.now = at("2026-12-25T23:59:59+01:00")
    requests = late(clock, monkeypatch, {"days": {"2026-12-25": 25}}, 2)
    stored = []
    adapter, group = await poll(mock_bus, {"value": "days.${date.today}", "interval_s": 3600}, query={"day": "${date.today}"})

    async def store(key, entry):
        stored.append((entry.fetched_at, entry.evaluated_at))

    monkeypatch.setattr(adapter._cache, "store", store)
    await run(adapter, group)
    assert [request.url.params["day"] for request in requests] == ["2026-12-25"]
    assert published(mock_bus) == [(25, "good")]
    # The cache keeps the time the request was rendered for, so it renders to the same request again,
    # and beside it the time the answer was read for: the test data export needs both (review #1629).
    assert stored == [(at("2026-12-25T23:59:59+01:00"), at("2026-12-26T00:00:01+01:00"))]


async def test_an_answer_after_midnight_without_a_date_in_its_request_is_read_for_now(mock_bus, clock, monkeypatch):
    clock.now = at("2026-12-25T23:59:59+01:00")
    late(clock, monkeypatch, {"days": {"2026-12-25": 25, "2026-12-26": 26}}, 2)
    stored = []
    adapter, group = await poll(mock_bus, {"value": "days.${date.today}", "interval_s": 3600})

    async def store(key, entry):
        stored.append((entry.fetched_at, entry.evaluated_at))

    monkeypatch.setattr(adapter._cache, "store", store)
    await run(adapter, group)
    assert published(mock_bus) == [(26, "good")]
    # The cache keeps the time the answer was read for: the request has no date, so it renders the
    # same at that time, and the test data export reads the value the poll published (review #1629).
    assert stored == [(at("2026-12-26T00:00:01+01:00"), None)]


MIDNIGHT = at("2026-12-26T00:00:00+01:00")
# A request for 25 December whose answer holds the first slot of the 26th, too.
DATED_SLOTS = {
    "days": {
        "2026-12-25": [
            {"s": MIDNIGHT - 900, "e": MIDNIGHT, "v": 25},
            {"s": MIDNIGHT, "e": MIDNIGHT + 900, "v": 26},
        ]
    }
}
DATED_SERIES = {"interval_s": 3600, "current_slot": {"series": "days.${date.today}", "value": "v", "slot": {"start": "s", "end": "e"}}}


async def test_a_dated_answer_keeps_its_date_at_a_later_slot_boundary(mock_bus, clock, api):
    # Review #1619: at the midnight boundary the stored answer was read for the 26th and gave bad.
    api.answers.append(httpx.Response(200, json=DATED_SLOTS))
    clock.now, clock.limit = at("2026-12-25T23:50:00+01:00"), 2
    adapter, group = await poll(mock_bus, DATED_SERIES, query={"day": "${date.today}"})
    await run(adapter, group)
    assert [request.url.params["day"] for request in api.requests] == ["2026-12-25"]
    assert published(mock_bus) == [(25, "good"), (26, "good")]
    assert clock.delays == [600.0, pytest.approx(900.0)]
    # Read again at the slot boundary without a request: the cache holds that time for the test data
    # export, beside the date of the request (review #1629).
    stored = await adapter._cache.load(group.key)
    assert (stored.fetched_at, stored.evaluated_at) == (at("2026-12-25T23:50:00+01:00"), pytest.approx(MIDNIGHT))


async def test_a_dated_answer_from_the_cache_keeps_its_date_after_a_restart(mock_bus, clock, api):
    api.answers.append(httpx.Response(500))
    clock.now, clock.limit = at("2026-12-25T23:55:00+01:00"), 2
    adapter, group = await poll(mock_bus, DATED_SERIES, query={"day": "${date.today}"})
    rendered = adapter._render(group.capability, group.params, clock.now)
    await adapter._cache.store(group.key, CachedResponse(rendered.fingerprint(), at("2026-12-25T23:50:00+01:00"), json.dumps(DATED_SLOTS).encode()))
    await run(adapter, group)
    assert api.requests == []
    assert published(mock_bus) == [(25, "good"), (26, "good")]


async def test_a_time_beyond_the_float_range_is_a_bad_answer_and_the_poll_goes_on(mock_bus, clock, api):
    broken = {"x": [{"s": 10**309, "e": 600, "v": 1}]}
    api.answers.extend([httpx.Response(200, json=broken), httpx.Response(200, json=TWO_SLOTS)])
    clock.now, clock.limit = 300.0, 2
    adapter, group = await poll(mock_bus, SLOTS)
    await run(adapter, group)
    assert len(api.requests) == 2
    assert published(mock_bus) == [(None, "bad"), (2, "good")]
