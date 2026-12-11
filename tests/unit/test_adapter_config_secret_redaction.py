"""Schema-driven secret redaction of adapter configs (#1400).

Every adapter config field marked ``format: "password"`` is hidden from non-admin readers
and restored from the stored value whenever a client echoes the placeholder back.
"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import BaseModel, Field

import obs.adapters.go2rtc.adapter
import obs.adapters.homeassistant.adapter
import obs.adapters.iobroker.adapter
import obs.adapters.knx.adapter
import obs.adapters.mqtt.adapter
import obs.adapters.snmp.adapter  # noqa: F401 — registers the adapter types used below
from obs.api.auth import Principal
from obs.api.v1 import adapters as adapters_api
from obs.api.v1.redaction import REDACTED, restore_redacted_fields, secret_field_names
from obs.db.database import Database

NOW = "2026-11-29T00:00:00+00:00"
ADMIN = Principal(subject="admin", type="user", is_admin=True)
ALICE = Principal(subject="alice", type="user", is_admin=False)

# adapter type -> (secret fields, config with every secret set)
CASES = {
    "IOBROKER": (
        ("password", "access_token"),
        {"host": "io", "username": "u", "password": "pw", "access_token": "tok"},
    ),
    "KNX": (
        ("knxkeys_password", "user_password", "device_authentication_password", "backbone_key"),
        {
            "knxkeys_password": "kp",
            "user_password": "up",
            "device_authentication_password": "dap",
            "backbone_key": "bk",
        },
    ),
    "MQTT": (("password",), {"host": "mq", "username": "u", "password": "pw"}),
    "SNMP": (("auth_key", "priv_key"), {"security_name": "s", "auth_key": "ak", "priv_key": "pk"}),
    "HOME_ASSISTANT": (("token",), {"host": "ha", "token": "LLAT"}),
    "GO2RTC": (("password",), {"host": "g2", "username": "u", "password": "pw"}),
}
ADAPTER_TYPES = list(CASES)


def _redacted(adapter_type: str) -> dict:
    fields, config = CASES[adapter_type]
    return {key: REDACTED if key in fields else value for key, value in config.items()}


@pytest.fixture
async def db() -> Database:
    database = Database(":memory:")
    await database.connect()
    try:
        yield database
    finally:
        await database.disconnect()


@pytest.fixture
def no_runtime(monkeypatch):
    monkeypatch.setattr(adapters_api.adapter_registry, "get_instance_by_id", lambda _id: None)
    monkeypatch.setattr(adapters_api.adapter_registry, "stop_instance", AsyncMock())


async def _instance(db: Database, adapter_type: str, config: dict) -> uuid.UUID:
    instance_id = uuid.uuid4()
    await db.execute_and_commit(
        "INSERT INTO adapter_instances (id, adapter_type, name, config, enabled, created_at, updated_at) VALUES (?, ?, ?, ?, 0, ?, ?)",
        (str(instance_id), adapter_type, f"{adapter_type}-{instance_id}", json.dumps(config), NOW, NOW),
    )
    return instance_id


async def _grant(db: Database, instance_id: uuid.UUID, role: str = "guest") -> None:
    await db.execute_and_commit(
        """INSERT INTO authz_node_roles (principal_type, principal_id, node_type, node_id, role, effect)
           VALUES ('user', 'alice', 'adapter_instance', ?, ?, 'allow')""",
        (str(instance_id), role),
    )


async def _stored(db: Database, instance_id: uuid.UUID) -> dict:
    row = await db.fetchone("SELECT config FROM adapter_instances WHERE id=?", (str(instance_id),))
    return json.loads(row["config"])


# ---------------------------------------------------------------------------
# Field discovery
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("adapter_type", ADAPTER_TYPES)
def test_secret_fields_come_from_the_config_schema(adapter_type):
    assert adapters_api._secret_config_fields(adapter_type) == CASES[adapter_type][0]


def test_unregistered_or_secret_free_types_have_no_secret_fields():
    assert adapters_api._secret_config_fields("NOT_REGISTERED") == ()
    assert secret_field_names(None) == ()


def test_secret_field_names_ignores_other_schema_extras():
    class Model(BaseModel):
        plain: str = ""
        hinted: str = Field(default="", json_schema_extra={"format": "uri"})
        secret: str = Field(default="", json_schema_extra={"format": "password"})
        dynamic: str = Field(default="", json_schema_extra=lambda schema: None)

    assert secret_field_names(Model) == ("secret",)


# ---------------------------------------------------------------------------
# Redact on read
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("adapter_type", ADAPTER_TYPES)
async def test_delegated_reader_sees_placeholders(db, no_runtime, adapter_type):
    instance_id = await _instance(db, adapter_type, CASES[adapter_type][1])
    await _grant(db, instance_id)

    listed = await adapters_api.list_instances(_user=ALICE, db=db)
    assert [item.config for item in listed] == [_redacted(adapter_type)]
    one = await adapters_api.get_instance(instance_id, _user=ALICE, db=db)
    assert one.config == _redacted(adapter_type)


@pytest.mark.parametrize("adapter_type", ADAPTER_TYPES)
async def test_admin_sees_the_real_values(db, no_runtime, adapter_type):
    instance_id = await _instance(db, adapter_type, CASES[adapter_type][1])

    one = await adapters_api.get_instance(instance_id, _user=ADMIN, db=db)
    assert one.config == CASES[adapter_type][1]


async def test_empty_secrets_stay_visible_as_unset(db, no_runtime):
    instance_id = await _instance(db, "MQTT", {"host": "mq", "password": None})
    await _grant(db, instance_id)

    one = await adapters_api.get_instance(instance_id, _user=ALICE, db=db)
    assert one.config == {"host": "mq", "password": None}


# ---------------------------------------------------------------------------
# Restore on write
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("adapter_type", ADAPTER_TYPES)
async def test_patch_with_placeholders_keeps_the_stored_secrets(db, no_runtime, adapter_type):
    stored = CASES[adapter_type][1]
    instance_id = await _instance(db, adapter_type, stored)

    await adapters_api.update_instance(
        instance_id,
        adapters_api.AdapterInstanceUpdate(config=_redacted(adapter_type), enabled=False),
        _user=ADMIN,
        db=db,
    )
    assert await _stored(db, instance_id) == stored


async def test_patch_with_a_new_secret_replaces_the_stored_one(db, no_runtime):
    instance_id = await _instance(db, "SNMP", CASES["SNMP"][1])

    await adapters_api.update_instance(
        instance_id,
        adapters_api.AdapterInstanceUpdate(config={"security_name": "s", "auth_key": "new", "priv_key": REDACTED}, enabled=False),
        _user=ADMIN,
        db=db,
    )
    assert await _stored(db, instance_id) == {"security_name": "s", "auth_key": "new", "priv_key": "pk"}


@pytest.mark.parametrize("adapter_type", ADAPTER_TYPES)
async def test_connection_test_uses_the_stored_secrets(monkeypatch, db, adapter_type):
    stored = CASES[adapter_type][1]
    instance_id = await _instance(db, adapter_type, stored)
    seen: dict = {}
    real_cls = adapters_api.adapter_registry.get_class(adapter_type)

    class Probe:
        config_schema = real_cls.config_schema

        def __init__(self, event_bus, config):
            seen.update(config)
            self.connected = True

        async def connect(self):
            pass

        async def disconnect(self):
            pass

    monkeypatch.setattr(adapters_api.adapter_registry, "get_class", lambda _t: Probe)
    result = await adapters_api.test_instance(
        instance_id,
        adapters_api.TestRequest(config=_redacted(adapter_type)),
        request=SimpleNamespace(state=SimpleNamespace()),
        _user=ADMIN,
        db=db,
    )
    assert result.success is True
    assert seen == stored


@pytest.mark.parametrize("adapter_type", ADAPTER_TYPES)
async def test_legacy_type_config_hides_and_keeps_the_secrets(db, adapter_type):
    stored = CASES[adapter_type][1]
    await adapters_api.update_adapter_config(adapter_type, adapters_api.ConfigPatch(config=stored), _user="admin", db=db)

    read = await adapters_api.get_adapter_config(adapter_type, _user="viewer", db=db)
    assert read.config == _redacted(adapter_type)

    written = await adapters_api.update_adapter_config(adapter_type, adapters_api.ConfigPatch(config=_redacted(adapter_type)), _user="admin", db=db)
    assert written.config == stored
    row = await db.fetchone("SELECT config FROM adapter_configs WHERE adapter_type=?", (adapter_type,))
    assert json.loads(row["config"]) == stored


async def test_legacy_type_config_without_stored_row_drops_the_placeholder(db):
    written = await adapters_api.update_adapter_config(
        "MQTT", adapters_api.ConfigPatch(config={"host": "mq", "password": REDACTED}), _user="admin", db=db
    )
    assert written.config == {"host": "mq"}


def test_restore_redacted_fields_only_touches_placeholders_of_secret_fields():
    stored = {"password": "pw", "token": "tok"}
    incoming = {"password": REDACTED, "token": "new", "note": REDACTED, "missing": REDACTED}
    assert restore_redacted_fields(stored, incoming, ("password", "token", "missing")) == {
        "password": "pw",
        "token": "new",
        "note": REDACTED,
    }
