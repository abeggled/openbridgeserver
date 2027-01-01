"""Logic Graph Executor.

Topologically sorts the graph and evaluates each node in order.
Returns a dict of node_id → output_values.
"""

from __future__ import annotations

import ast
import copy
import json
import logging
import math
import operator
import re
import sys
import time
from collections.abc import Callable
from datetime import UTC as _UTC
from datetime import date as _date
from datetime import datetime as _datetime
from datetime import time as _time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from functools import cache, lru_cache
from itertools import combinations, product
from types import CodeType
from typing import Any
from zoneinfo import ZoneInfo as _ZoneInfo
from zoneinfo import ZoneInfoNotFoundError

from obs.datetime_format import DEFAULT_CUSTOM_FORMAT, DEFAULT_DATE_FORMAT, DEFAULT_TIME_FORMAT, format_datetime
from obs.logic import alarm_ack, countdown, hems_surplus, math_rules
from obs.logic.booleans import to_bool
from obs.logic.graph_analysis import TICK_BOUNDARY_NODE_TYPES, analyze_topology
from obs.logic.models import FlowData, LogicNode
from obs.logic.variables import ResolvedTemplate, TimeSnapshot, make_obs_resolver, make_time_snapshot, resolve_template

logger = logging.getLogger(__name__)
_AVG_MULTI_MAX_SAMPLES = 100_000
# Plain decimal literal; shared with gui/src/utils/binaryStatsInputCount.js.
_DECIMAL_NUMBER_RE = re.compile(r"[ \t\n\r\f\v]*[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?[ \t\n\r\f\v]*")


def _plain_decimal(value: Any) -> float:
    """``float()`` restricted to plain decimal strings, like the Admin GUI (no "1_0")."""
    if isinstance(value, str) and not _DECIMAL_NUMBER_RE.fullmatch(value):
        raise ValueError(value)
    return float(value)


# json_extractor `_preview` snapshot (config-panel path picker, issue #1104):
# the full document up to this size; larger documents are pruned
# structurally (arrays and strings shortened) so the snapshot stays valid
# JSON — a text cut would leave the picker without any paths at all. The
# snapshot rides along in every debug WebSocket broadcast and run response,
# which is why the limit is not simply "unbounded".
_JSON_PREVIEW_MAX_CHARS = 256_000
_JSON_PREVIEW_PRUNE_LIST_ITEMS = 5
_JSON_PREVIEW_PRUNE_STR_CHARS = 200


def _prune_json_preview(value: Any) -> Any:
    """Shorten arrays and strings recursively; dict keys are kept intact."""
    if isinstance(value, dict):
        return {str(k): _prune_json_preview(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_prune_json_preview(v) for v in value[:_JSON_PREVIEW_PRUNE_LIST_ITEMS]]
    if isinstance(value, str) and len(value) > _JSON_PREVIEW_PRUNE_STR_CHARS:
        return value[:_JSON_PREVIEW_PRUNE_STR_CHARS] + "…"
    return value


def _preview_fallback_text(value: Any) -> str:
    """``str(value)`` for a preview, or a marker when even that fails
    (e.g. RecursionError on an absurdly nested structure) — a preview must
    never turn the block's normal outputs into ``__error__``."""
    try:
        return str(value)
    except (TypeError, ValueError, RecursionError):
        return "<unrepresentable>"


def _json_preview_snapshot(data_obj: Any) -> tuple[str, bool]:
    """Serialise a json_extractor payload for the GUI path picker.

    Returns ``(snapshot, pruned)`` — ``pruned`` tells the GUI that the
    snapshot is not the complete document, so per-row live previews may
    differ from what the block actually outputs.
    """
    try:
        preview = json.dumps(data_obj, default=str, ensure_ascii=False)
        if len(preview) <= _JSON_PREVIEW_MAX_CHARS:
            return preview, False
        pruned = json.dumps(_prune_json_preview(data_obj), default=str, ensure_ascii=False)
        if len(pruned) <= _JSON_PREVIEW_MAX_CHARS:
            return pruned, True
        return pruned[:_JSON_PREVIEW_MAX_CHARS] + "…", True
    except (TypeError, ValueError, RecursionError):
        # Not JSON-serialisable (circular, absurdly deep, …): fall back to
        # the Python repr, bounded like everything else.
        text = _preview_fallback_text(data_obj)
        if len(text) <= _JSON_PREVIEW_MAX_CHARS:
            return text, False
        return text[:_JSON_PREVIEW_MAX_CHARS] + "…", True


# Source blocks whose outputs are object levels: a cached value of theirs is
# still the object's state. Any other source, e.g. a Trigger, supplies a
# resting value between its pulses that says nothing about an alarm (#1588).
_ALARM_LEVEL_SOURCE_TYPES = frozenset({"datapoint_read", "const_value"})
# Outputs that are true only in the run of their event: a Trigger's pulse, an
# edge, a ``changed`` output, an alarm's report or acknowledgement, the end of a
# countdown. On an ``alarm`` input each of their true values is
# a new alarm, and their resting false between two events is no all-clear.
_ALARM_PULSE_OUTPUTS = frozenset(
    {
        ("timer_cron", "trigger"),
        ("timer_delay", "trigger"),
        ("edge_detect", "rising"),
        ("edge_detect", "falling"),
        ("alarm_ack", "notify"),
        ("alarm_ack", "acked"),
        ("countdown", "finished"),
        ("countdown", "aborted"),
    }
)
# Blocks without state between an impulse and an alarm input: evaluating them
# once more, with the impulse at rest, tells whether it reached the input.
_ALARM_PURE_TYPES = frozenset({"and", "or", "not", "xor", "compare", "decision", "value_mapping", "math_map", "math_rules", "clamp"})
# Blocks whose only state is their hysteresis_state entry: evaluated once more
# on a copy of that entry as it was before they ran, which stays untouched.
_ALARM_REPLAY_TYPES = frozenset({"gate", "hysteresis"})
_AlarmPulse = tuple[str, str]


class NotWholeFloat(float):
    """A numeric Festwert that must not be written to an INTEGER object as an int (#1551).

    Two cases look like a whole number after the float conversion, but are not:

    - ``"1.00000000000000001"`` evaluates to ``1.0``; only the float rounding
      dropped its fraction.
    - ``"42,7"``, ``""`` or ``"abc"`` do not parse and fall back to ``0.0``.
      Written to an INTEGER object, that fallback must not become a real ``0``.

    The marker keeps such a value a plain float at the write, so the WriteRouter
    refuses it for an INTEGER object like before.
    """


def _const_number(raw: Any) -> float:
    """Evaluate a numeric Festwert, marking a value that is no whole number."""
    if GraphExecutor._try_num(raw) is None:
        return NotWholeFloat(GraphExecutor._to_num(raw))
    value = GraphExecutor._to_num(raw)
    if not isinstance(raw, str) or not value.is_integer():
        return value
    # float() parsed it above, and Decimal accepts every string float() accepts.
    exact = Decimal(raw.strip())
    if exact.is_finite() and exact != exact.to_integral_value():
        return NotWholeFloat(value)
    return value


class _OpaqueRecoveredStr(str):
    """String restored from an ``opaque_str`` persistence tag."""

    def __new__(cls, value: str, type_name: str | None = None):
        instance = super().__new__(cls, value)
        instance.type_name = type_name if isinstance(type_name, str) else None
        return instance


def _opaque_recovered_matches(left: Any, right: Any, *, allow_unmarked: bool = False) -> bool:
    if isinstance(right, _OpaqueRecoveredStr):
        # ``opaque_str`` is deliberately a lossy persistence fallback.  Even
        # the fully-qualified runtime type plus str(value) cannot prove that
        # the restored value equals the next live instance: distinct objects
        # of one type may share the same string representation. Treat the
        # first live value after restore as changed and migrate to a lossless
        # in-memory baseline for subsequent executions.
        return False
    elif not (allow_unmarked and isinstance(right, str)):
        return False
    try:
        return str(left) == right
    except Exception:  # noqa: BLE001 - opaque runtime values may define failing string conversion
        return False


class _OpaqueRecoveredSet:
    """Lossless decoded set members awaiting opaque-type recovery."""

    def __init__(self, items: list[Any], *, frozen: bool):
        self.items = items
        self.frozen = frozen


class _OpaqueRecoveredDict:
    """Lossless decoded mapping entries awaiting opaque-key recovery."""

    def __init__(self, items: list[tuple[Any, Any]]):
        self.items = items


def _is_nan(value: Any) -> bool:
    try:
        if isinstance(value, float):
            return bool(math.isnan(value))
        if isinstance(value, Decimal):
            return bool(value.is_nan())
    except Exception:  # noqa: BLE001 - numeric subclasses may fail classification or truth conversion arbitrarily
        return False
    return False


def _snapshot_debug_value(value: Any) -> Any:
    try:
        return copy.deepcopy(value)
    except Exception:  # noqa: BLE001 - arbitrary runtime values may define failing copy hooks
        try:
            return json.loads(json.dumps(value, default=str))
        except Exception:  # noqa: BLE001 - debug capture must never break graph execution
            return str(value)


def _replay_known_output_value(value: Any) -> Any:
    """Isolate a known_outputs value from in-place mutation by a downstream
    node re-executed during a replay, without changing its type when that
    isn't possible.

    Unlike _snapshot_debug_value (used for pure debug capture, where only a
    human-readable snapshot matters), a known_outputs value can be
    genuinely CONSUMED by a downstream node inside the replayed island —
    degrading its type to a JSON/str fallback there could replace that
    consumer's own valid output with "__error__" instead of merely
    misrepresenting it in a debug log. Falls back to the ORIGINAL reference
    (accepting the narrow mutation risk the deep copy exists to avoid, for
    this one value only) rather than a lossy snapshot.
    """
    try:
        return copy.deepcopy(value)
    except Exception:  # noqa: BLE001 - a value with a failing copy hook must still reach downstream consumers unmutated in type
        return value


_COMPARE_OPS = {
    ">": operator.gt,
    "gt": operator.gt,
    "<": operator.lt,
    "lt": operator.lt,
    "=": operator.eq,
    "==": operator.eq,
    "eq": operator.eq,
    ">=": operator.ge,
    "gte": operator.ge,
    "<=": operator.le,
    "lte": operator.le,
    "!=": operator.ne,
    "ne": operator.ne,
}
_TEXT_COMPARE_OPS = {"text", "text_eq", "equals_text"}
_RANGE_OPS = {"range", "between"}
_CONTAINS_OPS = {"contains"}
_STARTS_WITH_OPS = {"starts_with", "startswith", "begins_with"}
_ENDS_WITH_OPS = {"ends_with", "endswith"}
_REGEX_OPS = {"regex", "regexp"}


class ExecutionError(Exception):
    pass


# Keys of a hems_surplus node state that belong to the executor, not the engine.
_HEMS_RUN = "_run"
_HEMS_UNDO = "_undo"
# Engine state keys that record what the meter reported, not what the block decided.
_HEMS_OBSERVATIONS = ("last_seen", "held")


def undo_hems_run(state: dict[str, Any], run_tag: object) -> None:
    """Restore a hems_surplus node state to before ``run_tag``'s first tick.

    Only when that run made the last tick: if another run ticked after it,
    that run's state is newer and is kept.
    """
    if state.get(_HEMS_RUN) == run_tag and _HEMS_UNDO in state:
        before = state[_HEMS_UNDO]
        # What the meter reported (telegram times, last values) did happen:
        # only the block's decisions are undone.
        observed = {key: state[key] for key in _HEMS_OBSERVATIONS if key in state}
        state.clear()
        state.update(before)
        state.update(observed)


def forget_hems_undo(state: dict[str, Any], run_tag: object) -> None:
    """Drop ``run_tag``'s undo snapshot once that run is through (committed or undone)."""
    if state.get(_HEMS_RUN) == run_tag:
        state.pop(_HEMS_UNDO, None)
        state.pop(_HEMS_RUN, None)


def hems_clock() -> float:
    """The hems_surplus time base: monotonic seconds.

    Its timers are relative and its state is never persisted, so a process-local
    monotonic clock is enough — and unlike the wall clock it cannot jump when
    NTP or a user corrects the time.
    """
    return time.monotonic()


def _skips_unchanged(wired: dict[str, tuple[str, str]], hems_only_on_change: set[str]) -> bool:
    """Whether a Write Object's value comes straight from a hems_surplus block that sends only changes."""
    return "trigger" not in wired and "value" in wired and wired["value"][0] in hems_only_on_change


# Consumption counter (#1471): how far below its baseline, relative to it, a
# rise out of a low glitch may land and still count as the meter recovering
# rather than a meter reset. One reading cannot tell the two apart, so the
# band only decides which error is possible: a recovery keeps the old baseline
# and never adds consumption, while a reset or replacement normally starts far
# lower. A real reset whose first rise lands inside the band is not counted
# until the meter passes the old baseline: it loses at most the span from the
# low reading up to that baseline, never more than the baseline itself.
_METER_RECOVERY_BAND = 0.1


class GraphExecutor:
    """Executes a logic graph with given input overrides.

    input_overrides: {node_id: {handle_id: value}} — e.g. from datapoint changes
    Returns: {node_id: {handle_id: value}}
    """

    def __init__(
        self,
        flow: FlowData,
        hysteresis_state: dict[str, Any] | None = None,
        app_config: dict[str, Any] | None = None,
        input_capture: dict[str, dict[str, dict[str, Any]]] | None = None,
        ical_result_cache: dict[str, Any] | None = None,
        ical_cache_outputs_owned: bool = False,
        retained_boundary_handles: dict[str, set[str]] | None = None,
        run_time: _datetime | None = None,
        datapoint_lookup: Callable[[str], Any] | None = None,
    ):
        self.flow = flow
        node_ids = {n.id for n in flow.nodes}
        # Wired input handles per node: like the edge map the last edge into a
        # handle wins, and an edge whose source node no longer exists is not wired.
        last_source = {(edge.target, edge.targetHandle or "in"): edge.source for edge in flow.edges}
        self._wired_handles: dict[str, set[str]] = {}
        for (target, handle), source in last_source.items():
            if source in node_ids:
                self._wired_handles.setdefault(target, set()).add(handle)
        # NOTE: use `is not None` instead of `or {}` — an empty dict {} is falsy,
        # so `hysteresis_state or {}` would silently create a *new* dict instead of
        # using the passed-in reference, breaking state persistence between runs.
        self.hysteresis_state = hysteresis_state if hysteresis_state is not None else {}
        # Set by LogicManager per graph run: lets a run made obsolete undo what
        # it changed in a hems_surplus block (see _HEMS_UNDO).
        self.run_tag: object | None = None
        # Set by LogicManager per graph run: the timer_pulse blocks that are on.
        self.active_pulses: frozenset[str] = frozenset()
        # Set by LogicManager per graph run: the input handles its real events
        # reach, directly or through other blocks (the manager's
        # _fresh_input_handles), as opposed to a Read Object it merely seeds
        # with its cached value. None = unknown (a manual run, or a caller
        # outside the manager): every alarm_ack input then counts as arrived (#1588).
        self.event_input_handles: dict[str, set[str]] | None = None
        # The outputs of the run in progress, for blocks that look upstream (alarm_ack).
        self._run_outputs: dict[str, dict[str, Any]] = {}
        # The hysteresis_state entry of each _ALARM_REPLAY_TYPES block before it ran in this run.
        self._state_before_run: dict[str, dict[str, Any]] = {}
        # Set by LogicManager per graph run: what each countdown block shows
        # (obs.logic.countdown.view, plus the pulses of the run that sends them).
        self.countdowns: dict[str, dict[str, Any]] = {}
        # The blocks this run is no event for, set by the manager for a run a
        # countdown started for itself. An API Client, a Host Check or a
        # Wake-on-LAN among them does not act and shows its last result
        # (api_results); a Change Filter or an Edge Detection reports nothing
        # and keeps what it remembers for the run of the event.
        self.resting: set[str] = set()
        self.api_results: dict[str, dict[str, Any]] = {}
        # Told what a hems_surplus block sends, before the blocks behind it are evaluated.
        self.on_hems_sent: Callable[[str, list[str]], None] | None = None
        self.app_config = app_config or {}
        self.input_capture = input_capture
        # Parsed/filtered calendar results are runtime-only and intentionally
        # separate from hysteresis state, which LogicManager deep-copies for
        # async replay passes.
        self.ical_result_cache = ical_result_cache if ical_result_cache is not None else {}
        self.ical_cache_outputs_owned = ical_cache_outputs_owned
        self.retained_boundary_handles = retained_boundary_handles or {}
        # Shared ``###VAR###`` context (#1301): one instant per run and a
        # datapoint-id → current-value lookup for ``###OBSn###`` slots.
        self.run_time = run_time
        self.datapoint_lookup = datapoint_lookup
        self._variable_snapshot: TimeSnapshot | None = None
        self._variable_issues: dict[str, list[str]] = {}
        self._variable_failed: set[str] = set()

    def _time_snapshot(self) -> TimeSnapshot:
        if self._variable_snapshot is None:
            self._variable_snapshot = make_time_snapshot(self.app_config, self.run_time)
        return self._variable_snapshot

    def _resolve_path_template(
        self,
        node: LogicNode,
        path: str,
        issues: list[str],
        quote: Callable[[str], str] | None = None,
    ) -> ResolvedTemplate:
        """Expand ``###VAR###`` placeholders of an extractor path; problems go to *issues*."""
        resolved = resolve_template(
            path,
            self._time_snapshot(),
            make_obs_resolver(node.data.get("variables"), self.datapoint_lookup),
            quote,
        )
        issues.extend(f"unknown variable ###{name}###" for name in resolved.unknown)
        issues.extend(resolved.errors)
        return resolved

    def _alarm_input_is_level(self, node_id: str, outputs: dict[str, dict[str, Any]] | None = None) -> bool:
        """Whether an alarm_ack's ``alarm`` input carries a known level, not an impulse (#1588).

        It does when every source block upstream is a level source and no edge on
        the way comes from a ``changed`` output: that one rests at ``false``
        between telegrams, like a Trigger between its pulses. With *outputs* (of
        the run in progress), every Read Object upstream must also have a value:
        a comparison of a sensor without a value yet yields a ``false`` that is
        no all-clear.
        """
        node_types = {node.id: node.type for node in self.flow.nodes}
        incoming: dict[str, list[Any]] = {}
        for edge in math_rules.edges_in_use(self.flow):
            incoming.setdefault(edge.target, []).append(edge)
        pending = [edge for edge in self.flow.edges if edge.target == node_id and (edge.targetHandle or "in") == "alarm"]
        seen: set[str] = set()
        sources: set[str] = set()
        while pending:
            edge = pending.pop()
            if edge.sourceHandle == "changed":
                return False
            if edge.source in seen:
                continue
            seen.add(edge.source)
            if edge.source in incoming:
                pending.extend(incoming[edge.source])
            else:
                sources.add(edge.source)
        if not sources or not {node_types.get(source) for source in sources} <= _ALARM_LEVEL_SOURCE_TYPES:
            return False
        return outputs is None or all(
            outputs.get(source, {}).get("value") is not None for source in sources if node_types.get(source) == "datapoint_read"
        )

    def _alarm_pulse_input(self, node_id: str, outputs: dict[str, dict[str, Any]] | None = None, input_handle: str = "alarm") -> tuple[bool, bool]:
        """How impulses feed an alarm_ack's ``alarm`` (or *input_handle*) input (#1588): ``(only, fired)``.

        An impulse is an output of ``_ALARM_PULSE_OUTPUTS`` or a ``changed``
        output. *only*: every path to the input passes one, so the input holds
        no level. *fired*: an impulse true in *outputs* (of the run in progress)
        gets through to the input, so a true there is a new alarm even beside a
        level. It gets through a block whose output is true when the impulse
        makes that output true, or when one of its inputs carries the impulse
        already (an OR beside an object that is true). In a math_rules block the
        parts of its rules count like such blocks. Whether the impulse
        makes an output true is found out by evaluating the blocks of
        ``_ALARM_PURE_TYPES`` once more with every impulse at rest, and those of
        ``_ALARM_REPLAY_TYPES`` on their state before the run (a closed Gate
        holds its value either way); any other block counts as made true when
        what comes in changes. So an AND that
        is closed stops an impulse, and two NOTs or XORs in a row hand it on.
        """
        outputs = outputs or {}
        nodes = {node.id: node for node in self.flow.nodes}
        edge_map = self._build_edge_map()
        alarm_source = edge_map.get(node_id, {}).get(input_handle)
        if alarm_source is None:
            return False, False

        def is_pulse(source: str, handle: str) -> bool:
            return handle == "changed" or (getattr(nodes.get(source), "type", None), handle) in _ALARM_PULSE_OUTPUTS

        only, pending, seen = True, [alarm_source], set()
        while pending:
            source, handle = pending.pop()
            if is_pulse(source, handle) or source in seen:
                continue
            seen.add(source)
            wired = edge_map.get(source) if source in nodes else None
            if wired:
                pending.extend(wired.values())
            else:
                only = False  # a source reached past no impulse: a level

        def feeding(source: str) -> dict[str, tuple[str, str]]:
            """What comes into *source* within this run: nothing for a tick boundary
            such as a Memory, whose output this run's inputs never change."""
            if source not in nodes or nodes[source].type in TICK_BOUNDARY_NODE_TYPES:
                return {}
            return edge_map.get(source, {})

        resting: dict[tuple[str, str, frozenset[_AlarmPulse]], Any] = {}

        def at_rest(
            source: str,
            handle: str,
            kept: frozenset[_AlarmPulse],
            values: dict[tuple[str, str, frozenset[_AlarmPulse]], Any],
        ) -> Any:
            """The value with upstream impulses at rest except the ones held active in *kept*."""
            key = (source, handle, kept)
            if key in values:
                return values[key]
            actual = outputs.get(source, {}).get(handle)
            values[key] = actual  # a loop back to here changes nothing
            wired = feeding(source)
            upstream = {port: at_rest(*origin, kept, values) for port, origin in wired.items()}
            if is_pulse(source, handle):
                value = False if (source, handle) not in kept and self._to_bool(actual) else actual
            elif all(upstream[port] == outputs.get(origin[0], {}).get(origin[1]) for port, origin in wired.items()):
                value = actual  # no impulse changes what comes in
            elif nodes[source].type in _ALARM_PURE_TYPES:
                if nodes[source].type == "math_rules":
                    for port, origin in wired.items():
                        if self._is_idle_hems_trigger(*origin, outputs.get(origin[0], {})):
                            upstream[port] = False
                try:
                    value = self._eval_node(nodes[source], self._resolve_effective_inputs(nodes[source], upstream)).get(handle)
                except ExecutionError:
                    value = None  # at rest the block has no result, e.g. a math_rules block dividing by the impulse
            elif source in self._state_before_run:
                value = self._replay_at_rest(nodes[source], upstream, handle)
            else:
                value = False if self._to_bool(actual) else actual
            values[key] = value
            return value

        handing_on: dict[tuple[str, str, frozenset[_AlarmPulse]], bool] = {}

        def hands_on(source: str, handle: str, kept: frozenset[_AlarmPulse]) -> bool:
            """*source*'s *handle* is true and carries an impulse: the impulse makes
            it true, or it stays true and one of its inputs carries one. A Gate
            passes on only what comes in at its data input, and only while open."""
            if (source, handle) in kept:
                return False  # this pulse is fixed in the comparison, like a level
            key = (source, handle, kept)
            if key not in handing_on:
                handing_on[key] = False  # a loop back to here carries nothing
                wired = feeding(source)
                if source in nodes and nodes[source].type == "gate":
                    enable = wired.get("enable")
                    open_ = self._to_bool(outputs.get(enable[0], {}).get(enable[1]) if enable else None) != bool(
                        nodes[source].data.get("negate_enable")
                    )
                    wired = {port: origin for port, origin in wired.items() if port == "in" and open_}
                handing_on[key] = self._to_bool(outputs.get(source, {}).get(handle)) and (
                    not self._to_bool(at_rest(source, handle, kept, resting)) or passes_on(source, wired, kept)
                )
            return handing_on[key]

        def passes_on(source: str, wired: dict[str, tuple[str, str]], kept: frozenset[_AlarmPulse]) -> bool:
            if source not in nodes or nodes[source].type != "math_rules":
                return any(hands_on(*origin, kept) for origin in wired.values())
            now = {port: outputs.get(origin[0], {}).get(origin[1]) for port, origin in wired.items()}

            def selector_inputs(fixed: frozenset[_AlarmPulse]) -> dict[str, Any]:
                # A failed selector trial needs neither impulse propagation
                # through the graph nor a place in the run's replay cache.
                values: dict[tuple[str, str, frozenset[_AlarmPulse]], Any] = {}
                return {port: at_rest(*origin, fixed, values) for port, origin in wired.items()}

            @cache
            def replay(fixed: frozenset[_AlarmPulse]) -> tuple[dict[str, Any], set[str]]:
                rest = {port: at_rest(*origin, fixed, resting) for port, origin in wired.items()}
                carrying = {port for port, origin in wired.items() if hands_on(*origin, fixed)}
                return rest, carrying

            def pulse_sources(ports: set[str]) -> set[_AlarmPulse]:
                upstream = [wired[port] for port in ports]
                visited: set[_AlarmPulse] = set()
                fired: set[_AlarmPulse] = set()
                while upstream:
                    origin = upstream.pop()
                    if origin in visited:
                        continue
                    visited.add(origin)
                    node, handle = origin
                    if is_pulse(node, handle):
                        if self._to_bool(outputs.get(node, {}).get(handle)):
                            fired.add(origin)
                    else:
                        upstream.extend(feeding(node).values())
                return fired

            return self._rules_pass_on(math_rules.expressions(nodes[source].data), now, replay, selector_inputs, pulse_sources, kept)

        return only, hands_on(*alarm_source, frozenset())

    def _rules_pass_on(
        self,
        expressions: list[str],
        now: dict[str, Any],
        replay: Callable[[frozenset[_AlarmPulse]], tuple[dict[str, Any], set[str]]],
        selector_inputs: Callable[[frozenset[_AlarmPulse]], dict[str, Any]],
        pulse_sources: Callable[[set[str]], set[_AlarmPulse]],
        kept: frozenset[_AlarmPulse],
    ) -> bool:
        """Whether an impulse gets through the rules of a math_rules block.

        *now* and *replay(kept)* give the inputs with the impulse active and at rest;
        the *carrying* ones are true and hand it on. An impulse can also arrive
        as a falling value, which a part such as ``not in2`` turns around. The
        parts of an expression count like blocks: one hands the impulse on when
        it is true and either false at rest or made of a part that hands it on.
        So ``in1 and in2`` stops it while ``in2`` is 0, as a closed AND does.
        """

        def numbers(inputs: dict[str, Any]) -> dict[str, Any]:
            # An idle trigger output of a hems_surplus block is absent and off.
            return {port: self._try_num(False if value is None else value) for port, value in inputs.items()}

        rest, carrying = replay(kept)
        contexts = (numbers(now), numbers(rest))
        carried = set(carrying)
        changed_inputs = {port for port, value in contexts[0].items() if value != contexts[1][port]}
        changed = changed_inputs
        previous_inputs: set[str] = set()

        def referenced_inputs(part: ast.expr) -> set[str]:
            names = {name.id for name in ast.walk(part) if isinstance(name, ast.Name)}
            return (names - {"x"}) | previous_inputs if "x" in names else names

        def values(part: ast.expr) -> list[Any]:
            found = []
            for context in contexts:
                try:
                    found.append(self._safe_eval(ast.unparse(part), context))
                except ExecutionError:
                    found.append(None)  # a part that is not reached, or has no result at rest
            return found

        def selection_with(test: str, fixed: frozenset[_AlarmPulse]) -> bool | None:
            context = numbers(selector_inputs(fixed))
            try:
                for expression in expressions[:index]:
                    context["x"] = self._safe_eval(expression, context)
                return bool(self._safe_eval(test, context))
            except ExecutionError:
                return None

        def monotone_selector_masks(
            test: ast.expr, selected: bool, required: frozenset[_AlarmPulse], fixed: frozenset[_AlarmPulse]
        ) -> set[frozenset[_AlarmPulse]] | None:
            # Combine sufficient groups directly when each input depends on
            # at most one shared pulse. For nonnegative operands, min has the
            # truth value of AND and addition has the truth value of OR.
            parts = list(ast.walk(test))
            if any(not isinstance(part, (ast.Name, ast.Load, ast.BoolOp, ast.And, ast.Or, ast.Call, ast.BinOp, ast.Add)) for part in parts):
                return None
            ports = {part.id for part in parts if isinstance(part, ast.Name)} - {"min"}
            if not ports <= now.keys():
                return None
            baseline = numbers(selector_inputs(required))
            pinned = numbers(selector_inputs(fixed))
            if any(isinstance(part, (ast.BinOp, ast.Call)) for part in parts) and any(
                value is None or not value >= 0 for values in (baseline, pinned) for value in (values[port] for port in ports)
            ):
                return None
            shared = fixed - required
            leaves: dict[str, set[frozenset[_AlarmPulse]]] = {}
            for port in ports:
                origins = pulse_sources({port}) & shared
                if len(origins) > 1:
                    return None
                if bool(baseline[port]) is selected:
                    if bool(pinned[port]) is not selected:
                        return None  # a negative constraint needs general replay
                    leaves[port] = {frozenset()}
                elif bool(pinned[port]) is selected:
                    leaves[port] = {frozenset(origins)}
                else:
                    leaves[port] = set()

            def combine(part: ast.expr) -> set[frozenset[_AlarmPulse]] | None:
                match part:
                    case ast.Name(id=name):
                        return leaves.get(name)
                    case ast.BoolOp(op=op, values=children):
                        conjunction = isinstance(op, ast.And)
                    case ast.Call(func=ast.Name(id="min"), args=[_, _, *_] as children, keywords=[]):
                        conjunction = True
                    case ast.BinOp(left=left, op=ast.Add(), right=right):
                        conjunction = False
                        children = [left, right]
                    case _:
                        return None
                groups = []
                for child in children:
                    group = combine(child)
                    if group is None:
                        return None
                    groups.append(group)
                if conjunction is selected:
                    return {frozenset().union(*choices) for choices in product(*groups)}
                return set().union(*groups)

            return combine(test)

        def selected_branch_passes_on(test: ast.expr, active: ast.expr, selected: bool) -> bool:
            fixed = kept | pulse_sources(referenced_inputs(test) & changed_inputs)
            shared = (fixed - kept) & pulse_sources(referenced_inputs(active) & now.keys())
            required = fixed - shared
            # Try smaller sets of fixed pulses first. Redundant selectors can
            # have several minimal sets, each exposing different branch pulses.
            # Previous rules can fail on a Boolean mask that selects the
            # branch. An additional pulse can make those rules evaluable.
            masks = None if index else monotone_selector_masks(test, selected, required, fixed)
            if masks is None:
                trials = (frozenset(group) for size in range(len(shared) + 1) for group in combinations(shared, size))
            else:
                trials = iter(sorted(masks, key=len))

            selector = ast.unparse(test)
            branch_rules = [*expressions[:index], ast.unparse(active)]
            sufficient: list[frozenset[_AlarmPulse]] = []
            for mask in trials:
                trial = required | mask
                # Leave jointly independent pulses at rest together. Pinning
                # extra pulses can hide a cancellation within the branch.
                if trial == kept or any(prior <= trial for prior in sufficient):
                    continue
                if selection_with(selector, trial) is selected:
                    sufficient.append(trial)
                    if self._rules_pass_on(branch_rules, now, replay, selector_inputs, pulse_sources, trial):
                        return True
            return False

        def part_passes_on(part: ast.expr) -> bool:
            if not any(isinstance(name, ast.Name) and name.id in carried | changed for name in ast.walk(part)):
                return False
            current, at_rest = values(part)
            if not current or not at_rest:
                return bool(current)
            # Arithmetic and numeric calls (e.g. round) can cancel an impulse.
            # Keep min/max as fan-in selectors, like Boolean gates beside a level.
            is_selector = isinstance(part, ast.Call) and isinstance(part.func, ast.Name) and part.func.id in {"min", "max"}
            if current == at_rest and isinstance(part, (ast.BinOp, ast.Call)) and not is_selector:
                return False
            if isinstance(part, ast.Name):
                return part.id in carried
            parts: list[Any] = list(ast.iter_child_nodes(part))
            if isinstance(part, ast.IfExp):
                selected, resting = (bool(value) for value in values(part.test))
                active = part.body if selected else part.orelse
                parts = [active]
                if selected != resting:
                    if current == at_rest:
                        # Selection made no difference. Hold its impulses
                        # fixed while checking the active branch for a pulse
                        # of its own, including through previous rules' x.
                        return selected_branch_passes_on(part.test, active, selected)
                    parts.append(part.test)
            return any(part_passes_on(child) for child in parts if isinstance(child, ast.expr))

        passed = False
        for index, expression in enumerate(expressions):
            rule = ast.parse(expression, mode="eval").body
            passed = part_passes_on(rule)
            results = values(rule)
            carried = carrying | ({"x"} if passed else set())
            changed = (changed - {"x"}) | ({"x"} if results[0] != results[1] else set())
            for context, result in zip(contexts, results, strict=True):
                context["x"] = result
            previous_inputs = referenced_inputs(rule)
        return passed

    def _replay_at_rest(self, node: LogicNode, inputs: dict[str, Any], handle: str) -> Any:
        """*node*'s *handle* on *inputs*, evaluated on a copy of its state before this run."""
        state = self.hysteresis_state
        self.hysteresis_state = copy.deepcopy(self._state_before_run[node.id])
        try:
            return self._eval_node(node, inputs).get(handle)
        finally:
            self.hysteresis_state = state

    def execute(
        self,
        input_overrides: dict[str, dict[str, Any]] | None = None,
        *,
        commit_memory: bool = True,
        capture_incoming_overrides: dict[str, dict[str, Any]] | None = None,
        known_outputs: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Run the graph. Returns output values for every node.

        `known_outputs` lets a caller replay only a subset of the graph: any
        node.id present there is not re-evaluated at all — its provided
        output is used as-is and downstream nodes read it like any other via
        the normal edge map. This is for replaying a specific node/descendant
        island with a fresh hyst snapshot (e.g. to correct a held
        change_filter) without re-invoking nodes outside that island a
        second time — a non-deterministic producer (random_value) or a
        real-world side effect (api_client, host_check, …) elsewhere in the
        graph must not run twice just because the replay re-executes the
        whole topological order.
        """
        self._variable_issues = {}
        self._variable_failed = set()
        input_overrides = input_overrides or {}
        capture_incoming_overrides = capture_incoming_overrides or {}
        known_outputs = known_outputs or {}

        # Build adjacency: edge target_node.handle ← source_node.handle value
        # edge_map[target_node_id][target_handle] = (source_node_id, source_handle)
        edge_map = self._build_edge_map()
        self._state_before_run = {}
        # memory: "out" is last tick's committed value, so its absence is a
        # defined boundary rather than a failed producer. edge_detect: "out"
        # is deliberately withheld on every tick without an edge ("send
        # nothing", not "send the same value again"), so a downstream node
        # must treat it as a normal missing input instead of reporting the
        # producer as broken on every single run.
        retained_boundary_handles = {node.id: {"out"} for node in self.flow.nodes if node.type in ("memory", "edge_detect")}
        # alarm_ack: its event outputs exist only on the run that sent them (#1588).
        for node in self.flow.nodes:
            if node.type == "alarm_ack":
                retained_boundary_handles[node.id] = set(alarm_ack.TRIGGER_HANDLES)
        # Which hems_surplus handles are levels: only an absent level counts as
        # a failed producer (see the unresolved filter below).
        hems_levels = {node.id: hems_surplus.level_output_handles(node.data) for node in self.flow.nodes if node.type == "hems_surplus"}
        hems_ids = set(hems_levels)
        hems_only_on_change = {node.id for node in self.flow.nodes if node.type == "hems_surplus" and hems_surplus.only_on_change(node.data)}
        for node_id, handles in self.retained_boundary_handles.items():
            retained_boundary_handles.setdefault(node_id, set()).update(handles)
        # Only failed-output paths that can influence a Change Filter need to
        # retain absence through synchronous nodes. Elsewhere, the executor's
        # longstanding missing-input/default behavior remains intentional.
        change_filter_ancestors = {node.id for node in self.flow.nodes if node.type == "change_filter"}
        pending_ancestors = list(change_filter_ancestors)
        while pending_ancestors:
            target_id = pending_ancestors.pop()
            for source_id, _source_handle in edge_map.get(target_id, {}).values():
                if source_id not in change_filter_ancestors:
                    change_filter_ancestors.add(source_id)
                    pending_ancestors.append(source_id)

        # Topological sort (Kahn's algorithm). Nodes left behind by the sort
        # are not executable in this single-pass DAG executor, so surface them
        # explicitly instead of silently dropping them from the result.
        topo = self._topo_sort()

        # Evaluate
        outputs: dict[str, dict[str, Any]] = {}
        self._run_outputs = outputs

        for node in topo.order:
            if node.id in known_outputs:
                # Deep copy: this replay's own nodes may still read a
                # known_outputs entry as one of their inputs (e.g. a
                # python_script downstream of the held island consuming a
                # dict/list value from outside it) and — python_script is
                # explicitly allowed to mutate its inputs in place — mutate
                # it. Handing out the caller's own object here would let
                # that mutation corrupt the original pass's outputs entry
                # for the *same* node, which the caller (and any later
                # correction pass reusing that same outputs dict) still
                # relies on being untouched. Snapshotting per output port
                # rather than the whole dict in one deepcopy call means a
                # single non-deepcopyable value on a completely unrelated
                # node — e.g. a permitted python_script legitimately
                # returning a generator — degrades only that one port
                # instead of raising TypeError and aborting this entire
                # replay before the executor's own per-node exception
                # boundary ever runs. Uses _replay_known_output_value, NOT
                # _snapshot_debug_value: a value here may be genuinely
                # CONSUMED by a downstream node inside the replayed island,
                # so a lossy JSON/str fallback (fine for pure debug capture)
                # would silently replace that consumer's valid output with
                # "__error__" instead of merely misrepresenting it in a log.
                outputs[node.id] = {port: _replay_known_output_value(val) for port, val in known_outputs[node.id].items()}
                continue

            # Resolve inputs for this node
            inputs: dict[str, Any] = {}
            missing_inputs: list[tuple[str, str, str]] = []
            for handle, (src_id, src_handle) in edge_map.get(node.id, {}).items():
                src_out = outputs.get(src_id, {})
                has_value, value = self._try_get_output_value(src_out, src_handle)
                if node.type == "datapoint_write" and handle == "value" and src_id in hems_ids and "trigger" not in edge_map.get(node.id, {}):
                    if src_id in hems_only_on_change:
                        # Its last value, even for a trigger output between firings:
                        # the manager writes only what differs from the value last
                        # actually written, so a pulse end a filter dropped is not lost.
                        retained = self.hysteresis_state.get(src_id, {}).get("last_out", {})
                        if not has_value and "__error__" not in src_out and src_handle in retained:
                            has_value, value = True, retained[src_handle]
                    elif src_handle not in src_out.get("_emitted", ()):
                        has_value = False  # "send every cycle": once per cycle, not on every run of the sheet
                if not has_value and node.type == "math_rules" and self._is_idle_hems_trigger(src_id, src_handle, src_out):
                    has_value, value = True, False
                if has_value:
                    inputs[handle] = value
                else:
                    missing_inputs.append((handle, src_id, src_handle))

            incoming_inputs = inputs.copy()
            incoming_inputs.update(capture_incoming_overrides.get(node.id, {}))
            node_overrides = input_overrides.get(node.id, {})
            inputs.update(node_overrides)

            try:
                inputs = self._resolve_effective_inputs(node, inputs, self)
                # A connected port that its producer did not emit is not the
                # same thing as an unconnected/defaulted input. In particular,
                # evaluating a synchronous node with its default here can turn
                # an upstream failure into a plausible synthetic value (for
                # example, failed_script -> NOT becomes True) which a later
                # Change Filter would then commit. Keep the output absent so
                # the missing state propagates through every intermediate hop.
                unresolved = [
                    item
                    for item in missing_inputs
                    if item[0] not in node_overrides
                    and item[2] not in retained_boundary_handles.get(item[1], set())
                    # Absent on purpose: a trigger output between firings (the
                    # manager's pulse provenance handles it like Edge
                    # Detection's) or the handle of a removed consumer. An
                    # absent *level* is a failed producer like any other.
                    and (item[1] not in hems_ids or "__error__" in outputs.get(item[1], {}) or item[2] in hems_levels[item[1]])
                ]
                if node.type == "hysteresis":
                    # An absent value deliberately means "emit retained
                    # state" for Hysteresis, making it a taint boundary just
                    # like Memory. Do not turn that defined fallback into an
                    # error merely because a downstream Change Filter exists.
                    unresolved = [item for item in unresolved if item[0] != "value"]
                if node.type == "edge_detect":
                    # Same reasoning as Hysteresis above, for "in": an absent
                    # input is a *defined* outcome for Edge Detect — it
                    # deliberately neither seeds nor advances its level and
                    # emits no edge, so nothing synthetic can reach a
                    # downstream Change Filter. Without this the node would
                    # become an error block on every run, and its own "reset"
                    # would stop being handled at all. Other handles still
                    # propagate: an unresolved "reset" would be read as
                    # "do not reset", which is a synthesized value.
                    unresolved = [item for item in unresolved if item[0] != "in"]
                if node.type in TICK_BOUNDARY_NODE_TYPES:
                    # A tick boundary (graph_analysis) may run before the blocks
                    # feeding it, and its output never depends on them within
                    # the run (a timer's level is read by the manager afterwards).
                    unresolved = []
                if node.type == "countdown":
                    # Its outputs follow the manager's state, not its inputs: a
                    # failed duration must not swallow the end of a countdown. An
                    # absent idle text means the configured one.
                    unresolved = []
                absorbed = False
                if unresolved and node.type == "gate" and all(item[0] == "in" for item in unresolved):
                    enable = self._to_bool(inputs.get("enable"))
                    if node.data.get("negate_enable"):
                        enable = not enable
                    absorbed = not enable
                elif unresolved and node.type in {"and", "or"}:
                    resolved_values: list[bool] = []
                    count = max(2, min(30, int(node.data.get("input_count", 2))))
                    unresolved_handles = {item[0] for item in unresolved}
                    for index in range(1, count + 1):
                        port = f"in{index}"
                        if port in unresolved_handles:
                            continue
                        value = self._to_bool(inputs.get(port))
                        if node.data.get(f"negate_{port}"):
                            value = not value
                        resolved_values.append(value)
                    absorbed = any(resolved_values) if node.type == "or" else any(not value for value in resolved_values)
                elif node.type == "hems_surplus":
                    # A wired input that delivered nothing is passed as None:
                    # the block treats it as unknown — a missing meter or
                    # interlock value puts it into the safe state — instead of
                    # mistaking it for an unwired (permissive) input.
                    for handle, _src_id, _src_handle in missing_inputs:
                        inputs.setdefault(handle, None)
                    absorbed = True
                elif unresolved and node.type == "binary_stats":
                    # A wired input without a value is defined as FALSE for
                    # Binary Statistics, so every output stays well-defined.
                    absorbed = True
                if unresolved and not absorbed and node.id in change_filter_ancestors and node.type not in {"change_filter", "memory"}:
                    details = ", ".join(f"{handle} <- {src_id}.{src_handle}" for handle, src_id, src_handle in unresolved)
                    raise ExecutionError(f"Missing upstream output: {details}")

                if self.input_capture is not None:
                    self.input_capture[node.id] = {
                        port: {
                            "incoming": _snapshot_debug_value(incoming_inputs.get(port)),
                            "effective": _snapshot_debug_value(inputs.get(port)),
                            "overridden": port in node_overrides,
                        }
                        for port in inputs
                    }

                # Python scripts are the only node type that can arbitrarily
                # mutate their inputs.  Keep upstream outputs (including shared
                # iCalendar cache entries) immutable across replay passes.
                # Per-value (not a single dict-wide deepcopy): an upstream
                # non-deepcopyable value (e.g. another permitted
                # python_script's own generator/complex-object result)
                # would otherwise make the WHOLE deepcopy raise, turning
                # this node into "__error__" even though only one of its
                # inputs is actually a problem — _replay_known_output_value
                # isolates each input independently, falling back to the
                # original reference only for that one value.
                if node.type == "python_script":
                    inputs = {port: _replay_known_output_value(val) for port, val in inputs.items()}
                if node.type in _ALARM_REPLAY_TYPES:
                    self._state_before_run[node.id] = copy.deepcopy({key: value for key, value in self.hysteresis_state.items() if key == node.id})
                result = self._eval_node(node, inputs)
                if node.id in self.resting:
                    result = self._at_rest(node, result)
                if node.type == "hems_surplus" and self.on_hems_sent is not None:
                    self.on_hems_sent(node.id, result["_emitted"])
                if node.type == "datapoint_write" and _skips_unchanged(edge_map.get(node.id, {}), hems_only_on_change):
                    # A Write Object fed straight from a hems_surplus block with
                    # "output only on change" (and no trigger of its own) gets the
                    # level on every run; the manager writes it only when it
                    # differs from the value it last actually wrote. So an
                    # unchanged level is not repeated, and a change a filter of
                    # the Write Object dropped is still written later.
                    result["_skip_unchanged"] = True
            except Exception as exc:
                logger.exception("Node %s (%s) error", node.id, node.type)
                result = {"__error__": str(exc)}

            outputs[node.id] = result

        if topo.skipped_node_ids:
            ordered_cyclic = [n.id for n in self.flow.nodes if n.id in topo.cyclic_node_ids]
            ordered_blocked = [n.id for n in self.flow.nodes if n.id in topo.blocked_node_ids]
            logger.warning(
                "Logic graph contains cycle(s); cyclic nodes=%s, blocked nodes=%s",
                ordered_cyclic,
                ordered_blocked,
            )
            cycle_summary = ", ".join(ordered_cyclic[:5])
            if len(ordered_cyclic) > 5:
                cycle_summary = f"{cycle_summary}, ..."
            for node in self.flow.nodes:
                if node.id in topo.cyclic_node_ids:
                    outputs[node.id] = {
                        "__error__": f"Graph cycle detected; node was not executed. Cycle nodes: {cycle_summary}",
                        "__diagnostic__": "graph_cycle",
                        "__cycle_nodes__": ordered_cyclic,
                    }
                elif node.id in topo.blocked_node_ids:
                    outputs[node.id] = {
                        "__error__": f"Graph cycle detected upstream; node was not executed. Cycle nodes: {cycle_summary}",
                        "__diagnostic__": "graph_cycle_blocked",
                        "__cycle_nodes__": ordered_cyclic,
                    }

        if commit_memory:
            self._commit_memory_inputs(outputs, input_overrides, edge_map)
        return outputs

    def _at_rest(self, node: LogicNode, result: dict[str, Any]) -> dict[str, Any]:
        """*result* of a block that must not act in this run, though its trigger may be high."""
        if node.type not in ("api_client", "host_check", "wake_on_lan") or not self._to_bool(result["_trigger"]):
            return result
        shown: dict[str, Any] = {}
        if node.type == "api_client":
            shown = {port: _replay_known_output_value(value) for port, value in self.api_results.get(node.id, {}).items()}
        elif node.type == "host_check":
            state = self.hysteresis_state.get(node.id) or {}
            shown = {"reachable": state.get("hc_last_reachable", False), "latency_ms": state.get("hc_last_latency_ms")}
        return {**result, **shown, "_trigger": False}

    def _is_idle_hems_trigger(self, source_id: str, handle: str, source_out: dict[str, Any]) -> bool:
        """An absent trigger output of a hems_surplus block: it is sent only when it fires and is off in between."""
        source = next((node for node in self.flow.nodes if node.id == source_id and node.type == "hems_surplus"), None)
        return (
            source is not None
            and handle not in source_out
            and "__error__" not in source_out
            and handle in hems_surplus.trigger_output_handles(source.data)
        )

    @staticmethod
    def _resolve_effective_inputs(node: LogicNode, inputs: dict[str, Any], executor: GraphExecutor | None = None) -> dict[str, Any]:
        """Include configured input fallbacks in the values used and captured.

        With an *executor*, ``###VAR###`` placeholders in static texts are expanded
        (#1301); connected values are data and never expanded.
        """
        effective = inputs.copy()
        data = node.data

        if node.type == "compare" and "in2" not in effective:
            operand = data.get("operand")
            if not (isinstance(operand, str) and operand.strip() == ""):
                effective["in2"] = operand
        elif node.type == "string_concat":
            count = max(2, min(20, int(data.get("count", 2))))
            for index in range(1, count + 1):
                port = f"in_{index}"
                if effective.get(port) is None:
                    static = data.get(f"text_{index}")
                    if executor is not None and isinstance(static, str) and static:
                        issues = executor._variable_issues.setdefault(node.id, [])
                        resolved = executor._resolve_path_template(node, static, issues)
                        if not resolved.ok:
                            executor._variable_failed.add(node.id)
                        static = resolved.text
                    effective[port] = static if static is not None else ""

        return effective

    # ── Topological Sort ──────────────────────────────────────────────────

    def _topo_sort(self):
        return analyze_topology(self.flow)

    def _build_edge_map(self) -> dict[str, dict[str, tuple[str, str]]]:
        edge_map: dict[str, dict[str, tuple[str, str]]] = {}
        for edge in math_rules.edges_in_use(self.flow):
            src_handle = edge.sourceHandle or "out"
            tgt_handle = edge.targetHandle or "in"
            edge_map.setdefault(edge.target, {})[tgt_handle] = (edge.source, src_handle)
        return edge_map

    def commit_memory_inputs(
        self,
        outputs: dict[str, dict[str, Any]],
        input_overrides: dict[str, dict[str, Any]] | None = None,
        blocked_inputs: set[tuple[str, str]] | None = None,
    ) -> set[str]:
        """Commit the Memory inputs of this pass; returns the ids of the Memory nodes it stored."""
        return self._commit_memory_inputs(outputs, input_overrides or {}, self._build_edge_map(), blocked_inputs)

    def _commit_memory_inputs(
        self,
        outputs: dict[str, dict[str, Any]],
        input_overrides: dict[str, dict[str, Any]],
        edge_map: dict[str, dict[str, tuple[str, str]]],
        blocked_inputs: set[tuple[str, str]] | None = None,
    ) -> set[str]:
        blocked_inputs = blocked_inputs or set()
        committed: set[str] = set()
        for node in self.flow.nodes:
            if node.type != "memory":
                continue
            node_overrides = input_overrides.get(node.id, {})
            has_reset, reset_value = (
                (False, None) if (node.id, "reset") in blocked_inputs else self._memory_input_value(node, "reset", outputs, node_overrides, edge_map)
            )
            if has_reset and self._to_bool(reset_value):
                self._set_memory_value(node, self._memory_initial_value(node))
                committed.add(node.id)
                continue
            has_input, input_value = (
                (False, None) if (node.id, "in") in blocked_inputs else self._memory_input_value(node, "in", outputs, node_overrides, edge_map)
            )
            if has_input:
                self._set_memory_value(node, self._coerce_typed_value(node, input_value))
                committed.add(node.id)
                continue
        return committed

    def _memory_input_value(
        self,
        node: LogicNode,
        handle: str,
        outputs: dict[str, dict[str, Any]],
        node_overrides: dict[str, Any],
        edge_map: dict[str, dict[str, tuple[str, str]]],
    ) -> tuple[bool, Any]:
        if handle in node_overrides:
            return True, node_overrides[handle]
        src = edge_map.get(node.id, {}).get(handle)
        if src is None:
            return False, None
        src_id, src_handle = src
        src_outputs = outputs.get(src_id)
        if not isinstance(src_outputs, dict) or "__diagnostic__" in src_outputs:
            return False, None
        return self._try_get_output_value(src_outputs, src_handle)

    # ── Type coercion helpers ─────────────────────────────────────────────

    @staticmethod
    def _get_output_value(outputs: dict[str, Any], handle: str) -> Any:
        """Read an output handle with compatibility for older result/out flows."""
        if handle in outputs:
            return outputs.get(handle)
        if handle == "result" and "out" in outputs:
            return outputs.get("out")
        if handle == "out" and "result" in outputs:
            return outputs.get("result")
        return None

    @classmethod
    def _try_get_output_value(cls, outputs: dict[str, Any], handle: str) -> tuple[bool, Any]:
        if handle in outputs:
            return True, outputs.get(handle)
        if handle == "result" and "out" in outputs:
            return True, outputs.get("out")
        if handle == "out" and "result" in outputs:
            return True, outputs.get("result")
        return False, None

    @staticmethod
    def _finite_meter_reading(v: Any) -> float | None:
        """Return *v* as a finite float meter reading, or None if it is not one.

        Numbers, numeric strings and bool (1/0, as ``_to_num``) qualify; None,
        empty or other text, NaN and infinities do not.
        """
        if not isinstance(v, (int, float, str)):
            return None
        try:
            f = float(v)
        except (ValueError, OverflowError):
            return None
        return f if math.isfinite(f) else None

    @staticmethod
    def _consumption_delta(state: dict[str, Any], fval: float) -> float:
        """Advance the consumption counter's baseline to *fval*; return the consumption.

        A reading below the baseline is held in ``pending_low`` instead of
        replacing the baseline: one low sample may be a glitch. Only a rise
        within the low sequence confirms a meter reset, and then only that rise
        counts; consumption before the first observed low reading is unknown
        and is not inferred. A rise that lands within ``_METER_RECOVERY_BAND``
        below the baseline is the meter recovering from the glitch, not a
        reset: it adds nothing and the baseline stays, since a meter cannot
        legitimately read below a value it already showed.
        """
        prev = state["last_value"]
        pending = state.get("pending_low")
        if prev is None:
            state["last_value"] = fval
            state["pending_low"] = None
            return 0.0
        if fval >= prev:
            state["last_value"] = fval
            state["pending_low"] = None
            return fval - prev
        if pending is not None and fval > pending:
            state["pending_low"] = None
            if fval >= prev - abs(prev) * _METER_RECOVERY_BAND:
                return 0.0
            state["last_value"] = fval
            return fval - pending
        state["pending_low"] = fval  # first low reading, or a still lower one
        return 0.0

    @staticmethod
    def _to_num(v: Any, default: float = 0.0) -> float:
        """Coerce any value to float. bool→1/0, str→float, None→default."""
        if v is None:
            return default
        if isinstance(v, bool):
            return 1.0 if v else 0.0
        try:
            return float(v)
        except (TypeError, ValueError, OverflowError):
            # OverflowError: an imported JSON integer can exceed what a float
            # can hold (10**400), and float() raises rather than returning inf.
            # Without it the exception escapes this coercion and fails the whole
            # node, instead of degrading to the default like every other
            # unusable value.
            return default

    @staticmethod
    def _try_num(v: Any) -> float | None:
        """Return a float only when the original value is numeric-like."""
        if isinstance(v, bool):
            return 1.0 if v else 0.0
        try:
            return float(v)
        except (TypeError, ValueError, OverflowError):
            # Same reason as _to_num: an int beyond float range raises here.
            # Callers that need such a value exactly use _try_int/_try_decimal.
            return None

    @staticmethod
    def _try_bool_literal(v: Any) -> bool | None:
        if isinstance(v, bool):
            return v
        if isinstance(v, str):
            try:
                s = v.strip().lower()
            except Exception:  # noqa: BLE001 - string subclasses may fail normalization arbitrarily
                return None
            if s in {"true", "1", "yes", "on"}:
                return True
            if s in {"false", "0", "no", "off"}:
                return False
            try:
                numeric = Decimal(s)
            except Exception:  # noqa: BLE001 - normalized string subclasses may fail Decimal conversion arbitrarily
                return None
            v = numeric
        # Numeric 0/1 are recognized too, so equality stays transitive across
        # adapter representations: 1 == "1" == "true" must all agree.
        if isinstance(v, Decimal):
            try:
                if not bool(v.is_finite()):
                    return None
                equals_zero = v == 0
                equals_one = v == 1
            except Exception:  # noqa: BLE001 - Decimal subclasses may fail classification or equality arbitrarily
                return None
            if type(equals_zero) is not bool or type(equals_one) is not bool:
                return None
            if equals_zero:
                return False
            if equals_one:
                return True
            return None
        if isinstance(v, (int, float)):
            try:
                equals_zero = v == 0
                equals_one = v == 1
            except Exception:  # noqa: BLE001 - numeric subclasses may implement hostile equality
                return None
            if type(equals_zero) is not bool or type(equals_one) is not bool:
                return None
            if equals_zero:
                return False
            if equals_one:
                return True
        return None

    @staticmethod
    def _try_exact_int(v: Any) -> int | None:
        """Return an int only when it can be represented without a float round-trip."""
        if isinstance(v, bool):
            return None
        if isinstance(v, int):
            try:
                return int(v)
            except Exception:  # noqa: BLE001 - user-provided int subclasses may fail conversion arbitrarily
                return None
        if isinstance(v, float):
            # A float that already holds a whole number carries no more
            # precision than its int() conversion — unlike converting the
            # *other* operand (an arbitrary-precision int) through float(),
            # which is exactly the precision loss this method exists to avoid.
            try:
                return int(v) if v.is_integer() else None
            except Exception:  # noqa: BLE001 - user-provided float subclasses may fail conversion arbitrarily
                return None
        if isinstance(v, str):
            try:
                s = v.strip()
            except Exception:  # noqa: BLE001 - string subclasses may fail normalization arbitrarily
                return None
            try:
                return int(s)
            except ValueError:
                pass
            # Decimal-form ("9007199254740993.0") or scientific-notation
            # strings aren't accepted by int() directly but may still be an
            # exact whole number — Decimal parses the literal digits without
            # any binary-float rounding, unlike float().
            try:
                dec = Decimal(s)
                if dec != dec.to_integral_value():
                    return None
                # A compact literal like "1e10000000000" parses instantly
                # (Decimal stores it as a coefficient+exponent pair, not the
                # expanded digit string) but int() on it would materialize
                # an actual multi-gigabyte integer — unlike plain digit
                # strings, which int(s) above already rejects past Python's
                # own conversion-length guard, this scientific-notation path
                # never touches that guard until it's too late. adjusted()
                # gives the result's digit count via the stored exponent,
                # without expanding it, so the bound check itself stays cheap.
                if dec != 0 and dec.adjusted() >= sys.get_int_max_str_digits():
                    return None
                return int(dec)
            except (InvalidOperation, OverflowError):
                # OverflowError: int() rejects a finite-looking but infinite
                # Decimal ("Infinity"/"-Infinity" are valid Decimal literals
                # and compare equal to their own to_integral_value(), so they
                # reach int() rather than being caught by the check above).
                return None
        return None

    @staticmethod
    def _try_decimal(v: Any) -> Decimal | None:
        """Return an exact Decimal only when the value is numeric-like.

        Unlike `_try_num`'s float() conversion, this preserves full
        precision for high-precision decimal strings (e.g. an adapter
        supplying "0.123456789012345678901") — float() would silently round
        both that value and a distinct neighbour like
        "0.123456789012345678902" to the same nearest binary value, making
        two genuinely different readings compare as equal.
        """
        if isinstance(v, bool):
            return Decimal(1) if v else Decimal(0)
        if isinstance(v, Decimal):
            dec = v
        elif isinstance(v, int):
            try:
                dec = Decimal(v)
            except Exception:  # noqa: BLE001 - integer subclasses may fail exact Decimal conversion arbitrarily
                return None
        elif isinstance(v, float):
            # A plain float always produces a valid Decimal literal, but a
            # float subclass may override __str__ with arbitrary behavior.
            # Let comparison fall back to exception-safe equality when that
            # conversion is unavailable.
            try:
                dec = Decimal(str(v))
            except Exception:  # noqa: BLE001 - user-provided float subclasses may fail conversion arbitrarily
                return None
        elif isinstance(v, str):
            try:
                dec = Decimal(v.strip())
            except Exception:  # noqa: BLE001 - string subclasses may fail normalization or Decimal conversion arbitrarily
                return None
        else:
            return None
        try:
            return dec if bool(dec.is_finite()) else None
        except Exception:  # noqa: BLE001 - Decimal subclasses may fail classification or truth conversion arbitrarily
            return None

    @classmethod
    def _compare_values(
        cls, left: Any, right: Any, *, right_is_recovered_str: bool = False, right_is_opaque_recovered_str: bool = False
    ) -> tuple[bool, bool]:
        """Return (are_equal, via_normalizing_path).

        via_normalizing_path is True when equality was decided by a
        normalizing equivalence — boolean/int/decimal aliasing, or
        structural dict/list `==` — and False when it fell through to one of
        the str()-recovery paths below. Those paths can equate a live value
        with a persisted, JSON-lossy string left over from `default=str`
        (e.g. a datetime.time vs. "10:30:00"), so a caller that wants to
        keep emitting one side's own representation on an "equal" result
        needs to know whether doing so is safe.

        `right_is_recovered_str` must be set only when `right` (always the
        previously-held/persisted side at the change_filter call site, per
        that node's own state layout) is known to have come from a DB
        restore rather than a live value received this session — otherwise
        a source that legitimately emits the literal string "10:30:00" and
        later emits datetime.time(10, 30) would have its genuine type
        transition swallowed by the recovery path below.

        `right_is_opaque_recovered_str` is the analogous flag for a value
        _persist_default had to fall back to str() for because it recognized
        no more specific type (e.g. a python_script's complex-number/custom-
        object result) — LogicManager._load_graphs sets it from that state's
        own "opaque_str" persistence tag. Unlike `right_is_recovered_str`
        (deliberately restricted to date/time `left` types, since a LEGACY
        pre-tag row could have flattened literally anything, including a
        list/dict that might coincidentally str()-match), this tag is
        unambiguous by construction: every JSON-native and specifically-
        recognized type (list/dict/tuple/set/frozenset/bytes/date/time/
        datetime) is tagged on its own, so an "opaque_str"-tagged value can
        never have originally been one of those — a broader match here
        carries none of that collision risk.
        """
        # IEEE NaN deliberately compares unequal to every value, including
        # itself.  For change detection, however, two repeated invalid sensor
        # readings are the same retained reading and must not emit a fresh
        # pulse on every graph execution.
        if _is_nan(left) and _is_nan(right):
            return True, True
        if _is_nan(left) or _is_nan(right):
            return False, True
        if isinstance(left, _datetime) and isinstance(right, _datetime):
            try:
                left_aware = left.tzinfo is not None and left.utcoffset() is not None
                right_aware = right.tzinfo is not None and right.utcoffset() is not None
                left_fold = left.fold
                right_fold = right.fold
            except Exception:  # noqa: BLE001 - arbitrary tzinfo implementations may fail awareness probing
                try:
                    return bool(left == right), True
                except Exception:  # noqa: BLE001 - the same tzinfo may also fail datetime equality
                    return False, True
            if left_aware and right_aware:
                try:
                    return bool(left.astimezone(_UTC) == right.astimezone(_UTC)), True
                except Exception:  # noqa: BLE001 - arbitrary tzinfo normalization may fail
                    try:
                        return bool(left == right), True
                    except Exception:  # noqa: BLE001 - arbitrary tzinfo implementations may fail equality
                        return False, True
            if not left_aware and not right_aware and left_fold != right_fold:
                return False, True
        if isinstance(left, _time) and isinstance(right, _time):
            try:
                left_fold = left.fold
                right_fold = right.fold
            except Exception:  # noqa: BLE001 - arbitrary time subclasses may fail fold classification
                try:
                    return bool(left == right), True
                except Exception:  # noqa: BLE001 - the same time subclass may also fail equality
                    return False, True
            try:
                if isinstance(left.tzinfo, _ZoneInfo) and isinstance(right.tzinfo, _ZoneInfo):
                    same_tz = left.tzinfo.key == right.tzinfo.key
                else:
                    same_tz = bool(left.tzinfo == right.tzinfo)
            except Exception:  # noqa: BLE001 - arbitrary tzinfo equality may raise or be ambiguous
                same_tz = False
            if left_fold != right_fold or not same_tz:
                return False, True
        bool_left, bool_right = cls._try_bool_literal(left), cls._try_bool_literal(right)
        if bool_left is not None and bool_right is not None:
            return bool_left == bool_right, True
        # Compare integral values exactly first — round-tripping through
        # float() loses precision beyond 2**53 (e.g. 64-bit counters/IDs).
        int_left, int_right = cls._try_exact_int(left), cls._try_exact_int(right)
        if int_left is not None and int_right is not None:
            return int_left == int_right, True
        dec_left, dec_right = cls._try_decimal(left), cls._try_decimal(right)
        if dec_left is not None and dec_right is not None:
            try:
                return bool(dec_left == dec_right), True
            except Exception:  # noqa: BLE001 - Decimal subclasses may implement unsafe equality
                dec_left = dec_right = None
        container_types = (dict, list, tuple, set, frozenset, _OpaqueRecoveredSet, _OpaqueRecoveredDict)
        if isinstance(left, container_types) and isinstance(right, container_types):
            if right_is_opaque_recovered_str:
                # An opaque_str tag can be nested arbitrarily deep inside a
                # persisted container (e.g. a python_script's [3 + 4j]
                # baseline persists as a list holding one opaque-tagged
                # item, decoded to ['(3+4j)']) — plain structural equality
                # would never match the live [3+4j] against that lossy
                # stand-in. _opaque_aware_container_equal applies the same
                # unambiguous str()-fallback recursively at every leaf,
                # exactly like the scalar case below does for a top-level
                # opaque value.
                # Restored v2 state carries a marker subclass on each exact
                # opaque leaf. Older in-memory/tests may only have the
                # historical container-wide flag, so retain its broad
                # behavior only when no precise leaf marker is available.
                precise = cls._contains_opaque_recovered_leaf(right)
                return cls._opaque_aware_container_equal(left, right, allow_unmarked=not precise), False
            return cls._nan_aware_equal(left, right), True
        # A persisted datetime.date/time/datetime (e.g. a KNX DPT10/11 value)
        # survives a restart only as its str() form (`default=str` in
        # _persist_node_state) — recognize *that specific* recovery, and
        # only when `right` is actually flagged as such a restored value. A
        # blanket str(left) == str(right) fallback would also equate a
        # list/dict with a string that happens to match its repr (e.g.
        # [1, 2] and "[1, 2]"), which are genuinely different values/types,
        # not a persistence artifact, so it must not be treated as
        # "unchanged".
        if right_is_recovered_str and isinstance(right, str) and isinstance(left, (_date, _time)):
            try:
                return str(left) == right, False
            except Exception:  # noqa: BLE001 - date/time subclasses may fail legacy string recovery arbitrarily
                right_is_recovered_str = False
        # See the docstring above: an "opaque_str" tag unambiguously means
        # `right` is a lossy str() of some type _persist_default didn't
        # otherwise recognize, so any `left` type may safely be compared via
        # str() here — except dict/list, excluded defensively for the same
        # coincidental-repr reason as above, even though a dict/list could
        # never actually be the type this tag was generated from.
        if right_is_opaque_recovered_str and isinstance(right, str) and not isinstance(left, container_types):
            return _opaque_recovered_matches(left, right), False
        try:
            return bool(left == right), True
        except Exception:  # noqa: BLE001 - arbitrary runtime values may define failing/non-scalar equality
            return False, True

    @classmethod
    def _contains_opaque_recovered_leaf(cls, value: Any) -> bool:
        pending = [value]
        seen: set[int] = set()
        while pending:
            current = pending.pop()
            if isinstance(current, _OpaqueRecoveredStr):
                return True
            if isinstance(current, (dict, list, tuple, set, frozenset, _OpaqueRecoveredSet, _OpaqueRecoveredDict)):
                if id(current) in seen:
                    continue
                seen.add(id(current))
            if isinstance(current, dict):
                for key, item in current.items():
                    pending.extend((key, item))
            elif isinstance(current, (list, tuple, set, frozenset)):
                pending.extend(current)
            elif isinstance(current, _OpaqueRecoveredSet):
                pending.extend(current.items)
            elif isinstance(current, _OpaqueRecoveredDict):
                for key, item in current.items:
                    pending.extend((key, item))
        return False

    @classmethod
    def _nan_aware_equal(cls, left: Any, right: Any, seen: set[tuple[int, int]] | None = None) -> bool:
        """Structural equality for leaves with non-standard equality.

        Besides treating matching NaNs as one retained reading, compare aware
        datetimes by UTC instant. Container ``==`` cannot be used before these
        leaf checks: signaling Decimal NaNs may raise from it, and datetimes
        using the same ZoneInfo can compare opposite DST folds as equal.
        """
        if _is_nan(left) and _is_nan(right):
            return True
        if _is_nan(left) or _is_nan(right):
            return False
        if isinstance(left, _datetime) and isinstance(right, _datetime):
            try:
                left_aware = left.tzinfo is not None and left.utcoffset() is not None
                right_aware = right.tzinfo is not None and right.utcoffset() is not None
                left_fold = left.fold
                right_fold = right.fold
            except Exception:  # noqa: BLE001 - arbitrary tzinfo implementations may fail awareness probing
                try:
                    return bool(left == right)
                except Exception:  # noqa: BLE001 - the same tzinfo may also fail datetime equality
                    return False
            if left_aware and right_aware:
                try:
                    return bool(left.astimezone(_UTC) == right.astimezone(_UTC))
                except Exception:  # noqa: BLE001 - arbitrary tzinfo normalization may fail
                    try:
                        return bool(left == right)
                    except Exception:  # noqa: BLE001 - arbitrary tzinfo implementations may fail equality
                        return False
            if not left_aware and not right_aware and left_fold != right_fold:
                return False
        if isinstance(left, _time) and isinstance(right, _time):
            try:
                left_fold = left.fold
                right_fold = right.fold
            except Exception:  # noqa: BLE001 - arbitrary time subclasses may fail fold classification
                try:
                    return bool(left == right)
                except Exception:  # noqa: BLE001 - the same time subclass may also fail equality
                    return False
            try:
                if isinstance(left.tzinfo, _ZoneInfo) and isinstance(right.tzinfo, _ZoneInfo):
                    same_tz = left.tzinfo.key == right.tzinfo.key
                else:
                    same_tz = bool(left.tzinfo == right.tzinfo)
            except Exception:  # noqa: BLE001 - arbitrary tzinfo equality may raise or be ambiguous
                same_tz = False
            if left_fold != right_fold or not same_tz:
                return False
        container_types = (dict, list, tuple, set, frozenset)
        if isinstance(left, container_types) and isinstance(right, container_types):
            seen = set() if seen is None else seen
            pair = (id(left), id(right))
            if pair in seen:
                return True
            seen.add(pair)
        # Keep ordinary JSON/container comparisons linear. Recursive
        # matching is only needed when a leaf has deliberately unusual
        # equality (NaN or an aware datetime whose DST fold Python's
        # same-tzinfo comparison can hide).
        if (
            isinstance(left, container_types)
            and isinstance(right, container_types)
            and not cls._contains_nonstandard_equality_leaf(left)
            and not cls._contains_nonstandard_equality_leaf(right)
        ):
            try:
                return bool(left == right)
            except RecursionError:
                return cls._plain_container_equal_iterative(left, right)
            except Exception:  # noqa: BLE001 - arbitrary runtime values may define failing equality
                return False
        if isinstance(left, dict) and isinstance(right, dict):
            return cls._nonstandard_container_equal_iterative(left, right)
        if isinstance(left, (list, tuple)) and isinstance(right, type(left)):
            try:
                return len(left) == len(right) and all(cls._nan_aware_equal(le, re, seen) for le, re in zip(left, right))
            except RecursionError:
                return cls._nonstandard_container_equal_iterative(left, right)
        if isinstance(left, (set, frozenset)) and isinstance(right, type(left)):
            if len(left) != len(right):
                return False
            remaining = list(right)
            for left_item in left:
                match = None
                matched_seen = None
                for index, right_item in enumerate(remaining):
                    candidate_seen = set(seen)
                    if cls._nan_aware_equal(left_item, right_item, candidate_seen):
                        match = index
                        matched_seen = candidate_seen
                        break
                if match is None:
                    return False
                if matched_seen is not None:
                    seen.update(matched_seen)
                remaining.pop(match)
            return True
        try:
            return bool(left == right)
        except Exception:  # noqa: BLE001 - arbitrary runtime values may define failing equality
            return False

    @classmethod
    def _contains_nonstandard_equality_leaf(cls, value: Any, seen: set[int] | None = None) -> bool:
        visited = set() if seen is None else seen
        pending = [value]
        while pending:
            current = pending.pop()
            if _is_nan(current):
                return True
            if isinstance(current, _datetime):
                try:
                    if (current.tzinfo is not None and current.utcoffset() is not None) or bool(current.fold):
                        return True
                except Exception:  # noqa: BLE001 - force arbitrary failing tzinfo through the guarded recursive path
                    return True
                continue
            if isinstance(current, _time):
                try:
                    if current.tzinfo is not None or bool(current.fold):
                        return True
                except Exception:  # noqa: BLE001 - force arbitrary failing time subclasses through guarded comparison
                    return True
                continue
            if isinstance(current, (dict, list, tuple, set, frozenset)):
                if id(current) in visited:
                    continue
                visited.add(id(current))
                if isinstance(current, dict):
                    try:
                        for key, item in current.items():
                            pending.extend((key, item))
                    except Exception:  # noqa: BLE001 - custom mappings may fail traversal arbitrarily
                        return True
                else:
                    try:
                        pending.extend(current)
                    except Exception:  # noqa: BLE001 - custom containers may fail traversal arbitrarily
                        return True
        return False

    @classmethod
    def _plain_container_equal_iterative(cls, left: Any, right: Any) -> bool:
        """Compare deeply nested ordinary containers without Python recursion."""
        pending = [(left, right)]
        seen: set[tuple[int, int]] = set()
        while pending:
            current_left, current_right = pending.pop()
            if type(current_left) is not type(current_right):
                return False
            if isinstance(current_left, (list, tuple)):
                if len(current_left) != len(current_right):
                    return False
                pair = (id(current_left), id(current_right))
                if pair in seen:
                    continue
                seen.add(pair)
                pending.extend(zip(current_left, current_right))
                continue
            if isinstance(current_left, dict):
                if len(current_left) != len(current_right):
                    return False
                pair = (id(current_left), id(current_right))
                if pair in seen:
                    continue
                seen.add(pair)
                try:
                    for key, item in current_left.items():
                        if key not in current_right:
                            return False
                        pending.append((item, current_right[key]))
                except Exception:  # noqa: BLE001 - arbitrary mapping keys may define unsafe equality
                    return False
                continue
            if isinstance(current_left, (set, frozenset)):
                try:
                    if not bool(current_left == current_right):
                        return False
                except Exception:  # noqa: BLE001 - arbitrary set members may define unsafe equality
                    return False
                continue
            try:
                if not bool(current_left == current_right):
                    return False
            except Exception:  # noqa: BLE001 - arbitrary leaves may define unsafe equality
                return False
        return True

    @classmethod
    def _nonstandard_container_equal_iterative(
        cls,
        left: Any,
        right: Any,
        seen_pairs: set[tuple[int, int]] | None = None,
    ) -> bool:
        """Compare deeply nested containers while preserving NaN semantics."""
        states: list[tuple[list[tuple[str, Any, Any]], set[tuple[int, int]]]] = [
            ([("pair", left, right)], set() if seen_pairs is None else set(seen_pairs))
        ]
        while states:
            work, seen = states.pop()
            while work:
                kind, current_left, current_right = work.pop()
                if kind == "dict":
                    left_items = current_left
                    right_items = current_right
                    if not left_items:
                        continue
                    left_key, left_value = left_items[0]
                    candidates = [
                        index
                        for index, (right_key, _right_value) in enumerate(right_items)
                        if cls._nonstandard_container_equal_iterative(left_key, right_key, seen)
                    ]
                    if not candidates:
                        break
                    if len(candidates) == 1:
                        index = candidates[0]
                        work.append(("dict", left_items[1:], right_items[:index] + right_items[index + 1 :]))
                        work.append(("pair", left_value, right_items[index][1]))
                        continue
                    if not cls._ambiguous_dictionary_entries_equal(left_items, right_items, seen):
                        break
                    continue
                if kind == "set":
                    left_items = current_left
                    right_items = current_right
                    if not left_items:
                        continue
                    left_item = left_items[0]
                    candidates = [
                        index for index, right_item in enumerate(right_items) if cls._nonstandard_container_equal_iterative(left_item, right_item)
                    ]
                    if not candidates:
                        break
                    if len(candidates) == 1:
                        index = candidates[0]
                        work.append(("set", left_items[1:], right_items[:index] + right_items[index + 1 :]))
                        continue
                    adjacency = [
                        [index for index, right_item in enumerate(right_items) if cls._nonstandard_container_equal_iterative(item, right_item)]
                        for item in left_items
                    ]
                    if not cls._has_perfect_bipartite_matching(adjacency):
                        break
                    continue

                if _is_nan(current_left) or _is_nan(current_right):
                    if not (_is_nan(current_left) and _is_nan(current_right)):
                        break
                    continue
                left_is_container = isinstance(current_left, (list, tuple, dict, set, frozenset))
                right_is_container = isinstance(current_right, (list, tuple, dict, set, frozenset))
                # Container kinds are structural and must match exactly, but
                # scalar leaves retain ordinary Python equality semantics.
                # In particular, 1 == 1.0 at shallow nesting and must remain
                # equal when recursion depth selects this iterative fallback.
                if (left_is_container or right_is_container) and type(current_left) is not type(current_right):
                    break
                if left_is_container:
                    pair = (id(current_left), id(current_right))
                    if pair in seen:
                        continue
                    seen.add(pair)
                if isinstance(current_left, (list, tuple)):
                    if len(current_left) != len(current_right):
                        break
                    work.extend(("pair", left_item, right_item) for left_item, right_item in zip(current_left, current_right))
                    continue
                if isinstance(current_left, dict):
                    try:
                        if len(current_left) != len(current_right):
                            break
                        left_items = list(current_left.items())
                        right_items = list(current_right.items())
                    except Exception:  # noqa: BLE001 - custom mappings may fail sizing or traversal arbitrarily
                        break
                    work.append(("dict", left_items, right_items))
                    continue
                if isinstance(current_left, (set, frozenset)):
                    if len(current_left) != len(current_right):
                        break
                    work.append(("set", list(current_left), list(current_right)))
                    continue
                if not cls._nan_aware_equal(current_left, current_right):
                    break
            else:
                return True
        return False

    @classmethod
    def _ambiguous_dictionary_entries_equal(
        cls,
        left_items: list[tuple[Any, Any]],
        right_items: list[tuple[Any, Any]],
        seen: set[tuple[int, int]],
    ) -> bool:
        """Polynomial bipartite matching for dictionaries with ambiguous keys."""
        adjacency: list[list[int]] = []
        for left_key, left_value in left_items:
            candidates = []
            for index, (right_key, right_value) in enumerate(right_items):
                candidate_seen = set(seen)
                if cls._nonstandard_container_equal_iterative(left_key, right_key, candidate_seen) and cls._nonstandard_container_equal_iterative(
                    left_value, right_value, candidate_seen
                ):
                    candidates.append(index)
            if not candidates:
                return False
            adjacency.append(candidates)

        return cls._has_perfect_bipartite_matching(adjacency)

    @staticmethod
    def _has_perfect_bipartite_matching(adjacency: list[list[int]]) -> bool:
        if any(not candidates for candidates in adjacency):
            return False
        match_left: dict[int, int] = {}
        match_right: dict[int, int] = {}
        for start in range(len(adjacency)):
            queue = [start]
            queue_index = 0
            parents: dict[int, tuple[int, int]] = {}
            seen_left = {start}
            seen_right: set[int] = set()
            endpoint: tuple[int, int] | None = None
            while queue_index < len(queue) and endpoint is None:
                left_index = queue[queue_index]
                queue_index += 1
                for right_index in adjacency[left_index]:
                    if right_index in seen_right:
                        continue
                    seen_right.add(right_index)
                    matched_left = match_right.get(right_index)
                    if matched_left is None:
                        endpoint = (left_index, right_index)
                        break
                    if matched_left not in seen_left:
                        seen_left.add(matched_left)
                        parents[matched_left] = (left_index, right_index)
                        queue.append(matched_left)
            if endpoint is None:
                return False
            left_index, right_index = endpoint
            while True:
                match_left[left_index] = right_index
                match_right[right_index] = left_index
                if left_index == start:
                    break
                left_index, right_index = parents[left_index]
        return True

    @classmethod
    def _ambiguous_opaque_dictionary_entries_equal(
        cls,
        left_items: list[tuple[Any, Any]],
        right_items: list[tuple[Any, Any]],
        seen: set[tuple[int, int]],
        *,
        allow_unmarked: bool,
    ) -> bool:
        """Polynomial matching for recovered dictionaries with ambiguous keys."""
        adjacency: list[list[int]] = []
        for left_key, left_value in left_items:
            candidates = []
            for index, (right_key, right_value) in enumerate(right_items):
                if cls._opaque_aware_container_equal(
                    left_key,
                    right_key,
                    allow_unmarked=allow_unmarked,
                    _seen_pairs=seen,
                ) and cls._opaque_aware_container_equal(
                    left_value,
                    right_value,
                    allow_unmarked=allow_unmarked,
                    _seen_pairs=seen,
                ):
                    candidates.append(index)
            if not candidates:
                return False
            adjacency.append(candidates)
        return cls._has_perfect_bipartite_matching(adjacency)

    @classmethod
    def _opaque_aware_container_equal(
        cls,
        left: Any,
        right: Any,
        *,
        allow_unmarked: bool = False,
        _seen_pairs: set[tuple[int, int]] | None = None,
    ) -> bool:
        """Compare recovered opaque containers without Python call-stack recursion."""
        states: list[tuple[list[tuple[str, Any, Any]], set[tuple[int, int]]]] = [
            ([("pair", left, right)], set() if _seen_pairs is None else set(_seen_pairs))
        ]
        while states:
            work, seen = states.pop()
            while work:
                kind, current_left, current_right = work.pop()
                if kind == "dict":
                    left_items = current_left
                    right_items = current_right
                    if not left_items:
                        continue
                    if not cls._ambiguous_opaque_dictionary_entries_equal(
                        left_items,
                        right_items,
                        seen,
                        allow_unmarked=allow_unmarked,
                    ):
                        break
                    continue
                if kind == "set":
                    left_items = current_left
                    right_items = current_right
                    if not left_items:
                        continue
                    adjacency = [
                        [
                            index
                            for index, right_item in enumerate(right_items)
                            if cls._opaque_aware_container_equal(item, right_item, allow_unmarked=allow_unmarked)
                        ]
                        for item in left_items
                    ]
                    if not cls._has_perfect_bipartite_matching(adjacency):
                        break
                    continue

                if _is_nan(current_left) or _is_nan(current_right):
                    if not (_is_nan(current_left) and _is_nan(current_right)):
                        break
                    continue
                if isinstance(current_right, _OpaqueRecoveredStr):
                    if not _opaque_recovered_matches(current_left, current_right, allow_unmarked=allow_unmarked):
                        break
                    continue
                pair = (id(current_left), id(current_right))
                if isinstance(current_left, (dict, list, tuple, set, frozenset)) and isinstance(
                    current_right, (dict, list, tuple, set, frozenset, _OpaqueRecoveredSet, _OpaqueRecoveredDict)
                ):
                    if pair in seen:
                        continue
                    seen.add(pair)
                if isinstance(current_left, dict) and isinstance(current_right, dict):
                    if len(current_left) != len(current_right):
                        break
                    work.append(("dict", list(current_left.items()), list(current_right.items())))
                    continue
                if isinstance(current_left, dict) and isinstance(current_right, _OpaqueRecoveredDict):
                    if len(current_left) != len(current_right.items):
                        break
                    work.append(("dict", list(current_left.items()), list(current_right.items)))
                    continue
                if isinstance(current_left, (list, tuple)) and isinstance(current_right, type(current_left)):
                    if len(current_left) != len(current_right):
                        break
                    work.extend(("pair", left_item, right_item) for left_item, right_item in zip(current_left, current_right))
                    continue
                if isinstance(current_left, (set, frozenset)) and isinstance(current_right, type(current_left)):
                    if len(current_left) != len(current_right):
                        break
                    work.append(("set", list(current_left), list(current_right)))
                    continue
                if isinstance(current_left, (set, frozenset)) and isinstance(current_right, _OpaqueRecoveredSet):
                    if isinstance(current_left, frozenset) != current_right.frozen or len(current_left) != len(current_right.items):
                        break
                    work.append(("set", list(current_left), list(current_right.items)))
                    continue
                try:
                    equal = bool(current_left == current_right)
                except Exception:  # noqa: BLE001 - opaque runtime equality may fail
                    equal = False
                if not equal and not _opaque_recovered_matches(current_left, current_right, allow_unmarked=allow_unmarked):
                    break
            else:
                return True
        return False

    @classmethod
    def _values_equal(cls, left: Any, right: Any) -> bool:
        """Type-tolerant equality for Decision/Value Mapping rule conditions.

        Their `expected` value is entered through a NodeConfigPanel text
        input and is therefore always a string — e.g. an API/JSON list
        `[1, 2]` must still match a rule configured as the string `"[1, 2]"`.
        Unlike `_compare_values` (change_filter's own persisted-state
        comparison, which needs the stricter behavior to avoid silently
        losing type information across a restart), this keeps the lenient
        str(left) == str(right) fallback for any pair not already handled by
        the normalizing paths below — narrowing it here too would silently
        break existing rules built around that fallback.
        """
        bool_left, bool_right = cls._try_bool_literal(left), cls._try_bool_literal(right)
        if bool_left is not None and bool_right is not None:
            return bool_left == bool_right
        int_left, int_right = cls._try_exact_int(left), cls._try_exact_int(right)
        if int_left is not None and int_right is not None:
            return int_left == int_right
        num_left, num_right = cls._try_num(left), cls._try_num(right)
        if num_left is not None and num_right is not None:
            return num_left == num_right
        if isinstance(left, (dict, list)) and isinstance(right, (dict, list)):
            return left == right
        return str(left) == str(right)

    @staticmethod
    def _to_bool(v: Any) -> bool:
        """Coerce any value to bool. Strings '0'/'false'/'off' → False."""
        return to_bool(v)

    def _memory_initial_value(self, node: LogicNode) -> Any:
        return self._coerce_typed_value(node, node.data.get("initial_value"))

    def _memory_value(self, node: LogicNode) -> Any:
        state = self.hysteresis_state.get(node.id)
        if isinstance(state, dict) and "value" in state:
            return state["value"]
        if state is not None and not isinstance(state, dict):
            return state
        return self._memory_initial_value(node)

    def _set_memory_value(self, node: LogicNode, value: Any) -> None:
        self.hysteresis_state[node.id] = {"value": value}

    def _coerce_typed_value(self, node: LogicNode, value: Any, default_type: str = "auto") -> Any:
        """Apply a node's ``data_type`` config to a raw configured/stored value.

        Shared by Memory and Edge Detect, which declare the same ``data_type``
        field with the same meaning. ``default_type`` is the node's own schema
        default, used when a graph carries no explicit ``data_type`` (an
        imported or hand-written flow, or one saved before the field existed).
        """
        dtype = node.data.get("data_type", default_type)
        if dtype == "bool":
            return self._to_bool(value)
        if dtype == "number":
            # A NotWholeFloat already is a number; _to_num would drop its marker (#1551).
            return value if isinstance(value, NotWholeFloat) else self._to_num(value)
        if dtype == "string":
            return "" if value is None else str(value)
        return value

    @staticmethod
    def _load_rule_list(value: Any) -> list[dict[str, Any]]:
        if isinstance(value, list):
            return [r for r in value if isinstance(r, dict)]
        if isinstance(value, str):
            try:
                parsed = json.loads(value or "[]")
            except (TypeError, ValueError):
                return []
            if isinstance(parsed, list):
                return [r for r in parsed if isinstance(r, dict)]
        return []

    @classmethod
    def _apply_replace_rules(cls, text: str, rules: list[dict[str, Any]]) -> str:
        """Apply ordered search/replace rules to ``text``.

        Every rule works on the result of its predecessor, so rules can build on
        each other. A rule without a search term is skipped, and so is a rule
        whose regular expression (or group reference) does not compile — an
        unfinished rule must not discard the text of the whole block.
        """
        for rule in rules:
            search = rule.get("search")
            if not isinstance(search, str) or search == "":
                continue
            raw_replacement = rule.get("replace")
            replacement = "" if raw_replacement is None else str(raw_replacement)
            case_sensitive = cls._to_bool(rule.get("case_sensitive", True))
            replace_all = cls._to_bool(rule.get("replace_all", True))
            if str(rule.get("mode") or "plain").strip().lower() == "regex":
                try:
                    text = re.sub(search, replacement, text, count=0 if replace_all else 1, flags=0 if case_sensitive else re.IGNORECASE)
                except (re.error, IndexError):
                    continue
            elif case_sensitive:
                text = text.replace(search, replacement, -1 if replace_all else 1)
            else:
                # Literal replacement via a callable — a plain replacement string
                # would be read as a regex template (backslashes, \g<…>).
                text = re.sub(
                    re.escape(search),
                    lambda _match, literal=replacement: literal,
                    text,
                    count=0 if replace_all else 1,
                    flags=re.IGNORECASE,
                )
        return text

    @staticmethod
    def _condition_value(rule: dict[str, Any], key: str, fallback: Any = None, *, blank_is_missing: bool = False) -> Any:
        value = rule.get(key, fallback)
        if blank_is_missing and isinstance(value, str) and value.strip() == "":
            return fallback
        return value

    @classmethod
    def _condition_matches(cls, input_value: Any, rule: dict[str, Any]) -> bool:
        operator_key = str(rule.get("operator") or rule.get("op") or "eq").strip().lower()
        expected = cls._condition_value(rule, "value")
        if input_value is None:
            return False

        if operator_key in _RANGE_OPS:
            lo = cls._condition_value(rule, "min", expected, blank_is_missing=True)
            hi = cls._condition_value(rule, "max", cls._condition_value(rule, "value_to", blank_is_missing=True), blank_is_missing=True)
            num_value, num_lo, num_hi = cls._try_num(input_value), cls._try_num(lo), cls._try_num(hi)
            if num_value is None or num_lo is None or num_hi is None:
                return False
            lower, upper = sorted((num_lo, num_hi))
            return lower <= num_value <= upper

        if operator_key in _REGEX_OPS:
            pattern = str(expected or "")
            if not pattern:
                return False
            flags = 0 if rule.get("case_sensitive") else re.IGNORECASE
            try:
                return re.search(pattern, str(input_value), flags=flags) is not None
            except re.error:
                return False

        if operator_key in _CONTAINS_OPS | _STARTS_WITH_OPS | _ENDS_WITH_OPS | _TEXT_COMPARE_OPS:
            left = str(input_value)
            right = str(expected if expected is not None else "")
            if operator_key in _CONTAINS_OPS | _STARTS_WITH_OPS | _ENDS_WITH_OPS and right == "":
                return False
            if not rule.get("case_sensitive"):
                left = left.casefold()
                right = right.casefold()
            if operator_key in _CONTAINS_OPS:
                return right in left
            if operator_key in _STARTS_WITH_OPS:
                return left.startswith(right)
            if operator_key in _ENDS_WITH_OPS:
                return left.endswith(right)
            return left == right

        if input_value is None or expected is None:
            return False
        equality_ops = {"=", "==", "eq"}
        inequality_ops = {"!=", "ne"}
        if operator_key in equality_ops:
            return cls._values_equal(input_value, expected)
        if operator_key in inequality_ops:
            return not cls._values_equal(input_value, expected)
        op = _COMPARE_OPS.get(operator_key, operator.eq)
        num_left, num_right = cls._try_num(input_value), cls._try_num(expected)
        if num_left is not None and num_right is not None:
            return op(num_left, num_right)
        return False

    @classmethod
    def _coerce_mapping_result(cls, value: Any, output_type: str) -> Any:
        output_type = str(output_type or "string").lower()
        if output_type == "bool":
            return cls._to_bool(value)
        if output_type == "int":
            try:
                return int(float(value))
            except (TypeError, ValueError):
                return 0
        if output_type == "float":
            return cls._to_num(value)
        return "" if value is None else str(value)

    # ── Node Evaluators ───────────────────────────────────────────────────

    def _eval_node(self, node: LogicNode, inputs: dict[str, Any]) -> dict[str, Any]:
        t = node.type
        d = node.data

        match t:
            case "const_value":
                raw = d.get("value", "0")
                dtype = d.get("data_type", "number")
                if dtype == "bool":
                    val: Any = self._to_bool(raw)
                elif dtype == "number":
                    val = _const_number(raw)
                else:
                    val = str(raw)
                return {"value": val}

            case "and":
                vals = self._collect_gate_inputs(inputs, d)
                result = all(vals)
                if d.get("negate_out"):
                    result = not result
                return {"out": result}
            case "or":
                vals = self._collect_gate_inputs(inputs, d)
                result = any(vals)
                if d.get("negate_out"):
                    result = not result
                return {"out": result}
            case "not":
                return {"out": not self._to_bool(inputs.get("in1"))}
            case "xor":
                vals = self._collect_gate_inputs(inputs, d)
                result = sum(vals) == 1  # exactly one input is True
                if d.get("negate_out"):
                    result = not result
                return {"out": result}

            case "binary_stats":
                try:
                    # Rounded like the Admin GUI does for integer fields.
                    count = max(2, min(30, int(self._round_half_up(_plain_decimal(d.get("input_count", 2))))))
                except (TypeError, ValueError, OverflowError):
                    count = 2  # cleared/null/non-finite field: fall back to the declared default
                d = {**d, "input_count": count}
                names = {f"in{i}" for i in range(1, count + 1)}
                # Debug/manual overrides arrive in ``inputs`` and count as supplied.
                supplied = (self._wired_handles.get(node.id, set()) | set(inputs)) & names
                # A wired input that delivered no value this run is FALSE and is
                # not negated: negating "no value" would invent a TRUE vote.
                vals: list[bool] = []
                if supplied:
                    with_value = {name for name in names if inputs.get(name) is not None}
                    vals = self._collect_gate_inputs(inputs, d, only_ports=with_value)
                    vals += [False] * len(supplied - with_value)
                    if str(d.get("unwired_inputs", "ignore")).strip().lower() == "count_false":
                        vals += self._collect_gate_inputs(inputs, d, only_ports=names - supplied)
                count_true = sum(vals)
                total = len(vals)
                count_false = total - count_true
                raw_threshold = d.get("threshold_count", 0)
                try:
                    # A boolean is no count (float(True) would be a threshold of 1).
                    threshold_value = 0.0 if isinstance(raw_threshold, bool) else _plain_decimal(raw_threshold or 0)
                except (TypeError, ValueError, OverflowError):
                    threshold_value = 0.0
                # A fractional threshold is invalid config: treat it as "off" rather than truncating.
                threshold = int(threshold_value) if threshold_value.is_integer() else 0
                return {
                    "count_true": count_true,
                    "count_false": count_false,
                    "majority_true": count_true > count_false,
                    "total": total,
                    "percent_true": self._round_half_up(count_true * 100 / total, 1) if total else 0.0,
                    "tie": total > 0 and count_true == count_false,
                    "threshold_reached": threshold > 0 and count_true >= threshold,
                }

            case "gate":
                enable = self._to_bool(inputs.get("enable"))
                if d.get("negate_enable"):
                    enable = not enable
                if enable:
                    val = inputs.get("in")
                    self.hysteresis_state[node.id] = val
                    return {"out": val}
                # Gate is closed
                if d.get("closed_behavior", "retain") == "retain":
                    return {"out": self.hysteresis_state.get(node.id)}
                raw = d.get("default_value", "0")
                try:
                    out_val: Any = float(raw)
                except (TypeError, ValueError):
                    out_val = str(raw) if raw is not None else None
                return {"out": out_val}

            case "merge":
                return {"out": self._eval_merge(node, inputs)}

            case "memory":
                return {"out": self._memory_value(node)}

            case "change_filter":
                state = self.hysteresis_state.get(node.id)
                prev_value = state["value"] if isinstance(state, dict) and "value" in state else None
                if inputs.get("_suppress_change_filter"):
                    # Held by LogicManager: an upstream async node (api_client/
                    # host_check/message_archive/notify) hasn't resolved on
                    # this pass, so its output feeding "in" is a placeholder,
                    # not a real value. Treat this exactly like an absent
                    # input — no state write, no pulse — whether or not prior
                    # state already exists; the manager re-runs this node with
                    # the real value once the async result is known.
                    return {"out": prev_value, "changed": False}
                if "in" not in inputs:
                    # Unwired input: this graph execution was not driven by
                    # this node's source, so an absent value must not look
                    # like "first value received" and fire a spurious pulse.
                    return {"out": prev_value, "changed": False}
                value = inputs["in"]
                if node.id in self.resting:
                    return {"out": value, "changed": False}
                has_prev = isinstance(state, dict) and "value" in state
                # `value` is stored as an isolated deep copy — never the same
                # object (or containing the same nested mutable objects) as
                # the one handed out as `out` — because a downstream node (a
                # "python_script" is explicitly allowed to mutate its inputs
                # in place) could otherwise mutate the object this filter is
                # using as its own comparison baseline, corrupting both the
                # next comparison and the persisted state without ever
                # passing through "in" again. Deep-copying unconditionally
                # (rather than only when the outer container is itself
                # dict/list/set) is required because an outer immutable
                # container — a tuple, e.g. ([1],) — can still hold a nested
                # mutable member; deciding isolation from the outer type
                # alone would miss that. A deepcopy of a genuinely atomic
                # value (int/str/bool/None/float/datetime/date/time/bytes)
                # is a cheap no-op, so there's no cost to doing this always.
                # A bare copy.deepcopy() would raise for a permitted
                # python_script legitimately returning a generator, or any
                # other value with a failing __deepcopy__/__reduce__ hook,
                # turning this node into "__error__" on its very first
                # input. Use _replay_known_output_value's fallback (keep the
                # ORIGINAL reference on a copy failure), not
                # _snapshot_debug_value's (json round-trip, then str()):
                # this baseline is semantic persisted state compared again
                # on every future pass, not a one-off debug capture — a
                # string stand-in here would permanently change its type,
                # so a live value of the original (non-copyable) type could
                # never compare equal to it again, reporting changed=True
                # forever and repeating downstream side effects on every
                # unrelated execution.
                baseline = _replay_known_output_value(value)
                if not has_prev:
                    self.hysteresis_state[node.id] = {"value": baseline}
                    return {"out": value, "changed": True}
                equal, via_normalizing_path = self._compare_values(
                    value,
                    state["value"],
                    right_is_recovered_str=bool(state.get("_recovered_str")),
                    right_is_opaque_recovered_str=bool(state.get("_opaque_recovered_str")),
                )
                if not equal:
                    self.hysteresis_state[node.id] = {"value": baseline}
                    return {"out": value, "changed": True}
                # On an "equal" result, normally keep emitting the persisted
                # representation (matches existing numeric/boolean-alias and
                # dict/list-key-order normalization). But when equality only
                # held via the str() fallback, the two sides can be
                # genuinely different types (e.g. a live datetime.time vs. a
                # persisted, JSON-lossy string left over from a restart's
                # `default=str` encoding) — emit the current input there
                # instead, so `out`'s type doesn't silently degrade to
                # whatever survived persistence. When emitting the persisted
                # representation, hand out a deep copy unconditionally — same
                # reasoning as the baseline above, since state["value"] is
                # otherwise the exact object (or container of objects) this
                # filter keeps comparing against on every future "unchanged"
                # tick. Same _replay_known_output_value fallback as the
                # baseline store above, for the same reason: state["value"]
                # can now genuinely be a non-deepcopyable object (e.g. a
                # generator a repeatedly-identical Memory source emits) once
                # its baseline is no longer forced through a lossy str()
                # snapshot — a bare copy.deepcopy() here would raise on the
                # very next "unchanged" tick instead of just handing out the
                # same reference again.
                if via_normalizing_path:
                    out_value = _replay_known_output_value(state["value"])
                    if state.get("_recovered_str") or state.get("_opaque_recovered_str"):
                        # A live value just confirmed the persisted,
                        # restart-recovered representation via ORDINARY
                        # equality (not either str()-recovery fallback
                        # above) — e.g. a source that genuinely emits the
                        # literal string "10:30:00" live, matching a
                        # persisted string tagged "_recovered_str" from
                        # before tagged persistence existed, or a live value
                        # matching an "_opaque_recovered_str"-tagged string.
                        # That resolves the ambiguity whichever marker
                        # exists for: this source evidently emits this
                        # representation live, not some other type that
                        # only happens to str()-match it. Clear the marker
                        # now so a LATER genuine type transition is reported
                        # as a real change instead of being silently
                        # swallowed by a recovery fallback forever.
                        self.hysteresis_state[node.id] = {"value": out_value}
                else:
                    # Equality here only held through one of the str()-
                    # recovery fallbacks above: state["value"] is still the
                    # pre-migration persisted string (or the "opaque_str"-
                    # tagged one) and its marker is still set. Migrate
                    # stored state to the live, typed value now (dropping
                    # the marker) so the *next* persist writes it properly
                    # tagged under the version-2 envelope — otherwise a
                    # future restart's loader (which only re-applies a
                    # recovery heuristic to an untagged legacy string or an
                    # "opaque_str"-tagged one, never to an already-migrated
                    # value) would keep comparing this same unmigrated
                    # value against a live value on every restart and
                    # report a spurious changed=True each time.
                    out_value = value
                    self.hysteresis_state[node.id] = {"value": baseline}
                return {"out": out_value, "changed": False}

            case "edge_detect":
                # Remembered previous *level* (already boolean) — Edge Detect
                # compares levels, not values, so unlike change_filter there is
                # nothing to deep-copy or type-recover across a restart.
                state = self.hysteresis_state.get(node.id)
                has_prev = isinstance(state, dict) and "value" in state
                idle: dict[str, Any] = {"rising": False, "falling": False}
                if inputs.get("_suppress_change_filter"):
                    # Held by LogicManager (the flag is shared with
                    # change_filter): an upstream async node — api_client/
                    # host_check/message_archive/notify — hasn't resolved on
                    # this pass, so whatever feeds "in" is a placeholder, not
                    # a real level. Treat it exactly like an absent input —
                    # no state write, no edge, nothing sent — and let the
                    # manager re-run this node once the real value is known.
                    # Checked before "reset" because that input can be fed
                    # from the same unresolved source.
                    return idle
                if node.id in self.resting:
                    return idle
                if self._to_bool(inputs.get("reset")):
                    # Reset wins over a value arriving on the same tick (same
                    # precedence as memory's deferred commit): the remembered
                    # level is dropped, so the next value re-seeds the baseline
                    # and produces no edge.
                    #
                    # Left as an empty marker rather than popped the node id:
                    # LogicManager._persist_node_state returns early when the
                    # whole map is empty, so popping the only stateful node's
                    # entry would leave the PRE-reset level in the database and
                    # a restart would resurrect it.
                    self.hysteresis_state[node.id] = {}
                    return idle
                if "in" not in inputs or inputs["in"] is None:
                    # Unwired/absent input, or an explicit "nothing arrived":
                    # this run was driven by some other source, so it must
                    # neither seed nor advance the level. None is treated as
                    # absent — not coerced to False — exactly like the other
                    # stateful blocks (hysteresis' `if val is None`,
                    # statistics' `if val is not None`). Otherwise an unseeded
                    # Read Object would seed a bogus False level and the first
                    # REAL value would fire a rising edge, contradicting "the
                    # first value after a start produces no edge". It is also
                    # how LogicManager neutralizes a Change Filter's no-pulse
                    # placeholder on an unrelated branch (issue #1090).
                    return idle
                current = self._to_bool(inputs["in"])
                # The level is tracked unconditionally — `mode` filters only
                # the outputs, so an ignored counter-edge still moves the
                # baseline and the next relevant edge is recognised correctly.
                self.hysteresis_state[node.id] = {"value": current}
                if not has_prev or current == bool(state["value"]):
                    # First value after start/reset, or a repeated level: no
                    # edge, and "out" stays absent so nothing downstream sees a
                    # (repeated) value at all.
                    return idle
                rising = current
                # Per-direction action: "off" stays silent (the level above is
                # still tracked, so the next edge in the other direction is
                # recognised), "trigger" pulses only, anything else — "value"
                # or an unknown/legacy setting — pulses and sends.
                action = str(d.get("on_rising", "value") if rising else d.get("on_falling", "value"))
                if action == "off":
                    return idle
                edge_result: dict[str, Any] = {"rising": rising, "falling": not rising}
                if action != "trigger":
                    configured = d.get("value_rising", "true") if rising else d.get("value_falling", "false")
                    edge_value = self._coerce_typed_value(node, configured, "bool")
                    if isinstance(edge_value, float) and not math.isfinite(edge_value):
                        # An imported or API-supplied "1e309" coerces to inf.
                        # The editor rejects it, but that guard does not cover
                        # LogicGraphImport or a direct API client, and this
                        # value goes straight to an actuator.
                        edge_value = 0.0
                    edge_result["out"] = edge_value
                return edge_result

            case "compare":
                operator_key = str(d.get("operator", ">")).strip().lower()
                op = _COMPARE_OPS.get(operator_key, operator.gt)
                a, b = inputs.get("in1"), inputs.get("in2")
                if a is None or b is None:
                    return {"out": False}
                # Auto-coerce to number when both values look numeric
                num_a, num_b = self._try_num(a), self._try_num(b)
                if num_a is not None and num_b is not None:
                    return {"out": op(num_a, num_b)}
                equality_ops = {"=", "==", "eq"}
                inequality_ops = {"!=", "ne"}
                if (num_a is None) != (num_b is None):
                    if operator_key in equality_ops:
                        return {"out": False}
                    if operator_key in inequality_ops:
                        return {"out": True}
                    return {"out": False}
                if operator_key not in equality_ops | inequality_ops:
                    return {"out": False}
                return {"out": op(str(a), str(b))}

            case "hysteresis":
                val = inputs.get("value")
                on_thr = float(d.get("threshold_on", 25.0))
                off_thr = float(d.get("threshold_off", 20.0))
                prev = self.hysteresis_state.get(node.id, False)
                if val is None:
                    return {"out": prev}
                fval = self._to_num(val)
                if fval >= on_thr:
                    state = True
                elif fval <= off_thr:
                    state = False
                else:
                    state = prev
                self.hysteresis_state[node.id] = state
                return {"out": state}

            case "decision":
                value = inputs.get("value")
                conditions = self._load_rule_list(d.get("conditions"))
                if not conditions:
                    conditions = [{"handle": "out_1"}, {"handle": "out_2"}]
                result: dict[str, Any] = {}
                for idx, rule in enumerate(conditions):
                    handle = str(rule.get("handle") or f"out_{idx + 1}")
                    result[handle] = self._condition_matches(value, rule)
                return result

            case "value_mapping":
                value = inputs.get("value")
                output_type = str(d.get("output_type", "string")).lower()
                for rule in self._load_rule_list(d.get("rules")):
                    if self._condition_matches(value, rule):
                        return {"result": self._coerce_mapping_result(rule.get("result"), output_type)}
                if self._to_bool(d.get("has_default")):
                    return {"result": self._coerce_mapping_result(d.get("default_value"), output_type)}
                return {"result": None}

            case "math_formula":
                formula = d.get("formula", "a + b")
                # Ports are in1/in2; formula variables remain a/b for user convenience
                a = self._to_num(inputs.get("in1"))
                b = self._to_num(inputs.get("in2"))
                result = self._safe_eval(formula, {"a": a, "b": b})
                output_formula = (d.get("output_formula") or "").strip()
                if output_formula:
                    result = self._safe_eval(output_formula, {"x": result})
                return {"result": result}

            case "math_rules":
                return self._eval_math_rules(inputs, d)

            case "math_map":
                val = self._to_num(inputs.get("value"))
                in_min = float(d.get("in_min", 0))
                in_max = float(d.get("in_max", 100))
                out_min = float(d.get("out_min", 0))
                out_max = float(d.get("out_max", 1))
                if in_max == in_min:
                    return {"result": out_min}
                mapped = (val - in_min) / (in_max - in_min) * (out_max - out_min) + out_min
                return {"result": mapped}

            case "datapoint_read":
                # Value is injected via input_overrides from the manager.
                # Apply optional value_formula transform (variable: x).
                raw = inputs.get("value")
                formula = (d.get("value_formula") or "").strip()
                if formula and raw is not None:
                    try:
                        raw = self._safe_eval(formula, {"x": self._to_num(raw)})
                    except ExecutionError as exc:
                        logger.debug("datapoint_read formula error: %s", exc)
                value_map = d.get("value_map")
                if value_map and raw is not None:
                    from obs.core.transformation import apply_value_map

                    raw = apply_value_map(raw, value_map)
                return {"value": raw, "changed": inputs.get("changed", False)}

            case "datapoint_write":
                # Apply optional value_formula transform (variable: x) before manager writes.
                write_val = inputs.get("value")
                formula = (d.get("value_formula") or "").strip()
                if formula and write_val is not None:
                    try:
                        # A marked Festwert keeps its marker as x, so the identity
                        # formula "x" cannot turn it into a whole number (#1551).
                        x = write_val if isinstance(write_val, NotWholeFloat) else self._to_num(write_val)
                        write_val = self._safe_eval(formula, {"x": x})
                    except ExecutionError as exc:
                        logger.debug("datapoint_write formula error: %s", exc)
                value_map = d.get("value_map")
                if value_map and write_val is not None:
                    from obs.core.transformation import apply_value_map

                    write_val = apply_value_map(write_val, value_map)
                return {"_write_value": write_val, "_triggered": inputs.get("trigger")}

            case "python_script":
                script = d.get("script", "result = 0")
                result = self._run_script(script, inputs)
                return {"result": result}

            case "clamp":
                lo = float(d.get("min", 0))
                hi = float(d.get("max", 100))
                val = self._to_num(inputs.get("value"))
                return {"result": max(lo, min(hi, val))}

            case "random_value":
                if not self._to_bool(inputs.get("trigger")):
                    return {"value": None}
                import random

                lo = float(d.get("min", 0))
                hi = float(d.get("max", 100))
                if lo > hi:
                    lo, hi = hi, lo
                if d.get("data_type", "int") == "float":
                    decimals = max(0, min(10, int(d.get("decimal_places", 2))))
                    result: int | float = round(random.uniform(lo, hi), decimals)
                else:
                    result = random.randint(int(lo), int(hi))
                return {"value": result}

            case "string_concat":
                count = max(2, min(20, int(d.get("count", 2))))
                sep = str(d.get("separator", ""))
                parts: list[str] = []
                for i in range(1, count + 1):
                    val = inputs.get(f"in_{i}")
                    parts.append(str(val) if val is not None else "")
                issues = self._variable_issues.get(node.id, [])
                result = {"result": None if node.id in self._variable_failed else sep.join(parts)}
                return {**result, "_issues": list(issues)} if issues else result

            case "string_replace":
                raw_text = inputs.get("text")
                if raw_text is None:
                    return {"result": None}
                rules = self._load_rule_list(d.get("rules"))
                issues: list[str] = []
                failed = False
                resolved_rules: list[dict[str, Any]] = []
                for rule in rules:
                    replacement = rule.get("replace")
                    if isinstance(replacement, str) and replacement:
                        # Values of regex rules are escaped so they stay literal in the template.
                        is_regex = str(rule.get("mode") or "plain").strip().lower() == "regex"
                        resolved = self._resolve_path_template(
                            node,
                            replacement,
                            issues,
                            (lambda v: v.replace("\\", "\\\\")) if is_regex else None,
                        )
                        failed = failed or not resolved.ok
                        rule = {**rule, "replace": resolved.text}
                    resolved_rules.append(rule)
                result = {"result": None if failed else self._apply_replace_rules(str(raw_text), resolved_rules)}
                return {**result, "_issues": issues} if issues else result

            case "statistics":
                # State stored in hysteresis_state keyed by node.id
                state = self.hysteresis_state.setdefault(node.id, {"s_min": None, "s_max": None, "s_sum": 0.0, "s_count": 0})
                if self._to_bool(inputs.get("reset")):
                    state.update({"s_min": None, "s_max": None, "s_sum": 0.0, "s_count": 0})
                val = inputs.get("value")
                if val is not None:
                    fval = self._to_num(val)
                    state["s_min"] = fval if state["s_min"] is None else min(state["s_min"], fval)
                    state["s_max"] = fval if state["s_max"] is None else max(state["s_max"], fval)
                    state["s_sum"] += fval
                    state["s_count"] += 1
                cnt = state["s_count"]
                avg = (state["s_sum"] / cnt) if cnt > 0 else None
                return {
                    "min": state["s_min"],
                    "max": state["s_max"],
                    "avg": round(avg, 6) if avg is not None else None,
                    "count": cnt,
                }

            case "astro_sun":
                try:
                    import datetime as _dt
                    from zoneinfo import ZoneInfo

                    from astral import LocationInfo
                    from astral.sun import sun as _astral_sun

                    lat = float(d.get("latitude", 47.37))
                    lon = float(d.get("longitude", 8.54))
                    tz_name = self.app_config.get("timezone", "Europe/Zurich")
                    tz = ZoneInfo(tz_name)
                    loc = LocationInfo(latitude=lat, longitude=lon, timezone=tz_name)
                    today = _dt.datetime.now(tz).date()
                    s = _astral_sun(loc.observer, date=today, tzinfo=tz)
                    now_dt = _dt.datetime.now(tz)
                    is_day = s["sunrise"] <= now_dt <= s["sunset"]
                    return {
                        "sunrise": s["sunrise"].strftime("%H:%M"),
                        "sunset": s["sunset"].strftime("%H:%M"),
                        "is_day": is_day,
                    }
                except ImportError:
                    logger.warning("astral not installed — astro_sun needs: pip install astral")
                    return {"sunrise": None, "sunset": None, "is_day": False}
                except Exception:
                    logger.exception("astro_sun error")
                    return {"sunrise": None, "sunset": None, "is_day": False}

            case "operating_hours":
                # _computed_hours is injected as override by LogicManager before execution
                hours = self._to_num(inputs.get("_computed_hours", 0.0))
                return {
                    "hours": round(hours, 4),
                    "_active": self._to_bool(inputs.get("active")),
                    "_reset": self._to_bool(inputs.get("reset")),
                }

            case "notify_pushover" | "notify_message":
                # Fires when message arrives OR trigger is truthy (both optional).
                # url/url_title/image_url are Pushover options; a connected input
                # overrides the static value in the block configuration.
                msg = inputs.get("message")
                triggered = self._to_bool(inputs.get("trigger")) if "trigger" in inputs else False
                return {
                    "_trigger": msg is not None or triggered,
                    "_message": msg,
                    "_url": inputs.get("url"),
                    "_url_title": inputs.get("url_title"),
                    "_image_url": inputs.get("image_url"),
                    "sent": False,
                }

            case "notify_sms":
                # Fires when message arrives OR trigger is truthy (both optional).
                msg = inputs.get("message")
                triggered = self._to_bool(inputs.get("trigger")) if "trigger" in inputs else False
                return {
                    "_trigger": msg is not None or triggered,
                    "_message": msg,
                    "sent": False,
                }

            case "message_archive":
                # Fires when message arrives OR trigger is truthy (both optional).
                msg = inputs.get("message")
                title = inputs.get("title")
                triggered = self._to_bool(inputs.get("trigger")) if "trigger" in inputs else False
                return {
                    "_trigger": msg is not None or triggered,
                    "_message": msg,
                    "_title": title,
                    "stored": False,
                }

            case "wake_on_lan":
                return {
                    "_trigger": self._to_bool(inputs.get("trigger")),
                    "sent": False,
                }

            case "host_check":
                # Async — fully handled by LogicManager after executor run
                return {
                    "_trigger": self._to_bool(inputs.get("trigger")),
                    "reachable": False,
                    "latency_ms": None,
                }

            case "api_client":
                # Async — fully handled by LogicManager after executor run
                return {
                    "_trigger": inputs.get("trigger"),
                    "_body": inputs.get("body"),
                    "response": None,
                    "status": None,
                    "success": False,
                }

            case "json_extractor":
                import json as _json_mod

                raw = inputs.get("data")
                json_path = (d.get("json_path") or "").strip()
                json_paths_raw = (d.get("json_paths") or "").strip()

                # Parse raw input to Python object. A JSON document that was
                # serialised twice (e.g. a string datapoint carrying JSON that
                # got JSON-encoded again upstream) decodes to a *string* on
                # the first pass — unwrap one such level so the paths inside
                # stay addressable (issue #1104).
                if isinstance(raw, str):
                    try:
                        data_obj: Any = _json_mod.loads(raw)
                    except (ValueError, TypeError, RecursionError):
                        data_obj = raw
                    if isinstance(data_obj, str):
                        try:
                            inner = _json_mod.loads(data_obj)
                        except (ValueError, TypeError, RecursionError):
                            inner = None
                        if isinstance(inner, (dict, list)):
                            data_obj = inner
                elif raw is not None:
                    data_obj = raw
                else:
                    data_obj = None

                # _preview: JSON snapshot for the config-panel path picker (see
                # _json_preview_snapshot). No payload at all → None, so the GUI
                # can tell "nothing arrived this run" apart from real data and
                # keep showing the previously received payload (issue #1104).
                # A *received* payload that decodes to null is real data and
                # yields the text "null" — the GUI then clears the stale paths.
                preview: str | None = None
                preview_pruned = False
                if raw is not None:
                    preview, preview_pruned = _json_preview_snapshot(data_obj)
                preview_ports: dict[str, Any] = {"_preview": preview}
                if preview_pruned:
                    preview_ports["_preview_pruned"] = True

                # Multi-path mode: json_paths is a JSON array of {label, path} entries
                if json_paths_raw:
                    try:
                        path_list = _json_mod.loads(json_paths_raw)
                    except (_json_mod.JSONDecodeError, TypeError):
                        path_list = []

                    if isinstance(path_list, list) and path_list:
                        result: dict[str, Any] = dict(preview_ports)
                        resolved_paths: list[str] = []
                        issues: list[str] = []
                        for i, entry in enumerate(path_list):
                            p = (entry.get("path") or "").strip() if isinstance(entry, dict) else ""
                            val: Any = None
                            resolved_p = self._resolve_path_template(node, p, issues)
                            resolved_paths.append(resolved_p.text)
                            if data_obj is not None and p and resolved_p.ok:
                                try:
                                    val = self._json_extract(data_obj, resolved_p.text)
                                except (KeyError, IndexError, TypeError, ValueError):
                                    val = None
                                    if resolved_p.text != p:
                                        issues.append(f"path '{resolved_p.text}' not found")
                            result[f"out_{i + 1}"] = val
                        result.update(
                            self._variable_debug_ports(resolved_paths, [e.get("path", "") if isinstance(e, dict) else "" for e in path_list], issues)
                        )
                        return result

                # Legacy single-path mode
                value: Any = None
                issues = []
                resolved_single = self._resolve_path_template(node, json_path, issues)
                if data_obj is not None and json_path and resolved_single.ok:
                    try:
                        value = self._json_extract(data_obj, resolved_single.text)
                    except (KeyError, IndexError, TypeError, ValueError):
                        value = None
                        if resolved_single.text != json_path:
                            issues.append(f"path '{resolved_single.text}' not found")

                return {
                    "value": value,
                    **preview_ports,
                    **self._variable_debug_ports([resolved_single.text], [json_path], issues),
                }

            case "xml_extractor":
                import json as _json_xml
                import xml.etree.ElementTree as _ET

                raw_xml = inputs.get("data")
                xml_path = (d.get("xml_path") or "").strip()
                xml_paths_raw = (d.get("xml_paths") or "").strip()

                _xml_root = None
                # _preview mirrors json_extractor: no input at all → None (the
                # GUI keeps the last received document); any received text —
                # including an empty one — is a real preview and replaces it
                # (issue #1104).
                preview_str: str | None = None
                if raw_xml is not None:
                    preview_text = raw_xml if isinstance(raw_xml, str) else _preview_fallback_text(raw_xml)
                    preview_str = preview_text[:20_000] if len(preview_text) > 20_000 else preview_text

                if isinstance(raw_xml, str) and raw_xml.strip():
                    try:
                        _xml_root = _ET.fromstring(raw_xml.strip())
                    except _ET.ParseError:
                        pass

                # Multi-path mode: xml_paths is a JSON array of {label, path} entries
                if xml_paths_raw:
                    try:
                        path_list = _json_xml.loads(xml_paths_raw)
                    except (_json_xml.JSONDecodeError, TypeError):
                        path_list = []

                    if isinstance(path_list, list) and path_list:
                        result: dict[str, Any] = {"_preview": preview_str}
                        resolved_paths = []
                        issues = []
                        for i, entry in enumerate(path_list):
                            p = (entry.get("path") or "").strip() if isinstance(entry, dict) else ""
                            val: Any = None
                            resolved_p = self._resolve_path_template(node, p, issues)
                            resolved_paths.append(resolved_p.text)
                            if _xml_root is not None and p and resolved_p.ok:
                                val = self._xml_find_text(_xml_root, resolved_p.text, issues)
                            result[f"out_{i + 1}"] = val
                        result.update(
                            self._variable_debug_ports(resolved_paths, [e.get("path", "") if isinstance(e, dict) else "" for e in path_list], issues)
                        )
                        return result

                # Legacy single-path mode
                value = None
                issues = []
                resolved_single = self._resolve_path_template(node, xml_path, issues)
                if _xml_root is not None and xml_path and resolved_single.ok:
                    value = self._xml_find_text(_xml_root, resolved_single.text, issues)

                return {
                    "value": value,
                    "_preview": preview_str,
                    **self._variable_debug_ports([resolved_single.text], [xml_path], issues),
                }

            case "substring_extractor":
                import re as _re

                raw_text = inputs.get("data")
                mode = (d.get("mode") or "rechts_von").strip()
                value = None

                if isinstance(raw_text, str) and raw_text:
                    try:
                        if mode == "links_von":
                            search = d.get("search") or ""
                            if search:
                                occ = d.get("occurrence", "first")
                                idx = raw_text.rfind(search) if occ == "last" else raw_text.find(search)
                                if idx != -1:
                                    value = raw_text[:idx]

                        elif mode == "rechts_von":
                            search = d.get("search") or ""
                            if search:
                                occ = d.get("occurrence", "first")
                                idx = raw_text.rfind(search) if occ == "last" else raw_text.find(search)
                                if idx != -1:
                                    value = raw_text[idx + len(search) :]

                        elif mode == "zwischen":
                            start_m = d.get("start_marker") or ""
                            end_m = d.get("end_marker") or ""
                            if start_m and end_m:
                                idx_s = raw_text.find(start_m)
                                if idx_s != -1:
                                    idx_s += len(start_m)
                                    idx_e = raw_text.find(end_m, idx_s)
                                    if idx_e != -1:
                                        value = raw_text[idx_s:idx_e]

                        elif mode == "ausschneiden":
                            start = int(d.get("start") or 0)
                            length = int(d.get("length") if d.get("length") is not None else -1)
                            if length < 0:
                                value = raw_text[start:]
                            else:
                                value = raw_text[start : start + length]

                        elif mode == "regex":
                            pattern = d.get("pattern") or ""
                            if pattern:
                                flag_str = (d.get("flags") or "").lower()
                                re_flags = 0
                                if "i" in flag_str:
                                    re_flags |= _re.IGNORECASE
                                if "m" in flag_str:
                                    re_flags |= _re.MULTILINE
                                if "s" in flag_str:
                                    re_flags |= _re.DOTALL
                                m = _re.search(pattern, raw_text, re_flags)
                                if m:
                                    group = int(d.get("group") or 0)
                                    value = m.group(group)
                    except (_re.error, ValueError, IndexError):
                        value = None

                preview_str = raw_text[:20_000] if raw_text and len(raw_text) > 20_000 else raw_text
                return {"value": value, "_preview": preview_str}

            case "timer_cron":
                # Fired by manager via input_overrides; pass trigger signal downstream
                return {"trigger": inputs.get("trigger", False)}

            case "datetime":
                try:
                    tz = _ZoneInfo(str(self.app_config.get("timezone", "Europe/Zurich")))
                except (ValueError, ZoneInfoNotFoundError):
                    tz = _ZoneInfo("UTC")
                now = _datetime.now(tz)
                language = str(self.app_config.get("language", "de"))
                return {
                    "date": format_datetime(now, str(self.app_config.get("date_format", DEFAULT_DATE_FORMAT)), language),
                    "time": format_datetime(now, str(self.app_config.get("time_format", DEFAULT_TIME_FORMAT)), language),
                    "custom": format_datetime(now, str(d.get("custom_format") or DEFAULT_CUSTOM_FORMAT), language),
                }

            case "timer_delay":
                # The manager owns the timer (issue #1166): it reads the trigger
                # level once the run is complete (a tick boundary runs before
                # its input) and fires the delayed run with the "_fire"
                # override, which — like a cron tick — is the only run that
                # carries a true "trigger".
                return {"trigger": bool(inputs.get("_fire"))}

            case "timer_pulse":
                # The manager starts and ends the pulse and hands each run the
                # pulses that are on, so every run in between sees the level.
                return {"out": node.id in self.active_pulses}

            case "countdown":
                # The manager owns the countdown (issue #1165): it reads the
                # control inputs below before the run's writes, ticks the
                # block in runs of its own and hands every run what it shows.
                result = countdown.outputs(self.countdowns.get(node.id), d, inputs.get("default_text"))
                result.update(
                    {
                        "_start": inputs.get("start"),
                        "_stop": inputs.get("stop"),
                        "_pause": inputs.get("pause"),
                        "_hours": inputs.get("hours"),
                        "_minutes": inputs.get("minutes"),
                        "_seconds": inputs.get("seconds"),
                    }
                )
                return result

            case "value_sequence":
                # The manager owns the async task; execution only exposes the
                # current control values and never sleeps in this synchronous pass.
                return {"_triggered": inputs.get("trigger"), "_condition": inputs.get("condition", True)}

            case "heating_circuit":
                # Mannheimer Methode (DIN 4710): Sommer/Winter-Umschaltung anhand Tagesmittel.
                # Messzeitpunkte (Erste-Kreuzung-Semantik — kein exakter Sensor-Takt nötig):
                #   T1 = anliegender Wert beim ersten Eintreffen einer Messung ab 07:00
                #   T2 = anliegender Wert beim ersten Eintreffen einer Messung ab 14:00
                #   T3 = anliegender Wert beim ersten Eintreffen einer Messung ab 21:00
                # T_avg = (T1 + T2 + 2×T3) / 4
                # Heizmodus EIN wenn T_avg < threshold_temp, AUS wenn >= threshold_temp + hysteresis.
                # Fehlende Slots werden aus history-Vorberechnungen des Managers ergänzt (_history_*).
                import datetime as _dt

                state = self.hysteresis_state.setdefault(
                    node.id,
                    {
                        "last_value": None,
                        "t1": None,
                        "t1_date": None,
                        "t2": None,
                        "t2_date": None,
                        "t3": None,
                        "t3_date": None,
                        "daily_temps": [],
                        "daily_avg": None,
                        "daily_avg_date": None,
                        "monthly_avg": None,
                        "heating_mode": 0,
                    },
                )
                # Migrate states persisted before these fields were introduced
                for _k in ("last_value", "t1", "t1_date", "t2", "t2_date", "t3", "t3_date", "daily_avg", "daily_avg_date", "monthly_avg"):
                    state.setdefault(_k, None)
                state.setdefault("daily_temps", [])
                state.setdefault("heating_mode", 0)

                # Read new config keys; fall back to legacy temp_winter/temp_summer for
                # graphs saved before this change so existing configurations are preserved.
                _tw = d.get("temp_winter")
                _ts = d.get("temp_summer")
                if "threshold_temp" not in d and _tw is not None:
                    threshold = float(_tw)
                    hysteresis = float(_ts) - float(_tw) if _ts is not None else 2.0
                else:
                    threshold = float(d.get("threshold_temp", 14.0))
                    hysteresis = float(d.get("hysteresis", 2.0))
                try:
                    tz = _ZoneInfo(str(self.app_config.get("timezone", "Europe/Zurich")))
                except (ValueError, ZoneInfoNotFoundError):
                    tz = _ZoneInfo("UTC")
                today = inputs.get("_date") or _dt.datetime.now(tz).date().isoformat()
                hour = inputs.get("_hour", _dt.datetime.now(tz).hour)
                val = inputs.get("value")

                # History fallback: fill missing slots pre-queried by the manager
                for _slot in ("t1", "t2", "t3"):
                    _hist_val = inputs.get(f"_history_{_slot}")
                    if state[f"{_slot}_date"] != today and _hist_val is not None:
                        state[_slot] = float(_hist_val)
                        state[f"{_slot}_date"] = today

                if val is not None:
                    fval = self._to_num(val)
                    prev_value = state["last_value"]

                    slot_override = inputs.get("_slot")
                    if slot_override in ("t1", "t2", "t3"):
                        # Test override: inject slot value directly
                        state[slot_override] = fval
                        state[f"{slot_override}_date"] = today
                    else:
                        # Erste-Kreuzung: capture the value already on the bus AT the threshold
                        # hour (prev_value), not the triggering measurement (fval).
                        # Falls back to fval on cold start (no prior reading).
                        capture_val = prev_value if prev_value is not None else fval
                        if hour >= 7 and state["t1_date"] != today:
                            state["t1"] = capture_val
                            state["t1_date"] = today
                        if hour >= 14 and state["t2_date"] != today:
                            state["t2"] = capture_val
                            state["t2_date"] = today
                        if hour >= 21 and state["t3_date"] != today:
                            state["t3"] = capture_val
                            state["t3_date"] = today

                    # Update last_value AFTER slot capture so prev_value was valid at threshold time
                    state["last_value"] = fval

                # Calculate daily average once all three slots are captured for today
                if state["t1_date"] == today and state["t2_date"] == today and state["t3_date"] == today and state["daily_avg_date"] != today:
                    daily_avg = (state["t1"] + state["t2"] + 2 * state["t3"]) / 4
                    state["daily_avg"] = daily_avg
                    state["daily_avg_date"] = today
                    state["daily_temps"].append(daily_avg)
                    state["daily_temps"] = state["daily_temps"][-31:]
                    state["monthly_avg"] = sum(state["daily_temps"]) / len(state["daily_temps"])

                # Heating mode: ON below threshold, OFF at or above threshold + hysteresis
                ref_temp = state["daily_avg"]
                if ref_temp is not None:
                    if ref_temp < threshold:
                        state["heating_mode"] = 1
                    elif ref_temp >= threshold + hysteresis:
                        state["heating_mode"] = 0
                    # Between thresholds: maintain current state (hysteresis band)
                elif val is not None:
                    # No daily avg yet: immediate estimate from current value
                    state["heating_mode"] = 1 if self._to_num(val) < threshold else 0
                return {
                    "heating_mode": state["heating_mode"],
                    "daily_avg": state["daily_avg"],
                    "monthly_avg": state["monthly_avg"],
                    "t1": state["t1"],
                    "t2": state["t2"],
                    "t3": state["t3"],
                }

            case "min_max_tracker":
                state = self.hysteresis_state.setdefault(
                    node.id,
                    {
                        "abs_min": None,
                        "abs_max": None,
                        "day_min": None,
                        "day_max": None,
                        "last_day": None,
                        "week_min": None,
                        "week_max": None,
                        "last_week": None,
                        "month_min": None,
                        "month_max": None,
                        "last_month": None,
                        "year_min": None,
                        "year_max": None,
                        "last_year": None,
                        "initialized": False,
                    },
                )
                # Min/max periods, like consumption periods, belong to the
                # configured application timezone rather than the server
                # process timezone (usually UTC in Docker).
                try:
                    tz = _ZoneInfo(str(self.app_config.get("timezone", "Europe/Zurich")))
                except (ValueError, ZoneInfoNotFoundError):
                    tz = _ZoneInfo("Europe/Zurich")
                today = _datetime.now(tz).date()
                day_key = today.isoformat()
                week_key = f"{today.isocalendar()[0]}-W{today.isocalendar()[1]:02d}"
                month_key = f"{today.year}-{today.month:02d}"
                year_key = str(today.year)
                # Period resets FIRST — so seeds applied afterwards survive the next call
                if state["last_day"] != day_key:
                    state["day_min"] = state["day_max"] = None
                    state["last_day"] = day_key
                if state["last_week"] != week_key:
                    state["week_min"] = state["week_max"] = None
                    state["last_week"] = week_key
                if state["last_month"] != month_key:
                    state["month_min"] = state["month_max"] = None
                    state["last_month"] = month_key
                if state["last_year"] != year_key:
                    state["year_min"] = state["year_max"] = None
                    state["last_year"] = year_key
                # Apply seed values AFTER resets (once, e.g. migrated from predecessor system)
                if not state["initialized"]:
                    for key, cfg_key in [
                        ("abs_min", "init_abs_min"),
                        ("abs_max", "init_abs_max"),
                        ("day_min", "init_day_min"),
                        ("day_max", "init_day_max"),
                        ("month_min", "init_month_min"),
                        ("month_max", "init_month_max"),
                        ("year_min", "init_year_min"),
                        ("year_max", "init_year_max"),
                    ]:
                        v = d.get(cfg_key)
                        if v not in (None, ""):
                            state[key] = float(v)
                    state["initialized"] = True
                val = inputs.get("value")
                if val is not None:
                    fval = self._to_num(val)
                    for mn_key, mx_key in [
                        ("abs_min", "abs_max"),
                        ("day_min", "day_max"),
                        ("week_min", "week_max"),
                        ("month_min", "month_max"),
                        ("year_min", "year_max"),
                    ]:
                        state[mn_key] = fval if state[mn_key] is None else min(state[mn_key], fval)
                        state[mx_key] = fval if state[mx_key] is None else max(state[mx_key], fval)
                return {
                    "min_daily": state["day_min"],
                    "max_daily": state["day_max"],
                    "min_weekly": state["week_min"],
                    "max_weekly": state["week_max"],
                    "min_monthly": state["month_min"],
                    "max_monthly": state["month_max"],
                    "min_yearly": state["year_min"],
                    "max_yearly": state["year_max"],
                    "min_abs": state["abs_min"],
                    "max_abs": state["abs_max"],
                }

            case "avg_multi":
                import datetime as _dt

                state = self.hysteresis_state.setdefault(node.id, {"samples": []})
                count = max(2, min(20, int(d.get("input_count", 2))))
                # Collect all non-None inputs
                values: list[float] = []
                for i in range(1, count + 1):
                    v = inputs.get(f"in_{i}")
                    if v is not None:
                        values.append(self._to_num(v))
                if values:
                    current_avg: float | None = sum(values) / len(values)
                    now_utc = _dt.datetime.now(_dt.UTC)
                    state["samples"].append([now_utc.isoformat(), current_avg])
                    # Keep the 365-day window bounded even for high-frequency inputs.
                    cutoff_iso = (now_utc - _dt.timedelta(days=365)).isoformat()
                    state["samples"] = [s for s in state["samples"] if s[0] >= cutoff_iso]
                    if len(state["samples"]) > _AVG_MULTI_MAX_SAMPLES:
                        state["samples"] = state["samples"][-_AVG_MULTI_MAX_SAMPLES:]
                else:
                    current_avg = None
                # Compute moving averages for each time window
                _WINDOWS = {
                    "avg_1m": 60,
                    "avg_1h": 3_600,
                    "avg_1d": 86_400,
                    "avg_7d": 604_800,
                    "avg_14d": 1_209_600,
                    "avg_30d": 2_592_000,
                    "avg_180d": 15_552_000,
                    "avg_365d": 31_536_000,
                }
                now_utc2 = _dt.datetime.now(_dt.UTC)
                result: dict[str, Any] = {"avg": round(current_avg, 6) if current_avg is not None else None}
                for key, seconds in _WINDOWS.items():
                    cutoff = (now_utc2 - _dt.timedelta(seconds=seconds)).isoformat()
                    window_vals = [s[1] for s in state["samples"] if s[0] >= cutoff]
                    result[key] = round(sum(window_vals) / len(window_vals), 6) if window_vals else None
                return result

            case "sensor_watchdog":
                now = _datetime.now(_UTC)
                state = self.hysteresis_state.setdefault(node.id, {"last_seen": {}, "stale": {}, "last_fault_notified": {}})
                last_seen = state.setdefault("last_seen", {})
                stale = state.setdefault("stale", {})
                last_fault_notified = state.setdefault("last_fault_notified", {})
                watched = self._load_rule_list(d.get("inputs"))[:10] or [{}]

                result: dict[str, Any] = {}
                fault_index: int | None = None
                fault_label = ""
                for i, cfg in enumerate(watched, start=1):
                    key = str(i)
                    value = inputs.get(f"in_{i}")
                    # A ``datapoint_read`` upstream re-supplies its current value on
                    # *every* graph execution (event-driven, cron, this node's own
                    # watchdog loop — see LogicManager's "seed all datapoint_read
                    # nodes from registry"), not only when its datapoint actually
                    # received a new telegram. "value is not None" is therefore
                    # always true once a sensor has ever reported anything, which
                    # would permanently defeat staleness detection. Only the
                    # upstream's "changed" signal (wired to in_{i}_changed) means a
                    # fresh telegram genuinely arrived this tick.
                    changed_now = bool(inputs.get(f"in_{i}_changed"))
                    if changed_now:
                        last_seen[key] = now.isoformat()

                    timeout_s = max(1.0, self._to_num(cfg.get("timeout_s", 60), default=60.0))
                    repeat_s = max(0.0, self._to_num(cfg.get("repeat_s", 0), default=0.0))
                    seen_iso = last_seen.get(key)
                    if seen_iso is None:
                        # No baseline yet — LogicManager seeds this during graph
                        # initialization; treat an unexpected gap as "just seen"
                        # so a freshly added input still gets its full grace
                        # period instead of firing immediately.
                        last_seen[key] = now.isoformat()
                        elapsed_s = 0.0
                    else:
                        elapsed_s = (now - _datetime.fromisoformat(seen_iso)).total_seconds()

                    is_stale_now = elapsed_s >= timeout_s
                    was_stale = bool(stale.get(key))
                    is_onset = is_stale_now and not was_stale
                    is_due_repeat = False
                    if is_stale_now and was_stale and repeat_s > 0:
                        notified_iso = last_fault_notified.get(key)
                        is_due_repeat = notified_iso is None or (now - _datetime.fromisoformat(notified_iso)).total_seconds() >= repeat_s
                    if (is_onset or is_due_repeat) and fault_index is None:
                        fault_index = i
                        fault_label = cfg.get("label") or f"Eingang {i}"
                        last_fault_notified[key] = now.isoformat()
                    stale[key] = is_stale_now

                    # While stale, keep re-asserting the fault value every tick
                    # (a held level, self-healing if a downstream sink lost it)
                    # rather than only on the onset tick — the onset itself is
                    # separately reported once via fault_text/fault_trigger below.
                    if is_stale_now:
                        result[f"out_{i}"] = cfg.get("fault_value")
                    elif value is not None:
                        result[f"out_{i}"] = value

                if fault_index is not None:
                    result["fault_text"] = f"Keine Daten von {fault_label}"
                    result["fault_trigger"] = True
                return result

            case "alarm_ack":
                # State machine in obs/logic/alarm_ack.py (#1588). Repetitions go
                # out only on the block's own scheduler run ("_tick", set by
                # LogicManager._alarm_ack_loop), where its notification is fresh.
                # Its edges count only on values that arrived in this run: a
                # cached alarm level taken over in a run started by another
                # object would use up the edge where no notification can go out.
                state = self.hysteresis_state.setdefault(node.id, {})
                arrived = self.event_input_handles.get(node.id, set()) if self.event_input_handles is not None else None
                pulse_only, pulse_fired = self._alarm_pulse_input(node.id, self._run_outputs)
                ack_pulse_fired = self._alarm_pulse_input(node.id, self._run_outputs, "ack")[1]
                return alarm_ack.evaluate(
                    d,
                    inputs,
                    state,
                    _datetime.now(_UTC),
                    tick=bool(inputs.get("_tick")),
                    arrived=arrived,
                    level_alarm=self._alarm_input_is_level(node.id, self._run_outputs),
                    pulse_alarm=pulse_only,
                    pulse_fired=pulse_fired,
                    ack_pulse_fired=ack_pulse_fired,
                )

            case "consumption_counter":
                state = self.hysteresis_state.setdefault(
                    node.id,
                    {
                        "last_value": None,
                        "pending_low": None,
                        "daily": 0.0,
                        "prev_daily": 0.0,
                        "last_day": None,
                        "weekly": 0.0,
                        "prev_weekly": 0.0,
                        "last_week": None,
                        "monthly": 0.0,
                        "prev_monthly": 0.0,
                        "last_month": None,
                        "yearly": 0.0,
                        "prev_yearly": 0.0,
                        "last_year": None,
                        "initialized": False,
                    },
                )
                # Consumption periods belong to the configured application timezone,
                # not the timezone of the server process (usually UTC in Docker).
                try:
                    tz = _ZoneInfo(str(self.app_config.get("timezone", "Europe/Zurich")))
                except (ValueError, ZoneInfoNotFoundError):
                    tz = _ZoneInfo("Europe/Zurich")
                today = _datetime.now(tz).date()
                day_key = today.isoformat()
                week_key = f"{today.isocalendar()[0]}-W{today.isocalendar()[1]:02d}"
                month_key = f"{today.year}-{today.month:02d}"
                year_key = str(today.year)
                # Period resets FIRST (save previous period total before clearing)
                if state["last_day"] != day_key:
                    state["prev_daily"] = state["daily"]
                    state["daily"] = 0.0
                    state["last_day"] = day_key
                if state["last_week"] != week_key:
                    state["prev_weekly"] = state["weekly"]
                    state["weekly"] = 0.0
                    state["last_week"] = week_key
                if state["last_month"] != month_key:
                    state["prev_monthly"] = state["monthly"]
                    state["monthly"] = 0.0
                    state["last_month"] = month_key
                if state["last_year"] != year_key:
                    state["prev_yearly"] = state["yearly"]
                    state["yearly"] = 0.0
                    state["last_year"] = year_key
                # Apply seed values AFTER resets (once, e.g. migrated from predecessor system)
                if not state["initialized"]:
                    v_meter = d.get("init_meter")
                    if v_meter not in (None, ""):
                        state["last_value"] = float(v_meter)
                    for key, cfg_key in [
                        ("daily", "init_daily"),
                        ("weekly", "init_weekly"),
                        ("monthly", "init_monthly"),
                        ("yearly", "init_yearly"),
                    ]:
                        v = d.get(cfg_key)
                        if v not in (None, ""):
                            state[key] = float(v)
                    state["initialized"] = True
                # Only a finite numeric reading is a sample (#1471): coercing
                # "" or text to 0.0 would make the next real reading count in full.
                fval = self._finite_meter_reading(inputs.get("value"))
                if fval is not None:
                    delta = self._consumption_delta(state, fval)
                    state["daily"] += delta
                    state["weekly"] += delta
                    state["monthly"] += delta
                    state["yearly"] += delta
                return {
                    "daily": state["daily"],
                    "weekly": state["weekly"],
                    "monthly": state["monthly"],
                    "yearly": state["yearly"],
                    "prev_daily": state["prev_daily"],
                    "prev_weekly": state["prev_weekly"],
                    "prev_monthly": state["prev_monthly"],
                    "prev_yearly": state["prev_yearly"],
                }

            case "hems_surplus":
                # Control engine lives in obs/logic/hems_surplus.py; the per-node
                # state is volatile (never persisted) so a restart begins safe.
                # The engine returns only what it sends this tick; the graph sees
                # every level output at its current value plus which ones were
                # sent. A trigger output is an event: present only when sent.
                state = self.hysteresis_state.setdefault(node.id, {})
                if self.run_tag is not None and state.get(_HEMS_RUN) != self.run_tag:
                    # The state before this run's first tick, to be restored if
                    # the run is made obsolete before it could write anything.
                    state[_HEMS_UNDO] = copy.deepcopy({k: v for k, v in state.items() if k not in (_HEMS_UNDO, _HEMS_RUN)})
                    state[_HEMS_RUN] = self.run_tag
                emitted = hems_surplus.evaluate(d, inputs, state, hems_clock(), node.id)
                triggers = hems_surplus.trigger_output_handles(d)
                levels = {k: v for k, v in state.get("last_out", {}).items() if k not in triggers}
                return {**levels, **emitted, "_emitted": sorted(emitted)}

            case "ical":
                # The raw iCal text is pre-fetched by LogicManager and stored in
                # hysteresis_state[node.id]["raw"] before each executor run.
                import json as _json_ic
                import re as _re_ic

                hyst_node = self.hysteresis_state.setdefault(node.id, {})
                raw_text: str = hyst_node.get("raw", "")
                filters_json = (d.get("filters") or "[]").strip()
                try:
                    filters: list[dict] = _json_ic.loads(filters_json) if filters_json else []
                    if not isinstance(filters, list):
                        filters = []
                except (_json_ic.JSONDecodeError, TypeError):
                    filters = []

                out: dict[str, Any] = {"raw": raw_text}

                if not raw_text:
                    for i in range(len(filters)):
                        out[f"f{i}_array"] = []
                        out[f"f{i}_next_date"] = None
                        out[f"f{i}_tomorrow"] = False
                        out[f"f{i}_today"] = False
                    return out

                cache_key: tuple[str, str, str] | None = None
                try:
                    import datetime as _dt_ic
                    from zoneinfo import ZoneInfo as _ZI

                    from icalendar import Calendar as _ICal

                    try:
                        import recurring_ical_events as _rie

                        _HAS_RIE = True
                    except ImportError:
                        _HAS_RIE = False

                    tz_name = self.app_config.get("timezone", "Europe/Zurich")
                    tz = _ZI(tz_name)
                    today = _datetime.now(tz).date()
                    cache_key = (filters_json, tz_name, today.isoformat())
                    cached = self.ical_result_cache.get(node.id)
                    if (
                        isinstance(cached, dict)
                        and cached.get("raw") is raw_text
                        and cached.get("key") == cache_key
                        and isinstance(cached.get("outputs"), dict)
                    ):
                        cached_outputs = cached["outputs"]
                        out.update(cached_outputs if self.ical_cache_outputs_owned else copy.deepcopy(cached_outputs))
                        return out

                    tomorrow = today + _dt_ic.timedelta(days=1)
                    window_end = today + _dt_ic.timedelta(days=365)

                    # Some generators produce malformed property names (e.g.
                    # X-WR-TIMEZONE','EUROPE/BERLIN: from steffisburg.ch).
                    # icalendar v7 is strict and raises on these lines.
                    # Strip them so the rest of the file parses correctly.
                    _clean_lines = []
                    for _ln in raw_text.splitlines(keepends=True):
                        _prop = _re_ic.split(r"[;:]", _ln, maxsplit=1)[0]
                        if _re_ic.search(r"['\"]", _prop):
                            logger.debug("ical node %s: skipping malformed line %r", node.id[:8], _ln.rstrip())
                            continue
                        _clean_lines.append(_ln)
                    cal = _ICal.from_ical("".join(_clean_lines))

                    if _HAS_RIE:
                        raw_events = _rie.of(cal).between(today, window_end)
                    else:
                        raw_events = [c for c in cal.walk() if c.name == "VEVENT"]

                    def _event_to_row(ev: Any) -> tuple[_dt_ic.date, list] | None:  # type: ignore[return]
                        dtstart = ev.get("DTSTART")
                        if dtstart is None:
                            return None
                        dtend = ev.get("DTEND")
                        start_raw = dtstart.dt
                        end_raw = dtend.dt if dtend else start_raw

                        if isinstance(start_raw, _dt_ic.datetime):
                            if start_raw.tzinfo is not None:
                                start_raw = start_raw.astimezone(tz)
                            event_date = start_raw.date()
                            start_time = start_raw.strftime("%H:%M")
                        else:
                            event_date = start_raw
                            start_time = ""

                        if isinstance(end_raw, _dt_ic.datetime):
                            if end_raw.tzinfo is not None:
                                end_raw = end_raw.astimezone(tz)
                            end_time = end_raw.strftime("%H:%M")
                        else:
                            end_time = ""

                        summary = str(ev.get("SUMMARY", "") or "")
                        location = str(ev.get("LOCATION", "") or "")
                        description = str(ev.get("DESCRIPTION", "") or "")
                        return event_date, [event_date.isoformat(), start_time, end_time, summary, location, description]

                    event_rows: list[tuple[_dt_ic.date, list]] = []
                    for ev in raw_events:
                        r = _event_to_row(ev)
                        if r:
                            event_rows.append(r)
                    event_rows.sort(key=lambda x: x[0])

                    _FIELD_IDX = {"summary": 3, "location": 4, "description": 5}

                    def _matches(row_data: list, flt: dict) -> bool:
                        case_sensitive = bool(flt.get("case_sensitive", False))
                        flags = 0 if case_sensitive else _re_ic.IGNORECASE
                        field_logic = str(flt.get("field_logic", "or")).lower()

                        def _pat_matches(pattern: str, text: str) -> bool:
                            if not pattern:
                                return True  # empty pattern = ignore this field
                            try:
                                return bool(_re_ic.search(pattern, text, flags))
                            except _re_ic.error:
                                needle = pattern if case_sensitive else pattern.lower()
                                haystack = text if case_sensitive else text.lower()
                                return needle in haystack

                        # New format: per-field patterns
                        if any(k in flt for k in ("summary_pattern", "location_pattern", "description_pattern")):
                            checks = [
                                (flt.get("summary_pattern") or "", row_data[3]),
                                (flt.get("location_pattern") or "", row_data[4]),
                                (flt.get("description_pattern") or "", row_data[5]),
                            ]
                            active = [(pat, val) for pat, val in checks if pat]
                            if not active:
                                return True  # all patterns empty = match all
                            if field_logic == "and":
                                return all(_pat_matches(p, v) for p, v in active)
                            return any(_pat_matches(p, v) for p, v in active)

                        # Legacy format: single pattern across selected fields
                        pattern = str(flt.get("pattern") or "")
                        if not pattern:
                            return True
                        fields = flt.get("fields") or ["summary"]
                        match_all = bool(flt.get("match_all_fields", False))
                        active_fields = [f for f in fields if f in _FIELD_IDX]
                        if not active_fields:
                            return False
                        results = [_pat_matches(pattern, row_data[_FIELD_IDX[f]]) for f in active_fields]
                        return all(results) if match_all else any(results)

                    for i, flt in enumerate(filters):
                        matching = [(ev_date, row) for ev_date, row in event_rows if _matches(row, flt)]
                        future = [(ev_date, row) for ev_date, row in matching if ev_date >= today]
                        out[f"f{i}_array"] = [row for _, row in future]
                        out[f"f{i}_next_date"] = future[0][0].isoformat() if future else None
                        out[f"f{i}_today"] = any(ev_date == today for ev_date, _ in matching)
                        out[f"f{i}_tomorrow"] = any(ev_date == tomorrow for ev_date, _ in matching)

                except ImportError as exc:
                    logger.warning("ical node %s: missing library — %s", node.id[:8], exc)
                except Exception:
                    logger.exception("ical node %s: parse error", node.id[:8])
                    for i in range(len(filters)):
                        out.setdefault(f"f{i}_array", [])
                        out.setdefault(f"f{i}_next_date", None)
                        out.setdefault(f"f{i}_today", False)
                        out.setdefault(f"f{i}_tomorrow", False)

                if cache_key is not None:
                    self.ical_result_cache[node.id] = {
                        "raw": raw_text,
                        "key": cache_key,
                        "outputs": copy.deepcopy({key: value for key, value in out.items() if key != "raw"}),
                    }
                return out

            case _:
                logger.debug("Unknown node type: %s", t)
                return {}

    @staticmethod
    def _variable_debug_ports(resolved: list[str], templates: list[str], issues: list[str]) -> dict[str, Any]:
        """Debug ports for the config panel: resolved paths and variable issues.

        Emitted only when a path actually used variables (or something went
        wrong) so blocks without variables keep their previous outputs.
        """
        ports: dict[str, Any] = {}
        if any(str(t).strip() != r for t, r in zip(templates, resolved, strict=False)) or issues:
            ports["_resolved_paths"] = resolved
            ports["_path_templates"] = [str(t).strip() for t in templates]
        if issues:
            ports["_issues"] = issues
        return ports

    @staticmethod
    def _xml_find_text(root: Any, xpath: str, issues: list[str]) -> str | None:
        """``root.find(xpath)`` text; an invalid XPath yields ``None`` plus an issue instead of aborting."""
        try:
            el = root.find(xpath)
        except (SyntaxError, KeyError, ValueError, TypeError) as exc:
            issues.append(f"invalid XPath '{xpath}': {exc}")
            return None
        return (el.text or "").strip() if el is not None else None

    @staticmethod
    def _json_extract(obj: Any, path: str) -> Any:
        """Extract a value from a nested dict/list using dotted-notation path.

        Supports:
          "key"           → obj["key"]
          "parent.child"  → obj["parent"]["child"]
          "items.0.name"  → obj["items"][0]["name"]
          "a[0].b"        → obj["a"][0]["b"]  (bracket notation normalised)
        """
        # Normalise array brackets: "items[0]" → "items.0"
        path = re.sub(r"\[(\d+)\]", r".\1", path)
        parts = [p for p in path.split(".") if p]
        current = obj
        for part in parts:
            if isinstance(current, dict):
                current = current[part]
            elif isinstance(current, (list, tuple)):
                current = current[int(part)]
            else:
                raise TypeError(f"Cannot traverse {type(current).__name__} with key '{part}'")
        return current

    def _eval_merge(self, node: LogicNode, inputs: dict[str, Any]) -> Any:
        """Route whichever wired input last produced a new value to ``out``.

        The graph is fully re-evaluated every tick, so every wired input has a
        current value on every pass — "last changed wins" therefore needs
        persisted per-input state (like ``hysteresis``) to detect which input
        actually changed *this* tick, rather than always picking a fixed port.
        If several inputs change in the same tick, the highest port number
        wins. Before any input has ever changed, the first wired input that
        currently has a value is used.
        """
        d = node.data
        count = max(2, min(30, int(d.get("input_count", 2))))
        port_ids = [f"in{i}" for i in range(1, count + 1)]
        state = self.hysteresis_state.get(node.id, {})
        prev_values: dict[str, Any] = state.get("values", {})
        active = state.get("active")

        wired = [p for p in port_ids if p in inputs]
        changed = [p for p in wired if inputs[p] is not None and (p not in prev_values or not self._values_equal(prev_values[p], inputs[p]))]
        if changed:
            active = changed[-1]  # highest port number among those changed this tick
        elif active not in wired or inputs.get(active) is None:
            active = None

        if active is None:
            active = next((p for p in wired if inputs[p] is not None), None)

        self.hysteresis_state[node.id] = {
            "values": {p: inputs[p] for p in wired},
            "active": active,
        }
        return inputs.get(active) if active is not None else None

    def _collect_gate_inputs(self, inputs: dict[str, Any], d: dict[str, Any], only_ports: set[str] | None = None) -> list[bool]:
        """Collect all active gate inputs with per-input negation applied.

        Port naming: in1, in2, in3, … up to input_count.
        Negation config: "negate_in1", "negate_in2", …
        ``only_ports`` restricts the result to the named ports (used by blocks
        that count only wired inputs instead of treating them as False).
        """
        count = max(2, min(30, int(d.get("input_count", 2))))
        vals: list[bool] = []
        for i in range(1, count + 1):
            port_id = f"in{i}"
            if only_ports is not None and port_id not in only_ports:
                continue
            v = self._to_bool(inputs.get(port_id))
            if d.get(f"negate_{port_id}"):
                v = not v
            vals.append(v)
        return vals

    def _eval_math_rules(self, inputs: dict[str, Any], d: dict[str, Any]) -> dict[str, Any]:
        """Run the rules of a math_rules block top to bottom and return the last result.

        Every run starts at rule 1 with the current inputs; ``x`` is the result
        of the rule directly before. A rule that cannot be calculated fails the
        whole block, so ``result`` is absent and never a partial value.
        """
        expressions = math_rules.expressions(d)
        if not expressions:
            raise ExecutionError("No calculation rule configured")

        ports = {f"in{i}" for i in range(1, math_rules.input_count(d) + 1)}
        result: Any = None
        for number, expression in enumerate(expressions, start=1):
            try:
                names = math_rules.names(expression)
            except ValueError as exc:
                raise ExecutionError(f"Rule {number}: Formula error: {exc}") from exc
            # Checked before evaluating: "1 or in11" would hide the bad reference.
            invalid = sorted(n for n in names if (n == "x" and number == 1) or (re.fullmatch(r"in\d+", n) and n not in ports))
            if invalid:
                raise ExecutionError(f"Rule {number}: not available: {', '.join(invalid)}")

            ctx: dict[str, Any] = {} if number == 1 else {"x": result}
            for name in sorted(names & ports):
                raw = inputs.get(name)
                value = None if raw is None else self._try_num(raw)
                if value is None or not math.isfinite(value):
                    # Usual until every object has sent its first value, so it is
                    # reported on the block without an error log entry per run.
                    return {"__error__": f"Rule {number}: {name} has no numeric value"}
                ctx[name] = value

            try:
                result = self._safe_eval(expression, ctx)
                usable = isinstance(result, (int, float)) and math.isfinite(result)
            except (ExecutionError, OverflowError) as exc:
                raise ExecutionError(f"Rule {number}: {exc}") from exc
            if not usable:
                raise ExecutionError(f"Rule {number}: the result is not a finite number")
        return {"result": result}

    @staticmethod
    def _round_half_up(x: Any, ndigits: int = 0) -> Any:
        """Round using ROUND_HALF_UP (mathematical rounding) via Decimal.

        Python's built-in round() uses banker's rounding (round-half-to-even)
        and is affected by float representation errors — e.g. round(21.16, 1)
        returns 21.1 because 21.16 is stored as 21.159999... in IEEE 754.
        This function converts via str(x) to avoid that issue.
        """
        try:
            d = Decimal(str(x))
            quant = Decimal(10) ** -ndigits
            result = float(d.quantize(quant, rounding=ROUND_HALF_UP))
            return int(result) if ndigits <= 0 else result
        except (InvalidOperation, TypeError):
            return round(x, ndigits)  # fallback

    @staticmethod
    def _validate_formula_ast(tree: ast.AST) -> None:
        """Allow only a constrained subset of expression AST nodes."""
        allowed_nodes = (
            ast.Expression,
            ast.BinOp,
            ast.UnaryOp,
            ast.BoolOp,
            ast.Compare,
            ast.Call,
            ast.Name,
            ast.Attribute,
            ast.Load,
            ast.Constant,
            ast.IfExp,
            ast.List,
            ast.Tuple,
            ast.Dict,
            ast.Subscript,
            ast.Slice,
            ast.Add,
            ast.Sub,
            ast.Mult,
            ast.Div,
            ast.FloorDiv,
            ast.Mod,
            ast.Pow,
            ast.UAdd,
            ast.USub,
            ast.And,
            ast.Or,
            ast.Not,
            ast.Eq,
            ast.NotEq,
            ast.Lt,
            ast.LtE,
            ast.Gt,
            ast.GtE,
            ast.In,
            ast.NotIn,
        )
        for node in ast.walk(tree):
            if not isinstance(node, allowed_nodes):
                raise ExecutionError(f"Formula contains disallowed syntax: {type(node).__name__}")
            if isinstance(node, ast.Attribute) and not (
                isinstance(node.value, ast.Name) and node.value.id == "math" and not node.attr.startswith("_")
            ):
                raise ExecutionError("Formula attribute access is not allowed")

    @staticmethod
    def _validate_script_ast(tree: ast.AST) -> None:
        """Disallow dangerous script syntax while preserving basic script support."""
        blocked = (
            ast.Import,
            ast.ImportFrom,
            ast.ClassDef,
            ast.FunctionDef,
            ast.AsyncFunctionDef,
            ast.Lambda,
            ast.Try,
            ast.With,
            ast.AsyncWith,
            ast.Global,
            ast.Nonlocal,
            ast.Raise,
            ast.Delete,
            ast.Yield,
            ast.YieldFrom,
            ast.Await,
        )
        for node in ast.walk(tree):
            if isinstance(node, blocked):
                raise ExecutionError(f"Script contains disallowed syntax: {type(node).__name__}")
            if isinstance(node, ast.Attribute) and not (
                isinstance(node.value, ast.Name) and node.value.id == "math" and not node.attr.startswith("_")
            ):
                raise ExecutionError("Script attribute access is not allowed")

    @staticmethod
    @lru_cache(maxsize=512)  # the same few formulas run on every event
    def _compile_formula(expr: str) -> CodeType:
        tree = ast.parse(expr, mode="eval")
        GraphExecutor._validate_formula_ast(tree)
        return compile(tree, "<formula>", "eval")

    @staticmethod
    def _safe_eval(expr: str, ctx: dict[str, Any]) -> Any:
        """Evaluate a math expression safely.

        Available: all math.* functions + abs, round, min, max + ctx variables.
        """
        allowed = {k: v for k, v in math.__dict__.items() if not k.startswith("_")}
        # Add Python builtins that are safe and useful in formulas.
        # Use _round_half_up instead of built-in round to get mathematical
        # rounding (0.5 always rounds up) rather than banker's rounding.
        allowed.update({"abs": abs, "round": GraphExecutor._round_half_up, "min": min, "max": max, "math": math})
        allowed.update(ctx)
        try:
            return eval(GraphExecutor._compile_formula(expr), {"__builtins__": {}}, allowed)
        except Exception as exc:
            raise ExecutionError(f"Formula error: {exc}") from exc

    @staticmethod
    def _run_script(script: str, inputs: dict[str, Any]) -> Any:
        """Run a restricted Python script."""
        local_ns: dict[str, Any] = {"inputs": inputs, "result": None, "math": math}
        try:
            tree = ast.parse(script, mode="exec")
            GraphExecutor._validate_script_ast(tree)
            exec(  # noqa: S102 -- the "python_script" node feature; AST-validated above and run with a locked-down __builtins__ dict
                compile(tree, "<script>", "exec"),
                {
                    "__builtins__": {
                        "range": range,
                        "len": len,
                        "int": int,
                        "float": float,
                        "str": str,
                        "bool": bool,
                        "abs": abs,
                        "min": min,
                        "max": max,
                        "round": GraphExecutor._round_half_up,
                        "math": math,
                    },
                },
                local_ns,
            )
            return local_ns.get("result")
        except Exception as exc:
            raise ExecutionError(f"Script error: {exc}") from exc
