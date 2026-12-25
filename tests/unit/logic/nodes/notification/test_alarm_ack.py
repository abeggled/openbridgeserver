from __future__ import annotations

from obs.logic.nodes.notification.alarm_ack import NODE_TYPE as ALARM_ACK
from obs.logic.registry import get_node_type


def test_metadata():
    assert ALARM_ACK.type == "alarm_ack"
    assert ALARM_ACK.category == "notification"
    assert ALARM_ACK.color.startswith("#")
    assert ALARM_ACK.help_id == "logic-block-alarm-ack"


def test_ports():
    assert [(p.id, p.type) for p in ALARM_ACK.inputs] == [
        ("alarm", "boolean"),
        ("ack", "trigger"),
        ("message", "string"),
        ("interval", "number"),
    ]
    assert [(p.id, p.type) for p in ALARM_ACK.outputs] == [
        ("notify", "trigger"),
        ("text", "string"),
        ("active", "boolean"),
        ("unacked", "boolean"),
        ("count", "number"),
        ("acked", "trigger"),
    ]


def test_config_schema_defaults():
    schema = ALARM_ACK.config_schema
    assert schema["message"]["default"] == "Alarm"
    assert schema["interval_min"]["default"] == 5
    assert schema["interval_min"]["min"] == 1
    assert schema["max_repeats"]["default"] == 0
    assert schema["clear_mode"]["enum"] == ["latching", "auto"]
    assert schema["clear_mode"]["default"] == "latching"
    assert schema["ack_message"]["default"] == ""
    assert schema["end_message"]["default"] == ""


def test_registered_as_pure_block():
    registered = get_node_type("alarm_ack")
    assert registered is not None
    assert registered.has_external_side_effect is False
    assert registered.required_capability is None
