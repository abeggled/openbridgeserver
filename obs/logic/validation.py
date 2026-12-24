"""Validation shared by logic graph persistence paths."""

from __future__ import annotations

import json
import math
from collections.abc import Iterable
from typing import Any

from obs.core.system_datapoints import is_system_datapoint
from obs.logic.models import FlowData, LogicNode
from obs.logic.registry import get_node_type

# Stands in for a type this server does not know; written by the import path.
MISSING_NODE_TYPE = "missing_node"

_DURATION_FIELDS = {
    "timer_delay": ("delay_s", 0),
    "timer_pulse": ("duration_s", 0),
    "countdown": ("output_interval_s", 0.5),
    "api_client": ("timeout_s", 1),
}


def validate_timer_durations(flow_data: FlowData) -> None:
    """Reject invalid durations before they are persisted."""
    for node in flow_data.nodes:
        duration_field = _DURATION_FIELDS.get(node.type)
        if duration_field is None:
            continue
        field, minimum = duration_field
        if (value := node.data.get(field)) is None:
            continue

        try:
            duration = float(value)
        except (TypeError, ValueError) as exc:
            if value == "":
                continue
            raise ValueError(f"{field} must be a number") from exc
        except OverflowError as exc:
            raise ValueError(f"{field} must be a finite number") from exc

        if not math.isfinite(duration):
            raise ValueError(f"{field} must be a finite number")
        if duration < minimum:
            raise ValueError(f"{field} must be greater than or equal to {minimum}")


def _written_datapoint_ids(node: LogicNode) -> list[Any]:
    """The DataPoints a node writes to: a Write Object's target, a value sequence's steps."""
    if node.type == "datapoint_write":
        return [node.data.get("datapoint_id")]
    if node.type != "value_sequence":
        return []
    steps = node.data.get("steps")
    if isinstance(steps, str):
        try:
            steps = json.loads(steps)
        except ValueError:
            return []
    return [step.get("datapoint_id") for step in steps if isinstance(step, dict)] if isinstance(steps, list) else []


def validate_write_targets(flow_data: FlowData) -> None:
    """Reject Logic writes into a read-only system DataPoint (#1370).

    The event bus drops them, so such a graph would report writes that never
    happen. Reading a system DataPoint stays allowed.
    """
    for node in flow_data.nodes:
        for dp_id in _written_datapoint_ids(node):
            if is_system_datapoint(dp_id):
                raise ValueError(f"DataPoint {dp_id} is a read-only system DataPoint and cannot be written by Logic")


def validate_node_types(flow_data: FlowData, tolerated: Iterable[str] = ()) -> None:
    """Reject node types that are not in the catalogue of ``GET /node-types`` (#1517).

    The executor skips a node of an unknown type, so a misspelled type would be
    stored and then silently do nothing. ``missing_node`` placeholders stay
    allowed. ``tolerated`` names types the stored graph already contains, so a
    sheet that carries one (e.g. after a downgrade) can still be saved.
    """
    allowed = {MISSING_NODE_TYPE, *tolerated}
    unknown = sorted({node.type for node in flow_data.nodes if node.type not in allowed and get_node_type(node.type) is None})
    if unknown:
        names = ", ".join(repr(node_type) for node_type in unknown)
        raise ValueError(f"Unknown node type(s): {names}. Valid types are listed by GET /api/v1/logic/node-types")
