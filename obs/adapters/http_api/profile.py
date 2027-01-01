"""Profile schema of the HTTP_API adapter (#1615, RFC #1503).

A profile describes an HTTP API declaratively: how to sign in, which requests
exist and where the value sits in the answer. It is meant to be shared, so it
is foreign content and holds no code and no secrets:

* Placeholders are the only dynamic part: ``${instance.<field>}``,
  ``${binding.<field>}``, in a command ``${value}``, and in value paths and
  query values ``${date.today}``/``${date.tomorrow}`` (#1616). They are
  inserted as values, never evaluated as expressions.
* The target host comes from the instance (``base_url``). A profile only has
  paths; a scheme, a host, ``..`` segments or a query in a path are rejected.
* Credentials are instance fields marked ``secret``. A credential template in
  ``auth`` must reference one, so a literal password cannot hide there, and a
  secret field has no default.

* ``objects`` proposes ready DataPoints per capability (#1617): name, type,
  unit, tags, a value formula or map, and fixed binding parameters. Whoever
  does not need one deletes or disables it.

Everything is validated with ``extra="forbid"`` when an instance is saved and
again when the adapter loads it.
"""

from __future__ import annotations

import json
import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from obs.adapters.http_api.series import SeriesError, parse_duration

PROFILE_SCHEMA_VERSION = 1

#: Fixed lower bound of every poll interval, whatever a profile asks for.
MIN_POLL_INTERVAL_S = 60
MAX_POLL_INTERVAL_S = 7 * 86400
#: A profile is a small declarative document; the JSON of one stays below this.
MAX_PROFILE_BYTES = 256 * 1024
MAX_BODY_BYTES = 16 * 1024
MAX_TEMPLATE_LENGTH = 2048
MAX_OBJECTS = 128
#: DataPoint types an object may propose (``obs.models.types``).
ObjectDataType = Literal["BOOLEAN", "INTEGER", "FLOAT", "STRING", "DATE", "TIME", "DATETIME", "UNKNOWN"]

IDENTIFIER_PATTERN = r"^[a-z][a-z0-9_]{0,31}$"
_IDENTIFIER = re.compile(IDENTIFIER_PATTERN)
PLACEHOLDER = re.compile(r"\$\{([^{}]*)\}")
_REFERENCE = re.compile(r"^(?:(instance|binding)\.([a-z][a-z0-9_]{0,31})|value|date\.(?:today|tomorrow))$")
_HEADER_NAME = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]{1,64}$")
_QUERY_NAME = re.compile(r"^[^\s&=#%]{1,64}$")
_VERSION = re.compile(r"^[0-9A-Za-z._-]{1,32}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

#: Headers a profile cannot set: transport framing, the target host and the
#: credentials, which only ``auth`` may place.
FORBIDDEN_HEADERS = frozenset(
    {
        "authorization",
        "connection",
        "content-length",
        "host",
        "keep-alive",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)

Scalar = str | int | float | bool
FieldType = Literal["string", "integer", "number", "boolean"]

_STRICT = ConfigDict(extra="forbid")


class ProfileError(ValueError):
    """A profile breaks a rule that the field types alone cannot express."""


def placeholders(text: str) -> list[str]:
    """The references of every ``${...}`` in *text*; raises on a malformed one."""
    refs = PLACEHOLDER.findall(text)
    if "${" in PLACEHOLDER.sub("", text):
        raise ProfileError(f"Unclosed placeholder in {text!r}")
    for ref in refs:
        if not _REFERENCE.match(ref):
            raise ProfileError(f"Unknown placeholder ${{{ref}}}: only instance.<field>, binding.<field>, value, date.today and date.tomorrow exist")
    return refs


def _strings_in(value: Any) -> list[str]:
    """Every string of a JSON value, keys included."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for key, item in value.items() for s in (key, *_strings_in(item))]
    if isinstance(value, list):
        return [s for item in value for s in _strings_in(item)]
    return []


def _check_scalar_type(field_type: FieldType, value: Any, where: str) -> None:
    ok = {
        "string": isinstance(value, str),
        "integer": isinstance(value, int) and not isinstance(value, bool),
        "number": isinstance(value, (int, float)) and not isinstance(value, bool),
        "boolean": isinstance(value, bool),
    }[field_type]
    if not ok:
        raise ProfileError(f"{where}: expected {field_type}, got {type(value).__name__}")


class _FieldBase(BaseModel):
    model_config = _STRICT

    type: FieldType = "string"
    required: bool = True
    default: Scalar | None = None
    label: str | None = Field(default=None, max_length=100)
    description: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _default_fits_type(self) -> _FieldBase:
        if self.default is not None:
            _check_scalar_type(self.type, self.default, "default")
        return self


class InstanceField(_FieldBase):
    secret: bool = False

    @model_validator(mode="after")
    def _secret_has_no_default(self) -> InstanceField:
        if self.secret and self.default is not None:
            raise ProfileError("A secret field cannot have a default: secrets belong to the instance, never to the profile")
        return self


class BindingField(_FieldBase):
    options: list[Scalar] | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def _options_fit_type(self) -> BindingField:
        for option in self.options or []:
            _check_scalar_type(self.type, option, "option")
        if self.default is not None and self.options is not None and self.default not in self.options:
            raise ProfileError("default is not one of the options")
        return self


Template = Annotated[str, Field(max_length=MAX_TEMPLATE_LENGTH)]


class AuthNone(BaseModel):
    model_config = _STRICT
    type: Literal["none"] = "none"


class AuthBasic(BaseModel):
    model_config = _STRICT
    type: Literal["basic"]
    username: Template
    password: Template


class AuthBearer(BaseModel):
    model_config = _STRICT
    type: Literal["bearer"]
    token: Template


class AuthApiKey(BaseModel):
    """An API key in a header, a query parameter or the path.

    ``path`` places nothing itself: the request paths carry the key as a
    placeholder of a secret instance field, e.g. forecast.solar's ``/{key}/estimate``.
    """

    model_config = _STRICT
    type: Literal["api_key"]
    location: Literal["header", "query", "path"]
    name: str | None = Field(default=None, max_length=64)
    value: Template | None = None

    @model_validator(mode="after")
    def _placement(self) -> AuthApiKey:
        if self.location == "path":
            if self.name is not None or self.value is not None:
                raise ProfileError("api_key in the path takes neither name nor value: the paths carry the key")
            return self
        if not self.name or self.value is None:
            raise ProfileError(f"api_key in the {self.location} needs name and value")
        pattern = _HEADER_NAME if self.location == "header" else _QUERY_NAME
        if not pattern.match(self.name):
            raise ProfileError(f"Invalid {self.location} name {self.name!r}")
        if self.location == "header" and self.name.lower() in FORBIDDEN_HEADERS:
            raise ProfileError(f"The header {self.name!r} cannot carry an API key")
        return self


Auth = Annotated[AuthNone | AuthBasic | AuthBearer | AuthApiKey, Field(discriminator="type")]


class Request(BaseModel):
    model_config = _STRICT

    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    path: Template
    query: dict[str, Template] = Field(default_factory=dict, max_length=32)
    headers: dict[str, Template] = Field(default_factory=dict, max_length=16)
    body: Any = None

    @field_validator("path")
    @classmethod
    def _relative_path(cls, path: str) -> str:
        """Only a path below the instance's base URL: no host, no query, no way up."""
        if not path.startswith("/"):
            raise ProfileError("A path starts with '/': the host comes from the instance, never from the profile")
        if "//" in path or "\\" in path or "?" in path or "#" in path or _CONTROL.search(path) or " " in path:
            raise ProfileError("A path has no '//', '\\', '?', '#', spaces or control characters; query parameters go into 'query'")
        if any(segment in (".", "..") for segment in path.split("/")):
            raise ProfileError("A path has no '.' or '..' segments")
        return path

    @field_validator("query")
    @classmethod
    def _query_names(cls, query: dict[str, str]) -> dict[str, str]:
        for name in query:
            if not _QUERY_NAME.match(name):
                raise ProfileError(f"Invalid query parameter name {name!r}")
        return query

    @field_validator("headers")
    @classmethod
    def _header_names(cls, headers: dict[str, str]) -> dict[str, str]:
        for name, value in headers.items():
            if not _HEADER_NAME.match(name):
                raise ProfileError(f"Invalid header name {name!r}")
            if name.lower() in FORBIDDEN_HEADERS:
                raise ProfileError(f"A profile cannot set the header {name!r}")
            if _CONTROL.search(value):
                raise ProfileError(f"The header {name!r} has control characters")
            if not value.isascii():
                # HTTP sends header values as ASCII; httpx refuses anything else when it builds the request.
                raise ProfileError(f"The header {name!r} has characters outside ASCII")
        return headers

    @model_validator(mode="after")
    def _body_rules(self) -> Request:
        if self.body is None:
            return self
        if self.method in ("GET", "DELETE"):
            raise ProfileError(f"A {self.method} request has no body")
        # parse_profile() already encoded the whole profile, so the body is JSON.
        if len(json.dumps(self.body).encode()) > MAX_BODY_BYTES:
            raise ProfileError(f"The body exceeds {MAX_BODY_BYTES} bytes")
        return self

    def fixed_templates(self) -> list[str]:
        """The strings a placeholder may sit in, except the query values: path, headers and body.

        Unlike these, a query value may take ``${date.*}`` (#1616).
        """
        return [self.path, *self.headers.values(), *_strings_in(self.body)]


def _check_duration(value: str) -> str:
    try:
        parse_duration(value)
    except SeriesError as exc:
        raise ProfileError(str(exc)) from None
    return value


class SlotSpec(BaseModel):
    """Where an entry's slot sits: ``start``+``end``, ``start`` or ``end`` plus a duration, or ``keys``."""

    model_config = _STRICT

    start: Template | None = None
    end: Template | None = None
    #: A fixed ISO 8601 duration, e.g. ``PT15M``.
    duration: str | None = Field(default=None, max_length=32)
    #: Path to the duration within the entry: ISO 8601 or seconds.
    duration_field: Template | None = None
    keys: bool = False

    @field_validator("duration")
    @classmethod
    def _duration(cls, value: str | None) -> str | None:
        return None if value is None else _check_duration(value)

    @model_validator(mode="after")
    def _one_form(self) -> SlotSpec:
        durations = (self.duration is not None) + (self.duration_field is not None)
        if self.keys:
            if self.start or self.end or durations:
                raise ProfileError("slot.keys takes no start, end or duration: the keys are the times")
            return self
        if durations > 1:
            raise ProfileError("slot has duration or duration_field, not both")
        if not (self.start or self.end):
            raise ProfileError("slot needs start, end or keys")
        if bool(self.start) + bool(self.end) + durations != 2:
            raise ProfileError("slot is start+end, start+duration or end+duration")
        return self

    def paths(self) -> list[str]:
        return [path for path in (self.start, self.end, self.duration_field) if path]


class CurrentSlot(BaseModel):
    """The entry of a series whose slot holds the current time (#1616)."""

    model_config = _STRICT

    #: Path(s) to the series, a list or an object; several are read one after another (Tibber today/tomorrow).
    series: Template | list[Template] = Field(min_length=1)
    #: Path within the entry; empty takes the entry itself.
    value: Template = ""
    slot: SlotSpec

    @field_validator("series")
    @classmethod
    def _series(cls, series: str | list[str]) -> str | list[str]:
        if isinstance(series, list) and len(series) > 4:
            raise ProfileError("series has at most 4 paths")
        return series

    def series_paths(self) -> list[str]:
        return [self.series] if isinstance(self.series, str) else list(self.series)

    def paths(self) -> list[str]:
        return [*self.series_paths(), self.value, *self.slot.paths()]


class Capability(BaseModel):
    """What a binding can do: read a value (``poll``) or send a command."""

    model_config = _STRICT

    kind: Literal["poll", "command"]
    label: str | None = Field(default=None, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    request: Request
    # poll only
    value: Template = ""
    response: Literal["json", "text"] = "json"
    interval_s: int | None = Field(default=None, ge=MIN_POLL_INTERVAL_S, le=MAX_POLL_INTERVAL_S)
    data_type: Literal["auto", "BOOLEAN", "INTEGER", "FLOAT", "STRING"] = "auto"
    unit: str | None = Field(default=None, max_length=32)
    #: Instead of ``value``: the entry of a series that holds the current time (#1616).
    current_slot: CurrentSlot | None = None

    @model_validator(mode="after")
    def _kind_rules(self) -> Capability:
        poll_only = {"value", "response", "interval_s", "data_type", "unit", "current_slot"} & self.model_fields_set
        if self.kind == "command":
            if poll_only:
                raise ProfileError(f"A command has no {', '.join(sorted(poll_only))}")
            return self
        if self.interval_s is None:
            raise ProfileError(f"A poll needs interval_s (at least {MIN_POLL_INTERVAL_S} s)")
        if self.response == "text" and (self.value or self.current_slot):
            raise ProfileError("A text response is the value itself: leave 'value' and 'current_slot' empty")
        if self.current_slot and self.value:
            raise ProfileError("A poll reads either 'value' or 'current_slot'")
        return self

    def value_paths(self) -> list[str]:
        """The paths into the answer; they may take ``${date.*}``."""
        return [self.value, *(self.current_slot.paths() if self.current_slot else [])]

    def uses_date(self) -> bool:
        """Whether the value paths move on at midnight."""
        return any(ref.startswith("date.") for text in self.value_paths() for ref in placeholders(text))

    def request_uses_date(self) -> bool:
        """Whether the request names a date: its answer then belongs to that date."""
        return any(ref.startswith("date.") for text in self.request.query.values() for ref in placeholders(text))


class ProfileObject(BaseModel):
    """A DataPoint the profile proposes, bound to one of its capabilities (#1617)."""

    model_config = _STRICT

    capability: str
    name: str = Field(min_length=1, max_length=255)
    data_type: ObjectDataType = "UNKNOWN"
    unit: str | None = Field(default=None, max_length=32)
    tags: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(default_factory=list, max_length=20)
    value_formula: str | None = Field(default=None, max_length=500)
    value_map: dict[Annotated[str, Field(max_length=100)], Annotated[str, Field(max_length=255)]] | None = Field(default=None, max_length=64)
    #: Fixed values for the profile's ``binding_fields``, e.g. relay 1 and relay 2 as two objects.
    params: dict[str, Scalar] = Field(default_factory=dict, max_length=16)

    @field_validator("value_formula")
    @classmethod
    def _formula(cls, formula: str | None) -> str | None:
        from obs.core.formula import validate_formula

        if formula is not None and (error := validate_formula(formula)):
            raise ProfileError(f"value_formula: {error}")
        return formula


class HttpApiProfile(BaseModel):
    model_config = _STRICT

    schema_: Literal[1] = Field(alias="schema")
    name: str = Field(min_length=1, max_length=100)
    version: str
    author: str = Field(default="", max_length=100)
    description: str = Field(default="", max_length=2000)
    instance_fields: dict[str, InstanceField] = Field(default_factory=dict, max_length=32)
    auth: Auth = Field(default_factory=AuthNone)
    binding_fields: dict[str, BindingField] = Field(default_factory=dict, max_length=16)
    capabilities: dict[str, Capability] = Field(min_length=1, max_length=64)
    objects: dict[str, ProfileObject] = Field(default_factory=dict, max_length=MAX_OBJECTS)

    @field_validator("version")
    @classmethod
    def _version(cls, version: str) -> str:
        if not _VERSION.match(version):
            raise ProfileError("version has 1 to 32 letters, digits, '.', '_' or '-'")
        return version

    @field_validator("instance_fields", "binding_fields", "capabilities", "objects")
    @classmethod
    def _identifiers(cls, entries: dict[str, Any]) -> dict[str, Any]:
        for name in entries:
            if not _IDENTIFIER.match(name):
                raise ProfileError(f"Invalid name {name!r}: lower-case letters, digits and '_', starting with a letter")
        return entries

    @model_validator(mode="after")
    def _references(self) -> HttpApiProfile:
        secrets = self.secret_fields()
        for name, capability in self.capabilities.items():
            fixed = [ref for text in capability.request.fixed_templates() for ref in placeholders(text)]
            if any(ref.startswith("date.") for ref in fixed):
                raise ProfileError(f"{name}: ${{date.*}} is only allowed in query values and value paths")
            value_refs = [ref for text in capability.value_paths() for ref in placeholders(text)]
            refs = fixed + [ref for text in capability.request.query.values() for ref in placeholders(text)] + value_refs
            if "value" in refs and capability.kind != "command":
                raise ProfileError(f"{name}: only a command sends ${{value}}")
            for ref in value_refs:
                if ref.startswith("instance.") and ref.removeprefix("instance.") in secrets:
                    raise ProfileError(f"{name}: a secret has no place in the value path")
            self._check_refs(name, refs)
        auth_templates = [text for text in self._auth_templates().values() if text is not None]
        auth_refs = [ref for text in auth_templates for ref in placeholders(text)]
        if any(ref.startswith("date.") for ref in auth_refs):
            raise ProfileError("auth: ${date.*} cannot sign in")
        self._check_refs("auth", auth_refs)
        for key, text in self._auth_templates(credentials_only=True).items():
            if text is not None and not any(ref.removeprefix("instance.") in secrets for ref in placeholders(text) if ref.startswith("instance.")):
                raise ProfileError(f"auth.{key} must reference a secret instance field: a profile holds no credentials")
        for name, obj in self.objects.items():
            if obj.capability not in self.capabilities:
                raise ProfileError(f"objects.{name}: the profile has no capability {obj.capability!r}")
            check_values(self.binding_fields, obj.params, f"objects.{name}.params")
        if isinstance(self.auth, AuthApiKey) and self.auth.location == "path":
            in_paths = {ref.removeprefix("instance.") for c in self.capabilities.values() for ref in placeholders(c.request.path)}
            if not in_paths & secrets:
                raise ProfileError("api_key in the path: no request path references a secret instance field")
        return self

    def _auth_templates(self, *, credentials_only: bool = False) -> dict[str, str | None]:
        auth = self.auth
        if isinstance(auth, AuthBasic):
            return {"password": auth.password} if credentials_only else {"username": auth.username, "password": auth.password}
        if isinstance(auth, AuthBearer):
            return {"token": auth.token}
        if isinstance(auth, AuthApiKey):
            return {"value": auth.value}
        return {}

    def _check_refs(self, where: str, refs: list[str]) -> None:
        for ref in refs:
            scope, _, field = ref.partition(".")
            if scope == "instance" and field not in self.instance_fields:
                raise ProfileError(f"{where}: ${{{ref}}} is not an instance field of this profile")
            if scope == "binding" and field not in self.binding_fields:
                raise ProfileError(f"{where}: ${{{ref}}} is not a binding field of this profile")
            if scope == "binding" and where == "auth":
                raise ProfileError("auth: a binding field cannot sign in")

    def secret_fields(self) -> set[str]:
        return {name for name, field in self.instance_fields.items() if field.secret}


def parse_profile(raw: Any) -> HttpApiProfile:
    """Validate a profile document, also against the size limit."""
    if not isinstance(raw, dict):
        raise ProfileError("A profile is a JSON object")
    try:
        size = len(json.dumps(raw).encode())
    except (TypeError, ValueError, RecursionError) as exc:
        raise ProfileError(f"The profile is not JSON: {exc}") from None
    if size > MAX_PROFILE_BYTES:
        raise ProfileError(f"The profile exceeds {MAX_PROFILE_BYTES} bytes")
    return HttpApiProfile.model_validate(raw)


def check_values(fields: dict[str, _FieldBase], values: dict[str, Any], where: str) -> dict[str, Any]:
    """Values for *fields*: known names, fitting types, required ones present; defaults filled in."""
    unknown = set(values) - set(fields)
    if unknown:
        raise ProfileError(f"{where}: unknown field(s) {', '.join(sorted(unknown))}")
    resolved: dict[str, Any] = {}
    for name, field in fields.items():
        value = values.get(name)
        if value is None or value == "":
            value = field.default
        if value is None:
            if field.required:
                raise ProfileError(f"{where}: {name} is required")
            continue
        _check_scalar_type(field.type, value, f"{where}.{name}")
        options = getattr(field, "options", None)
        if options is not None and value not in options:
            raise ProfileError(f"{where}.{name}: not one of the options")
        resolved[name] = value
    return resolved
