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
    """Whether lists/dicts in *value* nest deeper than *limit* levels (iterative, cycle-safe)."""
    stack: list[tuple[Any, int]] = [(value, 0)]
    seen: set[int] = set()
    while stack:
        item, depth = stack.pop()
        if not isinstance(item, dict | list | tuple):
            continue
        if depth >= limit or id(item) in seen:
            return True
        seen.add(id(item))
        children = item.values() if isinstance(item, dict) else item
        stack.extend((child, depth + 1) for child in children)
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
