"""Rule list of the ``math_rules`` block (issue #1658), shared by executor and manager.

Pure and I/O-free: it says which rules a block has and which of its inputs they
use. Evaluating the expressions stays in ``GraphExecutor``.
"""

from __future__ import annotations

import ast
import json
import math
from functools import lru_cache
from typing import Any

from obs.logic.models import FlowData, LogicEdge

_DEFAULT_RULES = [{"expression": "in1 + in2"}]


def input_count(data: dict[str, Any]) -> int:
    """Number of inputs, limited to 2–20; an unusable setting counts as 2."""
    try:
        count = float(data.get("input_count", 2))
    except (TypeError, ValueError, OverflowError):
        return 2
    return 2 if math.isnan(count) else int(max(2.0, min(20.0, count)))


def expressions(data: dict[str, Any]) -> list[str]:
    """The expressions in execution order; an unreadable list is empty.

    An entry that is no rule counts as an empty expression: it fails the block
    instead of being skipped, which would yield a wrong result.
    """
    rules = data.get("rules", _DEFAULT_RULES)
    if isinstance(rules, str):
        try:
            rules = json.loads(rules)
        except ValueError:
            return []
    if not isinstance(rules, list):
        return []
    found = [rule.get("expression") if isinstance(rule, dict) else None for rule in rules]
    return ["" if expression is None else str(expression).strip() for expression in found]


@lru_cache(maxsize=512)  # asked several times per run
def names(expression: str) -> frozenset[str]:
    """Names an expression refers to. Raises ``ValueError`` if it cannot be parsed."""
    try:
        return frozenset(node.id for node in ast.walk(ast.parse(expression, mode="eval")) if isinstance(node, ast.Name))
    except (SyntaxError, RecursionError, MemoryError) as exc:
        raise ValueError(str(exc)) from exc


def used_inputs(data: dict[str, Any]) -> set[str]:
    """Input ports at least one rule refers to. A rule that cannot be parsed uses none."""
    ports = {f"in{i}" for i in range(1, input_count(data) + 1)}
    used: set[str] = set()
    for expression in expressions(data):
        try:
            used |= names(expression) & ports
        except ValueError:
            continue
    return used


def edges_in_use(flow: FlowData) -> list[LogicEdge]:
    """The edges of *flow* without those into a ``math_rules`` input no rule uses.

    Such an input has no effect on the block, so neither a missing nor a failed
    value on it may hold back the result or anything behind the block.
    """
    used = {node.id: used_inputs(node.data) for node in flow.nodes if node.type == "math_rules"}
    if not used:
        return flow.edges
    return [edge for edge in flow.edges if edge.target not in used or edge.targetHandle in used[edge.target]]
