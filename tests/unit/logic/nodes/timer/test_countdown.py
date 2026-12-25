from __future__ import annotations

from obs.logic.nodes.timer.countdown import NODE_TYPE as COUNTDOWN


def test_countdown_is_a_timer_block():
    assert COUNTDOWN.type == "countdown"
    assert COUNTDOWN.category == "timer"
    assert COUNTDOWN.color == "#b45309"
    assert COUNTDOWN.help_id == "logic-block-countdown"


def test_countdown_ports():
    assert [(port.id, port.type) for port in COUNTDOWN.inputs] == [
        ("start", "trigger"),
        ("hours", "number"),
        ("minutes", "number"),
        ("seconds", "number"),
        ("stop", "trigger"),
        ("pause", "boolean"),
        ("default_text", "string"),
    ]
    assert [(port.id, port.type) for port in COUNTDOWN.outputs] == [
        ("hours", "number"),
        ("minutes", "number"),
        ("seconds", "number"),
        ("text", "string"),
        ("remaining_s", "number"),
        ("percent", "number"),
        ("running", "boolean"),
        ("finished", "trigger"),
        ("aborted", "trigger"),
    ]


def test_countdown_defaults():
    schema = COUNTDOWN.config_schema
    assert schema["restart_policy"]["default"] == "restart"
    assert schema["restart_policy"]["enum"] == ["restart", "ignore", "extend", "restart_if_longer"]
    assert schema["output_interval_s"] == {"type": "number", "default": 1, "min": 0.5}
    assert schema["text_format"]["default"] == "hh:mm:ss"
    assert schema["text_format"]["enum"] == ["hh:mm:ss", "mm:ss", "auto"]
    assert schema["idle_text"]["default"] == "00:00:00"
    assert schema["persist_state"]["default"] is True
    assert schema["on_server_restart"]["default"] == "resume"
    assert schema["on_server_restart"]["enum"] == ["resume", "cancel"]
    # Only meaningful while the state is persisted.
    assert schema["on_server_restart"]["visible_when"] == {"field": "persist_state", "not_in": [False]}
