"""Test data for shared HTTP_API profiles (#1627): trimming, export, check and the command line."""

from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from obs.adapters.http_api import check as check_cli
from obs.adapters.http_api.cache import CachedResponse
from obs.adapters.http_api.fixtures import _take, check_fixtures, export_fixtures, trim_answer
from obs.adapters.http_api.profile import parse_profile
from obs.adapters.http_api.render import Context
from obs.adapters.http_api.sharing import ExportError

TZ = ZoneInfo("Europe/Zurich")
SECRET = "geheim-4711"
# 2026-12-26 14:40 local time
FETCHED = datetime(2026, 12, 26, 14, 40, tzinfo=TZ).timestamp()

# A status file as small devices answer it: much more than any profile reads.
STATUS = {
    "power_ac9": 5813,
    "temp1": 553,
    "cur_sn": "20012345678",
    "cur_ip": "192.0.2.10",
    "meter_ssid": "Heimnetz",
    "relays": [{"on": False, "serial": "a"}, {"on": True, "serial": "b"}],
}
PRICES = {
    "today": [
        {"start": "2026-12-26T14:00:00+01:00", "price": 0.21, "level": "NORMAL", "id": 1},
        {"start": "2026-12-26T15:00:00+01:00", "price": 0.25, "level": "HIGH", "id": 2},
    ],
    "tomorrow": [],
    "meta": {"account": "4711"},
}


def profile(**changes):
    raw = {
        "schema": 1,
        "name": "Testgerät",
        "version": "1.0",
        "author": "Beispiel",
        "instance_fields": {"token": {"secret": True}, "unit": {"default": "w"}},
        "auth": {"type": "bearer", "token": "${instance.token}"},
        "binding_fields": {"relay": {"type": "integer", "options": [0, 1], "default": 0}},
        "capabilities": {
            "power": {"kind": "poll", "request": {"path": "/data.jsn"}, "value": "power_ac9", "interval_s": 60, "data_type": "FLOAT"},
            "temp": {"kind": "poll", "request": {"path": "/data.jsn"}, "value": "temp1", "interval_s": 60},
            "relay": {"kind": "poll", "request": {"path": "/data.jsn"}, "value": "relays.${binding.relay}.on", "interval_s": 60},
            "price": {
                "kind": "poll",
                "request": {"path": "/prices"},
                "interval_s": 3600,
                "current_slot": {"series": ["today", "tomorrow"], "value": "price", "slot": {"start": "start", "duration": "PT1H"}},
            },
            "version": {"kind": "poll", "request": {"path": "/version"}, "response": "text", "interval_s": 3600},
            "switch": {"kind": "command", "request": {"method": "POST", "path": "/switch", "body": {"on": "${value}"}}},
        },
        "objects": {
            "power": {"capability": "power", "name": "Leistung", "data_type": "FLOAT"},
            "relay_1": {"capability": "relay", "name": "Relais 2", "data_type": "BOOLEAN", "params": {"relay": 1}},
            "price": {"capability": "price", "name": "Preis", "data_type": "FLOAT"},
            "switch": {"capability": "switch", "name": "Schalter", "data_type": "BOOLEAN"},
        },
    }
    raw.update(changes)
    return raw


def config(**changes):
    raw = {"base_url": "http://192.0.2.10", "profile": profile(), "values": {"token": SECRET}}
    raw.update(changes)
    return raw


def key(capability, params=None):
    """The cache key of a poll, with its parameters resolved as the adapter resolves them."""
    from obs.adapters.http_api.adapter import PollGroup
    from obs.adapters.http_api.profile import check_values

    parsed = parse_profile(profile())
    return PollGroup(capability, parsed.capabilities[capability], check_values(parsed.binding_fields, params or {}, "params")).key


def fingerprint(capability_id, params=None, cfg=None):
    """The fingerprint of the poll's request, as the adapter stores it with the answer."""
    from obs.adapters.http_api.adapter import HttpApiAdapterConfig
    from obs.adapters.http_api.profile import check_values
    from obs.adapters.http_api.render import render_request
    from obs.adapters.http_api.series import local_date

    parsed = HttpApiAdapterConfig(**(cfg or config()))
    profile_ = parsed.parsed_profile
    context = Context(parsed.resolved_values, check_values(profile_.binding_fields, params or {}, "params"), today=local_date(FETCHED, TZ))
    return render_request(parsed.base_url, profile_, profile_.capabilities[capability_id], context).fingerprint()


def cached(body, capability_id="power", params=None, cfg=None) -> CachedResponse:
    return CachedResponse(fingerprint(capability_id, params, cfg), FETCHED, body if isinstance(body, bytes) else json.dumps(body).encode())


def capability(name, raw=None):
    return parse_profile(raw or profile()).capabilities[name]


CTX = Context({"token": SECRET}, {"relay": 1})


# ── trimming ─────────────────────────────────────────────────────────────


def test_a_value_path_keeps_exactly_its_value():
    assert trim_answer(capability("power"), STATUS, CTX) == {"power_ac9": 5813}


def test_a_list_index_keeps_its_place_and_nothing_else():
    assert trim_answer(capability("relay"), STATUS, CTX) == {"relays": [None, {"on": True}]}


def test_a_missing_path_keeps_nothing():
    raw = profile()
    raw["capabilities"]["power"]["value"] = "nowhere.deep"
    assert trim_answer(capability("power", raw), STATUS, CTX) is None
    raw["capabilities"]["power"]["value"] = "relays.7.on"
    assert trim_answer(capability("power", raw), STATUS, CTX) is None
    raw["capabilities"]["power"]["value"] = "power_ac9.deeper"
    assert trim_answer(capability("power", raw), STATUS, CTX) is None


def test_an_empty_value_path_keeps_the_whole_answer():
    raw = profile()
    raw["capabilities"]["power"]["value"] = ""
    assert trim_answer(capability("power", raw), STATUS, CTX) == STATUS


def test_a_text_answer_is_the_value_itself():
    assert trim_answer(capability("version"), "fw 1.2.3", CTX) == "fw 1.2.3"


def test_a_series_keeps_its_entries_with_the_fields_the_profile_reads():
    assert trim_answer(capability("price"), PRICES, CTX) == {
        "today": [{"start": "2026-12-26T14:00:00+01:00", "price": 0.21}, {"start": "2026-12-26T15:00:00+01:00", "price": 0.25}],
        "tomorrow": [],
    }


def test_a_series_of_timestamp_keys_keeps_every_key():
    raw = profile()
    raw["capabilities"]["price"]["current_slot"] = {"series": "prices", "value": "v", "slot": {"keys": True}}
    data = {"prices": {"2026-12-26T14:00:00+01:00": {"v": 1, "x": 2}, "2026-12-26T15:00:00+01:00": {"v": 3}}, "other": 1}
    assert trim_answer(capability("price", raw), data, CTX) == {
        "prices": {"2026-12-26T14:00:00+01:00": {"v": 1}, "2026-12-26T15:00:00+01:00": {"v": 3}}
    }


def test_a_series_that_is_no_container_is_kept_as_it_is():
    assert trim_answer(capability("price"), {"today": 3, "tomorrow": "x", "meta": 1}, CTX) == {"today": 3, "tomorrow": "x"}


def test_taking_two_paths_merges_them_and_leaves_the_source_alone():
    source = {"a": {"b": 1, "c": 2, "d": 3}, "e": [1, 2]}
    result = _take(source, ["a"], None)
    result = _take(source, ["a", "b"], result)
    result = _take(source, ["e", "1"], result)
    result = _take(source, ["e", "0"], result)
    assert result == {"a": {"b": 1, "c": 2, "d": 3}, "e": [1, 2]}
    result["a"]["b"] = 99
    assert source["a"]["b"] == 1
    assert _take([1, 2], ["x"], "kept") == "kept"
    assert _take({"a": 1}, ["b"], "kept") == "kept"


def test_a_negative_index_is_read_as_the_poll_reads_it():
    """Review #1629: ``samples.-1.power`` reads the last item; the trimmed answer must keep it there."""
    raw = profile()
    raw["capabilities"]["power"]["value"] = "samples.-1.power"
    data = {"samples": [{"power": 12}, {"power": 23, "unused": 87}]}
    trimmed = trim_answer(capability("power", raw), data, CTX)
    assert trimmed == {"samples": [None, {"power": 23}]}
    # The same path finds the same value in the trimmed answer.
    assert _take(trimmed, ["samples", "-1", "power"], None) == {"samples": [None, {"power": 23}]}


def test_list_positions_outside_the_list_add_nothing():
    assert _take([1, 2], ["-2"], None) == [1, None]
    assert _take([1, 2], ["-3"], "kept") == "kept"
    assert _take([1, 2], ["2"], "kept") == "kept"


# ── export ───────────────────────────────────────────────────────────────


def all_cached():
    return {
        key("power"): cached(STATUS),
        key("relay", {"relay": 1}): cached(STATUS, "relay", {"relay": 1}),
        key("price"): cached(PRICES, "price"),
        key("version"): cached(b"fw 1.2.3", "version"),
    }


def test_the_export_trims_every_answer_and_names_what_has_none():
    bindings = [
        ("SOURCE", {"capability": "version"}),
        ("SOURCE", {"capability": "power"}),  # the same as the object: one answer
        ("SOURCE", {"capability": "temp"}),  # polled, nothing stored yet
        ("DEST", {"capability": "switch"}),
        ("SOURCE", {"capability": "nonexistent"}),
        ("SOURCE", {"capability": "relay", "params": {"relay": 5}}),
    ]
    result = export_fixtures(config(), bindings, all_cached(), TZ)
    assert result.missing == ["temp"]
    fixtures = result.fixtures
    assert fixtures["schema"] == 1 and fixtures["timezone"] == "Europe/Zurich"
    # The parameters as the adapter resolves them: the default of a binding field included.
    assert [(a["capability"], a["params"]) for a in fixtures["answers"]] == [
        ("power", {"relay": 0}),
        ("price", {"relay": 0}),
        ("relay", {"relay": 1}),
        ("version", {"relay": 0}),
    ]
    assert fixtures["answers"][0] == {
        "capability": "power",
        "params": {"relay": 0},
        "fetched_at": "2026-12-26T14:40:00+01:00",
        "body": {"power_ac9": 5813},
    }
    text = json.dumps(fixtures)
    for private in ("cur_sn", "20012345678", "cur_ip", "Heimnetz", "serial", "level", "4711"):
        assert private not in text
    assert check_fixtures(parse_profile(profile()), fixtures)[1] == []


def test_an_answer_to_another_request_counts_as_missing():
    """Review #1629: the profile moved power from /data.jsn to /other; the stored answer is the old endpoint's."""
    moved = profile()
    moved["capabilities"]["power"]["request"]["path"] = "/other"
    result = export_fixtures(config(profile=moved), [], {key("power"): cached(STATUS)}, TZ)
    assert "power" in result.missing and result.fixtures["answers"] == []


def test_a_request_that_no_longer_renders_counts_as_missing():
    broken = profile()
    broken["instance_fields"]["site"] = {"required": False}
    broken["capabilities"]["power"]["request"]["path"] = "/x/${instance.site}"
    result = export_fixtures(config(profile=broken), [], {key("power"): cached(STATUS)}, TZ)
    assert "power" in result.missing


def test_the_values_a_value_path_uses_go_along_and_the_check_reads_with_them():
    """Review #1629: exporter and check read ${instance.channel} the same way, secrets stay out."""
    raw = profile()
    raw["instance_fields"]["channel"] = {"default": "first"}
    raw["capabilities"]["power"]["value"] = "${instance.channel}.power"
    raw["objects"] = {"power": {"capability": "power", "name": "Leistung", "data_type": "FLOAT"}}
    cfg = config(profile=raw, values={"token": SECRET, "channel": "second"})
    body = {"first": {"power": 100}, "second": {"power": 120}}
    result = export_fixtures(cfg, [], {key("power"): cached(body, cfg=cfg)}, TZ)
    assert result.fixtures["instance"] == {"channel": "second"}
    assert result.fixtures["answers"][0]["body"] == {"second": {"power": 120}}
    checked, problems = check_fixtures(parse_profile(raw), result.fixtures)
    assert problems == [] and checked == ["answers[0] power = 120.0"]
    assert SECRET not in json.dumps(result.fixtures)


def test_an_unknown_or_secret_instance_value_in_the_test_data_is_refused():
    parsed = parse_profile(profile())
    for name in ("token", "nope"):
        raw = {**fixtures(*complete()), "instance": {name: "x"}}
        assert check_fixtures(parsed, raw) == ([], [f"fixtures.instance.{name}: no non-secret instance field of the profile"])


def test_the_export_refuses_test_data_the_check_would_refuse_as_too_large(monkeypatch):
    """Review #1629: several answers below the poll limit can together pass the file limit."""
    from obs.adapters.http_api import fixtures as module

    monkeypatch.setattr(module, "MAX_FIXTURES_BYTES", 400)
    with pytest.raises(ExportError) as caught:
        export_fixtures(config(), [], all_cached(), TZ)
    assert caught.value.code == "fixturesTooLarge"
    assert caught.value.params["limit"] == 400 and caught.value.params["size"] > 400


def test_the_export_refuses_more_answers_than_the_check_takes(monkeypatch):
    """Review #1629: the check takes at most 256 answers, so the export stops before the download."""
    from obs.adapters.http_api import fixtures as module

    answers = len(export_fixtures(config(), [], all_cached(), TZ).fixtures["answers"])
    monkeypatch.setattr(module, "MAX_FIXTURES_ANSWERS", answers - 1)
    with pytest.raises(ExportError) as caught:
        export_fixtures(config(), [], all_cached(), TZ)
    assert caught.value.code == "fixturesTooManyAnswers"
    assert caught.value.params == {"count": answers, "limit": answers - 1}
    monkeypatch.setattr(module, "MAX_FIXTURES_ANSWERS", answers)
    assert len(export_fixtures(config(), [], all_cached(), TZ).fixtures["answers"]) == answers


def test_an_answer_that_is_no_json_counts_as_missing():
    result = export_fixtures(config(), [], {key("power"): cached(b"<html>")}, TZ)
    assert result.missing == ["power", "price", "relay"]
    assert result.fixtures["answers"] == []


def test_the_export_refuses_an_invalid_instance():
    with pytest.raises(ExportError) as caught:
        export_fixtures({"base_url": "http://x", "profile": {"schema": 1}}, [], {}, TZ)
    assert caught.value.code == "invalidProfile"


@pytest.mark.parametrize(
    ("value", "code"),
    [(f"Bearer {SECRET}", "secretInFixtures"), ("see HTTP://192.0.2.10/data.jsn", "baseUrlInFixtures")],
)
def test_the_export_refuses_a_secret_or_the_base_url(value, code):
    with pytest.raises(ExportError) as caught:
        export_fixtures(config(), [], {key("power"): cached({"power_ac9": value})}, TZ)
    assert caught.value.code == code
    assert caught.value.params == {"where": "answers[0].body.power_ac9"}


# ── check ────────────────────────────────────────────────────────────────


def answer(capability_id, body, params=None, fetched_at="2026-12-26T14:40:00+01:00"):
    return {"capability": capability_id, "params": params or {}, "fetched_at": fetched_at, "body": body}


def fixtures(*answers, timezone="Europe/Zurich"):
    return {"schema": 1, "timezone": timezone, "answers": list(answers)}


def complete():
    return [
        answer("power", {"power_ac9": 5813}),
        answer("relay", {"relays": [None, {"on": True}]}, {"relay": 1}),
        answer("price", trim_answer(capability("price"), PRICES, CTX)),
        answer("version", "fw 1.2.3"),
    ]


def test_complete_test_data_gives_every_value():
    checked, problems = check_fixtures(parse_profile(profile()), fixtures(*complete()))
    assert problems == []
    assert checked == [
        "answers[0] power = 5813.0",
        "answers[1] relay = True",
        "answers[2] price = 0.21",
        "answers[3] version = 'fw 1.2.3'",
    ]


def test_a_text_answer_may_be_recorded_as_json():
    checked, problems = check_fixtures(parse_profile(profile()), fixtures(*complete()[:3], answer("version", 123)))
    assert problems == [] and checked[-1] == "answers[3] version = '123'"


def test_an_object_without_an_answer_fails():
    _checked, problems = check_fixtures(parse_profile(profile()), fixtures(complete()[0]))
    assert problems == [
        "objects.relay_1: no answer of 'relay' with these parameters gives a value",
        "objects.price: no answer of 'price' with these parameters gives a value",
    ]


@pytest.mark.parametrize(
    ("bad", "problem"),
    [
        (answer("switch", {}), "answers[4] switch: the profile has no poll 'switch'"),
        (answer("gone", {}), "answers[4] gone: the profile has no poll 'gone'"),
        (answer("temp", {"other": 1}), "answers[4] temp: No value at 'temp1'"),
        (answer("relay", {}, {"relay": 7}), "answers[4] relay: params.relay: not one of the options"),
        (answer("price", {"today": [], "tomorrow": []}), "answers[4] price: No entry of the series covers the current time: no current data"),
    ],
)
def test_a_failing_answer_is_named(bad, problem):
    checked, problems = check_fixtures(parse_profile(profile()), fixtures(*complete(), bad))
    assert len(checked) == 4
    assert [p.split(" (")[0] for p in problems] == [problem]


def test_an_instance_field_without_a_default_cannot_be_checked():
    raw = profile()
    raw["instance_fields"]["site"] = {}
    raw["capabilities"]["temp"]["value"] = "${instance.site}"
    _checked, problems = check_fixtures(parse_profile(raw), fixtures(*complete(), answer("temp", {"x": 1})))
    assert problems == ["answers[4] temp: ${instance.site} has no value"]


def test_an_instance_field_with_a_default_takes_it():
    raw = profile()
    raw["capabilities"]["temp"]["value"] = "${instance.unit}"
    checked, problems = check_fixtures(parse_profile(raw), fixtures(*complete(), answer("temp", {"w": 7})))
    assert problems == [] and checked[-1] == "answers[4] temp = 7"


@pytest.mark.parametrize(
    "raw",
    [
        {"schema": 2, "timezone": "Europe/Zurich", "answers": []},
        fixtures(timezone="Mars/Olympus"),
        fixtures(answer("power", {}, fetched_at="2026-12-26T14:40:00")),
        {"schema": 1, "timezone": "UTC", "answers": [], "extra": 1},
    ],
)
def test_invalid_test_data_is_refused(raw):
    checked, problems = check_fixtures(parse_profile(profile()), raw)
    assert checked == [] and len(problems) == 1 and problems[0].startswith("fixtures: ")


# ── command line ─────────────────────────────────────────────────────────


@pytest.fixture
def files(tmp_path):
    def write(name, content):
        path = tmp_path / name
        path.write_text(content if isinstance(content, str) else json.dumps(content))
        return str(path)

    return write


def test_the_command_line_accepts_a_valid_profile(files, capsys):
    assert check_cli.main([files("p.json", profile())]) == 0
    assert capsys.readouterr().out.startswith("OK   ")


def test_the_command_line_checks_the_test_data(files, capsys):
    path = files("p.json", profile())
    assert check_cli.main([path, "--fixtures", files("f.json", fixtures(*complete()))]) == 0
    assert "OK   answers[3] version = 'fw 1.2.3'" in capsys.readouterr().out
    assert check_cli.main([path, "--fixtures", files("g.json", fixtures(complete()[0]))]) == 1
    assert "FAIL objects.price" in capsys.readouterr().out


@pytest.mark.parametrize(
    "content",
    ["{not json", {"schema": 1, "name": "x"}, " " * (check_cli.MAX_PROFILE_BYTES + 1)],
)
def test_the_command_line_refuses_an_invalid_profile(files, capsys, content):
    assert check_cli.main([files("p.json", content)]) == 1
    assert capsys.readouterr().out.startswith("FAIL ")


def test_the_command_line_names_missing_or_unreadable_files(files, tmp_path, capsys):
    assert check_cli.main([str(tmp_path / "none.json")]) == 1
    path = files("p.json", profile())
    assert check_cli.main([path, "--fixtures", str(tmp_path / "none.json")]) == 1
    assert check_cli.main([path, "--fixtures", files("f.json", "{")]) == 1
    assert capsys.readouterr().out.count("FAIL ") == 3


# ── review #1629, round 4 ────────────────────────────────────────────────


def test_a_value_path_the_instance_no_longer_renders_counts_as_missing():
    """The optional field behind ${instance.channel} was emptied: the export goes on without that answer."""
    raw = profile()
    raw["instance_fields"]["channel"] = {"required": False}
    raw["capabilities"]["power"]["value"] = "${instance.channel}.power"
    cfg = config(profile=raw, values={"token": SECRET})
    result = export_fixtures(cfg, [], {key("power"): cached({"meter": {"power": 42}}, cfg=cfg), key("price"): cached(PRICES, "price")}, TZ)
    assert "power" in result.missing
    assert [answer["capability"] for answer in result.fixtures["answers"]] == ["price"]


def test_the_export_keeps_the_fraction_of_the_time_an_answer_was_fetched_for():
    """A slot that begins within a second: the check must read the answer at its real time."""
    raw = profile()
    raw["capabilities"]["power"].pop("value")
    raw["capabilities"]["power"]["current_slot"] = {"series": "slots", "value": "power", "slot": {"start": "s", "end": "e"}}
    raw["objects"] = {"power": {"capability": "power", "name": "Leistung", "data_type": "FLOAT"}}
    cfg = config(profile=raw)
    body = {"slots": [{"s": 1800000000.25, "e": 1800003600.25, "power": 23}]}
    entry = CachedResponse(fingerprint("power", cfg=cfg), 1800000000.5, json.dumps(body).encode())
    result = export_fixtures(cfg, [], {key("power"): entry}, TZ)
    (answer,) = result.fixtures["answers"]
    assert answer["fetched_at"] == datetime.fromtimestamp(1800000000.5, TZ).isoformat()
    assert answer["fetched_at"].endswith(".500000+01:00")
    checked, problems = check_fixtures(parse_profile(raw), result.fixtures)
    assert problems == [] and checked == ["answers[0] power = 23.0"]
    # A whole second keeps its short form.
    whole = export_fixtures(cfg, [], {key("power"): CachedResponse(entry.fingerprint, 1800000001.0, entry.body)}, TZ)
    assert whole.fixtures["answers"][0]["fetched_at"] == datetime.fromtimestamp(1800000001, TZ).isoformat(timespec="seconds")


def test_a_dated_answer_read_after_midnight_keeps_both_times():
    """Review #1629: a request for the 25th answered after midnight; the poll read the slot of 00:00:01."""
    from obs.adapters.http_api.adapter import HttpApiAdapterConfig
    from obs.adapters.http_api.render import render_request
    from obs.adapters.http_api.series import local_date

    midnight = datetime.fromisoformat("2026-12-26T00:00:00+01:00").timestamp()
    raw = profile()
    power = raw["capabilities"]["power"]
    power.pop("value")
    power["request"]["query"] = {"day": "${date.today}"}
    power["current_slot"] = {"series": "days.${date.today}", "value": "v", "slot": {"start": "s", "end": "e"}}
    raw["objects"] = {"power": {"capability": "power", "name": "Leistung", "data_type": "FLOAT"}}
    cfg = config(profile=raw)
    parsed = HttpApiAdapterConfig(**cfg)
    requested = midnight - 1
    context = Context(parsed.resolved_values, {}, today=local_date(requested, TZ))
    fp = render_request(parsed.base_url, parsed.parsed_profile, parsed.parsed_profile.capabilities["power"], context).fingerprint()
    body = json.dumps({"days": {"2026-12-25": [{"s": midnight, "e": midnight + 900, "v": 26}]}}).encode()
    result = export_fixtures(cfg, [], {key("power"): CachedResponse(fp, requested, body, midnight + 1)}, TZ)
    (answer,) = result.fixtures["answers"]
    assert (answer["fetched_at"], answer["evaluated_at"]) == ("2026-12-25T23:59:59+01:00", "2026-12-26T00:00:01+01:00")
    assert check_fixtures(parse_profile(raw), result.fixtures) == (["answers[0] power = 26.0"], [])
    # Read at the time of the request alone, the slot of 00:00:01 is not current yet.
    del answer["evaluated_at"]
    checked, problems = check_fixtures(parse_profile(raw), result.fixtures)
    assert checked == [] and "covers the current time" in problems[0]


def test_an_answer_without_a_date_in_its_request_is_read_for_the_date_it_was_read_on():
    """Review #1629: read again after midnight, ${date.today} of the value path names the new day, like the poll."""
    raw = profile()
    raw["capabilities"]["power"]["value"] = "days.${date.today}"
    raw["objects"] = {"power": {"capability": "power", "name": "Leistung", "data_type": "FLOAT"}}
    cfg = config(profile=raw)
    fetched = datetime.fromisoformat("2026-12-25T23:00:00+01:00").timestamp()
    read = datetime.fromisoformat("2026-12-26T00:00:00+01:00").timestamp()
    body = json.dumps({"days": {"2026-12-25": 25, "2026-12-26": 26}}).encode()
    result = export_fixtures(cfg, [], {key("power"): CachedResponse(fingerprint("power", cfg=cfg), fetched, body, read)}, TZ)
    (answer,) = result.fixtures["answers"]
    assert answer["body"] == {"days": {"2026-12-26": 26}}
    assert check_fixtures(parse_profile(raw), result.fixtures) == (["answers[0] power = 26.0"], [])
