"""DB migration v58: Trigger expressions into the OBS cron dialect (#1567)."""

from __future__ import annotations

import json
import logging

import pytest

from obs.db.database import MIGRATIONS, Database, _migration_v58_cron_dialect

NOW = "2026-11-15T00:00:00+00:00"


def _flow(*crons):
    return {
        "nodes": [
            {"id": f"n{index}", "type": "timer_cron", "position": {"x": 0, "y": 0}, "data": {"cron": cron}} for index, cron in enumerate(crons)
        ],
        "edges": [],
    }


async def _insert(db: Database, graph_id: str, flow_data: str, enabled: int = 1) -> None:
    await db.execute_and_commit(
        "INSERT INTO logic_graphs (id, name, enabled, flow_data, created_at, updated_at) VALUES (?,?,?,?,?,?)",
        (graph_id, f"Blatt {graph_id}", enabled, flow_data, NOW, NOW),
    )


async def _flow_of(db: Database, graph_id: str):
    row = await db.fetchone("SELECT flow_data, updated_at FROM logic_graphs WHERE id=?", (graph_id,))
    return json.loads(row["flow_data"]), row["updated_at"]


def test_v58_is_registered_last():
    assert MIGRATIONS[-1] == (58, _migration_v58_cron_dialect)


@pytest.mark.asyncio
async def test_v58_rewrites_enabled_and_disabled_sheets(caplog):
    db = Database(":memory:")
    await db.connect()
    try:
        await _insert(db, "on-graph", json.dumps(_flow("59/15 * * * *", "0 7 * * *")))
        await _insert(db, "off-graph", json.dumps(_flow("*/15 * * * * *")), enabled=0)
        await _insert(db, "same-graph", json.dumps(_flow("0 7 * * *")))
        await _insert(db, "l-graph", json.dumps(_flow("0 0 L * *")))
        await _insert(db, "digit-graph", json.dumps(_flow("0 7 * * \u00b2")), enabled=0)
        await _insert(db, "year-graph", json.dumps(_flow("0 12 31-0 * * 0 *", "0 12 0 * * 0 *")))
        await _insert(db, "broken-graph", "{not json")
        await _insert(db, "list-graph", "[]")

        with caplog.at_level(logging.INFO, logger="obs.logic.cron_migration"):
            await _migration_v58_cron_dialect(db.conn)
        await db.conn.commit()

        flow, updated_at = await _flow_of(db, "on-graph")
        assert [node["data"]["cron"] for node in flow["nodes"]] == ["*/15 * * * *", "0 7 * * *"]
        assert updated_at == NOW  # a migration, no user edit
        flow, _ = await _flow_of(db, "off-graph")
        assert flow["nodes"][0]["data"]["cron"] == "* */15 * * * *"
        flow, _ = await _flow_of(db, "same-graph")
        assert flow["nodes"][0]["data"]["cron"] == "0 7 * * *"
        flow, _ = await _flow_of(db, "l-graph")
        assert flow["nodes"][0]["data"]["cron"] == "0 0 L * *"
        flow, _ = await _flow_of(db, "digit-graph")
        assert flow["nodes"][0]["data"]["cron"] == "0 7 * * \u00b2"  # left as it is, no crash
        flow, _ = await _flow_of(db, "year-graph")
        # Day 0 is day 1 only with six fields: with a year field it is out of range.
        assert [node["data"]["cron"] for node in flow["nodes"]] == ["0 12 31 * *", "0 12 0 * * 0 *"]
        row = await db.fetchone("SELECT flow_data FROM logic_graphs WHERE id='broken-graph'")
        assert row["flow_data"] == "{not json"

        messages = [record.getMessage() for record in caplog.records]
        assert any("on-graph (Blatt on-graph)" in message and "'59/15 * * * *' -> '*/15 * * * *'" in message for message in messages)
        assert any("l-graph" in message and "left unchanged" in message for message in messages)
        assert any("digit-graph" in message and "croniter 6.2 rejected it" in message for message in messages)
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_v58_skips_a_schema_without_logic_sheets():
    db = Database(":memory:")
    await db.connect()
    try:
        await db.conn.execute("DROP TABLE logic_graphs")
        await _migration_v58_cron_dialect(db.conn)
    finally:
        await db.disconnect()
