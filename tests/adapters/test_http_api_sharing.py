"""Sharing HTTP_API profiles (#1617): objects, export check, object plan and update preview."""

from __future__ import annotations

import copy

import pytest
from pydantic import ValidationError

from obs.adapters.http_api.profile import MAX_PROFILE_BYTES, ProfileError, parse_profile
from obs.adapters.http_api.sharing import (
    ExportError,
    ObjectLink,
    binding_identity,
    export_profile,
    objects_to_create,
    plan_objects,
    preview_profile,
)

SECRET = "tok/3n-0815"


def profile(**changes):
    raw = {
        "schema": 1,
        "name": "Shelly Pro 2",
        "version": "1.0",
        "author": "Beispiel",
        "instance_fields": {"token": {"secret": True}},
        "auth": {"type": "bearer", "token": "${instance.token}"},
        "binding_fields": {"relay": {"type": "integer", "options": [0, 1], "default": 0}},
        "capabilities": {
            "power": {
                "kind": "poll",
                "request": {"path": "/rpc/Switch.GetStatus", "query": {"id": "${binding.relay}"}},
                "value": "apower",
                "interval_s": 60,
            },
            "switch": {
                "kind": "command",
                "request": {"method": "POST", "path": "/rpc/Switch.Set", "body": {"id": "${binding.relay}", "on": "${value}"}},
            },
        },
        "objects": {
            "power_0": {
                "capability": "power",
                "name": "Leistung Kanal 1",
                "data_type": "FLOAT",
                "unit": "W",
                "params": {"relay": 0},
                "tags": ["energie", "energie"],
            },
            "power_1": {"capability": "power", "name": "Leistung Kanal 2", "data_type": "FLOAT", "unit": "W", "params": {"relay": 1}},
            "switch_0": {
                "capability": "switch",
                "name": "Relais Kanal 1",
                "data_type": "BOOLEAN",
                "params": {"relay": 0},
                "value_map": {"true": "true", "false": "false"},
            },
        },
    }
    raw.update(changes)
    return raw


def config(**changes):
    return {"base_url": "https://shelly.example/api", "profile": profile(), "values": {"token": SECRET}, **changes}


# ── objects in a profile ─────────────────────────────────────────────────


def test_a_profile_with_objects():
    parsed = parse_profile(profile())
    assert parsed.objects["power_1"].params == {"relay": 1}
    assert parsed.objects["switch_0"].value_map == {"true": "true", "false": "false"}


@pytest.mark.parametrize(
    ("objects", "message"),
    [
        ({"x": {"capability": "gone", "name": "X"}}, "no capability 'gone'"),
        ({"x": {"capability": "power", "name": "X", "params": {"relay": 7}}}, "not one of the options"),
        ({"x": {"capability": "power", "name": "X", "params": {"nope": 1}}}, "unknown field"),
        ({"x": {"capability": "power", "name": "X", "value_formula": "__import__('os')"}}, "value_formula"),
        ({"x": {"capability": "power", "name": "X", "data_type": "BLOB"}}, "data_type"),
        ({"x": {"capability": "power", "name": ""}}, "at least 1 character"),
        ({"X": {"capability": "power", "name": "X"}}, "Invalid name 'X'"),
        ({"x": {"capability": "power", "name": "X", "datapoint_id": "abc"}}, "Extra inputs"),
    ],
)
def test_object_rules(objects, message):
    with pytest.raises((ProfileError, ValidationError), match=message):
        parse_profile(profile(objects=objects))


def test_a_valid_formula_passes():
    parse_profile(profile(objects={"x": {"capability": "power", "name": "X", "value_formula": "x / 1000"}}))


# ── malicious imports ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"capabilities": {"x": {"kind": "command", "request": {"path": "https://evil.example/steal"}}}}, "starts with '/'"),
        ({"auth": {"type": "bearer", "token": "hard-coded-token"}}, "secret instance field"),
        ({"capabilities": {"x": {"kind": "poll", "request": {"path": "/x"}, "interval_s": 5}}}, "greater than or equal to 60"),
        ({"script": "rm -rf /"}, "Extra inputs"),
        ({"description": "x" * (MAX_PROFILE_BYTES + 1)}, "exceeds"),
    ],
)
def test_a_malicious_profile_is_refused(change, message):
    raw = profile(**change)
    if "capabilities" in change:
        raw["objects"] = {}
    with pytest.raises((ProfileError, ValidationError), match=message):
        parse_profile(raw)


# ── export ───────────────────────────────────────────────────────────────


def test_the_export_is_the_profile_without_instance_data():
    exported = export_profile(config())
    assert exported == profile()
    assert "base_url" not in exported and "values" not in exported
    assert SECRET not in str(exported)


@pytest.mark.parametrize(
    ("raw", "code", "where"),
    [
        (profile(description=f"Token: {SECRET}"), "secretInProfile", "description"),
        (profile(description="Key tok%2F3n-0815 in the path"), "secretInProfile", "description"),  # the path form of the secret
        (profile(objects={"x": {"capability": "power", "name": "X", "tags": [SECRET]}}), "secretInProfile", "objects.x.tags[0]"),
        (profile(description="Runs at HTTPS://SHELLY.EXAMPLE/API"), "baseUrlInProfile", "description"),
        (profile(author=" "), "authorMissing", None),
    ],
)
def test_the_export_refuses_what_must_not_leave(raw, code, where):
    with pytest.raises(ExportError) as caught:
        export_profile(config(profile=raw))
    assert caught.value.code == code
    assert caught.value.params.get("where") == where
    assert SECRET not in str(caught.value)


def test_a_secret_in_a_key_or_a_number_is_found_too():
    keyed = profile(binding_fields={**profile()["binding_fields"], "s3cret_key": {"required": False}})
    with pytest.raises(ExportError, match="binding_fields.s3cret_key"):
        export_profile(config(profile=keyed, values={"token": "s3cret_key"}))
    numbered = profile(instance_fields={"token": {"secret": True}, "port": {"type": "integer", "default": 48151623}})
    with pytest.raises(ExportError, match="instance_fields.port.default"):
        export_profile(config(profile=numbered, values={"token": "48151623"}))


def test_an_instance_that_does_not_load_cannot_export():
    with pytest.raises(ExportError) as caught:
        export_profile(config(values={}))
    assert caught.value.code == "invalidProfile"


# ── object plan ──────────────────────────────────────────────────────────


def link(object_id, exists=True):
    return ObjectLink(object_id=object_id, datapoint_id=f"dp-{object_id}", binding_id=f"b-{object_id}", binding_exists=exists)


def statuses(candidates):
    return {candidate.object_id: (candidate.status, candidate.proposed) for candidate in candidates}


def test_a_first_import_proposes_every_object():
    candidates = plan_objects(parse_profile(profile()), [], [], first_import=True)
    assert statuses(candidates) == {"power_0": ("new", True), "power_1": ("new", True), "switch_0": ("new", True)}
    power = candidates[0]
    assert (power.direction, power.config, power.tags, power.unit) == (
        "SOURCE",
        {"capability": "power", "params": {"relay": 0}},
        ["http_api", "energie"],
        "W",
    )
    assert candidates[2].direction == "DEST"
    assert candidates[2].value_map == {"true": "true", "false": "false"}


def test_an_update_offers_new_objects_and_knows_existing_and_deleted_ones():
    candidates = plan_objects(parse_profile(profile()), [link("power_0"), link("switch_0", exists=False)], [], first_import=False)
    assert statuses(candidates) == {"power_0": ("exists", False), "power_1": ("new", False), "switch_0": ("deleted", False)}
    assert candidates[0].datapoint_id == "dp-power_0"


def test_a_binding_with_the_same_capability_and_parameters_is_the_object():
    bound = [
        ("b1", "SOURCE", {"capability": "power", "params": {}}),
        ("b2", "DEST", {"capability": "switch", "params": {"relay": 9}}),
        ("b3", "SOURCE", {"capability": "power", "params": "bad"}),
    ]
    # params {} resolves to the default relay 0: the same as power_0. relay 9 is no option and matches nothing.
    candidates = plan_objects(parse_profile(profile()), [link("switch_0", exists=False)], bound, first_import=False)
    assert statuses(candidates) == {"power_0": ("exists", False), "power_1": ("new", False), "switch_0": ("deleted", False)}


def test_a_binding_kept_with_the_old_direction_is_not_the_object():
    """Review #1620: after poll became command, the kept SOURCE binding blocked the new DEST object."""
    raw = profile()
    raw["capabilities"]["power"] = raw["capabilities"]["switch"]
    bound = [
        ("b1", "SOURCE", {"capability": "power", "params": {"relay": 0}}),  # was a poll, the capability is a command now
        ("b2", "SOURCE", {"capability": "gone", "params": {}}),  # a capability the profile no longer has
    ]
    candidates = plan_objects(parse_profile(raw), [], bound, first_import=False)
    assert statuses(candidates)["power_0"] == ("new", False)
    assert candidates[0].direction == "DEST"
    # The same binding in the direction of the new kind is the object again.
    candidates = plan_objects(parse_profile(raw), [], [("b1", "DEST", {"capability": "power", "params": {"relay": 0}})], first_import=False)
    assert statuses(candidates)["power_0"] == ("exists", False)


def two_objects_on_one_request():
    raw = profile()
    power = raw["objects"]["power_0"]
    raw["objects"] = {
        "watts": {**power, "name": "Power W", "unit": "W"},
        "kilowatts": {**power, "name": "Power kW", "unit": "kW", "value_formula": "x / 1000"},
    }
    return parse_profile(raw)


def test_a_binding_linked_to_one_object_is_not_another_object_on_the_same_request():
    """Review #1620: once W was created, its binding made kW "exists" as well."""
    bound = [("b-watts", "SOURCE", {"capability": "power", "params": {"relay": 0}})]
    candidates = plan_objects(two_objects_on_one_request(), [link("watts")], bound, first_import=False)
    assert statuses(candidates) == {"watts": ("exists", False), "kilowatts": ("new", False)}


def test_a_binding_without_a_link_counts_for_one_object_at_most():
    one = [("b1", "SOURCE", {"capability": "power", "params": {"relay": 0}})]
    candidates = plan_objects(two_objects_on_one_request(), [], one, first_import=False)
    assert statuses(candidates) == {"watts": ("exists", False), "kilowatts": ("new", False)}
    two = [*one, ("b2", "SOURCE", {"capability": "power", "params": {}})]
    candidates = plan_objects(two_objects_on_one_request(), [], two, first_import=False)
    assert statuses(candidates) == {"watts": ("exists", False), "kilowatts": ("exists", False)}


def test_binding_identity():
    parsed = parse_profile(profile())
    assert binding_identity(parsed, {"capability": "power", "params": {"relay": 0}}) == binding_identity(parsed, {"capability": "power"})
    assert binding_identity(parsed, {"capability": "power", "params": {"relay": 5}}) is None


def ids(chosen):
    return [candidate.object_id for candidate in chosen]


def test_what_an_import_creates():
    candidates = plan_objects(parse_profile(profile()), [link("power_0"), link("switch_0", exists=False)], [], first_import=False)
    assert ids(objects_to_create(candidates, None, restore_missing=False)) == []  # an update proposes nothing
    assert ids(objects_to_create(candidates, ["power_1", "power_0", "switch_0"], restore_missing=False)) == ["power_1"]
    assert ids(objects_to_create(candidates, [], restore_missing=True)) == ["switch_0"]
    assert ids(objects_to_create(candidates, ["power_1"], restore_missing=True)) == ["power_1", "switch_0"]
    first = plan_objects(parse_profile(profile()), [], [], first_import=True)
    assert ids(objects_to_create(first, None, restore_missing=False)) == ["power_0", "power_1", "switch_0"]


# ── update preview ───────────────────────────────────────────────────────


def test_the_preview_of_an_update():
    new = copy.deepcopy(profile())
    new["version"] = "2.0"
    new["instance_fields"]["site"] = {"label": "Standort"}  # required, no default
    new["instance_fields"]["region"] = {"default": "eu"}  # has a default: needs no value
    new["capabilities"]["power"]["interval_s"] = 120  # changed
    new["capabilities"]["power"]["label"] = "Leistung"  # a label alone is no change of the request
    del new["capabilities"]["switch"]
    new["capabilities"]["energy"] = {"kind": "poll", "request": {"path": "/rpc/Switch.GetEnergy"}, "value": "total", "interval_s": 300}
    new["objects"] = {"power_0": profile()["objects"]["power_0"], "energy": {"capability": "energy", "name": "Energie", "data_type": "FLOAT"}}
    bindings = [
        ("b1", "dp1", "Relais Kanal 1", "DEST", {"capability": "switch", "params": {"relay": 0}}),
        ("b2", "dp2", "Leistung", "SOURCE", {"capability": "power", "params": {"relay": 0}}),
    ]
    preview = preview_profile(new, profile(), {"token": SECRET, "old": "x"}, [link("power_0")], bindings)
    assert (preview.name, preview.version, preview.previous_version, preview.author) == ("Shelly Pro 2", "2.0", "1.0", "Beispiel")
    assert {item.id: item.change for item in preview.capabilities} == {"power": "changed", "energy": "new", "switch": "removed"}
    power = next(item for item in preview.capabilities if item.id == "power")
    assert (power.method, power.path, power.query, power.interval_s) == ("GET", "/rpc/Switch.GetStatus", ["id"], 120)
    assert [(item.binding_id, item.datapoint_name, item.capability, item.reason) for item in preview.affected_bindings] == [
        ("b1", "Relais Kanal 1", "switch", "The profile has no capability 'switch'")
    ]
    assert statuses(preview.objects) == {"power_0": ("exists", False), "energy": ("new", False)}
    assert preview.missing_values == ["site"]
    assert preview.dropped_values == ["old"]


def test_an_unchanged_capability_and_a_first_import():
    preview = preview_profile(profile(), {"schema": 1, "broken": True}, {}, [], [])
    assert preview.previous_version is None
    assert {item.id: item.change for item in preview.capabilities} == {"power": "new", "switch": "new"}
    assert all(candidate.proposed for candidate in preview.objects)
    assert preview.missing_values == ["token"]
    same = preview_profile(profile(), profile(), {"token": SECRET}, [link("power_0")], [])
    assert {item.id: item.change for item in same.capabilities} == {"power": "unchanged", "switch": "unchanged"}


@pytest.mark.parametrize(
    ("direction", "config", "reason"),
    [
        ("SOURCE", {"capability": "power", "params": {"relay": 0}}, None),
        ("SOURCE", {"capability": "power", "params": {"relay": 7}}, "params.relay: not one of the options"),
        ("DEST", {"capability": "power", "params": {}}, "'power' is a poll: direction SOURCE"),
        ("SOURCE", {"capability": "power", "params": {"channel": 1}}, "unknown"),
        ("SOURCE", {"params": {}}, "capability"),  # a stored config the binding model refuses
    ],
)
def test_a_binding_is_affected_when_the_new_profile_would_refuse_it(direction, config, reason):
    """Review #1620: the same check as on saving a binding, not only "does the capability still exist"."""
    preview = preview_profile(profile(), profile(), {"token": SECRET}, [link("power_0")], [("b", "dp", "Leistung", direction, config)])
    reasons = [item.reason for item in preview.affected_bindings]
    if reason is None:
        assert reasons == []
    else:
        assert len(reasons) == 1 and reason in reasons[0]


def test_a_binding_whose_default_parameter_moves_is_affected():
    """Review #1620: relay left to its default 0 would silently switch to channel 1."""
    moved = profile(version="2.0", binding_fields={"relay": {"type": "integer", "options": [0, 1], "default": 1}})
    bindings = [
        ("b-default", "dp1", "Leistung", "SOURCE", {"capability": "power", "params": {}}),
        ("b-explicit", "dp2", "Leistung 0", "SOURCE", {"capability": "power", "params": {"relay": 0}}),
    ]
    preview = preview_profile(moved, profile(), {"token": SECRET}, [], bindings)
    assert [(item.binding_id, item.reason) for item in preview.affected_bindings] == [("b-default", "params.relay: 0 → 1")]


def test_a_binding_that_did_not_fit_before_is_judged_by_the_new_profile_alone():
    bindings = [("b", "dp", "Leistung", "SOURCE", {"capability": "power", "params": {"relay": 7}})]
    wider = profile(version="2.0", binding_fields={"relay": {"type": "integer", "options": [0, 1, 7], "default": 0}})
    assert preview_profile(wider, profile(), {"token": SECRET}, [], bindings).affected_bindings == []
    # Without a readable current profile there is nothing to compare with
    assert preview_profile(profile(), {"schema": 1, "broken": True}, {"token": SECRET}, [], bindings[:0]).affected_bindings == []
    fits = [("b", "dp", "Leistung", "SOURCE", {"capability": "power", "params": {}})]
    assert preview_profile(profile(), {"schema": 1, "broken": True}, {"token": SECRET}, [], fits).affected_bindings == []


def test_a_stored_value_the_new_profile_refuses_is_asked_for_again():
    """Review #1620: site was text and becomes an integer; the dialog must be able to collect it."""
    new = profile(
        version="2.0", instance_fields={"token": {"secret": True}, "site": {"type": "integer", "required": False}, "zone": {"type": "integer"}}
    )
    preview = preview_profile(new, profile(), {"token": SECRET, "site": "Büro", "zone": 3}, [], [])
    assert preview.missing_values == ["site"]  # zone fits, token fits, an optional site that does not fit is asked for too
    empty = preview_profile(new, profile(), {"token": SECRET, "site": "", "zone": 3}, [], [])
    assert empty.missing_values == []  # an optional field may stay empty


def test_a_link_to_a_deleted_datapoint_offers_no_datapoint_to_bind_again():
    parsed = parse_profile(profile())
    gone = ObjectLink(object_id="power_0", datapoint_id="dp-power_0", binding_id="b-power_0", binding_exists=False, datapoint_exists=False)
    kept = ObjectLink(object_id="power_1", datapoint_id="dp-power_1", binding_id="b-power_1", binding_exists=False)
    candidates = {candidate.object_id: candidate for candidate in plan_objects(parsed, [gone, kept], [], first_import=False)}
    assert (candidates["power_0"].status, candidates["power_0"].datapoint_id) == ("deleted", None)
    assert (candidates["power_1"].status, candidates["power_1"].datapoint_id) == ("deleted", "dp-power_1")


def test_an_update_offers_new_objects_without_preselecting_them():
    """Review #1620: an instance with a profile but without object links is updated, not imported first."""
    update = preview_profile(profile(version="2.0"), profile(objects={}), {"token": SECRET}, [], [])
    assert update.objects and not any(candidate.proposed for candidate in update.objects)


def test_the_preview_refuses_an_invalid_profile():
    with pytest.raises(ValidationError):
        preview_profile(profile(capabilities={}), profile(), {}, [], [])
