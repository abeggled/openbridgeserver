"""Keep a DataPoint's MQTT alias off the topics MQTT bindings read (#1556).

OBS publishes every value change of a DataPoint as a retained OBS payload
(``{"v": …, "u": …, "t": …, "q": …}``) on its MQTT alias. When an MQTT binding
reads that same topic, the adapter receives the OBS payload as a new value and
OBS publishes it again, one level deeper, in an endless loop. When the topic is
read by a binding of another DataPoint, OBS keeps overwriting that DataPoint's
source with foreign values. Both are rejected when they are saved.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, status

MQTT_ADAPTER_TYPE = "MQTT"
_READING_DIRECTIONS = ("SOURCE", "BOTH")
CONFLICT_CODE = "mqttAliasReadTopic"


def topic_filter_matches(topic_filter: str, topic: str) -> bool:
    """Whether *topic* is delivered to a subscription on *topic_filter* (MQTT 3.1.1, 4.7)."""
    filter_levels = topic_filter.split("/")
    topic_levels = topic.split("/")
    # Topics starting with "$" are not matched by a leading wildcard.
    if topic.startswith("$") and filter_levels[0] in ("+", "#"):
        return False
    for index, level in enumerate(filter_levels):
        if level == "#":
            return True
        if index >= len(topic_levels):
            return False
        if level != "+" and level != topic_levels[index]:
            return False
    return len(filter_levels) == len(topic_levels)


@dataclass(frozen=True)
class AliasConflict:
    alias: str
    topic: str
    datapoint_id: uuid.UUID
    datapoint_name: str


def conflict_error(conflict: AliasConflict) -> HTTPException:
    """422 with a structured detail the Admin GUI explains in the user's language."""
    message = (
        f"MQTT alias '{conflict.alias}' is read by the MQTT binding topic '{conflict.topic}' "
        f"of DataPoint '{conflict.datapoint_name}'; OBS would read its own publications back"
    )
    return HTTPException(
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        {
            "code": CONFLICT_CODE,
            "alias": conflict.alias,
            "topic": conflict.topic,
            "datapoint_id": str(conflict.datapoint_id),
            "datapoint_name": conflict.datapoint_name,
            "message": message,
        },
    )


def _binding_topic(config: Any) -> str | None:
    if isinstance(config, str):
        try:
            config = json.loads(config)
        except ValueError:
            return None
    topic = config.get("topic") if isinstance(config, dict) else None
    return topic if isinstance(topic, str) and topic else None


async def find_binding_reading_alias(db: Any, registry: Any, alias: str) -> AliasConflict | None:
    """The first MQTT binding that reads *alias*, if any."""
    rows = await db.fetchall(
        "SELECT datapoint_id, config FROM adapter_bindings WHERE adapter_type=? AND direction IN (?, ?) ORDER BY created_at, id",
        (MQTT_ADAPTER_TYPE, *_READING_DIRECTIONS),
    )
    for row in rows:
        topic = _binding_topic(row["config"])
        if topic is None or not topic_filter_matches(topic, alias):
            continue
        dp_id = uuid.UUID(row["datapoint_id"])
        dp = registry.get(dp_id)
        return AliasConflict(alias=alias, topic=topic, datapoint_id=dp_id, datapoint_name=dp.name if dp else str(dp_id))
    return None


def find_alias_read_by_binding(registry: Any, adapter_type: str, direction: str, config: Any) -> AliasConflict | None:
    """The first DataPoint whose alias the MQTT binding *config* would read, if any."""
    if adapter_type != MQTT_ADAPTER_TYPE or direction not in _READING_DIRECTIONS:
        return None
    topic = _binding_topic(config)
    if topic is None:
        return None
    for dp in registry.all():
        alias = getattr(dp, "mqtt_alias", None)
        if alias and topic_filter_matches(topic, alias):
            return AliasConflict(alias=alias, topic=topic, datapoint_id=dp.id, datapoint_name=dp.name)
    return None
