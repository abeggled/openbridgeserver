"""The ping OBS builds is what the telemetry server accepts (issue #1235).

``telemetry-ping.schema.json`` is a copy of ``telemetry/ping.schema.json`` in
open-bridge-project/openbridge-www, which the server validates every ping against. Change
both together, the server first.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

jsonschema = pytest.importorskip("jsonschema")

from obs.telemetry import payload
from obs.telemetry.identity import new_installation_id

SCHEMA = json.loads((Path(__file__).parent / "telemetry-ping.schema.json").read_text(encoding="utf-8"))
VALIDATOR = jsonschema.Draft202012Validator(SCHEMA)


def test_schema_is_valid_and_lists_exactly_the_allowed_keys():
    jsonschema.Draft202012Validator.check_schema(SCHEMA)
    assert set(SCHEMA["required"]) == payload.ALLOWED_KEYS
    assert set(SCHEMA["properties"]) == payload.ALLOWED_KEYS | {"features"}
    assert SCHEMA["additionalProperties"] is False


@pytest.mark.parametrize("version", ["2026.12.0", "2026.12.0-RC1", "nightly-20261201-abcdef1", "dev-version"])
def test_basic_payload_matches_the_schema(version):
    VALIDATOR.validate(payload.collect_basic_payload(new_installation_id(), version))


def test_features_schema_matches_the_code():
    features = SCHEMA["properties"]["features"]
    assert set(features["properties"]) == set(features["required"]) == payload.ALLOWED_FEATURE_KEYS
    assert features["additionalProperties"] is False
    assert features["properties"]["datapoints_bucket"]["enum"] == [label for _, label in payload.DATAPOINT_BUCKETS] + [payload.DATAPOINT_BUCKET_TOP]
    assert features["properties"]["logic_graphs_bucket"]["enum"] == [label for _, label in payload.LOGIC_GRAPH_BUCKETS] + [
        payload.LOGIC_GRAPH_BUCKET_TOP
    ]


@pytest.mark.parametrize("backend", ["sqlite", "influxdb", "timescaledb", "none"])
def test_full_payload_matches_the_schema(backend):
    full = payload.collect_basic_payload(new_installation_id(), "2026.12.0")
    full["features"] = payload.build_features_payload(
        adapter_types=["KNX", "MODBUS_TCP", "HOME_ASSISTANT"], datapoints=5, history_backend=backend, logic_graphs=0
    )
    VALIDATOR.validate(full)
