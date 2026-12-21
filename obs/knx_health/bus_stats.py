"""Bus health aggregation per KNX adapter instance (#1474, KNX-BUS-02).

Counts what the cEMI observer reports in one-minute buckets. No raw frame is
kept: a bucket holds counters, distributions and bounded per-address tallies.
Closed buckets stay in memory for the rolling windows (last hour) and are
handed to the store for the persisted trend (retention in ``store``).

Terms (see the epic): a *frame* is one observed ``L_Data.ind``; a *repeated
frame* is one whose repeat bit says so; a *logical telegram* is a frame that is
not a repetition. OBS' own frames are counted apart (``frames_out``), its
diagnostic telegrams once more apart (``diagnostic_out``).
"""

from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from obs.knx_health.models import BusBucketOut, BusSummaryOut, TalkerOut

# Bound of distinct addresses / pairs tallied per bucket; the rest is summed up.
MAX_TALLY_ENTRIES = 2048
OTHER_KEY = "*"
# Closed buckets kept in memory for the rolling windows.
MEMORY_BUCKETS = 60
TOP_N = 10

COUNTER_FIELDS = (
    "frames_in",
    "repeated_in",
    "frames_out",
    "diagnostic_out",
    "confirmations",
    "confirmation_errors",
    "confirmation_timeouts",
    "send_errors",
    "parse_errors",
    "unsupported_frames",
    "secure_undecodable",
    "connection_losses",
)


def minute_floor(ts: datetime) -> datetime:
    return ts.replace(second=0, microsecond=0)


def _tally(table: dict[str, list[int]], key: str, repeated: bool) -> None:
    entry = table.get(key)
    if entry is None:
        if len(table) >= MAX_TALLY_ENTRIES:
            key = OTHER_KEY
            entry = table.get(key)
        if entry is None:
            entry = table[key] = [0, 0]
    entry[0] += 1
    if repeated:
        entry[1] += 1


@dataclass
class Bucket:
    start: datetime
    counters: Counter = field(default_factory=Counter)
    sources: dict[str, list[int]] = field(default_factory=dict)
    pairs: dict[str, list[int]] = field(default_factory=dict)
    hop_counts: Counter = field(default_factory=Counter)
    priorities: Counter = field(default_factory=Counter)

    def to_out(self) -> BusBucketOut:
        values = {name: int(self.counters.get(name, 0)) for name in COUNTER_FIELDS}
        return BusBucketOut(
            bucket_start=self.start.isoformat(),
            logical_in=values["frames_in"] - values["repeated_in"],
            **values,
        )


def pair_key(source: str, destination: str) -> str:
    return f"{source}>{destination}"


def split_pair(key: str) -> tuple[str, str | None]:
    source, _, destination = key.partition(">")
    return source, destination or None


def top_talkers(table: dict[str, list[int]], *, by_repeated: bool, pairs: bool, limit: int = TOP_N) -> list[TalkerOut]:
    index = 1 if by_repeated else 0
    entries = [(key, value) for key, value in table.items() if key != OTHER_KEY and value[index] > 0]
    entries.sort(key=lambda item: (-item[1][index], -item[1][1 - index], item[0]))
    result = []
    for key, (frames, repeated) in entries[:limit]:
        source, destination = split_pair(key) if pairs else (key, None)
        result.append(TalkerOut(source=source, destination=destination, frames=frames, repeated=repeated))
    return result


class BusAggregator:
    """Counters of one adapter instance. Not thread-safe; runs on the event loop."""

    def __init__(self, now: datetime) -> None:
        self.current = Bucket(minute_floor(now))
        self.closed: deque[Bucket] = deque(maxlen=MEMORY_BUCKETS)
        self.pending_persist: list[Bucket] = []

    # -- recording ---------------------------------------------------------

    def roll(self, now: datetime) -> list[Bucket]:
        """Close the current bucket once its minute has passed. Returns the buckets closed."""
        closed: list[Bucket] = []
        start = minute_floor(now)
        while self.current.start < start:
            finished = self.current
            self.closed.append(finished)
            self.pending_persist.append(finished)
            closed.append(finished)
            self.current = Bucket(finished.start + timedelta(minutes=1))
            if self.current.start < start - timedelta(minutes=MEMORY_BUCKETS):
                # Idle for longer than the memory window: skip the empty minutes.
                self.current = Bucket(start)
        return closed

    def count(self, name: str, amount: int = 1) -> None:
        self.current.counters[name] += amount

    def record_frame(self, source: str, destination: str, *, repeated: bool, hop_count: int, priority: str) -> None:
        bucket = self.current
        bucket.counters["frames_in"] += 1
        if repeated:
            bucket.counters["repeated_in"] += 1
        _tally(bucket.sources, source, repeated)
        _tally(bucket.pairs, pair_key(source, destination), repeated)
        bucket.hop_counts[str(hop_count)] += 1
        bucket.priorities[priority] += 1

    def take_pending(self) -> list[Bucket]:
        pending, self.pending_persist = self.pending_persist, []
        return pending

    # -- reading -----------------------------------------------------------

    def window(self, minutes: int, *, include_current: bool = True) -> list[Bucket]:
        buckets = list(self.closed)[-minutes:] if minutes > 0 else []
        if include_current:
            buckets.append(self.current)
        return buckets

    def summary(self, now: datetime, minutes: int) -> BusSummaryOut:
        """Rolling summary over the last ``minutes`` closed buckets plus the running minute."""
        buckets = self.window(minutes - 1 if minutes > 1 else 0)
        counters: Counter = Counter()
        sources: dict[str, list[int]] = {}
        pairs: dict[str, list[int]] = {}
        hop_counts: Counter = Counter()
        priorities: Counter = Counter()
        for bucket in buckets:
            counters.update(bucket.counters)
            hop_counts.update(bucket.hop_counts)
            priorities.update(bucket.priorities)
            for table, merged in ((bucket.sources, sources), (bucket.pairs, pairs)):
                for key, (frames, repeated) in table.items():
                    entry = merged.setdefault(key, [0, 0])
                    entry[0] += frames
                    entry[1] += repeated
        oldest = buckets[0].start if buckets else minute_floor(now)
        elapsed = max(1.0, (now - oldest).total_seconds())
        frames_in = int(counters.get("frames_in", 0))
        repeated_in = int(counters.get("repeated_in", 0))
        logical_in = frames_in - repeated_in
        return BusSummaryOut(
            window_s=minutes * 60,
            frames_in=frames_in,
            repeated_in=repeated_in,
            logical_in=logical_in,
            repeat_ratio=(repeated_in / frames_in) if frames_in else None,
            frames_per_s=round(frames_in / elapsed, 3),
            logical_per_s=round(logical_in / elapsed, 3),
            frames_out=int(counters.get("frames_out", 0)),
            diagnostic_out=int(counters.get("diagnostic_out", 0)),
            confirmation_errors=int(counters.get("confirmation_errors", 0)),
            confirmation_timeouts=int(counters.get("confirmation_timeouts", 0)),
            parse_errors=int(counters.get("parse_errors", 0)),
            unsupported_frames=int(counters.get("unsupported_frames", 0)),
            secure_undecodable=int(counters.get("secure_undecodable", 0)),
            connection_losses=int(counters.get("connection_losses", 0)),
            hop_counts=dict(sorted(hop_counts.items())),
            priorities=dict(sorted(priorities.items())),
            top_sources_frames=top_talkers(sources, by_repeated=False, pairs=False),
            top_sources_repeated=top_talkers(sources, by_repeated=True, pairs=False),
            top_pairs_repeated=top_talkers(pairs, by_repeated=True, pairs=True),
        )


@dataclass
class ThresholdState:
    """Hysteresis state of the bus health alarms of one instance."""

    repeat_high: bool = False
    confirmation_high: bool = False


def evaluate_thresholds(
    summary: BusSummaryOut,
    state: ThresholdState,
    *,
    repeat_ratio_threshold: float,
    repeat_min_frames: int,
    confirmation_error_threshold: int,
) -> list[tuple[str, str, dict]]:
    """Return the (kind, severity, params) events a 5-minute summary causes and update ``state``.

    The repeat alarm is raised above the threshold and cleared below three
    quarters of it; the confirmation alarm is raised at the threshold and
    cleared below half of it. The hotspot names the source and destination with
    the most repetitions — the sender of a repetition, not its cause.
    """
    events: list[tuple[str, str, dict]] = []
    ratio = summary.repeat_ratio
    if summary.frames_in >= repeat_min_frames and ratio is not None:
        if not state.repeat_high and ratio > repeat_ratio_threshold:
            state.repeat_high = True
            params: dict = {"ratio": round(ratio, 4), "frames": summary.frames_in, "repeated": summary.repeated_in}
            if summary.top_pairs_repeated:
                hotspot = summary.top_pairs_repeated[0]
                params.update(source=hotspot.source, destination=hotspot.destination, hotspot_repeated=hotspot.repeated)
            events.append(("bus_repeat_ratio_high", "warning", params))
        elif state.repeat_high and ratio < repeat_ratio_threshold * 0.75:
            state.repeat_high = False
            events.append(("bus_repeat_ratio_normal", "info", {"ratio": round(ratio, 4), "frames": summary.frames_in}))
    elif state.repeat_high and summary.frames_in == 0:
        state.repeat_high = False
        events.append(("bus_repeat_ratio_normal", "info", {"ratio": 0.0, "frames": 0}))

    errors = summary.confirmation_errors + summary.confirmation_timeouts
    if not state.confirmation_high and errors >= confirmation_error_threshold:
        state.confirmation_high = True
        events.append(
            (
                "bus_confirmation_errors_high",
                "warning",
                {"errors": summary.confirmation_errors, "timeouts": summary.confirmation_timeouts},
            )
        )
    elif state.confirmation_high and errors < max(1, confirmation_error_threshold // 2):
        state.confirmation_high = False
        events.append(("bus_confirmation_errors_normal", "info", {"errors": summary.confirmation_errors, "timeouts": summary.confirmation_timeouts}))
    return events
