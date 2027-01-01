"""Sharing HTTP_API profiles: export, import preview, objects and updates (#1617, RFC #1503).

Pure functions, after the pattern of the Home Assistant import: the API layer
reads the instance, its bindings and its object links from the database, this
module decides. The preview and the import therefore share exactly one plan.

* **Export** hands out the profile of an instance, never its instance data,
  and checks itself that no current secret value and no base URL hides in it.
* **Objects** of a profile are DataPoints with a binding. The instance remembers
  which object it created (``http_api_profile_objects``): an object the user
  deleted comes back only with "restore missing objects", a renamed one keeps
  its name, a disabled binding stays disabled.
* **An update** is an explicit import of a new version: new capabilities and
  objects are offered (never preselected), changed requests are listed, and a
  binding the new profile would refuse (capability, direction or parameters)
  needs a confirmation; such bindings stay, a missing capability shows as
  "capability missing".
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from obs.adapters.http_api.adapter import HttpApiAdapterConfig, HttpApiBindingConfig, check_binding
from obs.adapters.http_api.profile import Capability, HttpApiProfile, ProfileError, check_values, parse_profile
from obs.adapters.http_api.render import secret_values, text_of


class ExportError(ValueError):
    """The profile cannot leave the instance; ``code`` is the key under ``adapters.httpApi.export``."""

    def __init__(self, code: str, detail: str, params: dict[str, Any] | None = None) -> None:
        super().__init__(detail)
        self.code = code
        self.params = params or {}


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


def json_texts(value: Any, where: str = "") -> list[tuple[str, str]]:
    """Every key and scalar of a JSON value as text, with where it sits."""
    if isinstance(value, dict):
        return [
            item
            for key, child in value.items()
            for item in ((f"{where}.{key}".lstrip("."), str(key)), *json_texts(child, f"{where}.{key}".lstrip(".")))
        ]
    if isinstance(value, list):
        return [item for index, child in enumerate(value) for item in json_texts(child, f"{where}[{index}]")]
    return [(where, text_of(value))]


def export_profile(config: dict[str, Any]) -> dict[str, Any]:
    """The instance's profile, fit to be shared; raises ``ExportError`` if it is not."""
    try:
        parsed = HttpApiAdapterConfig(**config)
    except (ValidationError, ProfileError, TypeError) as exc:
        raise ExportError("invalidProfile", f"The instance has no valid profile: {exc}") from None
    profile = parsed.parsed_profile
    if not profile.author.strip():
        raise ExportError("authorMissing", "A shared profile names its author")
    secrets = secret_values(profile, parsed.resolved_values)
    base_url = parsed.base_url.lower()
    raw: dict[str, Any] = config["profile"]  # HttpApiAdapterConfig accepted it: a dict
    for where, text in json_texts(raw):
        if any(secret in text for secret in secrets):
            raise ExportError("secretInProfile", f"{where} contains the value of a secret instance field", {"where": where})
        if base_url in text.lower():
            raise ExportError("baseUrlInProfile", f"{where} contains the base URL of the instance", {"where": where})
    return dict(raw)


# ---------------------------------------------------------------------------
# Objects
# ---------------------------------------------------------------------------


class ObjectLink(BaseModel):
    """What ``http_api_profile_objects`` remembers of one created object."""

    object_id: str
    datapoint_id: str
    binding_id: str
    binding_exists: bool
    #: Only the binding may be gone: then a restore binds the same DataPoint again (review #1620).
    datapoint_exists: bool = True


class ObjectCandidate(BaseModel):
    object_id: str
    capability: str
    name: str
    data_type: str
    unit: str | None = None
    tags: list[str]
    direction: Literal["SOURCE", "DEST"]
    config: dict[str, Any]
    value_formula: str | None = None
    value_map: dict[str, str] | None = None
    #: new: never created; exists: created and still bound; deleted: created, then removed by the user.
    status: Literal["new", "exists", "deleted"]
    #: What an import creates unless the request names its own choice.
    proposed: bool
    datapoint_id: str | None = None


def direction_of(capability: Capability) -> Literal["SOURCE", "DEST"]:
    return "SOURCE" if capability.kind == "poll" else "DEST"


def binding_identity(profile: HttpApiProfile, config: dict[str, Any]) -> str | None:
    """What a binding reads or writes: its capability and its resolved parameters; None if it does not fit."""
    try:
        params = check_values(profile.binding_fields, dict(config.get("params") or {}), "params")
    except (ProfileError, TypeError, ValueError):
        return None
    return json.dumps([config.get("capability"), params], sort_keys=True, separators=(",", ":"))


def _matches_direction(profile: HttpApiProfile, direction: str, config: dict[str, Any]) -> bool:
    """Whether a binding's direction is the one its capability has in *profile*."""
    capability = profile.capabilities.get(str(config.get("capability")))
    return capability is not None and direction == direction_of(capability)


def plan_objects(
    profile: HttpApiProfile, links: list[ObjectLink], bound: list[tuple[str, str, dict[str, Any]]], *, first_import: bool
) -> list[ObjectCandidate]:
    """Every object of *profile* with what an import would do to it.

    *bound* holds binding id, direction and config of the instance's bindings. A
    binding with the object's capability, parameters and direction counts as the
    object, also without a link (e.g. after a configuration import, which does not
    carry the links). A binding kept with the old direction after a capability
    changed its kind does not: it cannot read or write what the object would
    (review #1620). A binding linked to an object is that object's, and a binding
    without a link counts for one object at most: two objects on the same request,
    e.g. W and kW, are two objects (review #1620).
    A new object is proposed on the first import (variant a of the RFC) and
    only offered on an update. A deleted object is never proposed: only
    ``restore_missing`` brings it back.
    """
    by_id = {link.object_id: link for link in links}
    linked = {link.binding_id for link in links}
    free = Counter(
        identity
        for binding_id, direction, config in bound
        if binding_id not in linked and _matches_direction(profile, direction, config) and (identity := binding_identity(profile, config)) is not None
    )
    result = []
    for object_id, obj in profile.objects.items():
        capability = profile.capabilities[obj.capability]
        link = by_id.get(object_id)
        config = {"capability": obj.capability, "params": dict(obj.params)}
        status: Literal["new", "exists", "deleted"]
        identity = binding_identity(profile, config)
        if link is not None and link.binding_exists:
            status = "exists"
        elif free[identity] > 0:
            free[identity] -= 1
            status = "exists"
        else:
            status = "new" if link is None else "deleted"
        result.append(
            ObjectCandidate(
                object_id=object_id,
                capability=obj.capability,
                name=obj.name,
                data_type=obj.data_type,
                unit=obj.unit,
                tags=["http_api", *dict.fromkeys(tag.strip() for tag in obj.tags)],
                direction=direction_of(capability),
                config=config,
                value_formula=obj.value_formula,
                value_map=obj.value_map,
                status=status,
                proposed=status == "new" and first_import,
                # Set only while the DataPoint exists: a restore then binds it again instead of creating another.
                datapoint_id=link.datapoint_id if link is not None and link.datapoint_exists else None,
            )
        )
    return result


def objects_to_create(candidates: list[ObjectCandidate], selected: list[str] | None, *, restore_missing: bool) -> list[ObjectCandidate]:
    """The candidates an import creates: the selection (or the proposal), never an existing one."""
    wanted = {candidate.object_id for candidate in candidates if candidate.proposed} if selected is None else set(selected)
    if restore_missing:
        wanted |= {candidate.object_id for candidate in candidates if candidate.status == "deleted"}
    return [
        candidate
        for candidate in candidates
        if candidate.object_id in wanted and (candidate.status == "new" or (candidate.status == "deleted" and restore_missing))
    ]


# ---------------------------------------------------------------------------
# Updates
# ---------------------------------------------------------------------------


class CapabilitySummary(BaseModel):
    id: str
    kind: str
    label: str | None = None
    method: str
    path: str
    query: list[str]
    interval_s: int | None = None
    change: Literal["new", "changed", "unchanged", "removed"]


class AffectedBinding(BaseModel):
    binding_id: str
    datapoint_id: str
    datapoint_name: str | None = None
    capability: str
    #: Why the binding no longer fits: capability gone, other direction or parameters it refuses.
    reason: str


#: (binding_id, datapoint_id, datapoint_name, direction, config) of a binding of the instance.
BoundBinding = tuple[str, str, str | None, str, dict[str, Any]]


def _resolved(config: dict[str, Any], direction: str, profile: HttpApiProfile) -> dict[str, Any]:
    """The parameters a stored binding gets with *profile*, defaults filled in; raises when it does not fit."""
    _capability, params = check_binding(HttpApiBindingConfig(**config), direction, profile)
    return params


def _misfit(config: dict[str, Any], direction: str, new: HttpApiProfile, current: HttpApiProfile | None) -> str | None:
    """Why a stored binding would not be accepted with *new*, or would reach another target; ``None`` when it stays."""
    try:
        params = _resolved(config, direction, new)
    except (ProfileError, ValidationError, TypeError) as exc:
        return str(exc)
    try:
        before = _resolved(config, direction, current) if current is not None else params
    except (ProfileError, ValidationError, TypeError):
        return None  # it did not fit the current profile either: the update changes nothing for it
    # A parameter the binding leaves to its default follows a new default: e.g. relay 0 becomes 1 (review #1620).
    changed = sorted(name for name in set(before) | set(params) if before.get(name) != params.get(name))
    if changed:
        return "; ".join(f"params.{name}: {before.get(name)!r} → {params.get(name)!r}" for name in changed)
    return None


def _value_misfits(new: HttpApiProfile, values: dict[str, Any]) -> list[str]:
    """Instance fields the new profile needs a (new) value for: required and empty, or a stored value it refuses.

    A value that no longer fits (e.g. text in a field that became an integer) is asked for again, so the
    import dialog can collect the replacement (review #1620).
    """
    names = []
    for name, field in new.instance_fields.items():
        value = values.get(name)
        if value in (None, ""):
            if field.required and field.default is None:
                names.append(name)
            continue
        try:
            check_values({name: field}, {name: value}, "values")
        except ProfileError:
            names.append(name)
    return names


class ProfilePreview(BaseModel):
    name: str
    version: str
    author: str
    description: str
    previous_version: str | None = None
    capabilities: list[CapabilitySummary]
    objects: list[ObjectCandidate]
    #: Bindings the new profile would no longer accept: the update needs a confirmation.
    affected_bindings: list[AffectedBinding]
    #: Required instance fields the new profile adds and that have no value yet.
    missing_values: list[str]
    #: Instance fields the new profile drops: their values are removed.
    dropped_values: list[str]


def _summary(capability_id: str, capability: Capability, change: Any) -> CapabilitySummary:
    return CapabilitySummary(
        id=capability_id,
        kind=capability.kind,
        label=capability.label,
        method=capability.request.method,
        path=capability.request.path,
        query=sorted(capability.request.query),
        interval_s=capability.interval_s,
        change=change,
    )


def _same(left: Capability, right: Capability) -> bool:
    return left.model_dump(exclude={"label", "description"}) == right.model_dump(exclude={"label", "description"})


def preview_profile(
    new_raw: Any,
    current_raw: Any,
    values: dict[str, Any],
    links: list[ObjectLink],
    bindings: list[BoundBinding],
) -> ProfilePreview:
    """What taking *new_raw* over would do, for the instance's *bindings*.

    Raises ``ProfileError``/``ValidationError`` for a profile that breaks a guardrail.
    """
    new = parse_profile(new_raw)
    try:
        current: HttpApiProfile | None = parse_profile(current_raw)
    except (ProfileError, ValidationError):
        current = None  # an instance whose stored profile does not load: everything is new
    old_caps = current.capabilities if current else {}
    capabilities = [
        _summary(cid, cap, "new" if cid not in old_caps else "unchanged" if _same(old_caps[cid], cap) else "changed")
        for cid, cap in new.capabilities.items()
    ]
    capabilities += [_summary(cid, cap, "removed") for cid, cap in old_caps.items() if cid not in new.capabilities]
    # The same check a binding gets when it is saved: capability, direction and parameters (review #1620).
    affected = [
        AffectedBinding(binding_id=binding_id, datapoint_id=dp_id, datapoint_name=dp_name, capability=str(config.get("capability")), reason=reason)
        for binding_id, dp_id, dp_name, direction, config in bindings
        if (reason := _misfit(config, direction, new, current)) is not None
    ]
    missing = _value_misfits(new, values)
    return ProfilePreview(
        name=new.name,
        version=new.version,
        author=new.author,
        description=new.description,
        previous_version=current.version if current else None,
        capabilities=capabilities,
        # Only an instance without a profile gets the objects preselected: an update keeps them opt-in,
        # also when no object was ever created from the current profile (review #1620).
        objects=plan_objects(
            new, links, [(binding_id, direction, config) for binding_id, _dp, _name, direction, config in bindings], first_import=current is None
        ),
        affected_bindings=affected,
        missing_values=missing,
        dropped_values=sorted(set(values) - set(new.instance_fields)),
    )
