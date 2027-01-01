"""Dotted JSON paths, shared by the JSON-Extraktor block and the HTTP_API adapter (#1615).

One syntax for both: whoever learned the path picker of the logic block can write
the value path of an API profile.
"""

from __future__ import annotations

import re
from typing import Any

_BRACKET_INDEX = re.compile(r"\[(\d+)\]")


def extract_json_path(obj: Any, path: str) -> Any:
    """Extract a value from a nested dict/list using dotted-notation path.

    Supports:
      "key"           → obj["key"]
      "parent.child"  → obj["parent"]["child"]
      "items.0.name"  → obj["items"][0]["name"]
      "a[0].b"        → obj["a"][0]["b"]  (bracket notation normalised)

    An empty path returns *obj* itself. A missing key or index raises ``KeyError``
    or ``IndexError``, a step into a scalar ``TypeError``.
    """
    # Normalise array brackets: "items[0]" → "items.0"
    path = _BRACKET_INDEX.sub(r".\1", path)
    parts = [p for p in path.split(".") if p]
    current = obj
    for part in parts:
        if isinstance(current, dict):
            current = current[part]
        elif isinstance(current, (list, tuple)):
            current = current[int(part)]
        else:
            raise TypeError(f"Cannot traverse {type(current).__name__} with key '{part}'")
    return current
