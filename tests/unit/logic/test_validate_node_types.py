"""Unit tests for rejecting unknown Logic node types on save (#1517)."""

from __future__ import annotations

import json

import pytest
from fastapi import HTTPException

from obs.api.v1.logic import _stored_node_types, _validate_node_types
from obs.logic.models import FlowData
from obs.logic.validation import validate_node_types


def _flow(*types: str) -> FlowData:
    return FlowData.model_validate(
        {"nodes": [{"id": f"n{i}", "type": node_type, "position": {"x": 0, "y": 0}} for i, node_type in enumerate(types)], "edges": []}
    )


def _row(flow_data: str | None) -> dict:
    return {"id": "g1", "flow_data": flow_data}


def test_known_types_and_missing_node_placeholders_pass():
    validate_node_types(_flow("and", "datapoint_read", "missing_node"))


def test_unknown_types_are_named_sorted_once_with_the_catalogue_endpoint():
    with pytest.raises(ValueError) as exc:
        validate_node_types(_flow("zz_typo", "and", "aa_invented", "zz_typo"))

    assert str(exc.value) == "Unknown node type(s): 'aa_invented', 'zz_typo'. Valid types are listed by GET /api/v1/logic/node-types"


def test_tolerated_types_pass_but_other_unknown_types_still_fail():
    validate_node_types(_flow("legacy_block", "and"), tolerated={"legacy_block"})

    with pytest.raises(ValueError, match="'new_typo'"):
        validate_node_types(_flow("legacy_block", "new_typo"), tolerated={"legacy_block"})


def test_stored_node_types_reads_the_types_of_a_stored_flow():
    stored = {"nodes": [{"id": "a", "type": "legacy_block", "position": {"x": 0, "y": 0}}], "edges": []}

    assert _stored_node_types(_row(json.dumps(stored))) == {"legacy_block"}
    assert _stored_node_types(_row(None)) == set()


def test_stored_node_types_tolerates_nothing_when_the_stored_flow_is_corrupt():
    assert _stored_node_types(_row("not-json")) == set()
    assert _stored_node_types(_row(json.dumps({"nodes": [{"id": "a"}]}))) == set()


def test_api_helper_without_stored_row_rejects_with_422():
    with pytest.raises(HTTPException) as exc:
        _validate_node_types(_flow("legacy_block"))

    assert exc.value.status_code == 422
    assert "'legacy_block'" in exc.value.detail


def test_api_helper_tolerates_the_stored_rows_own_types():
    stored = {"nodes": [{"id": "a", "type": "legacy_block", "position": {"x": 0, "y": 0}}], "edges": []}

    _validate_node_types(_flow("legacy_block", "and"), _row(json.dumps(stored)))
