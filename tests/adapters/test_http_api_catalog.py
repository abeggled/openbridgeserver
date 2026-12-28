"""Profile catalog of the HTTP_API adapter (#1627): index, hash, compatibility, cache, fetching."""

from __future__ import annotations

import hashlib
import json

import httpx
import pytest
from pydantic import ValidationError

from obs.adapters.http_api import catalog
from obs.adapters.http_api.catalog import (
    CatalogEntry,
    CatalogError,
    CatalogIndex,
    CatalogSettings,
    ProfileOrigin,
    check_catalog_url,
    find_entry,
    listing,
    load_index,
    load_profile,
    profile_digest,
)
from obs.security.url_targets import UrlTargetBlockedError, UrlTargetDecision

URL = "https://catalog.example/profiles/main/index.json"
PROFILE = {
    "schema": 1,
    "name": "AC THOR 9s",
    "version": "1.0",
    "author": "Beispiel",
    "capabilities": {"power": {"kind": "poll", "request": {"path": "/data.jsn"}, "value": "power_ac9", "interval_s": 60}},
}
PROFILE_BYTES = json.dumps(PROFILE, indent=2).encode()
SHA = hashlib.sha256(PROFILE_BYTES).hexdigest()


def entry(**changes):
    raw = {
        "id": "my-pv/ac-thor-9s",
        "name": "AC THOR 9s",
        "version": "1.0",
        "author": "Beispiel",
        "description": "Heizstab",
        "profile_schema": 1,
        "path": "profiles/my-pv/ac-thor-9s/profile.json",
        "sha256": SHA,
    }
    raw.update(changes)
    return raw


def index(*entries):
    return {"schema": 1, "profiles": list(entries) or [entry()]}


@pytest.fixture(autouse=True)
def fresh_cache():
    catalog.clear_cache()
    yield
    catalog.clear_cache()


@pytest.fixture
def server(monkeypatch):
    """A catalog server: ``files`` maps URLs to bodies or status codes; ``calls`` lists the fetched URLs."""
    state = {
        "files": {URL: json.dumps(index()).encode(), "https://catalog.example/profiles/main/profiles/my-pv/ac-thor-9s/profile.json": PROFILE_BYTES},
        "calls": [],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        state["calls"].append(url)
        body = state["files"].get(url, 404)
        if isinstance(body, int):
            return httpx.Response(body)
        if isinstance(body, Exception):
            raise body
        return httpx.Response(200, content=body)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(catalog, "_client_factory", lambda **kw: httpx.AsyncClient(transport=transport, **kw))
    monkeypatch.setattr(catalog, "build_pinned_url_targets", lambda url, **kw: ([url], {"Host": "catalog.example"}, {}))
    return state


# ── settings and models ──────────────────────────────────────────────────


def test_the_default_is_the_community_repository():
    settings = CatalogSettings()
    assert settings.enabled is True
    assert settings.url == "https://raw.githubusercontent.com/open-bridge-project/openbridgeserver-profiles/main/index.json"


@pytest.mark.parametrize(
    "url",
    [
        "http://catalog.example/index.json",
        "https:///index.json",
        "https://user:pw@catalog.example/i.json",
        "https://catalog.example/i.json#x",
        "https://catalog.example:99999/i.json",
    ],
)
def test_a_catalog_url_is_https_without_credentials(url):
    with pytest.raises(ValueError):
        check_catalog_url(url)
    with pytest.raises(ValidationError):
        CatalogSettings(url=url)


def test_a_catalog_url_is_stripped():
    assert check_catalog_url("  https://catalog.example/index.json ") == "https://catalog.example/index.json"


@pytest.mark.parametrize("path", ["/abs/profile.json", "../up.json", "a//b.json", "a/./b.json", "https://x/p.json", "a?b", "a#b", "a\\b"])
def test_an_entry_path_stays_below_the_index(path):
    with pytest.raises(ValidationError):
        CatalogEntry(**entry(path=path))


@pytest.mark.parametrize("entry_id", ["My-PV/x", "/x", "a/b/c/d/e", "x" * 65])
def test_an_entry_id_is_a_short_lower_case_path(entry_id):
    with pytest.raises(ValidationError):
        CatalogEntry(**entry(id=entry_id))


def test_an_index_of_an_unknown_schema_or_with_duplicates_is_refused():
    with pytest.raises(ValidationError, match="Unknown index schema"):
        CatalogIndex.model_validate({"schema": 2, "profiles": []})
    with pytest.raises(ValidationError, match="twice"):
        CatalogIndex.model_validate(index(entry(), entry()))


def test_the_digest_ignores_formatting_and_key_order():
    assert profile_digest(PROFILE) == profile_digest(json.loads(json.dumps(PROFILE, indent=4, sort_keys=True)))
    assert profile_digest(PROFILE) != profile_digest({**PROFILE, "version": "1.1"})


def test_the_digest_reads_whole_numbers_as_a_browser_does():
    """Review #1629: a browser writes ``1.0`` back as ``1``; the unchanged catalog profile must still match."""
    written = {**PROFILE, "instance_fields": {"scale": {"type": "number", "default": 1.0}}, "limits": [2.0, [0.0]]}
    read_back = {**PROFILE, "instance_fields": {"scale": {"type": "number", "default": 1}}, "limits": [2, [0]]}
    assert profile_digest(written) == profile_digest(read_back)
    # A fraction, a string and true stay what they are.
    assert profile_digest({**PROFILE, "x": 1.5}) != profile_digest({**PROFILE, "x": 1})
    assert profile_digest({**PROFILE, "x": "1"}) != profile_digest({**PROFILE, "x": 1})
    assert profile_digest({**PROFILE, "x": True}) != profile_digest({**PROFILE, "x": 1})


# ── listing ──────────────────────────────────────────────────────────────


def origin(**changes):
    raw = {"catalog_url": URL, "id": "my-pv/ac-thor-9s", "version": "1.0", "sha256": SHA, "profile_digest": profile_digest(PROFILE)}
    raw.update(changes)
    return ProfileOrigin(**raw)


def listed(origin_, digest=None, *entries):
    parsed = CatalogIndex.model_validate(index(*entries))
    return listing(URL, parsed, origin_, digest).entries


def test_the_listing_marks_compatible_entries():
    entries = listed(None, None, entry(), entry(id="other/device", profile_schema=2))
    assert [(e["id"], e["compatible"], e["installed_version"], e["update_available"], e["modified"]) for e in entries] == [
        ("my-pv/ac-thor-9s", True, None, False, False),
        ("other/device", False, None, False, False),
    ]


def test_the_listing_marks_the_installed_entry_and_a_newer_version():
    assert listed(origin(), profile_digest(PROFILE))[0] | {} == {
        **entry(),
        "compatible": True,
        "installed_version": "1.0",
        "update_available": False,
        "modified": False,
    }
    newer = listed(origin(sha256="0" * 64, version="0.9"), profile_digest(PROFILE))[0]
    assert (newer["installed_version"], newer["update_available"], newer["modified"]) == ("0.9", True, False)


def test_the_listing_marks_an_edited_profile():
    assert listed(origin(), profile_digest({**PROFILE, "description": "edited"}))[0]["modified"] is True


def test_an_origin_in_another_catalog_is_not_installed_here():
    item = listed(origin(catalog_url="https://other.example/index.json"), profile_digest(PROFILE))[0]
    assert (item["installed_version"], item["update_available"], item["modified"]) == (None, False, False)


# ── fetching ─────────────────────────────────────────────────────────────


async def test_the_index_is_fetched_and_cached(server, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(catalog, "_now", lambda: clock[0])
    first = await load_index(URL)
    assert [item.id for item in first.profiles] == ["my-pv/ac-thor-9s"]
    assert await load_index(URL) is first
    assert server["calls"] == [URL]
    await load_index(URL, refresh=True)
    clock[0] += catalog.CACHE_TTL_S + 1
    await load_index(URL)
    assert server["calls"] == [URL, URL, URL]


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (b"{no json", "invalidIndex"),
        (json.dumps({"schema": 1, "profiles": [{"id": "x"}]}).encode(), "invalidIndex"),
        (404, "httpError"),
        (301, "httpError"),
        (b" " * (catalog.MAX_INDEX_BYTES + 1), "tooLarge"),
        (httpx.ConnectError("refused"), "unreachable"),
    ],
)
async def test_an_unusable_index_is_an_error(server, body, code):
    server["files"][URL] = body
    with pytest.raises(CatalogError) as caught:
        await load_index(URL)
    assert caught.value.code == code


async def test_the_next_address_is_tried_when_one_does_not_answer(server, monkeypatch):
    server["files"]["https://192.0.2.1/profiles/main/index.json"] = httpx.ConnectError("refused")
    server["files"]["https://192.0.2.2/profiles/main/index.json"] = json.dumps(index()).encode()
    monkeypatch.setattr(
        catalog,
        "build_pinned_url_targets",
        lambda url, **kw: ([url.replace("catalog.example", "192.0.2.1"), url.replace("catalog.example", "192.0.2.2")], {}, {}),
    )
    assert (await load_index(URL)).profiles[0].id == "my-pv/ac-thor-9s"


async def test_a_blocked_target_is_an_error(monkeypatch):
    decision = UrlTargetDecision(False, URL, "catalog.example", ["127.0.0.1"], ["127.0.0.1"], "loopback")

    def blocked(url, **kw):
        raise UrlTargetBlockedError(decision)

    monkeypatch.setattr(catalog, "build_pinned_url_targets", blocked)
    with pytest.raises(CatalogError) as caught:
        await load_index(URL)
    assert (caught.value.code, caught.value.params) == ("targetBlocked", {"host": "catalog.example"})

    def unresolved(url, **kw):
        raise ValueError("Blocked unresolved URL target")

    monkeypatch.setattr(catalog, "build_pinned_url_targets", unresolved)
    with pytest.raises(CatalogError) as caught:
        await load_index(URL)
    assert caught.value.code == "targetBlocked"


async def test_the_targets_are_checked_for_https(monkeypatch, server):
    seen = []
    monkeypatch.setattr(catalog, "build_pinned_url_targets", lambda url, **kw: seen.append(kw) or ([url], {}, {}))
    await load_index(URL)
    assert seen == [{"require_https": True, "preserve_userinfo": False}]


def test_find_entry_names_an_unknown_one():
    parsed = CatalogIndex.model_validate(index())
    assert find_entry(parsed, "my-pv/ac-thor-9s").version == "1.0"
    with pytest.raises(CatalogError) as caught:
        find_entry(parsed, "nope")
    assert caught.value.code == "unknownEntry"


async def test_a_profile_is_loaded_once_and_checked(server):
    item = CatalogEntry(**entry())
    assert await load_profile(URL, item) == PROFILE
    assert await load_profile(URL, item) == PROFILE
    assert len(server["calls"]) == 1


@pytest.mark.parametrize(
    ("body", "changes", "code"),
    [
        (b"tampered", {}, "hashMismatch"),
        (b"{no json", {}, "invalidCatalogProfile"),
        (json.dumps({**PROFILE, "capabilities": {}}).encode(), {}, "invalidCatalogProfile"),
        (PROFILE_BYTES, {"version": "2.0"}, "indexMismatch"),
        (PROFILE_BYTES, {"name": "Other"}, "indexMismatch"),
        (PROFILE_BYTES, {"profile_schema": 2}, "incompatible"),
    ],
)
async def test_a_profile_that_does_not_fit_its_entry_is_refused(server, body, changes, code):
    server["files"]["https://catalog.example/profiles/main/profiles/my-pv/ac-thor-9s/profile.json"] = body
    sha = hashlib.sha256(body).hexdigest() if code != "hashMismatch" else SHA
    with pytest.raises(CatalogError) as caught:
        await load_profile(URL, CatalogEntry(**entry(sha256=sha, **changes)))
    assert caught.value.code == code
