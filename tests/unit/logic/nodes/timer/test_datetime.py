"""Public output contract of the Date/Time block."""

from obs.logic.registry import get_node_type


def test_datetime_appends_numeric_unix_seconds_to_existing_ports():
    outputs = get_node_type("datetime").outputs
    assert [port.id for port in outputs] == ["date", "time", "custom", "unix_s"]
    assert outputs[-1].type == "number"
