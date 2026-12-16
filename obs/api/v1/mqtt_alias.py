"""Keep a DataPoint's MQTT alias off the topics MQTT bindings read (#1556).

OBS publishes every value change of a DataPoint as a retained OBS payload
(``{"v": …, "u": …, "t": …, "q": …}``) on its MQTT alias. When an MQTT binding
reads that same topic, the adapter receives the OBS payload as a new value and
OBS publishes it again, one level deeper, in an endless loop. When the topic is
read by a binding of another DataPoint, OBS keeps overwriting that DataPoint's
source with foreign values. Both are rejected when they are saved.

Only enabled bindings count, and only those of an adapter instance on the broker
OBS publishes to: a topic of the same name on an independent broker never
receives OBS's publications. A conflicting binding can therefore always be
disabled; enabling it again is checked.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, status

from obs.core.mqtt_client import broker_key, is_system_broker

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


def _json_object(config: Any) -> dict[str, Any] | None:
    if isinstance(config, str):
        try:
            config = json.loads(config)
        except ValueError:
            return None
    return config if isinstance(config, dict) else None


def _binding_topic(config: Any) -> str | None:
    topic = (_json_object(config) or {}).get("topic")
    return topic if isinstance(topic, str) and topic else None


def instance_on_system_broker(instance_config: Any) -> bool:
    """Whether an MQTT adapter instance connects to the broker OBS publishes aliases to.

    Unknown counts as yes, so a conflict is rather reported than missed: a binding
    without a readable instance config, or no initialized MqttClient. The
    defaults are those of ``MqttAdapterConfig``.
    """
    config = _json_object(instance_config)
    if config is None:
        return True
    return is_system_broker(config.get("host", "localhost"), config.get("port", 1883)) is not False


async def find_binding_reading_alias(db: Any, registry: Any, alias: str) -> AliasConflict | None:
    """The first enabled MQTT binding on the system broker that reads *alias*, if any."""
    rows = await db.fetchall(
        "SELECT b.datapoint_id, b.config, i.config AS instance_config FROM adapter_bindings b "
        "LEFT JOIN adapter_instances i ON i.id = b.adapter_instance_id "
        "WHERE b.adapter_type=? AND b.direction IN (?, ?) AND b.enabled=1 ORDER BY b.created_at, b.id",
        (MQTT_ADAPTER_TYPE, *_READING_DIRECTIONS),
    )
    for row in rows:
        topic = _binding_topic(row["config"])
        if topic is None or not topic_filter_matches(topic, alias) or not instance_on_system_broker(row["instance_config"]):
            continue
        dp_id = uuid.UUID(row["datapoint_id"])
        dp = registry.get(dp_id)
        return AliasConflict(alias=alias, topic=topic, datapoint_id=dp_id, datapoint_name=dp.name if dp else str(dp_id))
    return None


def instance_change_needs_alias_check(old_config: Any, new_config: Any, was_enabled: bool, enabling: bool) -> bool:
    """Whether a change of an MQTT instance can make its bindings read an alias (#1556).

    Only a move to another broker or switching the instance on can; saving the
    form with the same broker, e.g. to switch a conflicting instance off, cannot.
    """
    if enabling and not was_enabled:
        return True
    old, new = _json_object(old_config) or {}, _json_object(new_config) or {}
    return broker_key(old.get("host"), old.get("port")) != broker_key(new.get("host"), new.get("port"))


async def find_alias_read_by_instance(db: Any, instance_id: str, instance_config: Any) -> AliasConflict | None:
    """The first DataPoint alias an enabled reading binding of the MQTT instance would read with *instance_config*.

    For a change of the instance itself: its bindings were checked against the
    broker they had then, and a move to the system broker can make one of them
    read an alias OBS publishes to.
    """
    rows = await db.fetchall(
        "SELECT direction, config FROM adapter_bindings WHERE adapter_instance_id=? AND adapter_type=? AND enabled=1 ORDER BY created_at, id",
        (instance_id, MQTT_ADAPTER_TYPE),
    )
    if not rows:
        return None
    from obs.core.registry import get_registry

    registry = get_registry()
    for row in rows:
        conflict = find_alias_read_by_binding(registry, MQTT_ADAPTER_TYPE, row["direction"], row["config"], instance_config)
        if conflict is not None:
            return conflict
    return None


def find_alias_read_by_binding(registry: Any, adapter_type: str, direction: str, config: Any, instance_config: Any = None) -> AliasConflict | None:
    """The first DataPoint whose alias the MQTT binding *config* would read, if any.

    *instance_config* is the config of the binding's adapter instance.
    """
    if adapter_type != MQTT_ADAPTER_TYPE or direction not in _READING_DIRECTIONS:
        return None
    topic = _binding_topic(config)
    if topic is None or not instance_on_system_broker(instance_config):
        return None
    for dp in registry.all():
        alias = getattr(dp, "mqtt_alias", None)
        if alias and topic_filter_matches(topic, alias):
            return AliasConflict(alias=alias, topic=topic, datapoint_id=dp.id, datapoint_name=dp.name)
    return None
