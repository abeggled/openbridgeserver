"""Bus health aggregation and thresholds (#1474, KNX-BUS-02)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from obs.knx_health import bus_stats
from obs.knx_health.bus_stats import (
    MEMORY_BUCKETS,
    OTHER_KEY,
    BusAggregator,
    ThresholdState,
    evaluate_thresholds,
    pair_key,
    split_pair,
    top_talkers,
)
from obs.knx_health.models import BusSummaryOut, TalkerOut

T0 = datetime(2026, 12, 20, 12, 0, 30, tzinfo=UTC)


def _frame(agg: BusAggregator, source: str = "1.1.1", destination: str = "1/2/3", *, repeated: bool = False) -> None:
    agg.record_frame(source, destination, repeated=repeated, hop_count=6, priority="low")


def test_repetitions_are_counted_only_from_the_repeat_flag():
    agg = BusAggregator(T0)
    _frame(agg)
    _frame(agg)  # identical payload, no repeat flag: two logical telegrams
    _frame(agg, repeated=True)
    summary = agg.summary(T0 + timedelta(seconds=10), 1)
    assert summary.frames_in == 3
    assert summary.repeated_in == 1
    assert summary.logical_in == 2
    assert summary.repeat_ratio == 1 / 3
    assert summary.hop_counts == {"6": 3}
    assert summary.priorities == {"low": 3}


def test_empty_summary_has_no_ratio():
    summary = BusAggregator(T0).summary(T0, 5)
    assert summary.repeat_ratio is None
    assert summary.frames_per_s == 0.0


def test_roll_closes_minutes_and_keeps_them_for_persistence():
    agg = BusAggregator(T0)
    _frame(agg)
    agg.count("frames_out", 2)
    assert agg.roll(T0 + timedelta(seconds=10)) == []
    closed = agg.roll(T0 + timedelta(minutes=2))
    assert [bucket.start.minute for bucket in closed] == [0, 1]
    assert agg.current.start.minute == 2
    pending = agg.take_pending()
    assert len(pending) == 2 and agg.take_pending() == []
    out = pending[0].to_out()
    assert out.frames_in == 1 and out.frames_out == 2 and out.logical_in == 1
    assert out.bucket_start == "2026-12-20T12:00:00+00:00"


def test_roll_after_a_long_gap_skips_empty_minutes():
    agg = BusAggregator(T0)
    closed = agg.roll(T0 + timedelta(minutes=MEMORY_BUCKETS + 30))
    assert len(closed) == 1
    assert agg.current.start == (T0 + timedelta(minutes=MEMORY_BUCKETS + 30)).replace(second=0)


def test_summary_spans_closed_buckets_and_rates():
    agg = BusAggregator(T0)
    for _ in range(60):
        _frame(agg, "1.1.5", repeated=True)
    agg.roll(T0 + timedelta(minutes=1))
    for _ in range(30):
        _frame(agg, "1.1.6", "1/2/4")
    now = T0.replace(second=0) + timedelta(minutes=1, seconds=30)
    summary = agg.summary(now, 5)
    assert summary.window_s == 300
    assert summary.frames_in == 90
    assert summary.frames_per_s == round(90 / 90, 3)
    assert summary.top_sources_frames[0].source == "1.1.5"
    assert summary.top_sources_repeated == [TalkerOut(source="1.1.5", frames=60, repeated=60)]
    assert summary.top_pairs_repeated[0].destination == "1/2/3"
    # One-minute window: only the running minute.
    assert agg.summary(now, 1).frames_in == 30


def test_tally_is_bounded(monkeypatch):
    monkeypatch.setattr(bus_stats, "MAX_TALLY_ENTRIES", 2)
    agg = BusAggregator(T0)
    for source in ("1.1.1", "1.1.2", "1.1.3", "1.1.4"):
        _frame(agg, source, repeated=source == "1.1.4")
    assert set(agg.current.sources) == {"1.1.1", "1.1.2", OTHER_KEY}
    assert agg.current.sources[OTHER_KEY] == [2, 1]
    # The summed-up rest never shows up as a talker.
    assert all(talker.source != OTHER_KEY for talker in top_talkers(agg.current.sources, by_repeated=False, pairs=False))


def test_pair_keys_round_trip():
    assert split_pair(pair_key("1.1.1", "1/2/3")) == ("1.1.1", "1/2/3")
    assert split_pair("1.1.1") == ("1.1.1", None)


def test_window_without_current():
    agg = BusAggregator(T0)
    agg.roll(T0 + timedelta(minutes=1))
    assert len(agg.window(5, include_current=False)) == 1
    assert agg.window(0) == [agg.current]


def _summary(**values) -> BusSummaryOut:
    return BusSummaryOut(window_s=300, **values)


KW = {"repeat_ratio_threshold": 0.2, "repeat_min_frames": 50, "confirmation_error_threshold": 4}


def test_repeat_alarm_with_hotspot_and_hysteresis():
    state = ThresholdState()
    hotspot = TalkerOut(source="1.1.20", destination="2/1/14", frames=90, repeated=83)
    high = evaluate_thresholds(
        _summary(frames_in=400, repeated_in=100, repeat_ratio=0.25, top_pairs_repeated=[hotspot]),
        state,
        **KW,
    )
    assert high == [
        (
            "bus_repeat_ratio_high",
            "warning",
            {"ratio": 0.25, "frames": 400, "repeated": 100, "source": "1.1.20", "destination": "2/1/14", "hotspot_repeated": 83},
        )
    ]
    # Still above: no second event. Between 75 % and 100 % of the threshold: no clearing either.
    assert evaluate_thresholds(_summary(frames_in=400, repeated_in=100, repeat_ratio=0.25), state, **KW) == []
    assert evaluate_thresholds(_summary(frames_in=400, repeated_in=64, repeat_ratio=0.16), state, **KW) == []
    normal = evaluate_thresholds(_summary(frames_in=400, repeated_in=40, repeat_ratio=0.1), state, **KW)
    assert normal == [("bus_repeat_ratio_normal", "info", {"ratio": 0.1, "frames": 400})]
    assert state.repeat_high is False


def test_repeat_alarm_without_hotspot_and_below_minimum_frames():
    state = ThresholdState()
    assert evaluate_thresholds(_summary(frames_in=10, repeated_in=9, repeat_ratio=0.9), state, **KW) == []
    events = evaluate_thresholds(_summary(frames_in=100, repeated_in=50, repeat_ratio=0.5), state, **KW)
    assert events[0][2] == {"ratio": 0.5, "frames": 100, "repeated": 50}


def test_repeat_alarm_clears_when_the_bus_goes_silent():
    state = ThresholdState(repeat_high=True)
    assert evaluate_thresholds(_summary(frames_in=0), state, **KW) == [("bus_repeat_ratio_normal", "info", {"ratio": 0.0, "frames": 0})]
    # Few frames but not silent: the alarm stays.
    state.repeat_high = True
    assert evaluate_thresholds(_summary(frames_in=3, repeated_in=0, repeat_ratio=0.0), state, **KW) == []


def test_confirmation_alarm_with_hysteresis():
    state = ThresholdState()
    assert evaluate_thresholds(_summary(confirmation_errors=1, confirmation_timeouts=1), state, **KW) == []
    raised = evaluate_thresholds(_summary(confirmation_errors=3, confirmation_timeouts=1), state, **KW)
    assert raised == [("bus_confirmation_errors_high", "warning", {"errors": 3, "timeouts": 1})]
    assert evaluate_thresholds(_summary(confirmation_errors=2), state, **KW) == []
    cleared = evaluate_thresholds(_summary(confirmation_errors=1), state, **KW)
    assert cleared == [("bus_confirmation_errors_normal", "info", {"errors": 1, "timeouts": 0})]
