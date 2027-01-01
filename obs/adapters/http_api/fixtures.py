"""Test data for shared HTTP_API profiles (#1627, RFC #1503 decision 5).

A profile in the community repository brings recorded answers of its device,
so its CI can check that every object finds its value. Such an answer is
private by nature: a device's status file holds its serial number, its IP
addresses, the name of the wireless network. So OBS never hands out an answer
as it came, only **trimmed to the values the profile reads**:

* a ``value`` path keeps exactly that value;
* a ``current_slot`` series keeps its entries, each with only the value and
  slot fields the profile reads;
* a text answer is the value itself.

Like the profile export, it refuses when the value of a secret instance field or
the base URL still sits in the result.

``fixtures.json``::

    {"schema": 1, "timezone": "Europe/Zurich",
     "answers": [{"capability": "power", "params": {}, "fetched_at": "2026-12-26T14:40:00+01:00", "body": {...}}]}

``fetched_at`` is the time the request was made for, its ``${date.*}`` included. An answer the poll read
for another time carries it as ``evaluated_at``: a request for the 25th, sent a moment before midnight
and answered after it, gives the slot after midnight; a stored series gives its next slot at a later slot
boundary without a request. The check reads the date of a dated request from ``fetched_at``, else from
``evaluated_at``, and the slot for ``evaluated_at`` (review #1629).
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable
from datetime import datetime, tzinfo
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, field_validator

from obs.adapters.http_api.adapter import FetchError, HttpApiAdapterConfig, HttpApiBindingConfig, PollGroup, check_binding, evaluate_answer
from obs.adapters.http_api.cache import CachedResponse
from obs.adapters.http_api.profile import Capability, HttpApiProfile, ProfileError, Scalar, check_values, placeholders
from obs.adapters.http_api.render import Context, render_request, render_text, secret_values
from obs.adapters.http_api.series import local_date
from obs.adapters.http_api.sharing import ExportError, json_texts
from obs.core.json_path import extract_json_path

FIXTURES_SCHEMA_VERSION = 1
MAX_FIXTURES_BYTES = 2_000_000
MAX_FIXTURES_ANSWERS = 256
_BRACKET_INDEX = re.compile(r"\[(\d+)\]")
_STRICT = ConfigDict(extra="forbid")


class Answer(BaseModel):
    model_config = _STRICT

    capability: str
    params: dict[str, Scalar | None] = Field(default_factory=dict)
    fetched_at: AwareDatetime
    body: Any
    #: The time the poll read the answer for, when it is not ``fetched_at``.
    evaluated_at: AwareDatetime | None = None


class Fixtures(BaseModel):
    model_config = _STRICT

    schema_: Literal[1] = Field(alias="schema")
    timezone: str
    #: Non-secret instance values the value paths use (e.g. ``${instance.meter}``), so the check reads
    #: the answers the way the exporting instance did (review #1629). Absent: the profile defaults.
    instance: dict[str, Scalar] = Field(default_factory=dict, max_length=64)
    answers: list[Answer] = Field(max_length=MAX_FIXTURES_ANSWERS)

    @field_validator("timezone")
    @classmethod
    def _zone(cls, name: str) -> str:
        try:
            ZoneInfo(name)
        except (KeyError, ValueError) as exc:  # ZoneInfoNotFoundError is a KeyError
            raise ValueError(f"Unknown time zone {name!r}") from exc
        return name


class FixturesExport(BaseModel):
    fixtures: dict[str, Any]
    #: Capabilities of the profile's objects and bindings without a stored answer yet.
    missing: list[str]
    #: The file to download, written here: through a JavaScript number, an integer beyond 2**53 would
    #: change its last digits (review #1629).
    text: str


# ---------------------------------------------------------------------------
# Trimming
# ---------------------------------------------------------------------------


def _parts(path: str) -> list[str]:
    return [part for part in _BRACKET_INDEX.sub(r".\1", path).split(".") if part]


def _take(source: Any, parts: list[str], target: Any, leaf: Callable[[Any], Any] = copy.deepcopy) -> Any:
    """*target* with the value at *parts* of *source* added, in the shape of *source*; a missing path adds nothing.

    In a list the other items become ``null``, so an index still points to its item.
    """
    if not parts:
        return leaf(source)
    key, rest = parts[0], parts[1:]
    if isinstance(source, dict):
        if key not in source:
            return target
        base = target if isinstance(target, dict) else {}
        base[key] = _take(source[key], rest, base.get(key), leaf)
        return base
    index = _list_index(key, len(source)) if isinstance(source, list) else None
    if index is not None:
        base = target if isinstance(target, list) else [None] * len(source)
        base[index] = _take(source[index], rest, base[index], leaf)
        return base
    return target


def _list_index(key: str, length: int) -> int | None:
    """The position *key* names in a list of *length*, read as the poll reads it; None if it names none.

    ``extract_json_path`` takes ``int(key)``, so ``-1`` is the last item. The trimmed list keeps every
    position, so the same index still finds the item (review #1629).
    """
    try:
        index = int(key)
    except ValueError:
        return None
    return index % length if -length <= index < length else None


def _keep(source: Any, path: str, target: Any, leaf: Callable[[Any], Any] = copy.deepcopy) -> Any:
    """*target* with the value at *path* of *source*, if there is one: a missing path leaves no empty step behind."""
    try:
        extract_json_path(source, path)
    except (KeyError, IndexError, TypeError, ValueError):
        return target
    return _take(source, _parts(path), target, leaf)


def _trim_entry(entry: Any, paths: list[str]) -> Any:
    result: Any = None
    for path in paths:
        result = _keep(entry, path, result)
    return result


def trim_answer(capability: Capability, data: Any, context: Context) -> Any:
    """Only what *capability* reads of the parsed answer *data*."""
    if capability.response == "text":
        return data
    selector = capability.current_slot
    if selector is None:
        return _keep(data, render_text(capability.value, context), None)
    entry_paths = [render_text(path, context) for path in (selector.value, *selector.slot.paths())]

    def series(container: Any) -> Any:
        if isinstance(container, list):
            return [_trim_entry(entry, entry_paths) for entry in container]
        if isinstance(container, dict):
            return {key: _trim_entry(entry, entry_paths) for key, entry in container.items()}
        return copy.deepcopy(container)

    result: Any = None
    for path in selector.series_paths():
        result = _keep(data, render_text(path, context), result, series)
    return result


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


def _groups(profile: HttpApiProfile, bindings: list[tuple[str, dict[str, Any]]]) -> list[PollGroup]:
    """Every capability with parameters that the instance polls or one of its objects would poll."""
    groups: dict[str, PollGroup] = {}
    for obj in profile.objects.values():
        capability = profile.capabilities[obj.capability]
        if capability.kind == "poll":
            group = PollGroup(obj.capability, capability, check_values(profile.binding_fields, dict(obj.params), "params"))
            groups.setdefault(group.key, group)
    for direction, config in bindings:
        try:
            binding = HttpApiBindingConfig(**config)
            capability, params = check_binding(binding, direction, profile)
        except (ValidationError, ProfileError, TypeError):
            continue  # the adapter skips it as well
        if capability.kind == "poll":
            group = PollGroup(binding.capability, capability, params)
            groups.setdefault(group.key, group)
    return list(groups.values())


def export_fixtures(
    config: dict[str, Any], bindings: list[tuple[str, dict[str, Any]]], cached: dict[str, CachedResponse], tz: tzinfo
) -> FixturesExport:
    """The instance's last answers, trimmed; *bindings* are (direction, config), *cached* is keyed like the poll groups."""
    try:
        parsed = HttpApiAdapterConfig(**config)
    except (ValidationError, ProfileError, TypeError) as exc:
        raise ExportError("invalidProfile", f"The instance has no valid profile: {exc}") from None
    profile = parsed.parsed_profile
    answers, missing = [], []
    path_fields: set[str] = set()
    for group in _groups(profile, bindings):
        entry = cached.get(group.key)
        if entry is None:
            missing.append(group.capability_id)
            continue
        context = Context(
            parsed.resolved_values, group.params, today=local_date(_date_time(group.capability, entry.fetched_at, entry.evaluated_at), tz)
        )
        # An answer to another request (the profile changed its path, query or body since) is no test data
        # for this one: the same fingerprint check as the poll's (review #1629).
        try:
            current = render_request(parsed.base_url, profile, group.capability, context).fingerprint()
        except ProfileError:
            current = None
        if current != entry.fingerprint:
            missing.append(group.capability_id)
            continue
        if group.capability.response == "text":
            data: Any = entry.body.decode("utf-8", errors="replace")
        else:
            try:
                data = json.loads(entry.body)
            except (ValueError, RecursionError):
                missing.append(group.capability_id)
                continue
        try:
            body = trim_answer(group.capability, data, context)
        except ProfileError:
            # A value path the instance can no longer render, e.g. ${instance.channel} of an optional field
            # left empty: the poll cannot read this answer either, so it is no test data (review #1629).
            missing.append(group.capability_id)
            continue
        path_fields.update(
            ref.partition(".")[2] for text in group.capability.value_paths() if text for ref in placeholders(text) if ref.startswith("instance.")
        )
        answer: dict[str, Any] = {
            "capability": group.capability_id,
            "params": group.params,
            # With its fraction: a slot can begin within a second, and the check reads the answer for this time.
            "fetched_at": datetime.fromtimestamp(entry.fetched_at, tz).isoformat(),
            "body": body,
        }
        if entry.evaluated_at is not None:
            answer["evaluated_at"] = datetime.fromtimestamp(entry.evaluated_at, tz).isoformat()
        answers.append(answer)
    # The check takes no more: refused here, before the download (review #1629).
    if len(answers) > MAX_FIXTURES_ANSWERS:
        raise ExportError(
            "fixturesTooManyAnswers",
            f"The test data has {len(answers)} answers, more than {MAX_FIXTURES_ANSWERS}",
            {"count": len(answers), "limit": MAX_FIXTURES_ANSWERS},
        )
    answers.sort(key=lambda answer: (answer["capability"], json.dumps(answer["params"], sort_keys=True)))
    fixtures: dict[str, Any] = {"schema": FIXTURES_SCHEMA_VERSION, "timezone": str(getattr(tz, "key", tz))}
    secret_fields = profile.secret_fields()
    instance = {
        name: parsed.resolved_values[name]
        for name in sorted(path_fields)
        if name not in secret_fields and parsed.resolved_values.get(name) is not None
    }
    if instance:
        fixtures["instance"] = instance
    fixtures["answers"] = answers
    secrets = secret_values(profile, parsed.resolved_values)
    base_url = parsed.base_url.lower()
    for where, text in json_texts(answers, "answers"):
        if any(secret in text for secret in secrets):
            raise ExportError("secretInFixtures", f"{where} contains the value of a secret instance field", {"where": where})
        if base_url in text.lower():
            raise ExportError("baseUrlInFixtures", f"{where} contains the base URL of the instance", {"where": where})
    # The file the dialog offers must pass the check's limit.
    text = json.dumps(fixtures, indent=2, ensure_ascii=False) + "\n"
    size = len(text.encode())
    if size > MAX_FIXTURES_BYTES:
        raise ExportError(
            "fixturesTooLarge", f"The test data has {size} bytes, more than {MAX_FIXTURES_BYTES}", {"size": size, "limit": MAX_FIXTURES_BYTES}
        )
    return FixturesExport(fixtures=fixtures, missing=sorted(set(missing)), text=text)


# ---------------------------------------------------------------------------
# Check
# ---------------------------------------------------------------------------


def _date_time(capability: Capability, fetched_at: float, evaluated_at: float | None) -> float:
    """The time ``${date.*}`` stands for, as the poll reads the answer: the date of a dated request,
    else the time the answer was read for (review #1629)."""
    if capability.request_uses_date() or evaluated_at is None:
        return fetched_at
    return evaluated_at


def _body_bytes(capability: Capability, body: Any) -> bytes:
    if capability.response == "text":
        return (body if isinstance(body, str) else json.dumps(body)).encode()
    return json.dumps(body).encode()


def check_fixtures(profile: HttpApiProfile, raw: Any) -> tuple[list[str], list[str]]:
    """(checked, problems): every answer must give a value, and every object of a poll needs an answer.

    Instance values are not known here: a value path may only use instance fields with a default.
    """
    try:
        fixtures = Fixtures.model_validate(raw)
    except ValidationError as exc:
        return [], [f"fixtures: {exc}"]
    tz = ZoneInfo(fixtures.timezone)
    defaults = {name: field.default for name, field in profile.instance_fields.items() if field.default is not None}
    for name in fixtures.instance:
        if name not in profile.instance_fields or name in profile.secret_fields():
            return [], [f"fixtures.instance.{name}: no non-secret instance field of the profile"]
    defaults.update(fixtures.instance)
    checked: list[str] = []
    problems: list[str] = []
    answered: set[tuple[str, str]] = set()
    for number, answer in enumerate(fixtures.answers):
        where = f"answers[{number}] {answer.capability}"
        capability = profile.capabilities.get(answer.capability)
        if capability is None or capability.kind != "poll":
            problems.append(f"{where}: the profile has no poll {answer.capability!r}")
            continue
        try:
            params = check_values(profile.binding_fields, dict(answer.params), "params")
            fetched_at = answer.fetched_at.timestamp()
            now = fetched_at if answer.evaluated_at is None else answer.evaluated_at.timestamp()
            context = Context(defaults, params, today=local_date(_date_time(capability, fetched_at, now), tz))
            value = evaluate_answer(capability, _body_bytes(capability, answer.body), context, tz, now)
        except FetchError as exc:
            problems.append(f"{where}: {exc.detail}")
            continue
        except (ProfileError, TypeError, ValueError) as exc:
            problems.append(f"{where}: {exc}")
            continue
        answered.add((answer.capability, json.dumps(params, sort_keys=True)))
        checked.append(f"{where} = {value!r}")
    for object_id, obj in profile.objects.items():
        if profile.capabilities[obj.capability].kind != "poll":
            continue
        params = check_values(profile.binding_fields, dict(obj.params), "params")
        if (obj.capability, json.dumps(params, sort_keys=True)) not in answered:
            problems.append(f"objects.{object_id}: no answer of {obj.capability!r} with these parameters gives a value")
    return checked, problems
