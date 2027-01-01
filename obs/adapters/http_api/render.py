"""Turn a profile capability into a concrete HTTP request (#1615).

Placeholders are inserted as values, encoded for the place they stand in: a path
segment is percent-encoded, a query value is left to httpx, a header value must
stay on one line, and a body string that is exactly one placeholder takes the
value with its JSON type. Nothing is ever evaluated.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any
from urllib.parse import quote, urlsplit

from obs.adapters.http_api.profile import (
    PLACEHOLDER,
    AuthApiKey,
    AuthBasic,
    AuthBearer,
    Capability,
    HttpApiProfile,
    ProfileError,
)

_NO_VALUE = object()


@dataclass(frozen=True)
class Context:
    instance: dict[str, Any]
    binding: dict[str, Any] = field(default_factory=dict)
    value: Any = _NO_VALUE
    #: The server's local date, for ``${date.today}`` and ``${date.tomorrow}`` (#1616).
    today: date | None = None

    def lookup(self, ref: str) -> Any:
        if ref == "value":
            if self.value is _NO_VALUE:
                raise ProfileError("${value} outside a command")
            return self.value
        scope, _, name = ref.partition(".")
        if scope == "date":
            if self.today is None:
                raise ProfileError(f"${{{ref}}} has no date")
            return (self.today if name == "today" else self.today + timedelta(days=1)).isoformat()
        source = self.instance if scope == "instance" else self.binding
        if name not in source:
            raise ProfileError(f"${{{ref}}} has no value")
        return source[name]


@dataclass(frozen=True)
class RenderedRequest:
    method: str
    url: str
    query: dict[str, str]
    headers: dict[str, str]
    content: bytes | None
    basic_auth: tuple[str, str] | None = None

    def fingerprint(self) -> str:
        """Identifies the request, credentials included, without storing them."""
        material = json.dumps(
            [self.method, self.url, sorted(self.query.items()), sorted(self.headers.items()), (self.content or b"").hex(), self.basic_auth],
            separators=(",", ":"),
        )
        return hashlib.sha256(material.encode()).hexdigest()


def text_of(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, separators=(",", ":"))
    return str(value)


def render_text(template: str, context: Context, *, encode: Any = None) -> str:
    def replace(match: Any) -> str:
        text = text_of(context.lookup(match.group(1)))
        return encode(text) if encode else text

    return PLACEHOLDER.sub(replace, template)


def _render_path(template: str, context: Context) -> str:
    path = render_text(template, context, encode=lambda text: quote(text, safe=""))
    if any(segment in (".", "..") for segment in path.split("/")):
        raise ProfileError("A placeholder turned a path segment into '.' or '..'")
    return path


def _render_header(template: str, context: Context) -> str:
    value = render_text(template, context)
    if any(char in value for char in "\r\n\x00"):
        raise ProfileError("A placeholder put a line break into a header")
    if not value.isascii():
        # httpx encodes header values as ASCII and would fail while building the request.
        raise ProfileError("A header value has characters outside ASCII")
    return value


def _render_body(value: Any, context: Context) -> Any:
    if isinstance(value, str):
        whole = PLACEHOLDER.fullmatch(value)
        if whole:
            return context.lookup(whole.group(1))
        return render_text(value, context)
    if isinstance(value, dict):
        return {render_text(key, context): _render_body(item, context) for key, item in value.items()}
    if isinstance(value, list):
        return [_render_body(item, context) for item in value]
    return value


def join_url(base_url: str, path: str) -> str:
    """The base URL's path prefix plus the profile path; host and scheme stay the instance's."""
    return base_url.rstrip("/") + path


def render_request(base_url: str, profile: HttpApiProfile, capability: Capability, context: Context) -> RenderedRequest:
    request = capability.request
    url = join_url(base_url, _render_path(request.path, context))
    if urlsplit(url).netloc != urlsplit(base_url).netloc:
        raise ProfileError("The request left the instance's host")  # defence in depth: the path rules already forbid it
    query = {name: render_text(value, context) for name, value in request.query.items()}
    headers = {name: _render_header(value, context) for name, value in request.headers.items()}
    content = None
    if request.body is not None:
        content = json.dumps(_render_body(request.body, context)).encode()
        headers.setdefault("Content-Type", "application/json")
    headers.setdefault("Accept", "application/json" if capability.response == "json" else "*/*")

    auth = profile.auth
    basic_auth = None
    if isinstance(auth, AuthBasic):
        basic_auth = (render_text(auth.username, context), render_text(auth.password, context))
    elif isinstance(auth, AuthBearer):
        headers["Authorization"] = f"Bearer {_render_header(auth.token, context)}"
    elif isinstance(auth, AuthApiKey) and auth.location == "header":
        headers[auth.name or ""] = _render_header(auth.value or "", context)
    elif isinstance(auth, AuthApiKey) and auth.location == "query":
        query[auth.name or ""] = render_text(auth.value or "", context)
    return RenderedRequest(request.method, url, query, headers, content, basic_auth)


def render_value_path(capability: Capability, context: Context) -> str:
    return render_text(capability.value, context)


def secret_values(profile: HttpApiProfile, instance_values: dict[str, Any]) -> list[str]:
    """The texts a log line must never show: every secret, also as it appears in a path."""
    texts: set[str] = set()
    for name in profile.secret_fields():
        text = text_of(instance_values.get(name))
        if text:
            texts.update({text, quote(text, safe="")})
    return sorted(texts, key=len, reverse=True)


def mask(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        text = text.replace(secret, "***")
    return text
