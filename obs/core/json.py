"""JSON helpers for runtime values."""

from __future__ import annotations

import json
from datetime import date, datetime, time
from typing import Any


def json_default(value: Any) -> Any:
    if isinstance(value, (date, datetime, time)):
        return value.isoformat()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def json_dumps(value: Any) -> str:
    return json.dumps(value, default=json_default)


#: Nesting the API still serializes; Pydantic gives up at about 255 levels (#1556).
MAX_SERIALIZED_NESTING = 200


def exceeds_nesting(value: Any, limit: int = MAX_SERIALIZED_NESTING) -> bool:
    """Whether lists/dicts in *value* nest deeper than *limit* levels, or form a cycle.

    Iterative depth-first walk. Only a container on the current path counts as a
    cycle: one referenced twice side by side (``[item, item]``) is a valid value.
    The nesting height of every finished container is remembered, so a container
    shared many times is walked once instead of once per reference.
    """
    heights: dict[int, int] = {}
    on_path: set[int] = set()
    stack: list[tuple[Any, bool]] = [(value, False)]
    while stack:
        item, leaving = stack.pop()
        if not isinstance(item, dict | list | tuple):
            continue
        key = id(item)
        children = list(item.values()) if isinstance(item, dict) else list(item)
        if leaving:
            on_path.discard(key)
            heights[key] = 1 + max((heights[id(child)] for child in children if isinstance(child, dict | list | tuple)), default=0)
            continue
        if key in heights:
            # Reached again, maybe deeper than the first time.
            if len(on_path) + heights[key] > limit:
                return True
            continue
        if key in on_path or len(on_path) >= limit:
            return True
        on_path.add(key)
        stack.append((item, True))
        stack.extend((child, False) for child in children)
    return False


def jsonable(value: Any) -> Any:
    """Return JSON-compatible runtime values without following cycles."""
    return _jsonable(value, set())


def _jsonable(value: Any, active_containers: set[int]) -> Any:
    if isinstance(value, dict):
        container_id = id(value)
        if container_id in active_containers:
            return "<recursive dict>"
        active_containers.add(container_id)
        try:
            return {_jsonable_key(key): _jsonable(item, active_containers) for key, item in value.items()}
        finally:
            active_containers.remove(container_id)
    if isinstance(value, (list, tuple)):
        container_id = id(value)
        if container_id in active_containers:
            return f"<recursive {type(value).__name__}>"
        active_containers.add(container_id)
        try:
            return [_jsonable(item, active_containers) for item in value]
        finally:
            active_containers.remove(container_id)
    if isinstance(value, (date, datetime, time)):
        return value.isoformat()
    return value


def _jsonable_key(key: Any) -> Any:
    if isinstance(key, (str, int, float, bool)) or key is None:
        return key
    if isinstance(key, (date, datetime, time)):
        return key.isoformat()
    return str(key)
