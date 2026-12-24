"""Config import migrates Trigger expressions of exports before format 6 (#1567)."""

from __future__ import annotations

import json
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from obs.api.v1 import config as config_api
from tests.unit.test_coverage_config_ringbuffer_misc import _DbStub, _make_config_export, _RegistryStub


def _graph(cron):
    return config_api.ExportedLogicGraph(
        id=str(uuid.uuid4()),
        name="Morgens",
        description="",
        enabled=True,
        flow_data={"nodes": [{"id": "t", "type": "timer_cron", "position": {"x": 0, "y": 0}, "data": {"cron": cron}}], "edges": []},
    )


def test_export_carries_format_6():
    assert config_api._EXPORT_VERSION == "6"


@pytest.mark.parametrize(
    ("version", "predates"),
    [("1", True), ("5", True), ("6", False), ("7", False), ("test", False), ("1.0.0", False), ("٥", False)],
)
def test_export_predates_cron_dialect(version, predates):
    assert config_api._export_predates_cron_dialect(version) is predates


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("version", "stored"),
    [
        ("5", "*/15 * * * *"),  # croniter 6.2 read 59/15 as every 15 minutes
        ("6", "59/15 * * * *"),  # already the dialect: minute 59
    ],
)
async def test_import_stores_the_expression_in_the_dialect(monkeypatch, version, stored):
    monkeypatch.setattr(config_api, "get_registry", lambda: _RegistryStub())
    db = _DbStub(fetchone_result=None)
    with (
        patch("obs.adapters.registry.stop_all", new_callable=AsyncMock),
        patch("obs.adapters.registry.start_all", new_callable=AsyncMock),
        patch("obs.core.event_bus.get_event_bus", return_value=MagicMock()),
        patch("obs.adapters.registry.get_all_instances", return_value={}),
        patch("obs.logic.manager.get_logic_manager") as mock_lm,
    ):
        mock_lm.return_value.reload = AsyncMock()
        body = _make_config_export(obs_version=version, logic_graphs=[_graph("59/15 * * * *")])
        result = await config_api.import_config(body=body, _user="u", db=db)

    assert result.logic_graphs_created == 1
    [insert] = [params for query, params in db.committed if "INSERT INTO logic_graphs" in query]
    assert json.loads(insert[4])["nodes"][0]["data"]["cron"] == stored


@pytest.mark.asyncio
@pytest.mark.parametrize(("version", "rejected"), [("5", True), ("6", False)])
async def test_import_keeps_a_trigger_croniter_rejected_off(monkeypatch, version, rejected):
    monkeypatch.setattr(config_api, "get_registry", lambda: _RegistryStub())
    db = _DbStub(fetchone_result=None)
    with (
        patch("obs.adapters.registry.stop_all", new_callable=AsyncMock),
        patch("obs.adapters.registry.start_all", new_callable=AsyncMock),
        patch("obs.core.event_bus.get_event_bus", return_value=MagicMock()),
        patch("obs.adapters.registry.get_all_instances", return_value={}),
        patch("obs.logic.manager.get_logic_manager") as mock_lm,
    ):
        mock_lm.return_value.reload = AsyncMock()
        body = _make_config_export(obs_version=version, logic_graphs=[_graph("0 7 12 * * mon")])
        await config_api.import_config(body=body, _user="u", db=db)

    [insert] = [params for query, params in db.committed if "INSERT INTO logic_graphs" in query]
    data = json.loads(insert[4])["nodes"][0]["data"]
    assert ("cron_rejected" in data) is rejected and data["cron"] == "0 7 12 * * mon"
