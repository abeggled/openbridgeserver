"""Profile catalog of the HTTP_API adapter (#1627, RFC #1503).

Users share profiles in a community repository; the OBS team keeps the
repository, it does not write the profiles. The repository publishes an
``index.json`` that its CI generates. OBS reads it here:

* The server fetches, never the browser, and only when someone opens the
  catalog: no request in the background. ``https`` only, no redirects, every
  target through ``obs/security/url_targets.py``, size limits for the index and
  for a profile.
* A profile counts only with the SHA-256 the index names. Then it goes through
  the same checks as a file import; HTTPS and the review of the pull request
  are the trust anchor, there are no signatures.
* A profile whose schema version OBS does not know is listed, but not offered.

An instance remembers where its profile came from (``ProfileOrigin``), so the
catalog can tell that a newer version exists. Nothing is ever updated on its own.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from obs.adapters.http_api.profile import MAX_PROFILE_BYTES, PROFILE_SCHEMA_VERSION, ProfileError, parse_profile
from obs.security.url_targets import UrlTargetBlockedError, build_pinned_url_targets

#: The index of the community repository; a fork or an internal catalog replaces it in the settings.
DEFAULT_CATALOG_URL = "https://raw.githubusercontent.com/open-bridge-project/openbridgeserver-profiles/main/index.json"
SETTING_ENABLED = "http_api.catalog_enabled"
SETTING_URL = "http_api.catalog_url"
INDEX_SCHEMA_VERSION = 1
MAX_INDEX_BYTES = 1_000_000
MAX_ENTRIES = 2000
CACHE_TTL_S = 300.0
HTTP_TIMEOUT_S = 15.0

ENTRY_ID_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,63}(/[a-z0-9][a-z0-9._-]{0,63}){0,3}$"
SHA256_PATTERN = r"^[0-9a-f]{64}$"

# Module seams for the tests.
_now = time.monotonic
_client_factory = httpx.AsyncClient

_STRICT = ConfigDict(extra="forbid")


class CatalogError(Exception):
    """The catalog or one of its profiles cannot be used; ``code`` is the key under ``adapters.httpApi.catalog.error``."""

    def __init__(self, code: str, detail: str, params: dict[str, Any] | None = None) -> None:
        super().__init__(detail)
        self.code = code
        self.params = params or {}


def check_catalog_url(url: str) -> str:
    url = url.strip()
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 - raises on an invalid port
    except ValueError as exc:
        raise ValueError(f"Invalid catalog URL: {exc}") from None
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("The catalog URL starts with https:// and names a host")
    if parts.username is not None or parts.password is not None or parts.fragment:
        raise ValueError("The catalog URL has no credentials and no fragment")
    return url


class CatalogSettings(BaseModel):
    model_config = _STRICT

    enabled: bool = True
    url: str = Field(default=DEFAULT_CATALOG_URL, min_length=1, max_length=512)

    @field_validator("url")
    @classmethod
    def _url(cls, url: str) -> str:
        return check_catalog_url(url)


class ProfileOrigin(BaseModel):
    """Where an instance's profile came from: one entry of one catalog."""

    model_config = _STRICT

    catalog_url: str = Field(max_length=512)
    id: str = Field(pattern=ENTRY_ID_PATTERN)
    version: str = Field(min_length=1, max_length=32)
    sha256: str = Field(pattern=SHA256_PATTERN)
    #: Digest of the profile as it was taken over; a different profile was edited since.
    profile_digest: str = Field(pattern=SHA256_PATTERN)


class CatalogEntry(BaseModel):
    model_config = _STRICT

    id: str = Field(pattern=ENTRY_ID_PATTERN)
    name: str = Field(min_length=1, max_length=100)
    version: str = Field(min_length=1, max_length=32)
    author: str = Field(default="", max_length=100)
    description: str = Field(default="", max_length=2000)
    #: The ``schema`` of the profile: OBS offers only the versions it knows.
    profile_schema: int
    #: Relative to the index, e.g. ``profiles/my-pv/ac-thor-9s/profile.json``.
    path: str = Field(min_length=1, max_length=256)
    sha256: str = Field(pattern=SHA256_PATTERN)

    @field_validator("path")
    @classmethod
    def _relative(cls, path: str) -> str:
        segments = path.split("/")
        if path.startswith("/") or ":" in path or "\\" in path or "?" in path or "#" in path or any(s in ("", ".", "..") for s in segments):
            raise ValueError("A catalog path is relative to the index, without '..', '?', '#' or a scheme")
        return path


class CatalogIndex(BaseModel):
    model_config = _STRICT

    schema_: int = Field(alias="schema")
    profiles: list[CatalogEntry] = Field(max_length=MAX_ENTRIES)

    @field_validator("schema_")
    @classmethod
    def _known(cls, version: int) -> int:
        if version != INDEX_SCHEMA_VERSION:
            raise ValueError(f"Unknown index schema {version}: this OBS reads {INDEX_SCHEMA_VERSION}")
        return version

    @field_validator("profiles")
    @classmethod
    def _unique(cls, entries: list[CatalogEntry]) -> list[CatalogEntry]:
        ids = [entry.id for entry in entries]
        if len(ids) != len(set(ids)):
            raise ValueError("The index names an entry twice")
        return entries


class CatalogListing(BaseModel):
    url: str
    entries: list[dict[str, Any]]


def profile_digest(profile: Any) -> str:
    """The SHA-256 of a profile's canonical JSON: the same profile, whatever its formatting.

    A whole number counts the same written as ``1`` or ``1.0``: a browser reads both as one
    number and writes it back as ``1``, so a profile taken over unchanged from the catalog
    still matches its entry (review #1629).
    """
    return hashlib.sha256(json.dumps(_whole_numbers(profile), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def _whole_numbers(value: Any) -> Any:
    """*value* with every float that holds a whole number as an int, the way ``JSON.stringify`` writes it."""
    if isinstance(value, dict):
        return {key: _whole_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_whole_numbers(item) for item in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def compatible(entry: CatalogEntry) -> bool:
    return entry.profile_schema == PROFILE_SCHEMA_VERSION


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------

_index_cache: dict[str, tuple[float, CatalogIndex]] = {}
#: (name, version, raw profile) per file: a hash names the file, not the entry the index lists it under.
_profile_cache: dict[tuple[str, str], tuple[str, str, dict[str, Any]]] = {}
_fetch_lock = asyncio.Lock()


def clear_cache() -> None:
    _index_cache.clear()
    _profile_cache.clear()


async def _get(url: str, limit: int) -> bytes:
    try:
        pinned_urls, host_headers, extensions = await asyncio.to_thread(build_pinned_url_targets, url, require_https=True, preserve_userinfo=False)
    except UrlTargetBlockedError as exc:
        raise CatalogError("targetBlocked", exc.decision.reason, {"host": exc.decision.host}) from None
    except ValueError as exc:
        raise CatalogError("targetBlocked", str(exc), {"host": urlsplit(url).hostname or ""}) from None
    last_error: Exception | None = None
    async with _client_factory(timeout=HTTP_TIMEOUT_S, follow_redirects=False) as client:
        for pinned in pinned_urls:
            try:
                async with client.stream("GET", pinned, headers={**host_headers, "Accept": "application/json"}, extensions=extensions) as response:
                    if response.status_code != 200:
                        raise CatalogError("httpError", f"HTTP {response.status_code}", {"status": response.status_code})
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > limit:
                            raise CatalogError("tooLarge", f"> {limit} bytes", {"limit": limit})
                    return bytes(body)
            except httpx.TransportError as exc:
                last_error = exc  # the next resolved address may answer
    raise CatalogError("unreachable", f"{type(last_error).__name__}: {last_error}", {"error": str(last_error)})


async def load_index(url: str, *, refresh: bool = False) -> CatalogIndex:
    """The index at *url*, from a short-lived cache unless *refresh*."""
    async with _fetch_lock:
        cached = _index_cache.get(url)
        if cached is not None and not refresh and _now() - cached[0] < CACHE_TTL_S:
            return cached[1]
        body = await _get(url, MAX_INDEX_BYTES)
        try:
            index = CatalogIndex.model_validate(json.loads(body))
        except (ValueError, RecursionError) as exc:  # ValidationError is a ValueError
            raise CatalogError("invalidIndex", f"The catalog index is not valid: {exc}") from None
        _index_cache[url] = (_now(), index)
        return index


def find_entry(index: CatalogIndex, entry_id: str) -> CatalogEntry:
    for entry in index.profiles:
        if entry.id == entry_id:
            return entry
    raise CatalogError("unknownEntry", f"The catalog has no entry {entry_id!r}", {"id": entry_id})


async def load_profile(url: str, entry: CatalogEntry) -> dict[str, Any]:
    """The profile of *entry*: its hash matches the index, it passes the import checks, it is the listed version."""
    if not compatible(entry):
        raise CatalogError("incompatible", f"Profile schema {entry.profile_schema} is unknown to this OBS", {"schema": entry.profile_schema})
    key = (url, entry.sha256)
    if key not in _profile_cache:
        _profile_cache[key] = await _fetch_profile(url, entry)
    name, version, raw = _profile_cache[key]
    # Checked on every call: a refreshed index may list the same file as another version (review #1629).
    if version != entry.version or name != entry.name:
        raise CatalogError("indexMismatch", f"{entry.id}: the profile is {name} {version}, the index names {entry.name} {entry.version}")
    return raw


async def _fetch_profile(url: str, entry: CatalogEntry) -> tuple[str, str, dict[str, Any]]:
    """Name, version and content of the profile file of *entry*, its hash and the import checks passed."""
    body = await _get(urljoin(url, entry.path), MAX_PROFILE_BYTES)
    if hashlib.sha256(body).hexdigest() != entry.sha256:
        raise CatalogError("hashMismatch", f"{entry.path} does not have the SHA-256 the index names", {"id": entry.id})
    try:
        raw = json.loads(body)
        profile = parse_profile(raw)
    except (ValueError, RecursionError, ProfileError, ValidationError) as exc:
        raise CatalogError("invalidCatalogProfile", f"{entry.id}: {exc}", {"id": entry.id}) from None
    return profile.name, profile.version, raw


def listing(url: str, index: CatalogIndex, origin: ProfileOrigin | None, current_digest: str | None) -> CatalogListing:
    """The entries with what they mean for one instance: compatible, installed, newer version."""
    entries = []
    for entry in index.profiles:
        installed = origin is not None and origin.catalog_url == url and origin.id == entry.id
        entries.append(
            {
                **entry.model_dump(),
                "compatible": compatible(entry),
                "installed_version": origin.version if installed and origin else None,
                "update_available": bool(installed and origin and origin.sha256 != entry.sha256),
                "modified": bool(installed and origin and origin.profile_digest != current_digest),
            }
        )
    return CatalogListing(url=url, entries=entries)
