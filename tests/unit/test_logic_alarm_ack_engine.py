"""State machine of the ``alarm_ack`` function block (#1588), without the manager."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from obs.logic import alarm_ack

T0 = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)


class Block:
    """One alarm_ack node: config plus its persisted state, driven run by run."""

    def __init__(self, **config) -> None:
        self.config = config
        self.state: dict = {}
        self.now = T0

    def run(self, *, tick: bool = False, advance_min: float = 0, **inputs) -> dict:
        self.now += timedelta(minutes=advance_min)
        return alarm_ack.evaluate(self.config, inputs, self.state, self.now, tick=tick)


def fired(out: dict) -> str | None:
    return out["text"] if out.get("notify") else None


# ── Onset, repetition, acknowledgement ───────────────────────────────────────


def test_onset_reports_once_and_plans_the_repetition():
    block = Block()
    out = block.run(alarm=True, ack=False)
    assert out == {"active": True, "unacked": True, "count": 1, "notify": True, "text": "Alarm"}
    assert alarm_ack.next_due(block.state) == T0 + timedelta(minutes=5)


def test_repeats_every_interval_on_the_schedulers_run_only():
    block = Block(interval_min=5)
    block.run(alarm=True, ack=False)
    # Not due yet.
    assert fired(block.run(tick=True, advance_min=4, alarm=True, ack=False)) is None
    # Due, but a run started by an unrelated event does not send it.
    out = block.run(advance_min=1, alarm=True, ack=False)
    assert fired(out) is None and out["count"] == 1
    # The scheduler's own run does.
    out = block.run(tick=True, alarm=True, ack=False)
    assert fired(out) == "Alarm" and out["count"] == 2
    # No catch-up: the next one is counted from now.
    assert alarm_ack.next_due(block.state) == block.now + timedelta(minutes=5)


def test_acknowledgement_stops_the_repetition():
    block = Block(interval_min=5)
    block.run(alarm=True, ack=False)
    out = block.run(advance_min=1, alarm=True, ack=True)
    assert out == {"active": True, "unacked": False, "count": 1, "acked": True}
    assert alarm_ack.next_due(block.state) is None
    assert fired(block.run(tick=True, advance_min=10, alarm=True, ack=True)) is None


def test_a_held_acknowledgement_does_not_acknowledge_the_next_alarm():
    """A Read Object re-supplies its last value on every run: only the rising edge counts."""
    block = Block()
    block.run(alarm=True, ack=False)
    block.run(alarm=True, ack=True)
    block.run(alarm=False, ack=True)
    out = block.run(alarm=True, ack=True)
    assert out["unacked"] is True and fired(out) == "Alarm"


def test_a_new_alarm_after_acknowledgement_starts_from_the_beginning():
    block = Block(interval_min=5)
    block.run(alarm=True, ack=False)
    block.run(tick=True, advance_min=5, alarm=True, ack=False)
    block.run(alarm=True, ack=True)
    block.run(alarm=False, ack=False)
    out = block.run(alarm=True, ack=False)
    assert fired(out) == "Alarm" and out["count"] == 1 and out["unacked"] is True


def test_the_first_run_takes_a_true_acknowledgement_as_baseline():
    block = Block()
    out = block.run(alarm=True, ack=True)
    assert out["unacked"] is True and "acked" not in out
    # Released and pressed again: now it counts.
    block.run(alarm=True, ack=False)
    assert block.run(alarm=True, ack=True)["acked"] is True


def test_acknowledgement_without_open_alarm_does_nothing():
    block = Block()
    block.run(alarm=False, ack=False)
    out = block.run(alarm=False, ack=True)
    assert "acked" not in out and fired(out) is None


def test_acknowledgement_that_was_never_wired_is_a_rising_edge_once_it_arrives():
    block = Block()
    block.run(alarm=True)
    out = block.run(alarm=True, ack=True)
    assert out["acked"] is True


# ── Alarm input falling before the acknowledgement ───────────────────────────


def test_latching_alarm_stays_and_keeps_repeating_until_acknowledged():
    block = Block(interval_min=5)
    block.run(alarm=True, ack=False)
    out = block.run(advance_min=1, alarm=False, ack=False)
    assert out["active"] is True and out["unacked"] is True
    assert fired(block.run(tick=True, advance_min=4, alarm=False, ack=False)) == "Alarm"
    # A new rising edge while still unacknowledged is the same alarm.
    out = block.run(alarm=True, ack=False)
    assert fired(out) is None and out["count"] == 2
    block.run(alarm=False, ack=False)
    out = block.run(alarm=False, ack=True)
    assert out == {"active": False, "unacked": False, "count": 2, "acked": True}


def test_auto_alarm_clears_by_itself():
    block = Block(clear_mode="auto", end_message="Wieder trocken")
    block.run(alarm=True, ack=False)
    out = block.run(alarm=False, ack=False)
    assert out["active"] is False and out["unacked"] is False and fired(out) == "Wieder trocken"
    assert alarm_ack.next_due(block.state) is None
    assert fired(block.run(tick=True, advance_min=10, alarm=False, ack=False)) is None


def test_acknowledged_alarm_ends_when_the_input_falls():
    block = Block(end_message="Alarm vorbei")
    block.run(alarm=True, ack=False)
    block.run(alarm=True, ack=True)
    out = block.run(alarm=False, ack=True)
    assert out["active"] is False and fired(out) == "Alarm vorbei"


def test_end_without_end_message_sends_nothing():
    block = Block()
    block.run(alarm=True, ack=False)
    block.run(alarm=True, ack=True)
    out = block.run(alarm=False, ack=True)
    assert out["active"] is False and fired(out) is None


def test_ack_message_is_reported_and_wins_over_the_end_in_the_same_run():
    block = Block(ack_message="Quittiert", end_message="Vorbei")
    block.run(alarm=True, ack=False)
    out = block.run(alarm=False, ack=True)
    assert out["acked"] is True and out["active"] is False and fired(out) == "Quittiert"


def test_falling_without_open_alarm_does_nothing():
    block = Block(end_message="Vorbei")
    block.run(alarm=False)
    out = block.run(alarm=False)
    assert fired(out) is None and out["active"] is False


# ── Inputs that deliver nothing ──────────────────────────────────────────────


def test_none_on_alarm_keeps_the_last_level():
    block = Block(clear_mode="auto")
    block.run(alarm=True, ack=False)
    out = block.run(alarm=None, ack=None)
    assert out["active"] is True and out["unacked"] is True and fired(out) is None


def test_no_alarm_value_yet_starts_nothing():
    out = Block().run()
    assert out == {"active": False, "unacked": False, "count": 0}


# ── Configuration ────────────────────────────────────────────────────────────


def test_max_repeats_limits_the_repetitions():
    block = Block(interval_min=1, max_repeats=2)
    block.run(alarm=True, ack=False)
    assert fired(block.run(tick=True, advance_min=1, alarm=True, ack=False)) == "Alarm"
    assert fired(block.run(tick=True, advance_min=1, alarm=True, ack=False)) == "Alarm"
    assert alarm_ack.next_due(block.state) is None
    out = block.run(tick=True, advance_min=1, alarm=True, ack=False)
    assert fired(out) is None and out["count"] == 3 and out["unacked"] is True


def test_message_input_wins_over_the_configured_text():
    block = Block(message="Leckage")
    assert fired(block.run(alarm=True, message="Wasser im Keller")) == "Wasser im Keller"
    assert fired(Block(message="Leckage").run(alarm=True, message="")) == "Leckage"
    assert fired(Block(message="").run(alarm=True)) == "Alarm"
    assert fired(Block().run(alarm=True, message=42)) == "42"


@pytest.mark.parametrize(
    ("config", "inputs", "expected_min"),
    [
        ({}, {}, 5),
        ({"interval_min": 10}, {}, 10),
        ({"interval_min": 10}, {"interval": 2}, 2),
        ({"interval_min": 10}, {"interval": "3"}, 3),
        ({"interval_min": 10}, {"interval": 0}, 10),
        ({"interval_min": 10}, {"interval": "abc"}, 10),
        ({"interval_min": 10}, {"interval": True}, 10),
        ({"interval_min": 10}, {"interval": float("nan")}, 10),
        ({"interval_min": 0}, {}, 5),
        ({"interval_min": None}, {}, 5),
        ({}, {"interval": 0.2}, 1),
    ],
)
def test_interval(config, inputs, expected_min):
    assert alarm_ack.interval_s(config, inputs) == expected_min * 60


def test_interval_input_moves_the_planned_repetition():
    block = Block(interval_min=10)
    block.run(alarm=True)
    block.run(alarm=True, interval=2)
    assert alarm_ack.next_due(block.state) == T0 + timedelta(minutes=2)


@pytest.mark.parametrize(("value", "expected"), [(None, 0), ("x", 0), (-3, 0), (2.7, 2), ("4", 4)])
def test_max_repeats(value, expected):
    assert alarm_ack.max_repeats({"max_repeats": value}) == expected


@pytest.mark.parametrize("value", [None, 5, "not a time"])
def test_next_due_without_a_valid_plan(value):
    assert alarm_ack.next_due({"next_due": value}) is None
