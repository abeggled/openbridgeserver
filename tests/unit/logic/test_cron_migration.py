"""Migration of stored cron expressions to the OBS cron dialect (#1567).

Oracle: ``fixtures/cron_croniter62_golden.json`` holds the fire times croniter
6.2.4 — the version of release 2026.11.0 — computed for each expression
(``tools/generate_cron_migration_golden.py``). A migrated expression must fire at
exactly those times under the croniter installed now.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path

import pytest

from obs.logic.cron_dialect import croniter_expression
from obs.logic.cron_migration import (
    REJECTED_KEY,
    CronMigration,
    FlowCronChange,
    LegacyCronError,
    UnmigratableCronError,
    is_rejected,
    legacy_schedule,
    log_changes,
    migrate_expression,
    migrate_flow,
    migrate_flow_model,
)
from obs.logic.models import FlowData

GOLDEN = json.loads((Path(__file__).parent / "fixtures" / "cron_croniter62_golden.json").read_text())
START = datetime.fromisoformat(GOLDEN["start"])
CASES = GOLDEN["cases"]


def _fires(expression: str, count: int) -> list[str]:
    from croniter import croniter

    iterator = croniter(croniter_expression(expression), START)
    return [iterator.get_next(datetime).isoformat() for _ in range(count)]


def test_golden_file_comes_from_croniter_6_2():
    assert GOLDEN["croniter"].startswith("6.2.")
    assert len(CASES) > 400


@pytest.mark.parametrize("case", [case for case in CASES if case["fires"] is not None], ids=lambda case: case["expression"])
def test_migrated_expression_keeps_the_croniter_6_2_schedule(case):
    migration = migrate_expression(case["expression"])
    if migration.problem is not None:
        # Only L, W and # are accepted by croniter 6.2 and outside the dialect.
        assert migration.migrated is None
        assert "has no counterpart" in migration.problem
        with pytest.raises(UnmigratableCronError):
            legacy_schedule(case["expression"])
        return
    assert _fires(migration.migrated or case["expression"], len(case["fires"])) == case["fires"]


@pytest.mark.parametrize("case", [case for case in CASES if case["fires"] is None], ids=lambda case: case["expression"])
def test_an_expression_croniter_6_2_could_not_fire_stays_as_it_is(case):
    assert migrate_expression(case["expression"]).migrated is None


@pytest.mark.parametrize(
    ("expression", "migrated"),
    [
        ("0 7 * * *", None),
        ("*/5 8-18 * * 1-5", None),
        ("0 0 * * 7", None),
        ("59/15 * * * *", "*/15 * * * *"),
        ("50-10/15 * * * *", "6,50 * * * *"),
        ("0 0 */5 * 0-6", "0 0 */5 * *"),
        ("*/15 * * * * *", "* */15 * * * *"),
        ("0 0 1 1 * 0 *", "0 0 1 1 *"),
        ("@daily", "0 0 * * *"),
        ("0 0 ? * 1", "0 0 * * 1"),
        ("0 0 0-5 * * 0", "0 0 1-5 * *"),
        ("0 8 * * 0,6 30", "30 0 8 * * 0,6"),
        ("0 0 1,31 * * 30", "30 0 0 1,31 * *"),
    ],
)
def test_migration_examples(expression, migrated):
    assert migrate_expression(expression) == CronMigration(expression, migrated)


@pytest.mark.parametrize(
    ("expression", "problem"),
    [
        ("0 0 L * *", "has no counterpart"),
        ("0 0 15W * *", "has no counterpart"),
        ("0 0 * * 5#3", "has no counterpart"),
        ("0 0 * * L5", "has no counterpart"),
        ("H * * * *", "hashed value"),
        ("0 0 1 1 * 0 2099", "restricted year"),
        ("61 * * * *", "croniter 6.2 rejected it"),
        ("0 0 0-5 * *", "croniter 6.2 rejected it"),
        ("x * * * *", "croniter 6.2 rejected it"),
        ("*/0 * * * *", "croniter 6.2 rejected it"),
        ("-1 * * * *", "croniter 6.2 rejected it"),
        ("0 0 1? * *", "croniter 6.2 rejected it"),
        ("70-80 * * * *", "croniter 6.2 rejected it"),
        ("* * * *", "croniter 6.2 rejected it"),
        (None, "croniter 6.2 rejected it"),
        ("0 7 * * \u00b2", "croniter 6.2 rejected it"),  # "²".isdigit(), but int("²") fails
        ("*/\u00b2 * * * *", "croniter 6.2 rejected it"),
    ],
)
def test_expressions_that_stay(expression, problem):
    migration = migrate_expression(expression)
    assert migration.migrated is None
    assert problem in migration.problem


@pytest.mark.parametrize(
    ("expression", "rejected"),
    [
        ("0 7 12 * * mon", True),  # croniter 6.2: "mon" in the second field; the dialect: Mondays 12:07:00
        ("0 0 0-5 * *", False),  # rejected by both
        ("61 * * * *", False),
        ("0 7 * * *", False),
    ],
)
def test_an_expression_only_the_dialect_reads_stays_off(expression, rejected):
    migration = migrate_expression(expression)
    assert migration.migrated is None and migration.rejected is rejected
    assert ("stays off until it is corrected" in (migration.problem or "")) is rejected


@pytest.mark.parametrize(
    ("data", "rejected"),
    [
        ({"cron": "0 7 12 * * mon", REJECTED_KEY: "0 7 12 * * mon"}, True),
        ({"cron": "0 7 12 * * 1", REJECTED_KEY: "0 7 12 * * mon"}, False),  # corrected
        ({"cron": "0 7 12 * * mon"}, False),  # written in the dialect, never rejected
        ({REJECTED_KEY: None}, False),
        (None, False),
    ],
)
def test_is_rejected(data, rejected):
    assert is_rejected(data) is rejected


def test_legacy_errors_are_distinct():
    with pytest.raises(LegacyCronError):
        legacy_schedule("61 * * * *")
    with pytest.raises(UnmigratableCronError):
        legacy_schedule("0 0 L * *")


def _flow():
    return {
        "nodes": [
            {"id": "keep", "type": "timer_cron", "data": {"cron": "0 7 * * *"}},
            {"id": "move", "type": "timer_cron", "data": {"cron": "59/15 * * * *"}},
            {"id": "last", "type": "timer_cron", "data": {"cron": "0 0 L * *"}},
            {"id": "off", "type": "timer_cron", "data": {"cron": "0 7 12 * * mon"}},
            {"id": "default", "type": "timer_cron", "data": {}},
            {"id": "nodata", "type": "timer_cron"},
            {"id": "other", "type": "const", "data": {"cron": "59/15 * * * *"}},
            "not a node",
        ],
        "edges": [],
    }


def test_migrate_flow_rewrites_in_place_and_reports():
    flow = _flow()
    changes = migrate_flow(flow)
    assert [change.node_id for change in changes] == ["move", "last", "off"]
    assert flow["nodes"][1]["data"]["cron"] == "*/15 * * * *"
    assert flow["nodes"][2]["data"] == {"cron": "0 0 L * *"}  # never fires either way: no mark
    assert flow["nodes"][3]["data"] == {"cron": "0 7 12 * * mon", REJECTED_KEY: "0 7 12 * * mon"}
    assert flow["nodes"][0]["data"] == {"cron": "0 7 * * *"}
    assert flow["nodes"][6]["data"]["cron"] == "59/15 * * * *"


@pytest.mark.parametrize("flow", [{}, {"nodes": "x"}])
def test_migrate_flow_without_a_node_list(flow):
    assert migrate_flow(flow) == []


def test_migrate_flow_model():
    raw = _flow()
    raw["nodes"] = [{**node, "position": {"x": 0, "y": 0}, "data": node.get("data", {})} for node in raw["nodes"] if isinstance(node, dict)]
    flow = FlowData.model_validate(raw)
    changes = migrate_flow_model(flow)
    assert [change.node_id for change in changes] == ["move", "last", "off"]
    assert flow.nodes[1].data["cron"] == "*/15 * * * *"
    assert flow.nodes[3].data[REJECTED_KEY] == "0 7 12 * * mon"


def test_log_changes(caplog):
    changes = [
        FlowCronChange("move", CronMigration("59/15 * * * *", "*/15 * * * *")),
        FlowCronChange("last", CronMigration("0 0 L * *", None, "L has no counterpart")),
    ]
    with caplog.at_level(logging.INFO, logger="obs.logic.cron_migration"):
        log_changes("graph-1 (Morgens)", changes)
    info, warning = caplog.records
    assert info.levelno == logging.INFO
    assert "'59/15 * * * *' -> '*/15 * * * *'" in info.getMessage()
    assert warning.levelno == logging.WARNING
    assert "graph-1 (Morgens)" in warning.getMessage()
    assert "L has no counterpart" in warning.getMessage()
