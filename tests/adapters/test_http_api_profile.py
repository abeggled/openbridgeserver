"""Profile schema and request rendering of the HTTP_API adapter (#1615)."""

from __future__ import annotations

import copy
import json

import pytest
from pydantic import ValidationError

from obs.adapters.http_api.profile import (
    MAX_PROFILE_BYTES,
    MIN_POLL_INTERVAL_S,
    ProfileError,
    check_values,
    parse_profile,
    placeholders,
)
from obs.adapters.http_api.render import Context, join_url, mask, render_request, render_value_path, secret_values, text_of


def base_profile(**changes):
    profile = {
        "schema": 1,
        "name": "Demo",
        "version": "1.0",
        "author": "tests",
        "instance_fields": {"token": {"secret": True}, "site": {"type": "string", "required": False, "default": "home"}},
        "auth": {"type": "bearer", "token": "${instance.token}"},
        "binding_fields": {"relay": {"type": "integer", "options": [1, 2], "default": 1}},
        "capabilities": {
            "price": {"kind": "poll", "request": {"path": "/sites/${instance.site}/price"}, "value": "data.price", "interval_s": 900},
            "open": {"kind": "command", "request": {"method": "POST", "path": "/relay/${binding.relay}", "body": {"on": "${value}"}}},
        },
    }
    profile.update(changes)
    return profile


def with_capability(**capability):
    profile = base_profile()
    profile["capabilities"] = {"cap": capability}
    return profile


def invalid(profile, match):
    with pytest.raises((ValidationError, ProfileError), match=match):
        parse_profile(profile)


# ── accepted profiles ─────────────────────────────────────────────────────


def test_a_complete_profile_is_accepted():
    profile = parse_profile(base_profile())
    assert profile.name == "Demo"
    assert profile.secret_fields() == {"token"}
    assert profile.capabilities["price"].interval_s == 900
    assert profile.capabilities["open"].kind == "command"


@pytest.mark.parametrize(
    "auth",
    [
        {"type": "none"},
        {"type": "basic", "username": "${instance.user}", "password": "${instance.token}"},
        {"type": "api_key", "location": "header", "name": "X-Api-Key", "value": "${instance.token}"},
        {"type": "api_key", "location": "query", "name": "apikey", "value": "${instance.token}"},
    ],
)
def test_every_sign_in_kind_is_accepted(auth):
    profile = base_profile(auth=auth)
    profile["instance_fields"]["user"] = {"type": "string"}
    assert parse_profile(profile).auth.type == auth["type"]


def test_an_api_key_in_the_path_is_carried_by_the_paths():
    profile = base_profile(auth={"type": "api_key", "location": "path"})
    profile["capabilities"]["price"]["request"]["path"] = "/${instance.token}/estimate"
    assert parse_profile(profile).auth.location == "path"


def test_text_answers_and_types():
    profile = with_capability(kind="poll", request={"path": "/status"}, response="text", interval_s=60, data_type="STRING")
    assert parse_profile(profile).capabilities["cap"].response == "text"


# ── rejected profiles: guardrails ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("path", "match"),
    [
        ("https://evil.example/x", "starts with '/'"),
        ("relative", "starts with '/'"),
        ("//evil.example/x", "no '//'"),
        ("/a/../b", "'..' segments"),
        ("/a/./b", "'..' segments"),
        ("/x?key=1", "'query'"),
        ("/x#frag", "'query'"),
        ("/a\\b", "'query'"),
        ("/a b", "'query'"),
        ("/a\nb", "'query'"),
    ],
)
def test_a_path_never_leaves_the_instance_host(path, match):
    invalid(with_capability(kind="command", request={"path": path}), match)


def test_placeholders_are_values_not_expressions():
    invalid(with_capability(kind="command", request={"path": "/${__import__('os')}"}), "Unknown placeholder")
    invalid(with_capability(kind="command", request={"path": "/${instance.token"}), "Unclosed placeholder")
    invalid(with_capability(kind="command", request={"path": "/${instance.missing}"}), "not an instance field")
    invalid(with_capability(kind="command", request={"path": "/${binding.missing}"}), "not a binding field")


def test_code_like_text_stays_text():
    profile = with_capability(kind="command", request={"method": "POST", "path": "/run", "body": {"cmd": "__import__('os').system('id')"}})
    assert parse_profile(profile).capabilities["cap"].request.body == {"cmd": "__import__('os').system('id')"}


def test_only_a_command_sends_the_value():
    invalid(with_capability(kind="poll", request={"path": "/x/${value}"}, interval_s=60), "only a command")


def test_a_secret_has_no_place_in_the_value_path():
    invalid(with_capability(kind="poll", request={"path": "/x"}, value="${instance.token}", interval_s=60), "value path")


def test_credentials_must_come_from_a_secret_field():
    invalid(base_profile(auth={"type": "bearer", "token": "hunter2"}), "secret instance field")
    invalid(base_profile(auth={"type": "bearer", "token": "${instance.site}"}), "secret instance field")
    invalid(base_profile(auth={"type": "basic", "username": "${binding.relay}", "password": "${instance.token}"}), "binding field cannot sign in")


def test_a_secret_field_has_no_default():
    profile = base_profile()
    profile["instance_fields"]["token"]["default"] = "abc"
    invalid(profile, "cannot have a default")


@pytest.mark.parametrize(
    ("auth", "match"),
    [
        ({"type": "api_key", "location": "header", "name": "X-Key"}, "needs name and value"),
        ({"type": "api_key", "location": "header", "name": "Bad Name", "value": "${instance.token}"}, "Invalid header name"),
        ({"type": "api_key", "location": "query", "name": "a&b", "value": "${instance.token}"}, "Invalid query name"),
        ({"type": "api_key", "location": "header", "name": "Host", "value": "${instance.token}"}, "cannot carry"),
        ({"type": "api_key", "location": "path", "name": "x"}, "neither name nor value"),
        ({"type": "api_key", "location": "path"}, "no request path references"),
        ({"type": "oauth"}, "type"),
    ],
)
def test_api_key_placement_rules(auth, match):
    invalid(base_profile(auth=auth), match)


@pytest.mark.parametrize(
    ("request_", "match"),
    [
        ({"path": "/x", "headers": {"Host": "evil.example"}}, "cannot set the header"),
        ({"path": "/x", "headers": {"Authorization": "Basic abc"}}, "cannot set the header"),
        ({"path": "/x", "headers": {"Bad Header": "1"}}, "Invalid header name"),
        ({"path": "/x", "headers": {"X-Ok": "a\r\nInjected: 1"}}, "control characters"),
        # httpx sends header values as ASCII; a profile must not get as far as the request (review #1618).
        ({"path": "/x", "headers": {"X-Room": "K\u00fcche"}}, "outside ASCII"),
        ({"path": "/x", "query": {"a=b": "1"}}, "Invalid query parameter name"),
        ({"method": "GET", "path": "/x", "body": {"a": 1}}, "has no body"),
        ({"method": "POST", "path": "/x", "body": {"a": "x" * 20000}}, "exceeds"),
        ({"method": "POST", "path": "/x", "body": {"a": float("nan")}}, None),
        ({"method": "TRACE", "path": "/x"}, "method"),
    ],
)
def test_request_rules(request_, match):
    profile = with_capability(kind="command", request=request_)
    if match is None:  # NaN is valid JSON for Python's encoder: accepted as a value
        parse_profile(profile)
        return
    invalid(profile, match)


def test_a_body_that_is_no_json_is_rejected():
    profile = with_capability(kind="command", request={"method": "POST", "path": "/x", "body": {"a": object()}})
    with pytest.raises(ProfileError, match="not JSON"):
        parse_profile(profile)


def test_kind_rules():
    invalid(with_capability(kind="command", request={"path": "/x"}, interval_s=60), "A command has no interval_s")
    invalid(with_capability(kind="poll", request={"path": "/x"}), "needs interval_s")
    invalid(with_capability(kind="poll", request={"path": "/x"}, interval_s=MIN_POLL_INTERVAL_S - 1), "greater than or equal")
    invalid(with_capability(kind="poll", request={"path": "/x"}, interval_s=60, response="text", value="a"), "leave 'value' and 'current_slot' empty")


def test_names_versions_and_sizes():
    invalid(base_profile(version="1 0"), "version has")
    invalid(base_profile(schema=2), "schema")
    invalid(base_profile(unknown=True), "Extra inputs")
    invalid(base_profile(capabilities={}), "at least 1")
    profile = base_profile()
    profile["capabilities"]["Bad-Name"] = profile["capabilities"].pop("price")
    invalid(profile, "Invalid name")
    with pytest.raises(ProfileError, match="JSON object"):
        parse_profile([1])
    with pytest.raises(ProfileError, match="exceeds"):
        parse_profile(base_profile(description="x" * (MAX_PROFILE_BYTES + 1)))
    with pytest.raises(ProfileError, match="not JSON"):
        parse_profile(base_profile(description=object()))


def test_field_defaults_and_options_fit_their_type():
    profile = base_profile()
    profile["binding_fields"]["relay"]["default"] = "one"
    invalid(profile, "expected integer")
    profile = base_profile()
    profile["binding_fields"]["relay"]["default"] = 3
    invalid(profile, "not one of the options")
    profile = base_profile()
    profile["binding_fields"]["relay"]["options"] = [1, "two"]
    invalid(profile, "expected integer")


def test_check_values():
    profile = parse_profile(base_profile())
    assert check_values(profile.instance_fields, {"token": "t"}, "values") == {"token": "t", "site": "home"}
    assert check_values(profile.binding_fields, {}, "params") == {"relay": 1}
    with pytest.raises(ProfileError, match="token is required"):
        check_values(profile.instance_fields, {"token": ""}, "values")
    with pytest.raises(ProfileError, match="unknown field"):
        check_values(profile.instance_fields, {"token": "t", "other": 1}, "values")
    with pytest.raises(ProfileError, match="expected string"):
        check_values(profile.instance_fields, {"token": 5}, "values")
    with pytest.raises(ProfileError, match="not one of the options"):
        check_values(profile.binding_fields, {"relay": 3}, "params")
    fields = {"token": {"secret": True}, "site": {}, "note": {"required": False}}
    optional = parse_profile(base_profile(instance_fields=fields))
    assert check_values(optional.instance_fields, {"token": "t", "site": "s"}, "values") == {"token": "t", "site": "s"}
    for value, field_type in ((True, "boolean"), (1.5, "number"), (2, "number")):
        typed = parse_profile(base_profile(instance_fields={"token": {"secret": True}, "site": {}, "x": {"type": field_type}}))
        assert check_values(typed.instance_fields, {"token": "t", "site": "s", "x": value}, "values")["x"] == value


def test_placeholders_lists_the_references():
    assert placeholders("/a/${instance.x}/${binding.y}?${value}") == ["instance.x", "binding.y", "value"]
    assert placeholders("plain") == []


# ── rendering ─────────────────────────────────────────────────────────────


def render(profile_dict, capability, instance=None, binding=None, **value):
    profile = parse_profile(profile_dict)
    return render_request(
        "https://api.example/base/",
        profile,
        profile.capabilities[capability],
        Context(instance or {"token": "t0k/en", "site": "home"}, binding or {}, **value),
    )


def test_placeholders_are_encoded_for_their_place():
    profile = base_profile()
    profile["capabilities"]["price"]["request"].update({"query": {"q": "${instance.site} & more"}, "headers": {"X-Site": "${instance.site}"}})
    rendered = render(profile, "price", {"token": "t", "site": "a/b c"})
    assert rendered.url == "https://api.example/base/sites/a%2Fb%20c/price"
    assert rendered.query == {"q": "a/b c & more"}
    assert rendered.headers["X-Site"] == "a/b c"
    assert rendered.headers["Authorization"] == "Bearer t"
    assert rendered.headers["Accept"] == "application/json"
    assert rendered.content is None


def test_a_value_keeps_its_json_type_in_the_body():
    rendered = render(base_profile(), "open", binding={"relay": 2}, value=True)
    assert rendered.url.endswith("/relay/2")
    assert json.loads(rendered.content) == {"on": True}
    assert rendered.headers["Content-Type"] == "application/json"
    mixed = base_profile()
    mixed["capabilities"]["open"]["request"]["body"] = {"text": "set ${value}", "list": ["${binding.relay}", 3], "${binding.relay}": None}
    assert json.loads(render(mixed, "open", binding={"relay": 1}, value=False).content) == {"text": "set false", "list": [1, 3], "1": None}


def test_a_placeholder_cannot_climb_out_of_the_path():
    with pytest.raises(ProfileError, match="'.' or '..'"):
        render(base_profile(), "price", {"token": "t", "site": ".."})


def test_a_placeholder_cannot_break_a_header():
    profile = base_profile()
    profile["capabilities"]["price"]["request"]["headers"] = {"X-Site": "${instance.site}"}
    with pytest.raises(ProfileError, match="line break"):
        render(profile, "price", {"token": "t", "site": "a\r\nInjected: 1"})


def test_a_placeholder_cannot_put_non_ascii_into_a_header():
    """Review #1618: httpx would fail while building the request, after the status said ready."""
    profile = base_profile()
    profile["capabilities"]["price"]["request"]["headers"] = {"X-Site": "${instance.site}"}
    with pytest.raises(ProfileError, match="outside ASCII"):
        render(profile, "price", {"token": "t", "site": "K\u00fcche"})
    assert render(profile, "price", {"token": "t", "site": "Kueche"}).headers["X-Site"] == "Kueche"


def test_every_sign_in_kind_lands_where_it_belongs():
    basic = base_profile(auth={"type": "basic", "username": "${instance.user}", "password": "${instance.token}"})
    basic["instance_fields"]["user"] = {}
    assert render(basic, "price", {"token": "pw", "site": "s", "user": "u"}).basic_auth == ("u", "pw")
    header = base_profile(auth={"type": "api_key", "location": "header", "name": "X-Key", "value": "${instance.token}"})
    assert render(header, "price").headers["X-Key"] == "t0k/en"
    query = base_profile(auth={"type": "api_key", "location": "query", "name": "key", "value": "${instance.token}"})
    assert render(query, "price").query == {"key": "t0k/en"}
    none = base_profile(auth={"type": "none"})
    rendered = render(none, "price")
    assert "Authorization" not in rendered.headers and rendered.basic_auth is None


def test_text_responses_accept_anything():
    profile = with_capability(kind="poll", request={"path": "/status"}, response="text", interval_s=60)
    assert render(profile, "cap").headers["Accept"] == "*/*"


def test_missing_values_and_value_outside_a_command():
    with pytest.raises(ProfileError, match="has no value"):
        render(base_profile(), "price", {"token": "t"})
    with pytest.raises(ProfileError, match="outside a command"):
        Context({}).lookup("value")


def test_the_host_is_checked_once_more():
    profile = parse_profile(base_profile())
    capability = copy.deepcopy(profile.capabilities["price"])
    object.__setattr__(capability.request, "path", "@evil.example/x")  # bypasses the validator on purpose
    with pytest.raises(ProfileError, match="left the instance's host"):
        render_request("https://api.example", profile, capability, Context({"token": "t", "site": "s"}))


def test_fingerprints_change_with_the_request():
    first = render(base_profile(), "price")
    assert first.fingerprint() == render(base_profile(), "price").fingerprint()
    assert first.fingerprint() != render(base_profile(), "price", {"token": "other", "site": "home"}).fingerprint()
    assert "t0k" not in first.fingerprint()


def test_value_path_secrets_and_masking():
    profile = parse_profile(
        base_profile(capabilities={"p": {"kind": "poll", "request": {"path": "/x"}, "value": "items.${binding.relay}", "interval_s": 60}})
    )
    assert render_value_path(profile.capabilities["p"], Context({}, {"relay": 2})) == "items.2"
    secrets = secret_values(profile, {"token": "a/b", "site": "home"})
    assert secrets == ["a%2Fb", "a/b"]
    assert mask("GET https://h/a%2Fb/x?k=a/b", secrets) == "GET https://h/***/x?k=***"
    assert secret_values(profile, {"token": ""}) == []


def test_the_shared_json_path():
    from obs.core.json_path import extract_json_path

    data = {"a": [{"b": 1}], "c": "text"}
    assert extract_json_path(data, "a[0].b") == extract_json_path(data, "a.0.b") == 1
    assert extract_json_path(data, "") is data
    with pytest.raises(TypeError, match="Cannot traverse str"):
        extract_json_path(data, "c.d")
    with pytest.raises(KeyError):
        extract_json_path(data, "missing")


def test_text_of_and_join_url():
    assert [text_of(v) for v in (True, False, None, {"a": 1}, [1], 2.5)] == ["true", "false", "", '{"a":1}', "[1]", "2.5"]
    assert join_url("https://h/base/", "/x") == "https://h/base/x"
