"""Coverage tests for:
- obs/api/v1/adapters.py
- obs/api/v1/hierarchy.py
- obs/adapters/iobroker/adapter.py
- obs/logic/manager.py
"""

from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

# ---------------------------------------------------------------------------
# Shared helpers / stubs
# ---------------------------------------------------------------------------


class _Row(dict):
    """dict subclass that mimics sqlite3.Row attribute access used in tests."""

    def __getitem__(self, k):
        return super().__getitem__(k)

    def keys(self):
        return super().keys()


def _row(**kwargs) -> _Row:
    return _Row(kwargs)


class _DbStub:
    """Minimal async DB stub."""

    def __init__(self, rows=None, one=None):
        self._rows = rows or []
        self._one = one
        self.committed = []
        self._fetchone_seq: list | None = None

    def set_fetchone_sequence(self, seq: list):
        self._fetchone_seq = list(seq)

    async def fetchone(self, query, params=()):
        if self._fetchone_seq is not None:
            return self._fetchone_seq.pop(0)
        return self._one

    async def fetchall(self, query, params=()):
        return list(self._rows)

    async def execute_and_commit(self, query, params=()):
        self.committed.append((query, params))

    async def execute(self, query, params=()):
        self.committed.append(("execute", query, params))

    @asynccontextmanager
    async def transaction(self):
        yield

    async def commit(self):
        pass

    async def executemany(self, query, params_list):
        self.committed.append(("executemany", query))


def _inst_row(*, adapter_type="KNX", name="Test", enabled=1, config=None, iid=None):
    iid = iid or str(uuid.uuid4())
    now = "2024-01-01T00:00:00+00:00"
    return _row(
        id=iid,
        adapter_type=adapter_type,
        name=name,
        config=json.dumps(config or {}),
        enabled=enabled,
        created_at=now,
        updated_at=now,
    )


# ============================================================================
# obs/api/v1/adapters.py tests
# ============================================================================


class TestInstanceOut:
    """Tests for the _instance_out helper and instance listing."""

    def test_instance_out_no_instance(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: None)
        row = _inst_row()
        result = adp_api._instance_out(row, None, privileged=True)
        assert result.running is False
        assert result.connected is False
        assert result.registered is False
        assert result.severity == "ok"
        assert result.bindings == 0

    def test_instance_out_redacts_message_provider_secrets(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.redaction import REDACTED

        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: None)
        row = _inst_row(
            adapter_type="MESSAGE",
            config={
                "providers": {
                    "pushover": {
                        "enabled": True,
                        "api_token": "pushover-token",
                        "targets": {"ops": {"user_key": "pushover-user"}},
                    },
                    "telegram": {
                        "enabled": True,
                        "bot_token": "telegram-token",
                        "targets": {"ops": {"chat_id": "telegram-chat"}},
                    },
                    "seven.io": {
                        "enabled": True,
                        "api_key": "sevenio-key",
                        "sender": "OpenBridge",
                        "targets": {"ops": {"to": "+49123456789"}},
                    },
                }
            },
        )

        result = adp_api._instance_out(row, None, privileged=True)

        assert result.config["providers"]["pushover"]["api_token"] == REDACTED
        assert result.config["providers"]["pushover"]["targets"]["ops"]["user_key"] == REDACTED
        assert result.config["providers"]["telegram"]["bot_token"] == REDACTED
        assert result.config["providers"]["telegram"]["targets"]["ops"]["chat_id"] == REDACTED
        assert result.config["providers"]["seven.io"]["api_key"] == REDACTED
        assert result.config["providers"]["seven.io"]["targets"]["ops"]["to"] == REDACTED
        assert result.config["providers"]["seven.io"]["sender"] == "OpenBridge"

    def test_instance_out_with_instance(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        mock_cls = MagicMock()
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: mock_cls)
        inst = MagicMock()
        inst.connected = True
        inst.last_severity = "warning"
        inst.last_detail = "some detail"
        inst.last_detail_code = "knxTunnelOverload"
        inst.last_detail_params = {}
        inst.get_bindings.return_value = [1, 2, 3]
        row = _inst_row()
        result = adp_api._instance_out(row, inst, privileged=True)
        assert result.running is True
        assert result.connected is True
        assert result.severity == "warning"
        assert result.status_detail == "some detail"
        assert result.status_detail_code == "knxTunnelOverload"
        assert result.bindings == 3

    @pytest.mark.asyncio
    async def test_list_instances(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        row = _inst_row()
        db = _DbStub(rows=[row])
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: None)
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: None)
        result = await adp_api.list_instances(db=db, _user="admin")
        assert isinstance(result, list)
        assert len(result) == 1

    @pytest.mark.asyncio
    async def test_list_instances_empty(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        db = _DbStub(rows=[])
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: None)
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: None)
        result = await adp_api.list_instances(db=db, _user="admin")
        assert result == []


def _fake_adapter_cls(*, connect_raises=False, connected=False):
    """A minimal adapter class for driving the connection-test endpoints (issue #779)."""

    class _Fake:
        config_schema = staticmethod(lambda **_kw: None)

        def __init__(self, event_bus=None, config=None):
            self.connected = connected

        async def connect(self):
            if connect_raises:
                raise RuntimeError("boom")

        async def disconnect(self):
            return None

    return _Fake


class TestConnectionTestEndpoints:
    """Cover the TestResult code paths of the two connection-test endpoints."""

    @pytest.mark.asyncio
    async def test_instance_connect_failed_emits_code(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: _fake_adapter_cls(connected=False))
        # Skip the 5 s poll: deadline=0+5, first check returns 999 → loop exits immediately.
        loop = MagicMock()
        loop.time = MagicMock(side_effect=[0.0, 999.0, 999.0])
        monkeypatch.setattr(adp_api.asyncio, "get_event_loop", lambda: loop)

        db = _DbStub(one=_inst_row(adapter_type="MQTT"))
        result = await adp_api.test_instance(instance_id=uuid.uuid4(), body=None, _user="admin", db=db)
        assert result.success is False
        assert result.detail_code == "connectFailed"

    @pytest.mark.asyncio
    async def test_adapter_type_connect_exception_keeps_raw_detail(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: _fake_adapter_cls(connect_raises=True))
        body = adp_api.TestRequest(config={})
        result = await adp_api.test_adapter(adapter_type="MQTT", body=body, _user="admin")
        assert result.success is False
        assert result.detail_code is None  # dynamic exception text → no code
        assert "boom" in result.detail


class TestCreateInstance:
    @pytest.mark.asyncio
    async def test_create_instance_unknown_type(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import AdapterInstanceCreate

        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: None)
        body = AdapterInstanceCreate(adapter_type="UNKNOWN", name="test")
        with pytest.raises(HTTPException) as exc_info:
            await adp_api.create_instance(body=body, db=_DbStub(), _user="admin")
        assert exc_info.value.status_code == 422

    @pytest.mark.asyncio
    async def test_create_instance_invalid_config(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import AdapterInstanceCreate

        mock_cls = MagicMock()
        mock_cls.config_schema.side_effect = Exception("bad config")
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: mock_cls)
        body = AdapterInstanceCreate(adapter_type="SOME_TYPE", name="test", config={"bad": "val"})
        with pytest.raises(HTTPException) as exc_info:
            await adp_api.create_instance(body=body, db=_DbStub(), _user="admin")
        assert exc_info.value.status_code == 422

    @pytest.mark.asyncio
    async def test_create_message_instance_rejects_redacted_secrets(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import AdapterInstanceCreate
        from obs.api.v1.redaction import REDACTED

        mock_cls = MagicMock()
        mock_cls.config_schema.return_value = MagicMock()
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: mock_cls)
        body = AdapterInstanceCreate(
            adapter_type="MESSAGE",
            name="copy",
            config={
                "providers": {
                    "pushover": {
                        "enabled": True,
                        "api_token": REDACTED,
                        "targets": {"ops": {"user_key": REDACTED}},
                    },
                }
            },
        )
        db = _DbStub()

        with pytest.raises(HTTPException) as exc_info:
            await adp_api.create_instance(body=body, db=db, _user="admin")
        assert exc_info.value.status_code == 422
        assert db.committed == []

    @pytest.mark.asyncio
    async def test_create_instance_success_disabled(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import AdapterInstanceCreate

        mock_cls = MagicMock()
        mock_cls.config_schema.return_value = MagicMock()
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: mock_cls)
        row = _inst_row(adapter_type="KNX", enabled=0)
        db = _DbStub(one=row)
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: None)
        body = AdapterInstanceCreate(adapter_type="KNX", name="test", enabled=False)
        result = await adp_api.create_instance(body=body, db=db, _user="admin")
        assert result is not None

    @pytest.mark.asyncio
    async def test_create_instance_enabled_starts_instance(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import AdapterInstanceCreate

        mock_cls = MagicMock()
        mock_cls.config_schema.return_value = MagicMock()
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: mock_cls)
        start_called = []

        async def _fake_start(iid, bus, db):
            start_called.append(iid)

        monkeypatch.setattr(adp_api.adapter_registry, "start_instance", _fake_start)
        row = _inst_row(adapter_type="KNX", enabled=1)
        db = _DbStub(one=row)
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: None)

        fake_bus = MagicMock()
        with patch("obs.core.event_bus.get_event_bus", return_value=fake_bus):
            body = AdapterInstanceCreate(adapter_type="KNX", name="test", enabled=True)
            result = await adp_api.create_instance(body=body, db=db, _user="admin")
        assert len(start_called) == 1
        assert result is not None

    @pytest.mark.asyncio
    async def test_create_instance_start_exception_ignored(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import AdapterInstanceCreate

        mock_cls = MagicMock()
        mock_cls.config_schema.return_value = MagicMock()
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: mock_cls)

        async def _fail_start(iid, bus, db):
            raise RuntimeError("connect failed")

        monkeypatch.setattr(adp_api.adapter_registry, "start_instance", _fail_start)
        row = _inst_row(adapter_type="KNX", enabled=1)
        db = _DbStub(one=row)
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: None)

        fake_bus = MagicMock()
        with patch("obs.core.event_bus.get_event_bus", return_value=fake_bus):
            body = AdapterInstanceCreate(adapter_type="KNX", name="test", enabled=True)
            # Should not raise — exception is suppressed
            result = await adp_api.create_instance(body=body, db=db, _user="admin")
        assert result is not None


class TestGetInstance:
    @pytest.mark.asyncio
    async def test_get_instance_not_found(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        db = _DbStub(one=None)
        with pytest.raises(HTTPException) as exc_info:
            await adp_api.get_instance(instance_id=uuid.uuid4(), db=db, _user="admin")
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_get_instance_success(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        row = _inst_row()
        db = _DbStub(one=row)
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: None)
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: None)
        result = await adp_api.get_instance(instance_id=uuid.UUID(row["id"]), db=db, _user="admin")
        assert str(result.id) == row["id"]


class TestUpdateInstance:
    @pytest.mark.asyncio
    async def test_update_instance_not_found(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import AdapterInstanceUpdate

        db = _DbStub(one=None)
        with pytest.raises(HTTPException) as exc_info:
            await adp_api.update_instance(
                instance_id=uuid.uuid4(),
                body=AdapterInstanceUpdate(name="new"),
                db=db,
                _user="admin",
            )
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_update_instance_config_validation_error(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import AdapterInstanceUpdate

        row = _inst_row()
        mock_cls = MagicMock()
        mock_cls.config_schema.side_effect = Exception("bad config")
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: mock_cls)
        db = _DbStub(one=row)
        with pytest.raises(HTTPException) as exc_info:
            await adp_api.update_instance(
                instance_id=uuid.UUID(row["id"]),
                body=AdapterInstanceUpdate(config={"bad": True}),
                db=db,
                _user="admin",
            )
        assert exc_info.value.status_code == 422

    @pytest.mark.asyncio
    async def test_update_instance_enabled_restarts(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import AdapterInstanceUpdate

        row = _inst_row(enabled=1)
        mock_cls = MagicMock()
        mock_cls.config_schema.return_value = MagicMock()
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: mock_cls)
        restart_called = []

        async def _fake_restart(iid, bus, db):
            restart_called.append(iid)

        monkeypatch.setattr(adp_api.adapter_registry, "restart_instance", _fake_restart)
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: None)
        db = _DbStub(one=row)
        fake_bus = MagicMock()
        with patch("obs.core.event_bus.get_event_bus", return_value=fake_bus):
            result = await adp_api.update_instance(
                instance_id=uuid.UUID(row["id"]),
                body=AdapterInstanceUpdate(name="updated"),
                db=db,
                _user="admin",
            )
        assert len(restart_called) == 1
        assert result is not None

    @pytest.mark.asyncio
    async def test_update_instance_disabled_stops(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import AdapterInstanceUpdate

        row = _inst_row(enabled=1)
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: None)
        stop_called = []

        async def _fake_stop(iid):
            stop_called.append(iid)

        monkeypatch.setattr(adp_api.adapter_registry, "stop_instance", _fake_stop)
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: None)
        db = _DbStub(one=row)
        fake_bus = MagicMock()
        with patch("obs.core.event_bus.get_event_bus", return_value=fake_bus):
            await adp_api.update_instance(
                instance_id=uuid.UUID(row["id"]),
                body=AdapterInstanceUpdate(enabled=False),
                db=db,
                _user="admin",
            )
        assert len(stop_called) == 1

    @pytest.mark.asyncio
    async def test_update_message_instance_preserves_redacted_secrets(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import AdapterInstanceUpdate
        from obs.api.v1.redaction import REDACTED

        stored_config = {
            "providers": {
                "pushover": {
                    "enabled": True,
                    "api_token": "pushover-token",
                    "targets": {"ops": {"user_key": "pushover-user"}},
                },
                "telegram": {
                    "enabled": True,
                    "bot_token": "telegram-token",
                    "targets": {"ops": {"chat_id": "telegram-chat"}},
                },
                "seven.io": {
                    "enabled": True,
                    "api_key": "sevenio-key",
                    "targets": {"ops": {"to": "+49123456789"}},
                },
            }
        }
        incoming_config = {
            "providers": {
                "pushover": {
                    "enabled": True,
                    "api_token": REDACTED,
                    "targets": {"ops": {"user_key": REDACTED}},
                },
                "telegram": {
                    "enabled": True,
                    "bot_token": REDACTED,
                    "targets": {"ops": {"chat_id": REDACTED}},
                },
                "seven.io": {
                    "enabled": True,
                    "api_key": REDACTED,
                    "targets": {"ops": {"to": REDACTED}},
                },
            }
        }

        row = _inst_row(adapter_type="MESSAGE", enabled=0, config=stored_config)
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: None)
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: None)

        async def _fake_stop(iid):
            pass

        monkeypatch.setattr(adp_api.adapter_registry, "stop_instance", _fake_stop)
        db = _DbStub(one=row)

        await adp_api.update_instance(
            instance_id=uuid.UUID(row["id"]),
            body=AdapterInstanceUpdate(config=incoming_config),
            db=db,
            _user="admin",
        )

        saved_config = json.loads(db.committed[0][1][1])
        assert saved_config["providers"]["pushover"]["api_token"] == "pushover-token"
        assert saved_config["providers"]["pushover"]["targets"]["ops"]["user_key"] == "pushover-user"
        assert saved_config["providers"]["telegram"]["bot_token"] == "telegram-token"
        assert saved_config["providers"]["telegram"]["targets"]["ops"]["chat_id"] == "telegram-chat"
        assert saved_config["providers"]["seven.io"]["api_key"] == "sevenio-key"
        assert saved_config["providers"]["seven.io"]["targets"]["ops"]["to"] == "+49123456789"

    @pytest.mark.asyncio
    async def test_update_message_instance_preserves_redacted_target_secrets_when_renamed(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import AdapterInstanceUpdate
        from obs.api.v1.redaction import REDACTED

        stored_config = {
            "providers": {
                "pushover": {
                    "enabled": True,
                    "api_token": "pushover-token",
                    "targets": {"ops": {"user_key": "pushover-user"}},
                },
                "telegram": {
                    "enabled": True,
                    "bot_token": "telegram-token",
                    "targets": {"ops": {"chat_id": "telegram-chat"}},
                },
                "seven.io": {
                    "enabled": True,
                    "api_key": "sevenio-key",
                    "targets": {"ops": {"to": "+49123456789", "channel": "sms"}},
                },
            }
        }
        incoming_config = {
            "providers": {
                "pushover": {
                    "enabled": True,
                    "api_token": REDACTED,
                    "targets": {"oncall": {"user_key": REDACTED}},
                },
                "telegram": {
                    "enabled": True,
                    "bot_token": REDACTED,
                    "targets": {"oncall": {"chat_id": REDACTED}},
                },
                "seven.io": {
                    "enabled": True,
                    "api_key": REDACTED,
                    "targets": {"oncall": {"to": REDACTED, "channel": "voice"}},
                },
            }
        }

        row = _inst_row(adapter_type="MESSAGE", enabled=0, config=stored_config)
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: None)
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: None)

        async def _fake_stop(iid):
            pass

        monkeypatch.setattr(adp_api.adapter_registry, "stop_instance", _fake_stop)
        db = _DbStub(one=row)

        await adp_api.update_instance(
            instance_id=uuid.UUID(row["id"]),
            body=AdapterInstanceUpdate(config=incoming_config),
            db=db,
            _user="admin",
        )

        saved_config = json.loads(db.committed[0][1][1])
        assert saved_config["providers"]["pushover"]["targets"]["oncall"]["user_key"] == "pushover-user"
        assert saved_config["providers"]["telegram"]["targets"]["oncall"]["chat_id"] == "telegram-chat"
        assert saved_config["providers"]["seven.io"]["targets"]["oncall"]["to"] == "+49123456789"
        assert saved_config["providers"]["seven.io"]["targets"]["oncall"]["channel"] == "voice"

    @pytest.mark.asyncio
    async def test_update_message_instance_rejects_unresolvable_redacted_target_secrets(self, monkeypatch):
        """Multi-target rename with REDACTED secrets must be rejected (422), not silently saved."""
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import AdapterInstanceUpdate
        from obs.api.v1.redaction import REDACTED

        stored_config = {
            "providers": {
                "pushover": {
                    "enabled": True,
                    "api_token": "pushover-token",
                    "targets": {
                        "ops": {"user_key": "ops-user"},
                        "dev": {"user_key": "dev-user"},
                    },
                }
            }
        }
        incoming_config = {
            "providers": {
                "pushover": {
                    "enabled": True,
                    "api_token": REDACTED,
                    "targets": {
                        "oncall": {"user_key": REDACTED},
                        "developers": {"user_key": REDACTED},
                    },
                }
            }
        }

        row = _inst_row(adapter_type="MESSAGE", enabled=0, config=stored_config)
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: None)
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: None)

        async def _fake_stop(iid):
            pass

        monkeypatch.setattr(adp_api.adapter_registry, "stop_instance", _fake_stop)
        db = _DbStub(one=row)

        with pytest.raises(HTTPException) as exc_info:
            await adp_api.update_instance(
                instance_id=uuid.UUID(row["id"]),
                body=AdapterInstanceUpdate(config=incoming_config),
                db=db,
                _user="admin",
            )
        assert exc_info.value.status_code == 422

    @pytest.mark.asyncio
    async def test_update_message_instance_rejects_multiple_renamed_redacted_targets(self, monkeypatch):
        """Multi-rename with ambiguous REDACTED secrets must be rejected (422), not silently saved."""
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import AdapterInstanceUpdate
        from obs.api.v1.redaction import REDACTED

        stored_config = {
            "providers": {
                "pushover": {
                    "enabled": True,
                    "api_token": "pushover-token",
                    "targets": {
                        "ops": {"user_key": "ops-user"},
                        "dev": {"user_key": "dev-user"},
                    },
                }
            }
        }
        incoming_config = {
            "providers": {
                "pushover": {
                    "enabled": True,
                    "api_token": REDACTED,
                    "targets": {
                        "oncall": {"user_key": REDACTED},
                        "developers": {"user_key": REDACTED},
                        "new": {"user_key": "new-user"},
                    },
                }
            }
        }

        row = _inst_row(adapter_type="MESSAGE", enabled=0, config=stored_config)
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: None)
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: None)

        async def _fake_stop(iid):
            pass

        monkeypatch.setattr(adp_api.adapter_registry, "stop_instance", _fake_stop)
        db = _DbStub(one=row)

        with pytest.raises(HTTPException) as exc_info:
            await adp_api.update_instance(
                instance_id=uuid.UUID(row["id"]),
                body=AdapterInstanceUpdate(config=incoming_config),
                db=db,
                _user="admin",
            )
        assert exc_info.value.status_code == 422

    @pytest.mark.asyncio
    async def test_multi_rename_rejects_ambiguous_redacted_target_secrets(self, monkeypatch):
        """FIFO matching would swap secrets when admin renames targets in a different order than stored;
        the ambiguous multi-rename must be rejected (422) rather than silently saving wrong secrets."""
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import AdapterInstanceUpdate
        from obs.api.v1.redaction import REDACTED

        stored_config = {
            "providers": {
                "pushover": {
                    "enabled": True,
                    "api_token": "pushover-token",
                    "targets": {
                        "ops": {"user_key": "ops-user"},
                        "dev": {"user_key": "dev-user"},
                    },
                }
            }
        }
        incoming_config = {
            "providers": {
                "pushover": {
                    "enabled": True,
                    "api_token": REDACTED,
                    "targets": {
                        "developers": {"user_key": REDACTED},
                        "oncall": {"user_key": REDACTED},
                    },
                }
            }
        }

        row = _inst_row(adapter_type="MESSAGE", enabled=0, config=stored_config)
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: None)
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: None)

        async def _fake_stop(iid):
            pass

        monkeypatch.setattr(adp_api.adapter_registry, "stop_instance", _fake_stop)
        db = _DbStub(one=row)

        with pytest.raises(HTTPException) as exc_info:
            await adp_api.update_instance(
                instance_id=uuid.UUID(row["id"]),
                body=AdapterInstanceUpdate(config=incoming_config),
                db=db,
                _user="admin",
            )
        assert exc_info.value.status_code == 422

    @pytest.mark.asyncio
    async def test_update_message_instance_rejects_ambiguous_redacted_target_after_multi_delete(self, monkeypatch):
        """Deleting multiple targets while adding a new one with REDACTED is ambiguous; must be rejected (422)."""
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import AdapterInstanceUpdate
        from obs.api.v1.redaction import REDACTED

        stored_config = {
            "providers": {
                "pushover": {
                    "enabled": True,
                    "api_token": "pushover-token",
                    "targets": {
                        "ops": {"user_key": "ops-user"},
                        "dev": {"user_key": "dev-user"},
                    },
                }
            }
        }
        incoming_config = {
            "providers": {
                "pushover": {
                    "enabled": True,
                    "api_token": REDACTED,
                    "targets": {
                        "developers": {"user_key": REDACTED},
                    },
                }
            }
        }

        row = _inst_row(adapter_type="MESSAGE", enabled=0, config=stored_config)
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: None)
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: None)

        async def _fake_stop(iid):
            pass

        monkeypatch.setattr(adp_api.adapter_registry, "stop_instance", _fake_stop)
        db = _DbStub(one=row)

        with pytest.raises(HTTPException) as exc_info:
            await adp_api.update_instance(
                instance_id=uuid.UUID(row["id"]),
                body=AdapterInstanceUpdate(config=incoming_config),
                db=db,
                _user="admin",
            )
        assert exc_info.value.status_code == 422

    @pytest.mark.asyncio
    async def test_update_onewire_instance_preserves_stored_aliases_over_stale_client_copy(self, monkeypatch):
        # `aliases` is maintained exclusively by onewire_set_alias() (binding-form
        # sensor scan), never by this form — an alias saved elsewhere after this
        # form was loaded must survive a subsequent general instance-settings save,
        # even though the client's own (now stale) copy still says otherwise.
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import AdapterInstanceUpdate

        stored_config = {"host": "localhost", "port": 4304, "aliases": {"28.AA": "Fresh Label"}}
        incoming_config = {"host": "localhost", "port": 4304, "aliases": {"28.AA": "Stale Label"}}
        row = _inst_row(adapter_type="ONEWIRE", enabled=0, config=stored_config)
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: None)
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: None)

        async def _fake_stop(iid):
            pass

        monkeypatch.setattr(adp_api.adapter_registry, "stop_instance", _fake_stop)
        db = _DbStub(one=row)

        await adp_api.update_instance(
            instance_id=uuid.UUID(row["id"]),
            body=AdapterInstanceUpdate(config=incoming_config),
            db=db,
            _user="admin",
        )

        saved_config = json.loads(db.committed[0][1][1])
        assert saved_config["aliases"] == {"28.AA": "Fresh Label"}

    @pytest.mark.asyncio
    async def test_update_onewire_instance_without_stored_aliases_drops_client_copy(self, monkeypatch):
        # A fresh instance with no aliases set yet — the client shouldn't be able
        # to introduce an aliases value through this form either.
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import AdapterInstanceUpdate

        stored_config = {"host": "localhost", "port": 4304}
        incoming_config = {"host": "localhost", "port": 4304, "aliases": {"28.AA": "Injected"}}
        row = _inst_row(adapter_type="ONEWIRE", enabled=0, config=stored_config)
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: None)
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: None)

        async def _fake_stop(iid):
            pass

        monkeypatch.setattr(adp_api.adapter_registry, "stop_instance", _fake_stop)
        db = _DbStub(one=row)

        await adp_api.update_instance(
            instance_id=uuid.UUID(row["id"]),
            body=AdapterInstanceUpdate(config=incoming_config),
            db=db,
            _user="admin",
        )

        saved_config = json.loads(db.committed[0][1][1])
        assert "aliases" not in saved_config


class TestDeleteInstance:
    @pytest.mark.asyncio
    async def test_delete_instance_not_found(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        db = _DbStub(one=None)
        with pytest.raises(HTTPException) as exc_info:
            await adp_api.delete_instance(instance_id=uuid.uuid4(), db=db, _user="admin")
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_delete_instance_success(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        row = _inst_row()

        async def _fake_stop(iid):
            pass

        monkeypatch.setattr(adp_api.adapter_registry, "stop_instance", _fake_stop)
        db = _DbStub(one=row)
        # Should not raise
        await adp_api.delete_instance(instance_id=uuid.UUID(row["id"]), db=db, _user="admin")
        assert len(db.committed) >= 2  # DELETE bindings + DELETE instance


class TestRestartInstance:
    @pytest.mark.asyncio
    async def test_restart_not_found(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        db = _DbStub(one=None)
        with pytest.raises(HTTPException) as exc_info:
            await adp_api.restart_instance_route(instance_id=uuid.uuid4(), db=db, _user="admin")
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_restart_calls_registry(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        row = _inst_row()
        restart_called = []

        async def _fake_restart(iid, bus, db):
            restart_called.append(iid)

        monkeypatch.setattr(adp_api.adapter_registry, "restart_instance", _fake_restart)
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: None)
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: None)
        db = _DbStub(one=row)
        fake_bus = MagicMock()
        with patch("obs.core.event_bus.get_event_bus", return_value=fake_bus):
            result = await adp_api.restart_instance_route(instance_id=uuid.UUID(row["id"]), db=db, _user="admin")
        assert len(restart_called) == 1
        assert result is not None


class TestTestInstance:
    @pytest.mark.asyncio
    async def test_test_instance_not_found(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        db = _DbStub(one=None)
        with pytest.raises(HTTPException) as exc_info:
            await adp_api.test_instance(instance_id=uuid.uuid4(), body=None, db=db, _user="admin")
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_test_instance_type_not_registered(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        row = _inst_row(adapter_type="UNKNOWN")
        db = _DbStub(one=row)
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: None)
        result = await adp_api.test_instance(instance_id=uuid.UUID(row["id"]), body=None, db=db, _user="admin")
        assert result.success is False

    @pytest.mark.asyncio
    async def test_test_instance_config_error(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        row = _inst_row()
        db = _DbStub(one=row)
        mock_cls = MagicMock()
        mock_cls.config_schema.side_effect = Exception("bad config")
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: mock_cls)
        result = await adp_api.test_instance(instance_id=uuid.UUID(row["id"]), body=None, db=db, _user="admin")
        assert result.success is False
        assert "Config-Fehler" in result.detail

    @pytest.mark.asyncio
    async def test_test_instance_connection_fails(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        row = _inst_row()
        db = _DbStub(one=row)
        mock_cls = MagicMock()
        mock_cls.config_schema.return_value = MagicMock()
        inst = MagicMock()
        inst.connect = AsyncMock(side_effect=RuntimeError("refused"))
        inst.disconnect = AsyncMock()
        mock_cls.return_value = inst
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: mock_cls)
        result = await adp_api.test_instance(instance_id=uuid.UUID(row["id"]), body=None, db=db, _user="admin")
        assert result.success is False


class TestListInstanceBindings:
    @pytest.mark.asyncio
    async def test_list_bindings_returns_entries(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        bid = str(uuid.uuid4())
        dpid = str(uuid.uuid4())
        binding_row = _row(
            id=bid,
            datapoint_id=dpid,
            dp_name="Temperatur",
            enabled=1,
            config=json.dumps({"group_address": "1/1/1"}),
        )
        db = _DbStub(one=_inst_row(), rows=[binding_row])
        result = await adp_api.list_instance_bindings(instance_id=uuid.uuid4(), db=db, _user="admin")
        assert len(result) == 1
        assert result[0].datapoint_name == "Temperatur"


class TestListAdapters:
    @pytest.mark.asyncio
    async def test_list_adapters(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        monkeypatch.setattr(
            adp_api.adapter_registry,
            "get_status",
            lambda: {"KNX": {"registered": True, "running": True, "connected": True, "hidden": False}},
        )
        result = await adp_api.list_adapters(_user="admin")
        assert len(result) == 1
        assert result[0].adapter_type == "KNX"


class TestGetAdapterSchema:
    @pytest.mark.asyncio
    async def test_schema_not_found(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: None)
        with pytest.raises(HTTPException) as exc_info:
            await adp_api.get_adapter_schema(adapter_type="UNKNOWN", _user="admin")
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_schema_found(self, monkeypatch):
        from pydantic import BaseModel

        from obs.api.v1 import adapters as adp_api

        class FakeConfig(BaseModel):
            host: str = "localhost"

        mock_cls = MagicMock()
        mock_cls.config_schema = FakeConfig
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: mock_cls)
        result = await adp_api.get_adapter_schema(adapter_type="KNX", _user="admin")
        assert "KNX Connection Config" == result.get("title")


class TestGetBindingSchema:
    @pytest.mark.asyncio
    async def test_binding_schema_not_found(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: None)
        with pytest.raises(HTTPException) as exc_info:
            await adp_api.get_binding_schema(adapter_type="UNKNOWN", _user="admin")
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_binding_schema_no_schema_attr(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        mock_cls = MagicMock(spec=[])  # no binding_config_schema attr
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: mock_cls)
        result = await adp_api.get_binding_schema(adapter_type="KNX", _user="admin")
        assert result == {}


class TestUpdateAdapterConfig:
    @pytest.mark.asyncio
    async def test_update_config_not_found(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import ConfigPatch

        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: None)
        with pytest.raises(HTTPException) as exc_info:
            await adp_api.update_adapter_config(adapter_type="UNKNOWN", body=ConfigPatch(config={}), db=_DbStub(), _user="admin")
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_update_config_invalid_config(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import ConfigPatch

        mock_cls = MagicMock()
        mock_cls.config_schema.side_effect = Exception("bad")
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: mock_cls)
        with pytest.raises(HTTPException) as exc_info:
            await adp_api.update_adapter_config(adapter_type="KNX", body=ConfigPatch(config={"x": 1}), db=_DbStub(), _user="admin")
        assert exc_info.value.status_code == 422

    @pytest.mark.asyncio
    async def test_update_config_success(self, monkeypatch):
        from pydantic import BaseModel

        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import ConfigPatch

        class Cfg(BaseModel):
            host: str = "localhost"

        mock_cls = MagicMock()
        mock_cls.config_schema = Cfg
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: mock_cls)
        result = await adp_api.update_adapter_config(
            adapter_type="KNX", body=ConfigPatch(config={"host": "192.168.1.1"}), db=_DbStub(), _user="admin"
        )
        assert result.adapter_type == "KNX"

    @pytest.mark.asyncio
    async def test_update_config_preserves_legacy_message_redacted_secrets(self, monkeypatch):
        from pydantic import BaseModel

        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import ConfigPatch
        from obs.api.v1.redaction import REDACTED

        class Cfg(BaseModel):
            providers: dict

        mock_cls = MagicMock()
        mock_cls.config_schema = Cfg
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: mock_cls)
        stored_config = {
            "providers": {
                "pushover": {
                    "enabled": True,
                    "api_token": "pushover-token",
                    "targets": {"ops": {"user_key": "pushover-user"}},
                },
            }
        }
        incoming_config = {
            "providers": {
                "pushover": {
                    "enabled": True,
                    "api_token": REDACTED,
                    "targets": {"ops": {"user_key": REDACTED}},
                },
            }
        }
        row = _row(adapter_type="MESSAGE", config=json.dumps(stored_config), enabled=1, updated_at="2024-01-01T00:00:00")
        db = _DbStub(one=row)

        result = await adp_api.update_adapter_config(adapter_type="MESSAGE", body=ConfigPatch(config=incoming_config), db=db, _user="admin")

        saved_config = json.loads(db.committed[0][1][1])
        assert saved_config["providers"]["pushover"]["api_token"] == "pushover-token"
        assert saved_config["providers"]["pushover"]["targets"]["ops"]["user_key"] == "pushover-user"
        assert result.config["providers"]["pushover"]["api_token"] == REDACTED
        assert result.config["providers"]["pushover"]["targets"]["ops"]["user_key"] == REDACTED

    @pytest.mark.asyncio
    async def test_update_config_legacy_message_unresolvable_redaction_returns_422(self, monkeypatch):
        """PATCH /{type}/config must return 422 (not 500) when redacted target secret is unresolvable."""
        from pydantic import BaseModel

        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import ConfigPatch
        from obs.api.v1.redaction import REDACTED

        class Cfg(BaseModel):
            providers: dict

        mock_cls = MagicMock()
        mock_cls.config_schema = Cfg
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: mock_cls)
        # Two stored targets → rename-candidate queue is empty (ambiguous); new target with REDACTED → ValueError
        stored_config = {
            "providers": {
                "pushover": {
                    "api_token": "tok",
                    "targets": {
                        "alpha": {"user_key": "key_a"},
                        "beta": {"user_key": "key_b"},
                    },
                }
            }
        }
        incoming_config = {
            "providers": {
                "pushover": {
                    "api_token": "tok",
                    "targets": {"gamma": {"user_key": REDACTED}},
                }
            }
        }
        row = _row(adapter_type="MESSAGE", config=json.dumps(stored_config), enabled=1, updated_at="2024-01-01T00:00:00")
        db = _DbStub(one=row)

        with pytest.raises(HTTPException) as exc_info:
            await adp_api.update_adapter_config(adapter_type="MESSAGE", body=ConfigPatch(config=incoming_config), db=db, _user="admin")
        assert exc_info.value.status_code == 422

    @pytest.mark.asyncio
    async def test_update_config_legacy_message_rejects_redacted_secrets_without_stored_config(self, monkeypatch):
        from pydantic import BaseModel

        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import ConfigPatch
        from obs.api.v1.redaction import REDACTED

        class Cfg(BaseModel):
            providers: dict

        mock_cls = MagicMock()
        mock_cls.config_schema = Cfg
        monkeypatch.setattr(adp_api.adapter_registry, "get_class", lambda t: mock_cls)
        incoming_config = {
            "providers": {
                "telegram": {
                    "enabled": True,
                    "bot_token": REDACTED,
                    "targets": {"ops": {"chat_id": REDACTED}},
                }
            }
        }
        db = _DbStub(one=None)

        with pytest.raises(HTTPException) as exc_info:
            await adp_api.update_adapter_config(adapter_type="MESSAGE", body=ConfigPatch(config=incoming_config), db=db, _user="admin")
        assert exc_info.value.status_code == 422
        assert db.committed == []


class TestGetAdapterConfig:
    @pytest.mark.asyncio
    async def test_get_config_missing_returns_default(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        db = _DbStub(one=None)
        result = await adp_api.get_adapter_config(adapter_type="KNX", db=db, _user="admin")
        assert result.config == {}
        assert result.enabled is True

    @pytest.mark.asyncio
    async def test_get_config_existing(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        row = _row(adapter_type="KNX", config=json.dumps({"host": "10.0.0.1"}), enabled=1, updated_at="2024-01-01T00:00:00")
        db = _DbStub(one=row)
        result = await adp_api.get_adapter_config(adapter_type="KNX", db=db, _user="admin")
        assert result.config == {"host": "10.0.0.1"}

    @pytest.mark.asyncio
    async def test_get_config_redacts_legacy_message_secrets(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.redaction import REDACTED

        row = _row(
            adapter_type="MESSAGE",
            config=json.dumps(
                {
                    "providers": {
                        "pushover": {
                            "enabled": True,
                            "api_token": "pushover-token",
                            "targets": {"ops": {"user_key": "pushover-user"}},
                        },
                    }
                }
            ),
            enabled=1,
            updated_at="2024-01-01T00:00:00",
        )
        db = _DbStub(one=row)

        result = await adp_api.get_adapter_config(adapter_type="MESSAGE", db=db, _user="admin")

        assert result.config["providers"]["pushover"]["api_token"] == REDACTED
        assert result.config["providers"]["pushover"]["targets"]["ops"]["user_key"] == REDACTED


class TestMigrateInstanceBindings:
    @pytest.mark.asyncio
    async def test_migrate_same_source_and_target(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import BindingMigrationRequest

        iid = uuid.uuid4()
        with pytest.raises(HTTPException) as exc_info:
            await adp_api.migrate_instance_bindings(
                source_instance_id=iid,
                body=BindingMigrationRequest(target_instance_id=iid),
                db=_DbStub(),
                _user="admin",
            )
        assert exc_info.value.status_code == 422

    @pytest.mark.asyncio
    async def test_migrate_source_not_found(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import BindingMigrationRequest

        db = _DbStub(one=None)
        with pytest.raises(HTTPException) as exc_info:
            await adp_api.migrate_instance_bindings(
                source_instance_id=uuid.uuid4(),
                body=BindingMigrationRequest(target_instance_id=uuid.uuid4()),
                db=db,
                _user="admin",
            )
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_migrate_type_mismatch(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import BindingMigrationRequest

        source_id = str(uuid.uuid4())
        target_id = str(uuid.uuid4())
        source_row = _row(id=source_id, adapter_type="KNX")
        target_row = _row(id=target_id, adapter_type="MQTT")

        db = _DbStub()
        db.set_fetchone_sequence([source_row, target_row])

        with pytest.raises(HTTPException) as exc_info:
            await adp_api.migrate_instance_bindings(
                source_instance_id=uuid.UUID(source_id),
                body=BindingMigrationRequest(target_instance_id=uuid.UUID(target_id)),
                db=db,
                _user="admin",
            )
        assert exc_info.value.status_code == 422

    @pytest.mark.asyncio
    async def test_migrate_success_with_bindings(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import BindingMigrationRequest

        source_id = str(uuid.uuid4())
        target_id = str(uuid.uuid4())
        dp_id1 = str(uuid.uuid4())
        dp_id2 = str(uuid.uuid4())
        source_row = _row(id=source_id, adapter_type="KNX")
        target_row = _row(id=target_id, adapter_type="KNX")

        source_binding = _row(id=str(uuid.uuid4()), datapoint_id=dp_id1)
        target_binding = _row(datapoint_id=dp_id2)

        class _MultiDb:
            def __init__(self):
                self.committed = []
                self._fetchone_calls = 0
                self._fetchall_calls = 0

            async def fetchone(self, q, p=()):
                self._fetchone_calls += 1
                if self._fetchone_calls == 1:
                    return source_row
                return target_row

            async def fetchall(self, q, p=()):
                self._fetchall_calls += 1
                if self._fetchall_calls == 1:
                    return [source_binding]
                return [target_binding]

            async def execute(self, q, p=()):
                self.committed.append(p)

            async def commit(self):
                pass

        async def _fake_reload(iid, db):
            pass

        monkeypatch.setattr(adp_api.adapter_registry, "reload_instance_bindings", _fake_reload)
        db = _MultiDb()
        result = await adp_api.migrate_instance_bindings(
            source_instance_id=uuid.UUID(source_id),
            body=BindingMigrationRequest(target_instance_id=uuid.UUID(target_id)),
            db=db,
            _user="admin",
        )
        assert result.migrated == 1
        assert result.skipped == 0

    @pytest.mark.asyncio
    async def test_migrate_skips_existing_target_bindings(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1.adapters import BindingMigrationRequest

        source_id = str(uuid.uuid4())
        target_id = str(uuid.uuid4())
        dp_id = str(uuid.uuid4())
        source_row = _row(id=source_id, adapter_type="KNX")
        target_row = _row(id=target_id, adapter_type="KNX")
        shared_binding_src = _row(id=str(uuid.uuid4()), datapoint_id=dp_id)
        shared_binding_tgt = _row(datapoint_id=dp_id)

        class _Db2:
            def __init__(self):
                self.committed = []
                self._fo_calls = 0
                self._fa_calls = 0

            async def fetchone(self, q, p=()):
                self._fo_calls += 1
                return source_row if self._fo_calls == 1 else target_row

            async def fetchall(self, q, p=()):
                self._fa_calls += 1
                return [shared_binding_src] if self._fa_calls == 1 else [shared_binding_tgt]

            async def execute(self, q, p=()):
                self.committed.append(p)

            async def commit(self):
                pass

        async def _fake_reload(iid, db):
            pass

        monkeypatch.setattr(adp_api.adapter_registry, "reload_instance_bindings", _fake_reload)
        db = _Db2()
        result = await adp_api.migrate_instance_bindings(
            source_instance_id=uuid.UUID(source_id),
            body=BindingMigrationRequest(target_instance_id=uuid.UUID(target_id)),
            db=db,
            _user="admin",
        )
        assert result.migrated == 0
        assert result.skipped == 1


class TestIoBrokerHelpers:
    def test_iobroker_obs_type(self):
        from obs.api.v1.adapters import _iobroker_obs_type

        assert _iobroker_obs_type("boolean") == ("BOOLEAN", "bool")
        assert _iobroker_obs_type("number") == ("FLOAT", "float")
        assert _iobroker_obs_type("string") == ("STRING", "string")
        assert _iobroker_obs_type(None) == ("STRING", None)

    def test_iobroker_source_type(self):
        from obs.api.v1.adapters import _iobroker_source_type

        assert _iobroker_source_type("BOOLEAN") == "bool"
        assert _iobroker_source_type("FLOAT") == "float"
        assert _iobroker_source_type("INTEGER") == "int"
        assert _iobroker_source_type("UNKNOWN") is None

    def test_iobroker_direction_explicit(self):
        from obs.api.v1.adapters import _iobroker_direction

        assert _iobroker_direction({}, "SOURCE") == "SOURCE"
        assert _iobroker_direction({}, "DEST") == "DEST"
        assert _iobroker_direction({}, "BOTH") == "BOTH"

    def test_iobroker_direction_auto_bidirectional(self):
        from obs.api.v1.adapters import _iobroker_direction

        assert _iobroker_direction({"read": True, "write": True}, "auto") == "BOTH"

    def test_iobroker_direction_auto_readonly(self):
        from obs.api.v1.adapters import _iobroker_direction

        assert _iobroker_direction({"read": True, "write": False}, "auto") == "SOURCE"

    def test_iobroker_name_from_name(self):
        from obs.api.v1.adapters import _iobroker_name

        assert _iobroker_name({"name": "My Light"}) == "My Light"

    def test_iobroker_name_from_id(self):
        from obs.api.v1.adapters import _iobroker_name

        assert _iobroker_name({"id": "hue.0.light.on", "name": None}) == "on"

    def test_iobroker_tags_dedup(self):
        from obs.api.v1.adapters import _iobroker_tags

        tags = _iobroker_tags({"id": "hue.0.light", "role": "switch", "type": "boolean"}, ["hue", "extra"])
        assert tags.count("hue") == 1
        assert "iobroker" in tags

    def test_build_tls_context_no_tls(self):
        from obs.api.v1.adapters import _build_tls_context

        cfg = SimpleNamespace(tls=False)
        assert _build_tls_context(cfg) is None

    def test_build_tls_context_with_tls(self):
        import ssl

        from obs.api.v1.adapters import _build_tls_context

        cfg = SimpleNamespace(tls=True, tls_insecure=False)
        ctx = _build_tls_context(cfg)
        assert isinstance(ctx, ssl.SSLContext)

    def test_build_tls_context_insecure(self):
        import ssl

        from obs.api.v1.adapters import _build_tls_context

        cfg = SimpleNamespace(tls=True, tls_insecure=True)
        ctx = _build_tls_context(cfg)
        assert ctx.verify_mode == ssl.CERT_NONE


class TestIoBrokerBrowseStates:
    @pytest.mark.asyncio
    async def test_browse_not_found(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        db = _DbStub(one=None)
        with pytest.raises(HTTPException) as exc_info:
            await adp_api.iobroker_browse_states(instance_id=uuid.uuid4(), q="", limit=10, db=db, _user="admin")
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_browse_wrong_type(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        row = _inst_row(adapter_type="KNX")
        db = _DbStub(one=row)
        with pytest.raises(HTTPException) as exc_info:
            await adp_api.iobroker_browse_states(instance_id=uuid.uuid4(), q="", limit=10, db=db, _user="admin")
        assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    async def test_browse_instance_not_connected(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        row = _inst_row(adapter_type="IOBROKER")
        db = _DbStub(one=row)
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: None)
        with pytest.raises(HTTPException) as exc_info:
            await adp_api.iobroker_browse_states(instance_id=uuid.uuid4(), q="", limit=10, db=db, _user="admin")
        assert exc_info.value.status_code == 503


class TestSnmpWalk:
    @pytest.mark.asyncio
    async def test_snmp_walk_not_found(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        db = _DbStub(one=None)
        with pytest.raises(HTTPException) as exc_info:
            await adp_api.snmp_walk(
                instance_id=uuid.uuid4(),
                host="10.0.0.1",
                db=db,
                _user="admin",
            )
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_snmp_walk_wrong_type(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        row = _inst_row(adapter_type="KNX")
        db = _DbStub(one=row)
        with pytest.raises(HTTPException) as exc_info:
            await adp_api.snmp_walk(
                instance_id=uuid.UUID(row["id"]),
                host="10.0.0.1",
                db=db,
                _user="admin",
            )
        assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    async def test_snmp_walk_reconnects_when_instance_not_connected(self, monkeypatch):
        """Instance is not running -> a dummy SnmpAdapter is built inline (covers the local import)."""
        from obs.api.v1 import adapters as adp_api

        row = _inst_row(adapter_type="SNMP", config={})
        db = _DbStub(one=row)
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: None)

        with patch("obs.adapters.snmp.adapter._import_pysnmp", return_value=None), pytest.raises(HTTPException) as exc_info:
            await adp_api.snmp_walk(
                instance_id=uuid.UUID(row["id"]),
                host="10.0.0.1",
                db=db,
                _user="admin",
            )
        assert exc_info.value.status_code == 503


class TestListInstanceHolidays:
    @pytest.mark.asyncio
    async def test_reconstructs_dummy_adapter_when_instance_not_running(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        row = _inst_row(adapter_type="ZEITSCHALTUHR", config={"custom_holidays": ["01-01:Neujahr"]})
        db = _DbStub(one=row)
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: None)

        result = await adp_api.list_instance_holidays(
            instance_id=uuid.UUID(row["id"]),
            year=2026,
            _user="admin",
            db=db,
        )

        assert any(h.name == "Neujahr" for h in result)


class TestIoBrokerCandidatesInvalidBindingConfig:
    @pytest.mark.asyncio
    async def test_skips_binding_with_unparseable_config_json(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        instance = MagicMock()
        instance.browse_states = AsyncMock(return_value=[{"id": "state.1", "type": "boolean"}])
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: instance)

        bad_row = _row(config="{not-json")
        db = _DbStub(rows=[bad_row])

        body = adp_api.IoBrokerImportRequest(prefix="", states=[], direction="auto", tags=[], limit=10)
        result = await adp_api._iobroker_candidates("iid", body, db)

        assert result[0].state_id == "state.1"
        assert result[0].exists is False


class TestIoBrokerImportStatesFailure:
    @pytest.mark.asyncio
    async def test_logs_exception_and_records_error_on_datapoint_creation_failure(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        row = _inst_row(adapter_type="IOBROKER")
        db = _DbStub(one=row, rows=[])

        instance = MagicMock()
        instance.browse_states = AsyncMock(return_value=[{"id": "state.1", "type": "boolean", "name": "Lamp"}])
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: instance)

        fake_registry = MagicMock()
        fake_registry.create = AsyncMock(side_effect=RuntimeError("db boom"))
        monkeypatch.setattr("obs.core.registry.get_registry", lambda: fake_registry)

        body = adp_api.IoBrokerImportRequest(prefix="", states=[], direction="auto", tags=[], limit=10)
        result = await adp_api.iobroker_import_states(
            instance_id=uuid.UUID(row["id"]),
            body=body,
            _user="admin",
            db=db,
        )

        assert result.errors == ["state.1: db boom"]
        assert result.created_datapoints == 0


class TestAnwesenheitHealth:
    @pytest.mark.asyncio
    async def test_returns_unhealthy_on_invalid_config(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        row = _inst_row(adapter_type="ANWESENHEITSSIMULATION", config={"offset_days": "not-a-number"})
        db = _DbStub(one=row)

        result = await adp_api.anwesenheit_health(instance_id=uuid.UUID(row["id"]), _user="admin", db=db)

        assert result.healthy is False
        assert "Config-Fehler" in result.message

    @pytest.mark.asyncio
    async def test_logs_exception_when_history_query_fails_for_a_binding(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api

        dp_id = str(uuid.uuid4())
        binding_row = _row(id=str(uuid.uuid4()), datapoint_id=dp_id)
        row = _inst_row(adapter_type="ANWESENHEITSSIMULATION", config={"offset_days": 3})
        db = _DbStub(one=row, rows=[binding_row])

        fake_history = MagicMock()
        fake_history.query = AsyncMock(side_effect=RuntimeError("history boom"))

        with patch("obs.history.factory.get_history_plugin", return_value=fake_history):
            result = await adp_api.anwesenheit_health(instance_id=uuid.UUID(row["id"]), _user="admin", db=db)

        assert result.bindings_total == 1
        assert result.healthy is False


class TestAnwesenheitSyncBindingsFailurePaths:
    @pytest.mark.asyncio
    async def test_logs_exceptions_for_create_delete_and_reload_failures(self, monkeypatch):
        from obs.api.v1 import adapters as adp_api
        from obs.api.v1 import bindings as bindings_api

        inst_id = uuid.uuid4()
        existing_dp = str(uuid.uuid4())
        existing_binding_id = str(uuid.uuid4())
        new_dp = str(uuid.uuid4())

        row = _inst_row(adapter_type="ANWESENHEITSSIMULATION")
        binding_row = _row(datapoint_id=existing_dp, id=existing_binding_id)
        db = _DbStub(one=row, rows=[binding_row])

        monkeypatch.setattr(bindings_api, "create_binding", AsyncMock(side_effect=RuntimeError("create boom")))
        monkeypatch.setattr(bindings_api, "delete_binding", AsyncMock(side_effect=RuntimeError("delete boom")))
        monkeypatch.setattr(adp_api.adapter_registry, "get_instance_by_id", lambda iid: object())
        monkeypatch.setattr(
            adp_api.adapter_registry,
            "reload_instance_bindings",
            AsyncMock(side_effect=RuntimeError("reload boom")),
        )

        body = adp_api.AnwesenheitSyncRequest(datapoint_ids=[new_dp])
        result = await adp_api.anwesenheit_sync_bindings(
            instance_id=inst_id,
            body=body,
            _user="admin",
            db=db,
        )

        assert result.created == 0
        assert result.removed == 0
        assert len(result.errors) == 2


# ============================================================================
# obs/api/v1/hierarchy.py tests
# ============================================================================


class TestHierarchyHelpers:
    def test_row_to_tree(self):
        from obs.api.v1.hierarchy import _row_to_tree

        row = _row(
            id="t1",
            name="My Tree",
            description="desc",
            display_depth=2,
            created_at="2024-01-01",
            updated_at="2024-01-01",
            root_node_id="r1",
        )
        tree = _row_to_tree(row)
        assert tree.name == "My Tree"
        assert tree.display_depth == 2

    def test_row_to_tree_null_depth(self):
        from obs.api.v1.hierarchy import _row_to_tree

        row = _row(
            id="t1",
            name="My Tree",
            description="",
            display_depth=None,
            created_at="2024-01-01",
            updated_at="2024-01-01",
            root_node_id="r1",
        )
        tree = _row_to_tree(row)
        assert tree.display_depth == 0

    def test_build_tree_nested(self):
        from obs.api.v1.hierarchy import HierarchyNode, _build_tree

        parent = HierarchyNode(
            id="p1",
            tree_id="t1",
            parent_id=None,
            name="Parent",
            description="",
            order=0,
            icon=None,
            created_at="2024-01-01",
            updated_at="2024-01-01",
        )
        child = HierarchyNode(
            id="c1",
            tree_id="t1",
            parent_id="p1",
            name="Child",
            description="",
            order=1,
            icon=None,
            created_at="2024-01-01",
            updated_at="2024-01-01",
        )
        roots = _build_tree([parent, child])
        assert len(roots) == 1
        assert len(roots[0].children) == 1
        assert roots[0].children[0].id == "c1"

    def test_build_tree_orphan_becomes_root(self):
        from obs.api.v1.hierarchy import HierarchyNode, _build_tree

        node = HierarchyNode(
            id="n1",
            tree_id="t1",
            parent_id="nonexistent",
            name="Orphan",
            description="",
            order=0,
            icon=None,
            created_at="2024-01-01",
            updated_at="2024-01-01",
        )
        roots = _build_tree([node])
        assert len(roots) == 1


class TestListTrees:
    @pytest.mark.asyncio
    async def test_list_trees_empty(self):
        from obs.api.v1 import hierarchy as hier_api

        db = _DbStub(rows=[])
        result = await hier_api.list_trees(db=db, _user="admin")
        assert result == []

    @pytest.mark.asyncio
    async def test_list_trees_returns_items(self):
        from obs.api.v1 import hierarchy as hier_api

        row = _row(id="t1", name="Tree1", description="", display_depth=0, created_at="2024-01-01", updated_at="2024-01-01", root_node_id="r1")
        db = _DbStub(rows=[row])
        result = await hier_api.list_trees(db=db, _user="admin")
        assert len(result) == 1
        assert result[0].name == "Tree1"


class TestCreateTree:
    @pytest.mark.asyncio
    async def test_create_tree(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import HierarchyTreeCreate

        row = _row(id="t1", name="NewTree", description="", display_depth=0, created_at="2024-01-01", updated_at="2024-01-01", root_node_id="r1")
        db = _DbStub(one=row)
        result = await hier_api.create_tree(body=HierarchyTreeCreate(name="NewTree"), db=db, _user="admin")
        assert result.name == "NewTree"
        assert len(db.committed) >= 1


class TestUpdateTree:
    @pytest.mark.asyncio
    async def test_update_tree_not_found(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import HierarchyTreeUpdate

        db = _DbStub(one=None)
        with pytest.raises(HTTPException) as exc_info:
            await hier_api.update_tree(tree_id="t1", body=HierarchyTreeUpdate(name="X"), db=db, _user="admin")
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_update_tree_success(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import HierarchyTreeUpdate

        row = _row(id="t1", name="OldName", description="", display_depth=0, created_at="2024-01-01", updated_at="2024-01-01", root_node_id="r1")
        db = _DbStub(one=row)
        result = await hier_api.update_tree(tree_id="t1", body=HierarchyTreeUpdate(name="NewName"), db=db, _user="admin")
        assert result.name == "OldName"  # stub returns the same row


class TestDeleteTree:
    @pytest.mark.asyncio
    async def test_delete_tree_not_found(self):
        from obs.api.v1 import hierarchy as hier_api

        db = _DbStub(one=None)
        with pytest.raises(HTTPException) as exc_info:
            await hier_api.delete_tree(tree_id="t1", db=db, _user="admin")
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_delete_tree_success(self):
        from obs.api.v1 import hierarchy as hier_api

        row = _row(id="t1")
        db = _DbStub(one=row)
        await hier_api.delete_tree(tree_id="t1", db=db, _user="admin")
        assert any("DELETE" in str(c) for c in db.committed)


class TestGetTreeNodes:
    @pytest.mark.asyncio
    async def test_get_tree_nodes_not_found(self):
        from obs.api.v1 import hierarchy as hier_api

        db = _DbStub(one=None, rows=[])
        with pytest.raises(HTTPException) as exc_info:
            await hier_api.get_tree_nodes(tree_id="missing", db=db, _user="admin")
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_get_tree_nodes_empty(self):
        from obs.api.v1 import hierarchy as hier_api

        tree_row = _row(id="t1")
        db = _DbStub(one=tree_row, rows=[])
        result = await hier_api.get_tree_nodes(tree_id="t1", db=db, _user="admin")
        assert result == []

    @pytest.mark.asyncio
    async def test_get_tree_nodes_nested(self):
        from obs.api.v1 import hierarchy as hier_api

        tree_row = _row(id="t1")
        node_rows = [
            _row(
                id="p1",
                tree_id="t1",
                parent_id=None,
                name="Parent",
                description="",
                node_order=0,
                icon=None,
                created_at="2024-01-01",
                updated_at="2024-01-01",
            ),
            _row(
                id="c1",
                tree_id="t1",
                parent_id="p1",
                name="Child",
                description="",
                node_order=0,
                icon=None,
                created_at="2024-01-01",
                updated_at="2024-01-01",
            ),
        ]
        db = _DbStub(one=tree_row, rows=node_rows)
        result = await hier_api.get_tree_nodes(tree_id="t1", db=db, _user="admin")
        assert len(result) == 1  # only root
        assert len(result[0].children) == 1


class TestCreateNode:
    @pytest.mark.asyncio
    async def test_create_node_tree_not_found(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import HierarchyNodeCreate

        db = _DbStub(one=None)
        with pytest.raises(HTTPException) as exc_info:
            await hier_api.create_node(
                body=HierarchyNodeCreate(tree_id="t1", name="Node"),
                db=db,
                _user="admin",
            )
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_create_node_invalid_parent(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import HierarchyNodeCreate

        tree_row = _row(id="t1")
        parent_row = _row(tree_id="t2")  # different tree

        class _Db:
            def __init__(self):
                self.committed = []
                self._calls = 0

            async def fetchone(self, q, p=()):
                self._calls += 1
                return tree_row if self._calls == 1 else parent_row

            async def fetchall(self, q, p=()):
                return []

            async def execute_and_commit(self, q, p=()):
                self.committed.append(p)

        db = _Db()
        with pytest.raises(HTTPException) as exc_info:
            await hier_api.create_node(
                body=HierarchyNodeCreate(tree_id="t1", parent_id="p_other", name="Node"),
                db=db,
                _user="admin",
            )
        assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    async def test_create_node_success(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import HierarchyNodeCreate

        node_row = _row(
            id="n1",
            tree_id="t1",
            parent_id=None,
            name="Node",
            description="",
            node_order=0,
            icon=None,
            created_at="2024-01-01",
            updated_at="2024-01-01",
        )
        tree_row = _row(id="t1")
        _db_unused = _DbStub(one=tree_row, rows=[])

        class _Db2:
            def __init__(self):
                self.committed = []
                self._calls = 0

            async def fetchone(self, q, p=()):
                self._calls += 1
                return tree_row if self._calls == 1 else node_row

            async def fetchall(self, q, p=()):
                return []

            async def execute_and_commit(self, q, p=()):
                self.committed.append(p)

        db2 = _Db2()
        result = await hier_api.create_node(
            body=HierarchyNodeCreate(tree_id="t1", name="Node"),
            db=db2,
            _user="admin",
        )
        assert result.name == "Node"


class TestUpdateNode:
    @pytest.mark.asyncio
    async def test_update_node_not_found(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import HierarchyNodeUpdate

        db = _DbStub(one=None)
        with pytest.raises(HTTPException) as exc_info:
            await hier_api.update_node(node_id="n1", body=HierarchyNodeUpdate(name="X"), db=db, _user="admin")
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_update_node_success(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import HierarchyNodeUpdate

        node_row = _row(
            id="n1",
            tree_id="t1",
            parent_id=None,
            name="Old",
            description="",
            node_order=0,
            icon=None,
            created_at="2024-01-01",
            updated_at="2024-01-01",
        )
        db = _DbStub(one=node_row)
        result = await hier_api.update_node(node_id="n1", body=HierarchyNodeUpdate(name="New"), db=db, _user="admin")
        assert result.name == "Old"  # stub always returns same row


class TestDeleteNode:
    @pytest.mark.asyncio
    async def test_delete_node_not_found(self):
        from obs.api.v1 import hierarchy as hier_api

        db = _DbStub(one=None)
        with pytest.raises(HTTPException) as exc_info:
            await hier_api.delete_node(node_id="n1", db=db, _user="admin")
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_delete_node_success(self):
        from obs.api.v1 import hierarchy as hier_api

        row = _row(id="n1")
        db = _DbStub(rows=[row], one=row)
        await hier_api.delete_node(node_id="n1", db=db, _user="admin")
        assert any("DELETE" in str(c) for c in db.committed)


class TestMoveNode:
    @pytest.mark.asyncio
    async def test_move_node_not_found(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import HierarchyNodeMove

        db = _DbStub(one=None)
        with pytest.raises(HTTPException) as exc_info:
            await hier_api.move_node(node_id="n1", body=HierarchyNodeMove(), db=db, _user="admin")
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_move_node_self_reference(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import HierarchyNodeMove

        node_row = _row(id="n1", tree_id="t1")
        parent_row = _row(tree_id="t1")

        class _Db:
            def __init__(self):
                self._calls = 0

            async def fetchone(self, q, p=()):
                self._calls += 1
                return node_row if self._calls == 1 else parent_row

        db = _Db()
        with pytest.raises(HTTPException) as exc_info:
            await hier_api.move_node(node_id="n1", body=HierarchyNodeMove(new_parent_id="n1"), db=db, _user="admin")
        assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    async def test_move_node_wrong_tree(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import HierarchyNodeMove

        node_row = _row(id="n1", tree_id="t1")
        wrong_parent = _row(tree_id="t2")

        class _Db:
            def __init__(self):
                self._calls = 0

            async def fetchone(self, q, p=()):
                self._calls += 1
                return node_row if self._calls == 1 else wrong_parent

        db = _Db()
        with pytest.raises(HTTPException) as exc_info:
            await hier_api.move_node(node_id="n1", body=HierarchyNodeMove(new_parent_id="p_other"), db=db, _user="admin")
        assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    async def test_move_node_success(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import HierarchyNodeMove

        node_row = _row(
            id="n1",
            tree_id="t1",
            parent_id=None,
            name="Node",
            description="",
            node_order=0,
            icon=None,
            created_at="2024-01-01",
            updated_at="2024-01-01",
        )
        db = _DbStub(one=node_row)
        result = await hier_api.move_node(node_id="n1", body=HierarchyNodeMove(new_order=5), db=db, _user="admin")
        assert result.id == "n1"


class TestHierarchyLinks:
    @pytest.mark.asyncio
    async def test_get_node_datapoints_not_found(self):
        from obs.api.v1 import hierarchy as hier_api

        db = _DbStub(one=None, rows=[])
        with pytest.raises(HTTPException) as exc_info:
            await hier_api.get_node_datapoints(node_id="n1", db=db, _user="admin")
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_get_node_datapoints_empty(self):
        from obs.api.v1 import hierarchy as hier_api

        node_row = _row(id="n1")
        db = _DbStub(one=node_row, rows=[])
        result = await hier_api.get_node_datapoints(node_id="n1", db=db, _user="admin")
        assert result == []

    @pytest.mark.asyncio
    async def test_get_node_datapoints_with_items(self):
        from obs.api.v1 import hierarchy as hier_api

        node_row = _row(id="n1")
        dp_row = _row(
            link_id=str(uuid.uuid4()),
            id=str(uuid.uuid4()),
            name="Temp",
            data_type="FLOAT",
            unit="°C",
        )
        db = _DbStub(one=node_row, rows=[dp_row])
        result = await hier_api.get_node_datapoints(node_id="n1", db=db, _user="admin")
        assert len(result) == 1
        assert result[0].name == "Temp"

    @pytest.mark.asyncio
    async def test_create_link_node_not_found(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import HierarchyLinkCreate

        db = _DbStub(one=None)
        with pytest.raises(HTTPException) as exc_info:
            await hier_api.create_link(
                body=HierarchyLinkCreate(node_id="n1", datapoint_id="dp1"),
                db=db,
                _user="admin",
            )
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_create_link_dp_not_found(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import HierarchyLinkCreate

        class _Db:
            def __init__(self):
                self._calls = 0

            async def fetchone(self, q, p=()):
                self._calls += 1
                return _row(id="n1") if self._calls == 1 else None

        db = _Db()
        with pytest.raises(HTTPException) as exc_info:
            await hier_api.create_link(
                body=HierarchyLinkCreate(node_id="n1", datapoint_id="dp_missing"),
                db=db,
                _user="admin",
            )
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_create_link_existing_returns_existing(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import HierarchyLinkCreate

        existing_id = str(uuid.uuid4())

        class _Db:
            def __init__(self):
                self._calls = 0
                self.committed = []

            async def fetchone(self, q, p=()):
                self._calls += 1
                if self._calls <= 2:
                    return _row(id="n1") if self._calls == 1 else _row(id="dp1")
                return _row(id=existing_id)

            async def execute_and_commit(self, q, p=()):
                self.committed.append(p)

        db = _Db()
        result = await hier_api.create_link(
            body=HierarchyLinkCreate(node_id="n1", datapoint_id="dp1"),
            db=db,
            _user="admin",
        )
        assert result["id"] == existing_id
        assert len(db.committed) == 0  # no insert

    @pytest.mark.asyncio
    async def test_create_link_new(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import HierarchyLinkCreate

        class _Db:
            def __init__(self):
                self._calls = 0
                self.committed = []

            async def fetchone(self, q, p=()):
                self._calls += 1
                if self._calls == 1:
                    return _row(id="n1")
                elif self._calls == 2:
                    return _row(id="dp1")
                return None  # no existing link

            async def execute_and_commit(self, q, p=()):
                self.committed.append(p)

        db = _Db()
        result = await hier_api.create_link(
            body=HierarchyLinkCreate(node_id="n1", datapoint_id="dp1"),
            db=db,
            _user="admin",
        )
        assert result["node_id"] == "n1"
        assert len(db.committed) == 1  # insert

    @pytest.mark.asyncio
    async def test_delete_link(self):
        from obs.api.v1 import hierarchy as hier_api

        db = _DbStub()
        await hier_api.delete_link(node_id="n1", datapoint_id="dp1", db=db, _user="admin")
        assert len(db.committed) >= 1

    @pytest.mark.asyncio
    async def test_get_datapoint_nodes_empty(self):
        from obs.api.v1 import hierarchy as hier_api

        db = _DbStub(rows=[])
        result = await hier_api.get_datapoint_nodes(dp_id="dp1", db=db, _user="admin")
        assert result == []


class TestSearchNodes:
    @pytest.mark.asyncio
    async def test_search_nodes_empty(self):
        from obs.api.v1 import hierarchy as hier_api

        db = _DbStub(rows=[])
        result = await hier_api.search_nodes(q="", limit=10, db=db, _user="admin")
        assert isinstance(result, list)

    @pytest.mark.asyncio
    async def test_search_nodes_with_query(self):
        from obs.api.v1 import hierarchy as hier_api

        search_row = _row(
            node_id="n1",
            node_name="Wohnzimmer",
            tree_id="t1",
            tree_name="EG",
            display_depth=0,
        )

        class _Db:
            async def fetchall(self, q, p=()):
                if "LIKE" in q:
                    return [search_row]
                # path query
                return [_row(leaf_id="n1", cur_name="Wohnzimmer")]

        result = await hier_api.search_nodes(q="Wohnzimmer", limit=10, db=_Db(), _user="admin")
        assert len(result) == 1
        assert result[0].node_name == "Wohnzimmer"

    @pytest.mark.asyncio
    async def test_search_nodes_returns_descendant_for_hidden_ancestor_match(self):
        from obs.api.v1 import hierarchy as hier_api

        floor_row = _row(
            node_id="floor",
            node_name="EG",
            tree_id="t1",
            tree_name="Haus",
            display_depth=2,
        )

        class _Db:
            async def fetchall(self, q, p=()):
                if "LIKE" in q:
                    return [floor_row]
                return [
                    _row(leaf_id="floor", cur_name="Gebäude A"),
                    _row(leaf_id="floor", cur_name="EG"),
                ]

        result = await hier_api.search_nodes(q="Gebäude A", limit=10, db=_Db(), _user="admin")
        assert len(result) == 1
        assert result[0].node_id == "floor"
        assert result[0].path == ["Gebäude A", "EG"]


class TestEtsImport:
    @pytest.mark.asyncio
    async def test_ets_import_invalid_mode(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import EtsImportRequest

        db = _DbStub()
        with pytest.raises(HTTPException) as exc_info:
            await hier_api.import_from_ets(
                body=EtsImportRequest(tree_name="Test", mode="invalid"),
                db=db,
                _user="admin",
            )
        assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    async def test_ets_import_groups_no_data(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import EtsImportRequest

        db = _DbStub(rows=[])
        with pytest.raises(HTTPException) as exc_info:
            await hier_api.import_from_ets(
                body=EtsImportRequest(tree_name="Test", mode="groups"),
                db=db,
                _user="admin",
            )
        assert exc_info.value.status_code == 422

    @pytest.mark.asyncio
    async def test_ets_import_buildings_no_data(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import EtsImportRequest

        db = _DbStub(rows=[])
        with pytest.raises(HTTPException) as exc_info:
            await hier_api.import_from_ets(
                body=EtsImportRequest(tree_name="Test", mode="buildings"),
                db=db,
                _user="admin",
            )
        assert exc_info.value.status_code == 422

    @pytest.mark.asyncio
    async def test_ets_import_trades_no_data(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import EtsImportRequest

        db = _DbStub(rows=[])
        with pytest.raises(HTTPException) as exc_info:
            await hier_api.import_from_ets(
                body=EtsImportRequest(tree_name="Test", mode="trades"),
                db=db,
                _user="admin",
            )
        assert exc_info.value.status_code == 422

    @pytest.mark.asyncio
    async def test_ets_import_flat_mode(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import EtsImportRequest

        ga_rows = [
            _row(address="0/0/1", name="GA1", description="desc", dpt="1.001", main_group_name="Main0", mid_group_name="Mid0"),
            _row(address="0/1/1", name="GA2", description="", dpt="1.001", main_group_name="Main0", mid_group_name="Mid1"),
        ]

        class _Db:
            def __init__(self):
                self.committed = []

            async def fetchall(self, q, p=()):
                if "knx_group_addresses" in q:
                    return ga_rows
                return []

            async def execute_and_commit(self, q, p=()):
                self.committed.append(p)

            async def executemany(self, q, rows):
                pass

            async def commit(self):
                pass

        result = await hier_api.import_from_ets(
            body=EtsImportRequest(tree_name="Test", mode="flat"),
            db=_Db(),
            _user="admin",
        )
        assert result.nodes_created >= 1

    @pytest.mark.asyncio
    async def test_ets_import_mid_mode(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import EtsImportRequest

        ga_rows = [
            _row(address="0/0/1", name="GA1", description="", dpt="1.001", main_group_name="MG0", mid_group_name="MidG0"),
        ]

        class _Db:
            def __init__(self):
                self.committed = []

            async def fetchall(self, q, p=()):
                if "knx_group_addresses" in q:
                    return ga_rows
                return []

            async def execute_and_commit(self, q, p=()):
                self.committed.append(p)

            async def executemany(self, q, rows):
                pass

            async def commit(self):
                pass

        result = await hier_api.import_from_ets(
            body=EtsImportRequest(tree_name="Test", mode="mid"),
            db=_Db(),
            _user="admin",
        )
        assert result.nodes_created >= 2  # main + mid

    @pytest.mark.asyncio
    async def test_ets_import_groups_mode(self):
        from obs.api.v1 import hierarchy as hier_api
        from obs.api.v1.hierarchy import EtsImportRequest

        ga_rows = [
            _row(address="0/0/1", name="Light", description="", dpt="1.001", main_group_name="EG", mid_group_name="Wohnzimmer"),
        ]

        class _Db:
            def __init__(self):
                self.committed = []

            async def fetchall(self, q, p=()):
                if "knx_group_addresses" in q:
                    return ga_rows
                return []

            async def execute_and_commit(self, q, p=()):
                self.committed.append(p)

            async def executemany(self, q, rows):
                pass

            async def commit(self):
                pass

        result = await hier_api.import_from_ets(
            body=EtsImportRequest(tree_name="Test", mode="groups"),
            db=_Db(),
            _user="admin",
        )
        assert result.nodes_created >= 3  # main + mid + GA

    @pytest.mark.asyncio
    async def test_create_ets_hierarchy_service_reusable(self):
        from obs.api.v1.services.hierarchy_import import EtsImportRequest, create_ets_hierarchy

        ga_rows = [
            _row(address="1/2/3", name="Light", description="desc", dpt="1.001", main_group_name="Main", mid_group_name="Mid"),
        ]
        db = _DbStub(rows=ga_rows)

        result = await create_ets_hierarchy(
            db,
            EtsImportRequest(tree_name="Reusable", mode="groups", auto_link=False),
        )

        assert result.tree_name == "Reusable"
        assert result.nodes_created == 3
        assert any(entry[0] == "executemany" and "hierarchy_nodes" in entry[1] for entry in db.committed)

    async def test_create_ets_hierarchy_scopes_groups_to_current_import_addresses(self, monkeypatch):
        from obs.api.v1.services import hierarchy_import
        from obs.api.v1.services.hierarchy_import import EtsImportRequest, create_ets_hierarchy

        ga_rows = [
            _row(address="1/2/3", name="Current", description="", dpt="1.001", main_group_name="Main", mid_group_name="Mid"),
            _row(address="1/2/4", name="Current 2", description="", dpt="1.001", main_group_name="Main", mid_group_name="Mid"),
            _row(address="9/9/9", name="Stale", description="", dpt="1.001", main_group_name="Old", mid_group_name="Old"),
        ]

        class _Db:
            def __init__(self):
                self.queries = []
                self.node_rows = []

            async def fetchall(self, query, params=()):
                self.queries.append((query, params))
                if "knx_group_addresses" in query:
                    return [row for row in ga_rows if row["address"] in params]
                return []

            async def execute_and_commit(self, query, params=()):
                pass

            async def executemany(self, query, rows):
                if "hierarchy_nodes" in query:
                    self.node_rows.extend(rows)

            async def commit(self):
                pass

        monkeypatch.setattr(hierarchy_import, "_GA_SCOPE_CHUNK_SIZE", 2)
        db = _Db()
        result = await create_ets_hierarchy(
            db,
            EtsImportRequest(tree_name="Scoped", mode="groups", group_addresses=["1/2/3", "1/2/4", "9/9/8"]),
        )

        ga_queries = [(query, params) for query, params in db.queries if "knx_group_addresses" in query]
        assert result.nodes_created == 4
        assert [len(params) for _, params in ga_queries] == [2, 1]
        assert all("Stale" not in row for row in db.node_rows)

    @pytest.mark.asyncio
    async def test_create_ets_hierarchy_empty_scope_raises_no_data(self):
        from obs.api.v1.services.hierarchy_import import EtsImportRequest, create_ets_hierarchy

        with pytest.raises(HTTPException) as exc_info:
            await create_ets_hierarchy(
                _DbStub(),
                EtsImportRequest(tree_name="Scoped", mode="groups", group_addresses=[]),
            )

        assert exc_info.value.status_code == 422

    @pytest.mark.asyncio
    async def test_replace_existing_ets_trees_returns_zero_without_auto_trees(self):
        from obs.api.v1.services.hierarchy_import import replace_existing_ets_trees

        result = await replace_existing_ets_trees(_DbStub(rows=[]), "groups")

        assert result == 0

    @pytest.mark.asyncio
    async def test_replace_existing_ets_trees_deletes_auto_trees(self):
        from obs.api.v1.services.hierarchy_import import replace_existing_ets_trees

        class _Db:
            def __init__(self):
                self.executed = []
                self._fetchall_calls = 0

            async def fetchall(self, query, params=()):
                self._fetchall_calls += 1
                if self._fetchall_calls == 1:
                    assert query == "SELECT id FROM hierarchy_trees WHERE source=?"
                    assert params == ("ets_import:groups",)
                    return [_row(id="tree-1"), _row(id="tree-2")]
                return [_row(id="node-1"), _row(id="node-2")]

            async def execute(self, query, params=()):
                self.executed.append((query, tuple(params)))

            @asynccontextmanager
            async def transaction(self):
                yield

        db = _Db()
        result = await replace_existing_ets_trees(db, "groups")

        assert result == 2
        assert len(db.executed) == 2
        grant_query, grant_params = db.executed[0]
        assert grant_query == "DELETE FROM authz_node_roles WHERE node_type='hierarchy' AND node_id IN (?,?)"
        assert grant_params == ("node-1", "node-2")
        query, params = db.executed[1]
        assert query == "DELETE FROM hierarchy_trees WHERE id IN (?,?)"
        assert params == ("tree-1", "tree-2")

    @pytest.mark.asyncio
    async def test_create_ets_hierarchy_mid_skips_invalid_group_address(self):
        from obs.api.v1.services.hierarchy_import import EtsImportRequest, create_ets_hierarchy

        db = _DbStub(
            rows=[
                _row(address="1", name="Bad", description="", dpt="1.001", main_group_name="Main", mid_group_name="Mid"),
            ]
        )

        result = await create_ets_hierarchy(
            db,
            EtsImportRequest(tree_name="Mid Invalid", mode="mid"),
        )

        assert result.nodes_created == 0
        assert result.links_created == 0

    @pytest.mark.asyncio
    async def test_create_ets_hierarchy_groups_skips_non_three_part_address(self):
        from obs.api.v1.services.hierarchy_import import EtsImportRequest, create_ets_hierarchy

        db = _DbStub(
            rows=[
                _row(address="1/2", name="Bad", description="", dpt="1.001", main_group_name="Main", mid_group_name="Mid"),
            ]
        )

        result = await create_ets_hierarchy(
            db,
            EtsImportRequest(tree_name="Groups Invalid", mode="groups"),
        )

        assert result.nodes_created == 0
        assert result.links_created == 0

    @pytest.mark.asyncio
    async def test_create_ets_hierarchy_buildings_auto_link_skips_unknown_space(self):
        from obs.api.v1.services.hierarchy_import import EtsImportRequest, create_ets_hierarchy

        class _Db:
            def __init__(self):
                self.datapoint_queries = 0

            async def fetchall(self, query, params=()):
                if "FROM knx_locations" in query:
                    return [_row(id="building", parent_id=None, name="Building", space_type="Building", sort_order=1)]
                if "FROM knx_functions f" in query:
                    return [_row(space_id="missing", ga_address="1/2/3")]
                if "FROM datapoints dp" in query:
                    self.datapoint_queries += 1
                    return []
                return []

            async def execute_and_commit(self, query, params=()):
                pass

            async def executemany(self, query, rows):
                pass

            async def commit(self):
                pass

        db = _Db()
        result = await create_ets_hierarchy(
            db,
            EtsImportRequest(tree_name="Buildings", mode="buildings", auto_link=True),
        )

        assert result.nodes_created == 1
        assert result.links_created == 0
        assert db.datapoint_queries == 0

    @pytest.mark.asyncio
    async def test_create_ets_hierarchy_trades_without_auto_link_uses_function_tree_only(self):
        from obs.api.v1.services.hierarchy_import import EtsImportRequest, create_ets_hierarchy

        class _Db:
            async def fetchone(self, query, params=()):
                return _row(cnt=1)

            async def fetchall(self, query, params=()):
                if "FROM knx_trades" in query:
                    return [_row(id="trade-1", name="Lighting", parent_id=None, sort_order=1)]
                if "FROM knx_functions WHERE trade_id" in query:
                    return [_row(id="fn-1", name="Ceiling", usage_text="Lighting")]
                return []

            async def execute_and_commit(self, query, params=()):
                pass

            async def executemany(self, query, rows):
                pass

            async def commit(self):
                pass

        result = await create_ets_hierarchy(
            _Db(),
            EtsImportRequest(tree_name="Trades", mode="trades", auto_link=False),
        )

        assert result.nodes_created == 2
        assert result.links_created == 0

    @pytest.mark.asyncio
    async def test_create_ets_hierarchy_trades_without_function_gas_skips_link(self):
        from obs.api.v1.services.hierarchy_import import EtsImportRequest, create_ets_hierarchy

        class _Db:
            def __init__(self):
                self.datapoint_queries = 0

            async def fetchone(self, query, params=()):
                return _row(cnt=1)

            async def fetchall(self, query, params=()):
                if "FROM knx_trades" in query:
                    return [_row(id="trade-1", name="Lighting", parent_id=None, sort_order=1)]
                if "FROM knx_functions WHERE trade_id" in query:
                    return [_row(id="fn-1", name="Ceiling", usage_text="Lighting")]
                if "FROM knx_function_ga_links" in query:
                    return [_row(ga_address="")]
                if "FROM datapoints dp" in query:
                    self.datapoint_queries += 1
                return []

            async def execute_and_commit(self, query, params=()):
                pass

            async def executemany(self, query, rows):
                pass

            async def commit(self):
                pass

        db = _Db()
        result = await create_ets_hierarchy(
            db,
            EtsImportRequest(tree_name="Trades", mode="trades", auto_link=True),
        )

        assert result.nodes_created == 2
        assert result.links_created == 0
        assert db.datapoint_queries == 0

    @pytest.mark.asyncio
    async def test_create_ets_hierarchy_buildings_auto_links_datapoints(self):
        from obs.api.v1.services.hierarchy_import import EtsImportRequest, create_ets_hierarchy

        class _Db:
            def __init__(self):
                self.node_rows = []
                self.link_rows = []
                self.device_link_rows = []

            async def fetchall(self, query, params=()):
                if "FROM knx_locations" in query:
                    return [
                        _row(id="building", parent_id=None, name="Building", space_type="Building", sort_order=1),
                        _row(id="room", parent_id="building", name="Room", space_type="Room", sort_order=2),
                    ]
                if "FROM knx_functions f" in query:
                    return [_row(space_id="room", ga_address="1/2/3")]
                if "FROM knx_space_device_links" in query:
                    return [_row(space_id="room", device_id="dev-1")]
                if "FROM datapoints dp" in query:
                    return [_row(id="dp-1", address="1/2/3", adapter_instance_id="knx")]
                return []

            async def execute_and_commit(self, query, params=()):
                pass

            async def executemany(self, query, rows):
                if "hierarchy_nodes" in query:
                    self.node_rows.extend(rows)
                if "hierarchy_datapoint_links" in query:
                    self.link_rows.extend(rows)
                if "hierarchy_device_links" in query:
                    self.device_link_rows.extend(rows)

            async def commit(self):
                pass

        db = _Db()
        result = await create_ets_hierarchy(
            db,
            EtsImportRequest(tree_name="Buildings", mode="buildings", auto_link=True),
        )

        assert result.nodes_created == 2
        assert result.links_created == 1
        assert len(db.node_rows) == 2
        assert len(db.link_rows) == 1
        assert len(db.device_link_rows) == 1
        assert db.device_link_rows[0][1] == db.node_rows[1][0]
        assert db.device_link_rows[0][2] == "dev-1"

    @pytest.mark.asyncio
    async def test_create_ets_hierarchy_buildings_links_devices_without_datapoint_auto_link(self):
        from obs.api.v1.services.hierarchy_import import EtsImportRequest, create_ets_hierarchy

        class _Db:
            def __init__(self):
                self.node_rows = []
                self.link_rows = []
                self.device_link_rows = []
                self.datapoint_queries = 0

            async def fetchall(self, query, params=()):
                if "FROM knx_locations" in query:
                    return [
                        _row(id="building", parent_id=None, name="Building", space_type="Building", sort_order=1),
                        _row(id="room", parent_id="building", name="Room", space_type="Room", sort_order=2),
                    ]
                if "FROM datapoints dp" in query:
                    self.datapoint_queries += 1
                    return [_row(id="dp-1")]
                if "FROM knx_space_device_links" in query:
                    return [_row(space_id="room", device_id="dev-1")]
                if "FROM knx_comm_objects co" in query:
                    return [_row(space_id="room", device_id="dev-2")]
                return []

            async def execute_and_commit(self, query, params=()):
                pass

            async def executemany(self, query, rows):
                if "hierarchy_nodes" in query:
                    self.node_rows.extend(rows)
                if "hierarchy_datapoint_links" in query:
                    self.link_rows.extend(rows)
                if "hierarchy_device_links" in query:
                    self.device_link_rows.extend(rows)

            async def commit(self):
                pass

        db = _Db()
        result = await create_ets_hierarchy(
            db,
            EtsImportRequest(tree_name="Buildings", mode="buildings", auto_link=False),
        )

        room_node_id = db.node_rows[1][0]
        assert result.links_created == 0
        assert db.datapoint_queries == 0
        assert db.link_rows == []
        assert sorted((row[1], row[2]) for row in db.device_link_rows) == [
            (room_node_id, "dev-1"),
            (room_node_id, "dev-2"),
        ]

    @pytest.mark.asyncio
    async def test_create_ets_hierarchy_buildings_auto_links_unique_device_space_from_group_addresses(self):
        from obs.api.v1.services.hierarchy_import import EtsImportRequest, create_ets_hierarchy

        class _Db:
            def __init__(self):
                self.node_rows = []
                self.device_link_rows = []

            async def fetchall(self, query, params=()):
                if "FROM knx_locations" in query:
                    return [
                        _row(id="building", parent_id=None, name="Building", space_type="Building", sort_order=1),
                        _row(id="room", parent_id="building", name="Room", space_type="Room", sort_order=2),
                    ]
                if "FROM knx_functions f" in query:
                    return []
                if "FROM knx_space_device_links" in query:
                    return [_row(space_id="room", device_id="direct-device")]
                if "FROM knx_comm_objects co" in query:
                    return [
                        _row(space_id="room", device_id="inferred-device"),
                        _row(space_id="missing-room", device_id="missing-room-device"),
                    ]
                return []

            async def execute_and_commit(self, query, params=()):
                pass

            async def executemany(self, query, rows):
                if "hierarchy_nodes" in query:
                    self.node_rows.extend(rows)
                if "hierarchy_device_links" in query:
                    self.device_link_rows.extend(rows)

            async def commit(self):
                pass

        db = _Db()
        await create_ets_hierarchy(
            db,
            EtsImportRequest(tree_name="Buildings", mode="buildings", auto_link=True),
        )

        room_node_id = db.node_rows[1][0]
        assert sorted((row[1], row[2]) for row in db.device_link_rows) == [
            (room_node_id, "direct-device"),
            (room_node_id, "inferred-device"),
        ]

    @pytest.mark.asyncio
    async def test_create_ets_hierarchy_trades_auto_links_function_datapoints(self):
        from obs.api.v1.services.hierarchy_import import EtsImportRequest, create_ets_hierarchy

        class _Db:
            def __init__(self):
                self.node_rows = []
                self.link_rows = []

            async def fetchone(self, query, params=()):
                return _row(cnt=1)

            async def fetchall(self, query, params=()):
                if "FROM knx_trades" in query:
                    return [
                        _row(id="trade", name="Lighting", parent_id=None, sort_order=1),
                        _row(id="subtrade", name="Accent", parent_id="trade", sort_order=2),
                    ]
                if "FROM knx_functions WHERE trade_id" in query:
                    return [_row(id="fn-1", name="Ceiling", usage_text="Lighting")]
                if "FROM knx_function_ga_links" in query:
                    return [_row(ga_address="1/2/3")]
                if "FROM datapoints dp" in query:
                    return [_row(id="dp-1", address="1/2/3", adapter_instance_id="knx")]
                return []

            async def execute_and_commit(self, query, params=()):
                pass

            async def executemany(self, query, rows):
                if "hierarchy_nodes" in query:
                    self.node_rows.extend(rows)
                if "hierarchy_datapoint_links" in query:
                    self.link_rows.extend(rows)

            async def commit(self):
                pass

        db = _Db()
        result = await create_ets_hierarchy(
            db,
            EtsImportRequest(tree_name="Trades", mode="trades", auto_link=True),
        )

        assert result.nodes_created == 4
        assert result.links_created == 2
        assert len(db.node_rows) == 4
        assert len(db.link_rows) == 2

    @pytest.mark.asyncio
    async def test_create_ets_hierarchy_trades_without_function_links_creates_trade_nodes_only(self):
        from obs.api.v1.services.hierarchy_import import EtsImportRequest, create_ets_hierarchy

        class _Db:
            async def fetchone(self, query, params=()):
                return _row(cnt=0)

            async def fetchall(self, query, params=()):
                if "FROM knx_trades" in query:
                    return [_row(id="trade-1", name="Lighting", parent_id=None, sort_order=1)]
                raise AssertionError(f"unexpected fetchall: {query}")

            async def execute_and_commit(self, query, params=()):
                pass

            async def executemany(self, query, rows):
                pass

            async def commit(self):
                pass

        result = await create_ets_hierarchy(
            _Db(),
            EtsImportRequest(tree_name="Trades", mode="trades", auto_link=True),
        )

        assert result.nodes_created == 1
        assert result.links_created == 0

    @pytest.mark.asyncio
    async def test_create_ets_hierarchy_replace_existing_keeps_manual_trees(self, tmp_path):
        from obs.api.v1.services.hierarchy_import import EtsImportRequest, create_ets_hierarchy
        from obs.db.database import Database

        db = Database(str(tmp_path / "obs.db"))
        await db.connect()
        try:
            now = "2024-01-01T00:00:00+00:00"
            await db.execute_and_commit(
                "INSERT INTO hierarchy_trees (id, name, description, created_at, updated_at) VALUES (?,?,?,?,?)",
                ("manual-tree", "Manual", "ets_import:groups", now, now),
            )
            await db.execute_and_commit(
                "INSERT INTO hierarchy_trees (id, name, description, source, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                ("old-ets-tree", "Old ETS", "custom text", "ets_import:groups", now, now),
            )
            await db.execute_and_commit(
                """INSERT INTO hierarchy_nodes
                   (id, tree_id, parent_id, name, description, node_order, icon, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                ("old-node", "old-ets-tree", None, "Old", "", 0, None, now, now),
            )
            await db.execute_and_commit(
                """INSERT INTO knx_group_addresses
                   (address, name, description, dpt, main_group_name, mid_group_name, imported_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                ("1/2/3", "Light", "", "1.001", "Main", "Mid", now),
            )

            first = await create_ets_hierarchy(
                db,
                EtsImportRequest(tree_name="ETS Gruppenadressen", mode="groups", replace_existing=True),
            )
            second = await create_ets_hierarchy(
                db,
                EtsImportRequest(tree_name="ETS Gruppenadressen", mode="groups", replace_existing=True),
            )

            trees = await db.fetchall("SELECT id, description, source FROM hierarchy_trees ORDER BY id")
            auto_trees = [row for row in trees if row["source"] == "ets_import:groups"]
            manual_trees = [row for row in trees if row["id"] == "manual-tree"]
            old_nodes = await db.fetchall("SELECT id FROM hierarchy_nodes WHERE tree_id=?", ("old-ets-tree",))

            assert first.trees_replaced == 1
            assert second.trees_replaced == 1
            assert len(auto_trees) == 1
            assert len(manual_trees) == 1
            assert manual_trees[0]["description"] == "ets_import:groups"
            assert manual_trees[0]["source"] == ""
            assert old_nodes == []
        finally:
            await db.disconnect()


# ============================================================================
# obs/adapters/iobroker/adapter.py tests
# ============================================================================


class TestIoBrokerAdapterExtras:
    """Tests for uncovered branches in the ioBroker adapter."""

    def _make_adapter(self, mock_bus):
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        a = IoBrokerAdapter(
            event_bus=mock_bus,
            config={"host": "192.168.1.50", "port": 8084},
        )
        socket = MagicMock()
        socket.connected = True
        socket.call = AsyncMock()
        socket.disconnect = AsyncMock()
        a._socket = socket
        from obs.adapters.iobroker.adapter import IoBrokerAdapterConfig

        a._cfg = IoBrokerAdapterConfig(**a._config)
        return a

    def test_socket_is_connected_none(self):
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        a = IoBrokerAdapter(event_bus=MagicMock(), config={"host": "x", "port": 8084})
        a._socket = None
        assert a._socket_is_connected() is False

    def test_socket_is_connected_via_eio(self):
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        a = IoBrokerAdapter(event_bus=MagicMock(), config={"host": "x", "port": 8084})
        mock_socket = MagicMock()
        mock_socket.connected = False
        mock_socket.eio = MagicMock()
        mock_socket.eio.state = "connected"
        a._socket = mock_socket
        assert a._socket_is_connected() is True

    @pytest.mark.asyncio
    async def test_disconnect_clears_state(self):
        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock()
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        a = IoBrokerAdapter(event_bus=mock_bus, config={"host": "x", "port": 8084})
        mock_socket = MagicMock()
        mock_socket.disconnect = AsyncMock()
        a._socket = mock_socket
        a._state_map["test.0.state"] = ["binding"]
        a._last_source_values["key"] = 42

        await a.disconnect()

        assert a._socket is None
        assert a._state_map == {}
        assert a._last_source_values == {}
        assert a._disconnect_requested is True

    @pytest.mark.asyncio
    async def test_on_bindings_reloaded_no_cfg(self):
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        a = IoBrokerAdapter(event_bus=MagicMock(), config={"host": "x", "port": 8084})
        a._cfg = None
        # Should return early without error
        await a._on_bindings_reloaded()
        assert a._state_map == {}

    @pytest.mark.asyncio
    async def test_on_bindings_reloaded_source_bindings(self):
        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock()
        from obs.adapters.iobroker.adapter import IoBrokerAdapter, IoBrokerAdapterConfig

        a = IoBrokerAdapter(event_bus=mock_bus, config={"host": "x", "port": 8084})
        a._cfg = IoBrokerAdapterConfig()

        from tests.adapters.conftest import make_binding

        b = make_binding({"state_id": "hue.0.light.on"}, direction="SOURCE")
        a._bindings = [b]
        a._socket = None  # not connected → subscribe won't be called

        await a._on_bindings_reloaded()
        assert "hue.0.light.on" in a._state_map

    @pytest.mark.asyncio
    async def test_on_bindings_reloaded_dest_binding_ignored(self):
        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock()
        from obs.adapters.iobroker.adapter import IoBrokerAdapter, IoBrokerAdapterConfig

        a = IoBrokerAdapter(event_bus=mock_bus, config={"host": "x", "port": 8084})
        a._cfg = IoBrokerAdapterConfig()

        from tests.adapters.conftest import make_binding

        b = make_binding({"state_id": "hue.0.light.on"}, direction="DEST")
        a._bindings = [b]
        a._socket = None

        await a._on_bindings_reloaded()
        assert "hue.0.light.on" not in a._state_map

    @pytest.mark.asyncio
    async def test_on_bindings_reloaded_invalid_config_skipped(self):
        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock()
        from obs.adapters.iobroker.adapter import IoBrokerAdapter, IoBrokerAdapterConfig

        a = IoBrokerAdapter(event_bus=mock_bus, config={"host": "x", "port": 8084})
        a._cfg = IoBrokerAdapterConfig()

        from tests.adapters.conftest import make_binding

        # Missing state_id → invalid config
        b = make_binding({}, direction="SOURCE")
        a._bindings = [b]
        a._socket = None

        await a._on_bindings_reloaded()
        assert a._state_map == {}

    def test_should_retry_with_websocket(self):
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        assert IoBrokerAdapter._should_retry_with_websocket(Exception("OPEN packet not returned by server")) is True
        assert IoBrokerAdapter._should_retry_with_websocket(Exception("connection refused")) is False

    def test_prune_disconnects(self):
        from collections import deque
        from datetime import timedelta

        from obs.adapters.iobroker.adapter import IoBrokerAdapter, IoBrokerAdapterConfig

        a = IoBrokerAdapter(event_bus=MagicMock(), config={"host": "x", "port": 8084})
        a._cfg = IoBrokerAdapterConfig(socket_instability_window_s=60)
        import datetime

        t0 = datetime.datetime(2024, 1, 1, 12, 0, 0, tzinfo=datetime.UTC)
        t1 = t0 + timedelta(seconds=61)
        t2 = t0 + timedelta(seconds=70)
        a._disconnect_times = deque([t0, t1])
        a._prune_disconnects(t2)
        assert list(a._disconnect_times) == [t1]

    def test_disconnect_threshold_from_cfg(self):
        from obs.adapters.iobroker.adapter import IoBrokerAdapter, IoBrokerAdapterConfig

        a = IoBrokerAdapter(event_bus=MagicMock(), config={"host": "x", "port": 8084})
        a._cfg = IoBrokerAdapterConfig(socket_instability_threshold=5)
        assert a._disconnect_threshold() == 5

    def test_disconnect_threshold_from_raw_config(self):
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        a = IoBrokerAdapter(event_bus=MagicMock(), config={"host": "x", "port": 8084, "socket_instability_threshold": "4"})
        a._cfg = None
        assert a._disconnect_threshold() == 4

    def test_disconnect_threshold_default_on_error(self):
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        a = IoBrokerAdapter(event_bus=MagicMock(), config={"host": "x", "port": 8084, "socket_instability_threshold": "not_a_number"})
        a._cfg = None
        assert a._disconnect_threshold() == 3

    @pytest.mark.asyncio
    async def test_call_socket_not_connected(self):
        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock()
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        a = IoBrokerAdapter(event_bus=mock_bus, config={"host": "x", "port": 8084})
        a._socket = None
        with pytest.raises(RuntimeError):
            await a._call_socket("getState", "test.0.state")

    @pytest.mark.asyncio
    async def test_call_socket_single_result(self):
        mock_bus = MagicMock()
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        a = IoBrokerAdapter(event_bus=mock_bus, config={"host": "x", "port": 8084})
        mock_socket = MagicMock()
        mock_socket.connected = True
        mock_socket.call = AsyncMock(return_value=["single_value"])
        a._socket = mock_socket
        result = await a._call_socket("someEvent")
        assert result == "single_value"

    @pytest.mark.asyncio
    async def test_call_socket_no_args(self):
        mock_bus = MagicMock()
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        a = IoBrokerAdapter(event_bus=mock_bus, config={"host": "x", "port": 8084})
        mock_socket = MagicMock()
        mock_socket.connected = True
        mock_socket.call = AsyncMock(return_value=[None, "result"])
        a._socket = mock_socket
        result = await a._call_socket("someEvent")
        # called with no extra data arg → data is None
        mock_socket.call.assert_awaited_once_with("someEvent", None, timeout=10.0)
        assert result == "result"

    def test_extract_state_value_dict_val(self):
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        assert IoBrokerAdapter._extract_state_value({"val": 42}) == 42

    def test_extract_state_value_dict_value(self):
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        assert IoBrokerAdapter._extract_state_value({"value": "hello"}) == "hello"

    def test_extract_state_value_nested_state(self):
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        assert IoBrokerAdapter._extract_state_value({"state": {"val": 99}}) == 99

    def test_extract_state_value_nested_state_non_dict(self):
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        # state key is not a dict with "val" -> coerce
        assert IoBrokerAdapter._extract_state_value({"state": "true"}) is True

    def test_extract_state_value_string(self):
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        assert IoBrokerAdapter._extract_state_value("42") == 42

    def test_iobroker_common_type_mappings(self):
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        assert IoBrokerAdapter._iobroker_common_type("BOOLEAN") == "boolean"
        assert IoBrokerAdapter._iobroker_common_type("FLOAT") == "number"
        assert IoBrokerAdapter._iobroker_common_type("INTEGER") == "number"
        assert IoBrokerAdapter._iobroker_common_type("STRING") == "string"
        assert IoBrokerAdapter._iobroker_common_type("UNKNOWN") == "string"

    def test_iobroker_default_role_mappings(self):
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        assert IoBrokerAdapter._iobroker_default_role("BOOLEAN") == "switch"
        assert IoBrokerAdapter._iobroker_default_role("FLOAT") == "value"
        assert IoBrokerAdapter._iobroker_default_role("STRING") == "state"

    def test_state_row_to_info_localized_name(self):
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        row = {
            "id": "hue.0.light.on",
            "value": {
                "common": {
                    "name": {"de": "Licht an", "en": "Light on"},
                    "type": "boolean",
                    "role": "switch",
                    "read": True,
                    "write": True,
                }
            },
        }
        info = IoBrokerAdapter._state_row_to_info(row)
        assert info["name"] == "Licht an"

    def test_state_row_to_info_empty_row(self):
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        info = IoBrokerAdapter._state_row_to_info({})
        assert info["id"] == ""

    @pytest.mark.asyncio
    async def test_read_binding_value_no_socket(self):
        mock_bus = MagicMock()
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        a = IoBrokerAdapter(event_bus=mock_bus, config={"host": "x", "port": 8084})
        a._socket = None

        from tests.adapters.conftest import make_binding

        b = make_binding({"state_id": "test.0.state"})
        result = await a._read_binding_value(b)
        assert result is None

    @pytest.mark.asyncio
    async def test_write_no_socket(self):
        mock_bus = MagicMock()
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        a = IoBrokerAdapter(event_bus=mock_bus, config={"host": "x", "port": 8084})
        a._socket = None

        from tests.adapters.conftest import make_binding

        b = make_binding({"state_id": "test.0.state"})
        # Should log warning but not raise
        await a.write(b, True)

    @pytest.mark.asyncio
    async def test_publish_warning_status_connected(self):
        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock()
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        a = IoBrokerAdapter(event_bus=mock_bus, config={"host": "x", "port": 8084})
        mock_socket = MagicMock()
        mock_socket.connected = True
        a._socket = mock_socket
        a._connected = True

        await a._publish_warning_status("test warning")
        assert mock_bus.publish.called

    @pytest.mark.asyncio
    async def test_ensure_state_calls_set_object_and_set_state(self):
        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock()
        from obs.adapters.iobroker.adapter import IoBrokerAdapter, IoBrokerEnsureStateRequest

        a = IoBrokerAdapter(event_bus=mock_bus, config={"host": "x", "port": 8084})
        mock_socket = MagicMock()
        mock_socket.connected = True
        mock_socket.call = AsyncMock(return_value=[None, None])
        a._socket = mock_socket

        req = IoBrokerEnsureStateRequest(
            state_id="0_userdata.0.test",
            data_type="BOOLEAN",
            name="Test State",
            initial_value=True,
        )
        await a.ensure_state(req)
        assert mock_socket.call.await_count == 2  # setObject + setState

    @pytest.mark.asyncio
    async def test_ensure_state_no_initial_value(self):
        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock()
        from obs.adapters.iobroker.adapter import IoBrokerAdapter, IoBrokerEnsureStateRequest

        a = IoBrokerAdapter(event_bus=mock_bus, config={"host": "x", "port": 8084})
        mock_socket = MagicMock()
        mock_socket.connected = True
        mock_socket.call = AsyncMock(return_value=[None, None])
        a._socket = mock_socket

        req = IoBrokerEnsureStateRequest(state_id="0_userdata.0.test", data_type="FLOAT")
        await a.ensure_state(req)
        assert mock_socket.call.await_count == 1  # only setObject

    @pytest.mark.asyncio
    async def test_source_filters_throttle(self):
        import time

        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        a = IoBrokerAdapter(event_bus=MagicMock(), config={"host": "x", "port": 8084})

        from tests.adapters.conftest import make_binding

        b = make_binding({"state_id": "test.0.state"}, send_throttle_ms=10000)
        key = str(b.id)
        a._source_filter_last_sent[key] = time.monotonic()
        a._source_filter_last_values[key] = 1.0

        assert a._source_filters_allow(b, 2.0, "test.0.state") is False

    @pytest.mark.asyncio
    async def test_source_filters_min_delta_pct_blocked(self):
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        a = IoBrokerAdapter(event_bus=MagicMock(), config={"host": "x", "port": 8084})

        from tests.adapters.conftest import make_binding

        b = make_binding({"state_id": "test.0.state"}, send_min_delta_pct=10.0)
        key = str(b.id)
        a._source_filter_last_values[key] = 100.0

        # 1% change is below 10% threshold
        assert a._source_filters_allow(b, 101.0, "test.0.state") is False

    @pytest.mark.asyncio
    async def test_source_filters_min_delta_pct_allowed(self):
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        a = IoBrokerAdapter(event_bus=MagicMock(), config={"host": "x", "port": 8084})

        from tests.adapters.conftest import make_binding

        b = make_binding({"state_id": "test.0.state"}, send_min_delta_pct=5.0)
        key = str(b.id)
        a._source_filter_last_values[key] = 100.0

        # 20% change exceeds 5% threshold
        assert a._source_filters_allow(b, 120.0, "test.0.state") is True

    def test_ensure_reconnect_task_when_disconnect_requested(self):
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        a = IoBrokerAdapter(event_bus=MagicMock(), config={"host": "x", "port": 8084})
        a._disconnect_requested = True
        a._ensure_reconnect_task()
        assert a._reconnect_task is None

    @pytest.mark.asyncio
    async def test_stop_subscription_watchdog_none(self):
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        a = IoBrokerAdapter(event_bus=MagicMock(), config={"host": "x", "port": 8084})
        a._subscription_watchdog_task = None
        # Should not raise
        await a._stop_subscription_watchdog()

    @pytest.mark.asyncio
    async def test_stop_reconnect_task_none(self):
        from obs.adapters.iobroker.adapter import IoBrokerAdapter

        a = IoBrokerAdapter(event_bus=MagicMock(), config={"host": "x", "port": 8084})
        a._reconnect_task = None
        # Should not raise
        await a._stop_reconnect_task()


# ============================================================================
# obs/logic/manager.py tests
# ============================================================================


def _make_logic_manager(graphs=None):
    """Create a LogicManager with mock db/event_bus/registry."""
    db = MagicMock()
    db.execute_and_commit = AsyncMock()
    db.fetchall = AsyncMock(return_value=[])
    event_bus = MagicMock()
    event_bus.subscribe = MagicMock()
    event_bus.unsubscribe = MagicMock()
    event_bus.publish = AsyncMock()
    registry = MagicMock()
    registry.get_value = MagicMock(return_value=None)

    from obs.logic.manager import LogicManager

    mgr = LogicManager(db, event_bus, registry)
    if graphs is not None:
        mgr._graphs = graphs
    return mgr, db, event_bus, registry


def _make_flow(nodes=None, edges=None):
    from obs.logic.models import FlowData

    return FlowData.model_validate({"nodes": nodes or [], "edges": edges or []})


class TestLogicManagerBasics:
    def test_get_logic_manager_not_initialized(self):
        from obs.logic import manager as mgr_mod

        orig = mgr_mod._manager
        mgr_mod._manager = None
        try:
            with pytest.raises(RuntimeError):
                mgr_mod.get_logic_manager()
        finally:
            mgr_mod._manager = orig

    def test_init_logic_manager(self):
        from obs.logic import manager as mgr_mod

        orig = mgr_mod._manager
        try:
            m = mgr_mod.init_logic_manager(MagicMock(), MagicMock(), MagicMock())
            assert mgr_mod.get_logic_manager() is m
        finally:
            mgr_mod._manager = orig

    @pytest.mark.asyncio
    async def test_load_app_config(self):
        mgr, db, _, _ = _make_logic_manager()
        db.fetchall = AsyncMock(return_value=[_row(key="timezone", value="Europe/Berlin")])
        await mgr._load_app_config()
        assert mgr._app_config["timezone"] == "Europe/Berlin"

    @pytest.mark.asyncio
    async def test_load_app_config_db_error(self):
        mgr, db, _, _ = _make_logic_manager()
        db.fetchall = AsyncMock(side_effect=Exception("db error"))
        # Should not raise
        await mgr._load_app_config()

    def test_update_app_config(self):
        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, _make_flow())})
        original_generation = mgr._ical_cache_generations.setdefault("g1", object())
        mgr.update_app_config({"timezone": "America/New_York"})
        assert mgr._app_config["timezone"] == "America/New_York"
        changed_generation = mgr._ical_cache_generations["g1"]
        assert changed_generation is not original_generation
        mgr.update_app_config({"timezone": "America/New_York", "language": "en"})
        assert mgr._ical_cache_generations["g1"] is changed_generation

    @pytest.mark.asyncio
    async def test_stop_cancels_cron_tasks(self):
        mgr, _, _event_bus, _ = _make_logic_manager()
        task = MagicMock()
        task.cancel = MagicMock()
        mgr._cron_tasks[("g1", "n1")] = task
        await mgr.stop()
        task.cancel.assert_called_once()
        assert mgr._cron_tasks == {}

    @pytest.mark.asyncio
    async def test_stop_tolerates_cron_task_mutating_task_cache(self):
        mgr, _, _, _ = _make_logic_manager()
        task1 = MagicMock()
        task2 = MagicMock()

        def _cancel_and_mutate():
            mgr._cron_tasks.pop(("g2", "n2"), None)

        task1.cancel.side_effect = _cancel_and_mutate
        mgr._cron_tasks[("g1", "n1")] = task1
        mgr._cron_tasks[("g2", "n2")] = task2

        await mgr.stop()

        task1.cancel.assert_called_once()
        assert mgr._cron_tasks == {}

    @pytest.mark.asyncio
    async def test_reload(self):
        import asyncio

        mgr, db, _, _ = _make_logic_manager()
        live_flow = _make_flow(
            nodes=[
                {
                    "id": "remaining",
                    "type": "const_value",
                    "position": {"x": 0, "y": 0},
                    "data": {"value": 1},
                },
                {
                    "id": "current-ical",
                    "type": "ical",
                    "position": {"x": 200, "y": 0},
                    "data": {"url": "https://example.com/current.ics"},
                },
                {
                    "id": "url-less-ical",
                    "type": "ical",
                    "position": {"x": 400, "y": 0},
                    "data": {"url": ""},
                },
                {
                    "id": "invalid-url-ical",
                    "type": "ical",
                    "position": {"x": 600, "y": 0},
                    "data": {"url": 123},
                },
            ]
        )
        disabled_flow = _make_flow(
            nodes=[
                {
                    "id": "disabled-ical",
                    "type": "ical",
                    "position": {"x": 0, "y": 0},
                    "data": {"url": "https://example.com/disabled.ics"},
                }
            ]
        )
        db.fetchall = AsyncMock(
            return_value=[
                {
                    "id": "live",
                    "name": "Live",
                    "enabled": 1,
                    "flow_data": live_flow.model_dump_json(),
                    "node_state": "{}",
                },
                {
                    "id": "disabled",
                    "name": "Disabled",
                    "enabled": 0,
                    "flow_data": disabled_flow.model_dump_json(),
                    "node_state": "{}",
                },
            ]
        )
        mgr._hysteresis["removed"] = {"i1": {"raw": "large body"}}
        mgr._ical_result_caches["removed"] = {"i1": {"outputs": {"events": []}}}
        mgr._ical_fetch_locks[("removed", "i1")] = asyncio.Lock()
        mgr._ical_precompute_locks[("removed", "i1")] = asyncio.Lock()
        mgr._hysteresis["live"] = {
            "remaining": {"counter": 1},
            "current-ical": {"raw": "current body"},
            "url-less-ical": {"raw": "stale body"},
            "invalid-url-ical": {"raw": "invalid body"},
            "deleted-ical": {"raw": "large body"},
        }
        mgr._hysteresis["disabled"] = {"disabled-ical": {"raw": "disabled body"}}
        mgr._ical_result_caches["live"] = {
            "current-ical": {"outputs": {"events": ["current"]}},
            "url-less-ical": {"outputs": {"events": ["stale"]}},
            "invalid-url-ical": {"outputs": {"events": ["invalid"]}},
            "deleted-ical": {"outputs": {"events": []}},
        }
        mgr._ical_result_caches["disabled"] = {"disabled-ical": {"outputs": {"events": ["disabled"]}}}
        mgr._ical_fetch_locks[("live", "current-ical")] = asyncio.Lock()
        mgr._ical_fetch_locks[("live", "url-less-ical")] = asyncio.Lock()
        mgr._ical_fetch_locks[("live", "invalid-url-ical")] = asyncio.Lock()
        mgr._ical_fetch_locks[("live", "deleted-ical")] = asyncio.Lock()
        mgr._ical_fetch_locks[("disabled", "disabled-ical")] = asyncio.Lock()
        mgr._ical_precompute_locks[("live", "current-ical")] = asyncio.Lock()
        mgr._ical_precompute_locks[("live", "deleted-ical")] = asyncio.Lock()
        mgr._ical_precompute_locks[("disabled", "disabled-ical")] = asyncio.Lock()
        live_cache_before_reload = mgr._ical_result_caches["live"]
        live_generation_before_reload = mgr._ical_cache_generations.setdefault("live", object())
        mgr._ical_cache_generations["removed-without-cache"] = object()
        mgr._graph_executor_locks["removed"] = asyncio.Lock()
        task = MagicMock()
        task.cancel = MagicMock()
        mgr._cron_tasks[("g1", "n1")] = task
        mgr._start_cron_tasks = MagicMock()
        await mgr.reload()
        task.cancel.assert_called_once()
        assert "removed" not in mgr._hysteresis
        assert "removed" not in mgr._ical_result_caches
        assert "removed-without-cache" not in mgr._ical_cache_generations
        assert "removed" not in mgr._graph_executor_locks
        assert ("removed", "i1") not in mgr._ical_fetch_locks
        assert ("removed", "i1") not in mgr._ical_precompute_locks
        assert "deleted-ical" not in mgr._hysteresis["live"]
        assert "deleted-ical" not in mgr._ical_result_caches["live"]
        assert ("live", "deleted-ical") not in mgr._ical_fetch_locks
        assert ("live", "deleted-ical") not in mgr._ical_precompute_locks
        assert "url-less-ical" not in mgr._hysteresis["live"]
        assert "url-less-ical" not in mgr._ical_result_caches["live"]
        assert ("live", "url-less-ical") not in mgr._ical_fetch_locks
        assert "invalid-url-ical" not in mgr._hysteresis["live"]
        assert "invalid-url-ical" not in mgr._ical_result_caches["live"]
        assert ("live", "invalid-url-ical") not in mgr._ical_fetch_locks
        assert "disabled-ical" not in mgr._hysteresis["disabled"]
        assert "disabled-ical" not in mgr._ical_result_caches["disabled"]
        assert ("disabled", "disabled-ical") not in mgr._ical_fetch_locks
        assert ("disabled", "disabled-ical") not in mgr._ical_precompute_locks
        assert mgr._hysteresis["live"]["remaining"] == {"counter": 1}
        assert mgr._hysteresis["live"]["current-ical"]["raw"] == "current body"
        assert mgr._ical_result_caches["live"]["current-ical"]["outputs"]["events"] == ["current"]
        assert mgr._ical_result_caches["live"] is not live_cache_before_reload
        assert "deleted-ical" in live_cache_before_reload
        assert mgr._ical_cache_generations["live"] is live_generation_before_reload
        assert ("live", "current-ical") in mgr._ical_fetch_locks
        assert ("live", "current-ical") in mgr._ical_precompute_locks

    def test_invalidate_cache(self):
        mgr, _, _, _ = _make_logic_manager()
        flow = _make_flow()
        mgr._graphs["g1"] = ("G1", True, flow)
        mgr._node_state["g1"] = {"n1": {}}
        task = MagicMock()
        task.cancel = MagicMock()
        mgr._cron_tasks[("g1", "n1")] = task
        mgr._cron_tasks[("g2", "n1")] = MagicMock()  # different graph

        mgr.invalidate_cache("g1")
        assert "g1" not in mgr._graphs
        assert "g1" not in mgr._node_state
        task.cancel.assert_called_once()
        assert ("g1", "n1") not in mgr._cron_tasks
        assert ("g2", "n1") in mgr._cron_tasks

    def test_remove_graph_discards_ical_runtime_state(self):
        import asyncio

        mgr, _, _, _ = _make_logic_manager()
        mgr._graphs["g1"] = ("G1", True, _make_flow())
        mgr._hysteresis["g1"] = {"i1": {"raw": "large body"}}
        mgr._ical_result_caches["g1"] = {"i1": {"outputs": {"events": []}}}
        mgr._ical_fetch_locks[("g1", "i1")] = asyncio.Lock()
        mgr._ical_precompute_locks[("g1", "i1")] = asyncio.Lock()
        mgr._graph_executor_locks["g1"] = asyncio.Lock()

        mgr.remove_graph("g1")

        assert "g1" not in mgr._graphs
        assert "g1" not in mgr._hysteresis
        assert "g1" not in mgr._ical_result_caches
        assert ("g1", "i1") not in mgr._ical_fetch_locks
        assert ("g1", "i1") not in mgr._ical_precompute_locks
        assert "g1" not in mgr._graph_executor_locks

    @pytest.mark.asyncio
    async def test_execute_graph_missing(self):
        mgr, _, _, _ = _make_logic_manager()
        with pytest.raises(KeyError):
            await mgr.execute_graph("nonexistent-graph-id")

    @pytest.mark.asyncio
    async def test_execute_graph_success(self):
        from obs.logic.executor import GraphExecutor

        flow = _make_flow()
        mgr, _db, _event_bus, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        captures = []
        original_init = GraphExecutor.__init__

        def recording_init(instance, *args, **kwargs):
            captures.append(args[3] if len(args) > 3 else kwargs.get("input_capture"))
            original_init(instance, *args, **kwargs)

        with patch("obs.api.v1.websocket.get_ws_manager") as mock_ws:
            mock_ws.return_value.broadcast = AsyncMock()
            mock_ws.return_value.has_logic_debug_subscribers.return_value = False
            with patch.object(GraphExecutor, "__init__", recording_init):
                result = await mgr.execute_graph("g1")
        assert isinstance(result, dict)
        assert captures and all(capture is None for capture in captures)

    @pytest.mark.asyncio
    async def test_load_graphs_parses_flow(self):
        from obs.logic.models import FlowData

        flow = FlowData.model_validate({"nodes": [], "edges": []})
        flow_json = flow.model_dump_json()
        db_rows = [_row(id="g1", name="Graph1", enabled=1, flow_data=flow_json, node_state="{}")]
        mgr, db, _, _ = _make_logic_manager()
        db.fetchall = AsyncMock(return_value=db_rows)
        await mgr._load_graphs()
        assert "g1" in mgr._graphs

    @pytest.mark.asyncio
    async def test_load_graphs_skips_invalid(self):
        db_rows = [_row(id="g1", name="Bad", enabled=1, flow_data="not-json", node_state=None)]
        mgr, db, _, _ = _make_logic_manager()
        db.fetchall = AsyncMock(return_value=db_rows)
        await mgr._load_graphs()
        assert "g1" not in mgr._graphs

    @pytest.mark.asyncio
    async def test_load_graphs_restores_node_state(self):
        from obs.logic.models import FlowData

        flow = FlowData.model_validate({"nodes": [], "edges": []})
        state = {"n1": {"accumulated_hours": 10.0}}
        db_rows = [_row(id="g1", name="G1", enabled=1, flow_data=flow.model_dump_json(), node_state=json.dumps(state))]
        mgr, db, _, _ = _make_logic_manager()
        db.fetchall = AsyncMock(return_value=db_rows)
        await mgr._load_graphs()
        assert mgr._hysteresis.get("g1") == state

    @pytest.mark.asyncio
    async def test_load_graphs_ignores_malformed_node_state(self):
        """A malformed node_state column (not valid JSON) must not abort
        loading the graph itself — only the node_state restore is skipped."""
        from obs.logic.models import FlowData

        flow = FlowData.model_validate({"nodes": [], "edges": []})
        db_rows = [_row(id="g1", name="G1", enabled=1, flow_data=flow.model_dump_json(), node_state="not-json{")]
        mgr, db, _, _ = _make_logic_manager()
        db.fetchall = AsyncMock(return_value=db_rows)
        await mgr._load_graphs()
        assert "g1" in mgr._graphs
        assert "g1" not in mgr._hysteresis

    @pytest.mark.asyncio
    async def test_persist_then_load_restores_change_filter_temporal_type_exactly(self):
        """Regression: a change_filter's persisted state may hold a
        datetime.time (e.g. a KNX DPT10/11 value) that json.dumps cannot
        encode natively. Before _persist_default/_decode_persisted_value
        tagged it, the old default=str encoding flattened it to a lossy
        string with no way to tell it apart from a live change_filter
        value that happens to be that same string — restoring it as a
        plain str meant a live value of the exact same time could never
        compare equal to it again, firing a spurious pulse after every
        restart despite persist_state being enabled."""
        from datetime import time

        flow = _make_flow(nodes=[{"id": "cf", "type": "change_filter", "position": {"x": 0, "y": 0}, "data": {}}])
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        mgr._hysteresis["g1"] = {"cf": {"value": time(10, 30)}}

        await mgr._persist_node_state("g1")
        saved_json = db.execute_and_commit.await_args.args[1][0]

        mgr2, db2, _, _ = _make_logic_manager()
        db2.fetchall = AsyncMock(return_value=[_row(id="g1", name="G1", enabled=1, flow_data=flow.model_dump_json(), node_state=saved_json)])
        await mgr2._load_graphs()

        restored = mgr2._hysteresis["g1"]["cf"]["value"]
        assert restored == time(10, 30)
        assert isinstance(restored, time)
        assert "_recovered_str" not in mgr2._hysteresis["g1"]["cf"]

    @pytest.mark.asyncio
    async def test_load_graphs_marks_legacy_untagged_change_filter_string_as_recovered(self):
        """Regression: node_state saved *before* tagged persistence existed
        (plain default=str, no type tag) still holds a bare string for a
        change_filter that persisted a datetime.date/time/datetime. Such a
        legacy value has no tag for _decode_persisted_value to act on, so
        it must fall through to the older "_recovered_str" marker instead —
        otherwise GraphExecutor._compare_values could never again recognize
        it as a persisted (not live) string."""
        flow = _make_flow(nodes=[{"id": "cf", "type": "change_filter", "position": {"x": 0, "y": 0}, "data": {}}])
        legacy_state = json.dumps({"cf": {"value": "10:30:00"}})
        mgr, db, _, _ = _make_logic_manager()
        db.fetchall = AsyncMock(return_value=[_row(id="g1", name="G1", enabled=1, flow_data=flow.model_dump_json(), node_state=legacy_state)])

        await mgr._load_graphs()

        assert mgr._hysteresis["g1"]["cf"] == {"value": "10:30:00", "_recovered_str": True}

    @pytest.mark.asyncio
    async def test_persist_then_load_escapes_application_dict_colliding_with_type_tag(self):
        """Regression: a change_filter can hold an arbitrary JSON object
        (e.g. an api_client/json_extractor result) that — by pure
        coincidence or malicious input — already looks exactly like a
        generated type-tag envelope, such as
        {"__obs_persisted_type__": "date", "value": "2026-01-01"}. Without
        escaping this at persist time, _decode_persisted_value would
        misinterpret it as a real datetime.date on the next load and
        silently replace the application's actual dict value, corrupting
        it and causing every subsequent identical input to look like a
        genuine change."""
        colliding_value = {"__obs_persisted_type__": "date", "value": "2026-01-01"}
        flow = _make_flow(nodes=[{"id": "cf", "type": "change_filter", "position": {"x": 0, "y": 0}, "data": {}}])
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        mgr._hysteresis["g1"] = {"cf": {"value": colliding_value}}

        await mgr._persist_node_state("g1")
        saved_json = db.execute_and_commit.await_args.args[1][0]

        mgr2, db2, _, _ = _make_logic_manager()
        db2.fetchall = AsyncMock(return_value=[_row(id="g1", name="G1", enabled=1, flow_data=flow.model_dump_json(), node_state=saved_json)])
        await mgr2._load_graphs()

        restored = mgr2._hysteresis["g1"]["cf"]["value"]
        assert restored == colliding_value
        assert isinstance(restored, dict)

    @pytest.mark.asyncio
    async def test_persist_then_load_restores_change_filter_tuple_value_exactly(self):
        """Regression: a change_filter can hold a tuple (e.g. produced by a
        Python Script node). json.dumps natively serializes a tuple as a
        JSON array with no way to distinguish it from a genuine list
        afterwards — its `default=` hook is never invoked for tuples, since
        the encoder already knows how to handle them — so without explicit
        tagging in _escape_persist_collision, the restored value would come
        back as a list, and _compare_values would then report a spurious
        changed=True on the very next identical live tuple after a restart."""
        flow = _make_flow(nodes=[{"id": "cf", "type": "change_filter", "position": {"x": 0, "y": 0}, "data": {}}])
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        mgr._hysteresis["g1"] = {"cf": {"value": (1, 2, "three")}}

        await mgr._persist_node_state("g1")
        saved_json = db.execute_and_commit.await_args.args[1][0]

        mgr2, db2, _, _ = _make_logic_manager()
        db2.fetchall = AsyncMock(return_value=[_row(id="g1", name="G1", enabled=1, flow_data=flow.model_dump_json(), node_state=saved_json)])
        await mgr2._load_graphs()

        restored = mgr2._hysteresis["g1"]["cf"]["value"]
        assert restored == (1, 2, "three")
        assert isinstance(restored, tuple)

    @pytest.mark.asyncio
    async def test_persist_then_load_restores_change_filter_set_value_exactly(self):
        """Regression: a change_filter can hold a set (e.g. produced by a
        Python Script node). set/frozenset aren't natively JSON-encodable,
        so the old default=str fallback flattened them to a repr() string
        with no way back — _compare_values would then report a spurious
        changed=True on the very next identical live set after a restart."""
        flow = _make_flow(nodes=[{"id": "cf", "type": "change_filter", "position": {"x": 0, "y": 0}, "data": {}}])
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        mgr._hysteresis["g1"] = {"cf": {"value": {1, 2, "three"}}}

        await mgr._persist_node_state("g1")
        saved_json = db.execute_and_commit.await_args.args[1][0]

        mgr2, db2, _, _ = _make_logic_manager()
        db2.fetchall = AsyncMock(return_value=[_row(id="g1", name="G1", enabled=1, flow_data=flow.model_dump_json(), node_state=saved_json)])
        await mgr2._load_graphs()

        restored = mgr2._hysteresis["g1"]["cf"]["value"]
        assert restored == {1, 2, "three"}
        assert isinstance(restored, set)

    @pytest.mark.asyncio
    async def test_persist_then_load_restores_change_filter_nonstring_keyed_dict_exactly(self):
        """Regression: a change_filter can hold a dict with a non-string key
        (e.g. {1: "x"}, produced by a Python Script node or adapter).
        json.dumps silently stringifies such keys with no default= call at
        all, so the restored dict previously had the wrong key type
        ({"1": "x"}), and _compare_values reported a spurious changed=True
        on the next identical live dict after a restart."""
        flow = _make_flow(nodes=[{"id": "cf", "type": "change_filter", "position": {"x": 0, "y": 0}, "data": {}}])
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        mgr._hysteresis["g1"] = {"cf": {"value": {1: "x", 2: "y"}}}

        await mgr._persist_node_state("g1")
        saved_json = db.execute_and_commit.await_args.args[1][0]

        mgr2, db2, _, _ = _make_logic_manager()
        db2.fetchall = AsyncMock(return_value=[_row(id="g1", name="G1", enabled=1, flow_data=flow.model_dump_json(), node_state=saved_json)])
        await mgr2._load_graphs()

        restored = mgr2._hysteresis["g1"]["cf"]["value"]
        assert restored == {1: "x", 2: "y"}
        assert all(isinstance(k, int) for k in restored)

    @pytest.mark.asyncio
    async def test_persist_then_load_restores_change_filter_bytes_value_exactly(self):
        """Same round-trip as the temporal case above, for a change_filter
        holding raw bytes (e.g. a DataPoint of the UNKNOWN/fallback type).
        default=str previously flattened bytes to their repr() (e.g.
        "b'\\x01\\x02'"), which is not even reversible via bytes.fromhex,
        so the original value was unrecoverable after a restart."""
        flow = _make_flow(nodes=[{"id": "cf", "type": "change_filter", "position": {"x": 0, "y": 0}, "data": {}}])
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        mgr._hysteresis["g1"] = {"cf": {"value": b"\x01\x02\xff"}}

        await mgr._persist_node_state("g1")
        saved_json = db.execute_and_commit.await_args.args[1][0]

        mgr2, db2, _, _ = _make_logic_manager()
        db2.fetchall = AsyncMock(return_value=[_row(id="g1", name="G1", enabled=1, flow_data=flow.model_dump_json(), node_state=saved_json)])
        await mgr2._load_graphs()

        restored = mgr2._hysteresis["g1"]["cf"]["value"]
        assert restored == b"\x01\x02\xff"
        assert isinstance(restored, bytes)


class TestLogicManagerValueEvent:
    @pytest.mark.asyncio
    async def test_on_value_event_ignores_state_only_confirmation_actions(self):
        dp_id = uuid.uuid4()
        flow = _make_flow(
            nodes=[
                {
                    "id": "n1",
                    "type": "datapoint_read",
                    "position": {"x": 0, "y": 0},
                    "data": {"datapoint_id": str(dp_id)},
                }
            ]
        )
        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        mgr._execute_graph = AsyncMock()
        event = SimpleNamespace(
            datapoint_id=dp_id,
            value=42.0,
            suppress_action_triggers=True,
        )

        await mgr._on_value_event(event)

        mgr._execute_graph.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_on_value_event_no_matching_graph(self):
        """When no graph has a node watching the DP, no execute call is made."""
        mgr, _db, _event_bus, _ = _make_logic_manager(graphs={"g1": ("G1", True, _make_flow())})
        event = MagicMock()
        event.datapoint_id = uuid.uuid4()
        event.value = 42.0
        # Should not raise and no execute called
        await mgr._on_value_event(event)

    @pytest.mark.asyncio
    async def test_on_value_event_disabled_graph_skipped(self):
        dp_id = uuid.uuid4()
        flow = _make_flow(
            nodes=[
                {
                    "id": "n1",
                    "type": "datapoint_read",
                    "position": {"x": 0, "y": 0},
                    "data": {"datapoint_id": str(dp_id)},
                }
            ]
        )
        mgr, _, _, _ = _make_logic_manager(
            graphs={"g1": ("G1", False, flow)}  # disabled
        )
        event = MagicMock()
        event.datapoint_id = dp_id
        event.value = 1.0
        await mgr._on_value_event(event)
        # No execution happened (would call ws_manager)

    @pytest.mark.asyncio
    async def test_on_value_event_trigger_on_change_suppresses_duplicate(self):
        dp_id = uuid.uuid4()
        flow = _make_flow(
            nodes=[
                {
                    "id": "n1",
                    "type": "datapoint_read",
                    "position": {"x": 0, "y": 0},
                    "data": {"datapoint_id": str(dp_id), "trigger_on_change": True},
                }
            ]
        )
        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        mgr._node_state["g1"] = {"n1": {"last_value": 42.0, "last_ts": None}}

        executed = []
        orig_execute = mgr._execute_graph

        async def _spy(*args, **kwargs):
            executed.append(True)
            return await orig_execute(*args, **kwargs)

        mgr._execute_graph = _spy
        event = MagicMock()
        event.datapoint_id = dp_id
        event.value = 42.0  # same value

        with patch("obs.api.v1.websocket.get_ws_manager") as mock_ws:
            mock_ws.return_value.broadcast = AsyncMock()
            await mgr._on_value_event(event)
        assert len(executed) == 0

    @pytest.mark.asyncio
    async def test_on_value_event_min_delta_suppresses_small_change(self):
        dp_id = uuid.uuid4()
        flow = _make_flow(
            nodes=[
                {
                    "id": "n1",
                    "type": "datapoint_read",
                    "position": {"x": 0, "y": 0},
                    "data": {"datapoint_id": str(dp_id), "min_delta": 5.0},
                }
            ]
        )
        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        mgr._node_state["g1"] = {"n1": {"last_value": 100.0, "last_ts": None}}

        executed = []
        orig = mgr._execute_graph

        async def _spy(*a, **kw):
            executed.append(True)
            return await orig(*a, **kw)

        mgr._execute_graph = _spy
        event = MagicMock()
        event.datapoint_id = dp_id
        event.value = 102.0  # delta of 2.0 < 5.0

        await mgr._on_value_event(event)
        assert len(executed) == 0

    @pytest.mark.asyncio
    async def test_on_value_event_suppresses_logic_cascade_at_depth_limit(self):
        dp_id = uuid.uuid4()
        flow = _make_flow(
            nodes=[
                {
                    "id": "n1",
                    "type": "datapoint_read",
                    "position": {"x": 0, "y": 0},
                    "data": {"datapoint_id": str(dp_id)},
                }
            ]
        )
        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        mgr._execute_graph = AsyncMock()

        event = MagicMock()
        event.datapoint_id = dp_id
        event.value = 1.0
        event.logic_depth = 10

        await mgr._on_value_event(event)

        mgr._execute_graph.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_on_value_event_min_delta_pct_suppresses(self):
        dp_id = uuid.uuid4()
        flow = _make_flow(
            nodes=[
                {
                    "id": "n1",
                    "type": "datapoint_read",
                    "position": {"x": 0, "y": 0},
                    "data": {"datapoint_id": str(dp_id), "min_delta_pct": 10.0},
                }
            ]
        )
        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        mgr._node_state["g1"] = {"n1": {"last_value": 100.0, "last_ts": None}}

        executed = []
        orig = mgr._execute_graph

        async def _spy(*a, **kw):
            executed.append(True)
            return await orig(*a, **kw)

        mgr._execute_graph = _spy
        event = MagicMock()
        event.datapoint_id = dp_id
        event.value = 103.0  # 3% change < 10%

        await mgr._on_value_event(event)
        assert len(executed) == 0

    @pytest.mark.asyncio
    async def test_on_value_event_tolerates_graph_cache_mutation_during_iteration(self):
        dp_id = uuid.uuid4()
        flow1 = _make_flow(
            nodes=[
                {
                    "id": "n1",
                    "type": "datapoint_read",
                    "position": {"x": 0, "y": 0},
                    "data": {"datapoint_id": str(dp_id)},
                }
            ]
        )
        flow2 = _make_flow(
            nodes=[
                {
                    "id": "n2",
                    "type": "datapoint_read",
                    "position": {"x": 0, "y": 0},
                    "data": {"datapoint_id": str(dp_id)},
                }
            ]
        )
        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow1), "g2": ("G2", True, flow2)})
        executed = []

        async def _execute_and_mutate(graph_id, *_args, **_kwargs):
            executed.append(graph_id)
            mgr._graphs.pop("g2", None)

        mgr._execute_graph = _execute_and_mutate
        event = MagicMock()
        event.datapoint_id = dp_id
        event.value = 1.0

        await mgr._on_value_event(event)

        assert executed == ["g1"]


class TestLogicManagerHelpers:
    def test_msg_to_str_dict(self):
        from obs.logic.manager import _msg_to_str

        assert _msg_to_str({"key": "val"}) == '{"key": "val"}'

    def test_msg_to_str_list(self):
        from obs.logic.manager import _msg_to_str

        assert _msg_to_str([1, 2, 3]) == "[1, 2, 3]"

    def test_msg_to_str_zero(self):
        from obs.logic.manager import _msg_to_str

        assert _msg_to_str(0) == "0"

    def test_msg_to_str_false(self):
        from obs.logic.manager import _msg_to_str

        assert _msg_to_str(False) == "False"

    def test_msg_to_str_empty_string(self):
        from obs.logic.manager import _msg_to_str

        assert _msg_to_str("") == ""

    def test_parse_http_url_valid(self):
        from obs.logic.manager import _parse_http_url

        p = _parse_http_url("https://example.com/path")
        assert p is not None
        assert p.hostname == "example.com"

    def test_parse_http_url_invalid_scheme(self):
        from obs.logic.manager import _parse_http_url

        assert _parse_http_url("ftp://example.com") is None

    def test_parse_http_url_no_hostname(self):
        from obs.logic.manager import _parse_http_url

        assert _parse_http_url("https://") is None

    def test_url_target_policy_empty_host(self):
        from obs.security.url_targets import evaluate_url_target

        assert evaluate_url_target("http://", allow_loopback=True).allowed is False

    def test_url_target_policy_loopback_literal(self):
        from obs.security.url_targets import evaluate_url_target

        # 127.0.0.1 is loopback and api_client policy allows loopback targets.
        assert evaluate_url_target("http://127.0.0.1", allow_loopback=True).allowed is True

    def test_url_target_policy_private_ip(self):
        from obs.security.url_targets import evaluate_url_target

        # 192.168.x.x is private
        assert evaluate_url_target("http://192.168.1.1", allow_loopback=True).allowed is False

    def test_load_external_value_file_empty_path(self):
        from obs.logic.manager import _load_external_value_file

        assert _load_external_value_file("") == ""

    def test_load_external_value_file_nonexistent(self):
        from obs.logic.manager import _load_external_value_file

        assert _load_external_value_file("/nonexistent/path/value.txt") == ""

    def test_cookie_domain_matches(self):
        from obs.logic.manager import _cookie_domain_matches

        assert _cookie_domain_matches("auth.example.com", ".example.com") is True
        assert _cookie_domain_matches("example.com", "example.com") is True
        assert _cookie_domain_matches("other.com", "example.com") is False

    def test_cookie_path_matches(self):
        from obs.logic.manager import _cookie_path_matches

        assert _cookie_path_matches("/auth/sub", "/auth") is True
        assert _cookie_path_matches("/auth", "/auth") is True
        assert _cookie_path_matches("/authz", "/auth") is False

    def test_default_cookie_path(self):
        from obs.logic.manager import _default_cookie_path

        assert _default_cookie_path("/foo/bar/baz") == "/foo/bar"
        assert _default_cookie_path("/foo") == "/"
        assert _default_cookie_path("/") == "/"

    def test_origin_tuple_valid(self):
        from obs.logic.manager import _origin_tuple, _parse_http_url

        p = _parse_http_url("https://example.com/path")
        assert _origin_tuple(p) == ("https", "example.com", 443)

    def test_origin_tuple_none(self):
        from obs.logic.manager import _origin_tuple

        assert _origin_tuple(None) is None

    def test_build_http_host_header_ipv6(self):
        from obs.logic.manager import _build_http_host_header

        # IPv6 should be wrapped in brackets
        result = _build_http_host_header("2001:db8::1", "https", None)
        assert result == "[2001:db8::1]"

    def test_build_http_host_header_non_default_port(self):
        from obs.logic.manager import _build_http_host_header

        result = _build_http_host_header("example.com", "https", 8443)
        assert result == "example.com:8443"

    def test_build_http_host_header_default_port_omitted(self):
        from obs.logic.manager import _build_http_host_header

        result = _build_http_host_header("example.com", "https", 443)
        assert result == "example.com"

    def test_should_send_cookie_host_only_mismatch(self):
        from obs.logic.manager import _should_send_cookie

        assert (
            _should_send_cookie(
                req_hostname="other.example.com",
                req_path="/",
                req_is_https=True,
                cookie_domain="auth.example.com",
                cookie_path="/",
                cookie_host_only=True,
                cookie_secure=False,
            )
            is False
        )

    def test_should_send_cookie_secure_over_http(self):
        from obs.logic.manager import _should_send_cookie

        assert (
            _should_send_cookie(
                req_hostname="example.com",
                req_path="/",
                req_is_https=False,
                cookie_domain="example.com",
                cookie_path="/",
                cookie_host_only=True,
                cookie_secure=True,
            )
            is False
        )

    def test_should_send_cookie_allowed(self):
        from obs.logic.manager import _should_send_cookie

        assert (
            _should_send_cookie(
                req_hostname="example.com",
                req_path="/path",
                req_is_https=True,
                cookie_domain="example.com",
                cookie_path="/",
                cookie_host_only=True,
                cookie_secure=True,
            )
            is True
        )


class TestLogicManagerExecuteGraph:
    @pytest.mark.asyncio
    async def test_reload_preserves_generation_for_unchanged_graphs(self):
        unchanged_flow = _make_flow(nodes=[{"id": "constant", "type": "constant", "position": {"x": 0, "y": 0}, "data": {"value": 1}}])
        changed_before = _make_flow(nodes=[{"id": "constant", "type": "constant", "position": {"x": 0, "y": 0}, "data": {"value": 1}}])
        changed_after = _make_flow(nodes=[{"id": "constant", "type": "constant", "position": {"x": 0, "y": 0}, "data": {"value": 2}}])
        mgr, _, _, _ = _make_logic_manager(
            graphs={
                "unchanged": ("Old name", True, unchanged_flow),
                "changed": ("Changed", True, changed_before),
            }
        )
        unchanged_generation = mgr._ical_cache_generations.setdefault("unchanged", object())
        changed_generation = mgr._ical_cache_generations.setdefault("changed", object())

        async def _load_updated_graphs():
            mgr._graphs = {
                "unchanged": ("New name only", True, unchanged_flow),
                "changed": ("Changed", True, changed_after),
            }

        mgr._load_graphs = AsyncMock(side_effect=_load_updated_graphs)
        mgr._start_cron_tasks = MagicMock()

        await mgr.reload()

        assert mgr._ical_cache_generations["unchanged"] is unchanged_generation
        assert mgr._ical_cache_generations["changed"] is not changed_generation

    @pytest.mark.asyncio
    async def test_reload_retains_locked_ical_precompute_lock_until_worker_drains(self):
        import asyncio

        active_flow = _make_flow(
            nodes=[
                {
                    "id": "i1",
                    "type": "ical",
                    "position": {"x": 0, "y": 0},
                    "data": {"url": "https://example.com/calendar.ics"},
                }
            ]
        )
        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, active_flow)})
        lock = asyncio.Lock()
        await lock.acquire()
        mgr._ical_precompute_locks[("g1", "i1")] = lock

        async def _load_disabled_graph():
            mgr._graphs = {"g1": ("G1", False, active_flow)}

        mgr._load_graphs = AsyncMock(side_effect=_load_disabled_graph)
        mgr._start_cron_tasks = MagicMock()
        await mgr.reload()

        assert mgr._ical_precompute_locks[("g1", "i1")] is lock
        mgr._graphs["g1"] = ("G1", True, active_flow)
        assert mgr._ical_precompute_locks.setdefault(("g1", "i1"), asyncio.Lock()) is lock

        mgr._graphs.pop("g1")
        lock.release()
        mgr._prune_ical_precompute_lock(("g1", "i1"), lock)
        assert ("g1", "i1") not in mgr._ical_precompute_locks

    @pytest.mark.asyncio
    async def test_ical_precompute_lock_pruning_guards_active_and_replaced_locks(self):
        import asyncio

        flow = _make_flow(
            nodes=[
                {
                    "id": "i1",
                    "type": "ical",
                    "position": {"x": 0, "y": 0},
                    "data": {"url": "https://example.com/calendar.ics"},
                }
            ]
        )
        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        key = ("g1", "i1")
        lock = asyncio.Lock()
        mgr._ical_precompute_locks[key] = lock

        mgr._prune_ical_precompute_lock(("missing", "i1"))
        mgr._prune_ical_precompute_lock(key, asyncio.Lock())
        mgr._prune_ical_precompute_lock(key, lock)
        assert mgr._ical_precompute_locks[key] is lock

        mgr._graphs["g1"] = ("G1", False, flow)
        await lock.acquire()
        mgr._prune_ical_precompute_lock(key, lock)
        assert mgr._ical_precompute_locks[key] is lock

        lock.release()
        mgr._prune_ical_precompute_lock(key, lock)
        assert key not in mgr._ical_precompute_locks

    @pytest.mark.asyncio
    async def test_graph_worker_state_snapshot_runs_off_event_loop(self):
        import threading

        event_loop_thread = threading.get_ident()
        copy_threads = []

        class _CopyAware:
            def __deepcopy__(self, _memo):
                copy_threads.append(threading.get_ident())
                return self

        flow = _make_flow(
            nodes=[
                {
                    "id": "script",
                    "type": "python_script",
                    "position": {"x": 0, "y": 0},
                    "data": {"script": "result = 1"},
                }
            ]
        )
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()
        mgr._hysteresis["g1"] = {"large-state": _CopyAware()}

        with patch("obs.api.v1.websocket.get_ws_manager") as mock_ws:
            mock_ws.return_value.has_logic_debug_subscribers.return_value = False
            await mgr._execute_graph("g1", "G1", flow, {})

        assert copy_threads
        assert all(thread_id != event_loop_thread for thread_id in copy_threads)

    @pytest.mark.asyncio
    async def test_logic_debug_serialization_runs_off_event_loop(self):
        import asyncio
        import threading

        event_loop_thread = threading.get_ident()
        serialization_threads = []
        real_to_thread = asyncio.to_thread

        async def _tracked_worker(func, *args):
            def _run():
                serialization_threads.append(threading.get_ident())
                return func(*args)

            return await real_to_thread(_run)

        flow = _make_flow(nodes=[{"id": "constant", "type": "constant", "position": {"x": 0, "y": 0}, "data": {"value": 1}}])
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()

        with (
            patch("obs.logic.manager._run_logic_debug_serialization_in_worker", side_effect=_tracked_worker),
            patch("obs.api.v1.websocket.get_ws_manager") as mock_ws,
        ):
            mock_ws.return_value.has_logic_debug_subscribers.return_value = True
            mock_ws.return_value.broadcast_logic_debug = AsyncMock()
            await mgr._execute_graph("g1", "G1", flow, {})

        assert serialization_threads
        assert all(thread_id != event_loop_thread for thread_id in serialization_threads)

    @pytest.mark.asyncio
    async def test_python_script_input_clone_runs_off_event_loop(self):
        import threading

        event_loop_thread = threading.get_ident()
        copy_threads = []

        class _CopyAware:
            def __deepcopy__(self, _memo):
                copy_threads.append(threading.get_ident())
                return self

        flow = _make_flow(
            nodes=[
                {
                    "id": "script",
                    "type": "python_script",
                    "position": {"x": 0, "y": 0},
                    "data": {"script": "result = inputs['value']"},
                }
            ]
        )
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()

        with patch("obs.api.v1.websocket.get_ws_manager") as mock_ws:
            mock_ws.return_value.has_logic_debug_subscribers.return_value = False
            await mgr._execute_graph("g1", "G1", flow, {"script": {"value": _CopyAware()}})

        assert copy_threads
        assert all(thread_id != event_loop_thread for thread_id in copy_threads)

    @pytest.mark.asyncio
    async def test_debug_input_snapshots_run_off_event_loop(self):
        import threading

        event_loop_thread = threading.get_ident()
        copy_threads = []

        class _CopyAware:
            def __deepcopy__(self, _memo):
                copy_threads.append(threading.get_ident())
                return self

        flow = _make_flow(nodes=[{"id": "formula", "type": "math_formula", "position": {"x": 0, "y": 0}, "data": {"formula": "a"}}])
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()

        with patch("obs.api.v1.websocket.get_ws_manager") as mock_ws:
            mock_ws.return_value.has_logic_debug_subscribers.return_value = True
            mock_ws.return_value.broadcast_logic_debug = AsyncMock()
            await mgr._execute_graph("g1", "G1", flow, {"formula": {"a": _CopyAware()}})

        assert copy_threads
        assert all(thread_id != event_loop_thread for thread_id in copy_threads)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("worker_fails", [False, True])
    async def test_cancelled_python_script_keeps_lock_until_worker_exits(self, worker_fails):
        import asyncio

        flow = _make_flow(
            nodes=[
                {
                    "id": "script",
                    "type": "python_script",
                    "position": {"x": 0, "y": 0},
                    "data": {"script": "result = 1"},
                }
            ]
        )
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()
        first_worker_started = asyncio.Event()
        release_first_worker = asyncio.Event()
        worker_calls = 0

        async def _controlled_worker(func):
            nonlocal worker_calls
            worker_calls += 1
            if worker_calls == 1:
                first_worker_started.set()
                await release_first_worker.wait()
                if worker_fails:
                    raise RuntimeError("worker failed during cancellation")
            return func()

        with (
            patch("obs.logic.manager._run_graph_executor_in_worker", side_effect=_controlled_worker),
            patch("obs.api.v1.websocket.get_ws_manager") as mock_ws,
        ):
            mock_ws.return_value.has_logic_debug_subscribers.return_value = False
            obsolete = asyncio.create_task(mgr._execute_graph("g1", "G1", flow, {}))
            await first_worker_started.wait()
            obsolete.cancel()
            replacement = asyncio.create_task(mgr._execute_graph("g1", "G1", flow, {}))
            await asyncio.sleep(0)

            assert worker_calls == 1
            assert mgr._graph_executor_locks["g1"].locked()

            release_first_worker.set()
            with pytest.raises(asyncio.CancelledError):
                await obsolete
            result = await replacement

        assert worker_calls == 2
        assert result["script"]["result"] == 1

    @pytest.mark.asyncio
    async def test_obsolete_python_worker_discards_hysteresis_mutations(self):
        import asyncio

        flow = _make_flow(
            nodes=[
                {
                    "id": "script",
                    "type": "python_script",
                    "position": {"x": 0, "y": 0},
                    "data": {"script": "result = 1"},
                },
                {"id": "stats", "type": "statistics", "position": {"x": 200, "y": 0}, "data": {}},
            ]
        )
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()
        original_state = {"s_min": 2.0, "s_max": 2.0, "s_sum": 2.0, "s_count": 1}
        mgr._hysteresis["g1"] = {"stats": dict(original_state)}
        worker_mutated_snapshot = asyncio.Event()
        release_worker = asyncio.Event()

        async def _controlled_worker(func):
            result = func()
            worker_mutated_snapshot.set()
            await release_worker.wait()
            return result

        with (
            patch("obs.logic.manager._run_graph_executor_in_worker", side_effect=_controlled_worker),
            patch("obs.api.v1.websocket.get_ws_manager") as mock_ws,
        ):
            mock_ws.return_value.has_logic_debug_subscribers.return_value = False
            execution = asyncio.create_task(mgr._execute_graph("g1", "G1", flow, {"stats": {"value": 9.0}}))
            await worker_mutated_snapshot.wait()
            mgr.invalidate_cache("g1")
            release_worker.set()
            result = await execution

        assert result == {}
        assert mgr._hysteresis["g1"]["stats"] == original_state
        assert "g1" not in mgr._graph_executor_locks

    @pytest.mark.asyncio
    async def test_concurrent_python_executions_snapshot_state_under_lock(self):
        import asyncio

        flow = _make_flow(
            nodes=[
                {
                    "id": "script",
                    "type": "python_script",
                    "position": {"x": 0, "y": 0},
                    "data": {"script": "result = 1"},
                },
                {"id": "stats", "type": "statistics", "position": {"x": 200, "y": 0}, "data": {}},
            ]
        )
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()
        first_worker_started = asyncio.Event()
        release_first_worker = asyncio.Event()
        worker_calls = 0

        async def _controlled_worker(func):
            nonlocal worker_calls
            worker_calls += 1
            if worker_calls == 1:
                first_worker_started.set()
                await release_first_worker.wait()
            return func()

        with (
            patch("obs.logic.manager._run_graph_executor_in_worker", side_effect=_controlled_worker),
            patch("obs.api.v1.websocket.get_ws_manager") as mock_ws,
        ):
            mock_ws.return_value.has_logic_debug_subscribers.return_value = False
            first = asyncio.create_task(mgr._execute_graph("g1", "G1", flow, {"stats": {"value": 2.0}}))
            await first_worker_started.wait()
            second = asyncio.create_task(mgr._execute_graph("g1", "G1", flow, {"stats": {"value": 4.0}}))
            await asyncio.sleep(0)
            release_first_worker.set()
            await asyncio.gather(first, second)

        assert worker_calls == 2
        assert mgr._hysteresis["g1"]["stats"] == {
            "s_min": 2.0,
            "s_max": 4.0,
            "s_sum": 6.0,
            "s_count": 2,
        }

    @pytest.mark.asyncio
    async def test_python_worker_merge_preserves_concurrent_async_state(self):
        import asyncio

        flow = _make_flow(
            nodes=[
                {
                    "id": "script",
                    "type": "python_script",
                    "position": {"x": 0, "y": 0},
                    "data": {"script": "result = 1"},
                },
                {"id": "stats", "type": "statistics", "position": {"x": 200, "y": 0}, "data": {}},
            ]
        )
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()
        mgr._hysteresis["g1"] = {"host": {"hc_prev_trigger": False}}
        worker_started = asyncio.Event()
        release_worker = asyncio.Event()

        async def _controlled_worker(func):
            worker_started.set()
            await release_worker.wait()
            return func()

        with (
            patch("obs.logic.manager._run_graph_executor_in_worker", side_effect=_controlled_worker),
            patch("obs.api.v1.websocket.get_ws_manager") as mock_ws,
        ):
            mock_ws.return_value.has_logic_debug_subscribers.return_value = False
            execution = asyncio.create_task(mgr._execute_graph("g1", "G1", flow, {"stats": {"value": 3.0}}))
            await worker_started.wait()
            mgr._hysteresis["g1"]["host"].update({"hc_prev_trigger": True, "hc_last_reachable": True})
            release_worker.set()
            await execution

        assert mgr._hysteresis["g1"]["host"] == {"hc_prev_trigger": True, "hc_last_reachable": True}
        assert mgr._hysteresis["g1"]["stats"]["s_count"] == 1

    @pytest.mark.asyncio
    async def test_obsolete_python_replay_stops_before_datapoint_write(self):
        write_dp_id = uuid.uuid4()
        flow = _make_flow(
            nodes=[
                {
                    "id": "script",
                    "type": "python_script",
                    "position": {"x": 0, "y": 100},
                    "data": {"script": "result = 1"},
                },
                {
                    "id": "host",
                    "type": "host_check",
                    "position": {"x": 0, "y": 0},
                    "data": {"host": "example.com"},
                },
                {
                    "id": "write",
                    "type": "datapoint_write",
                    "position": {"x": 200, "y": 0},
                    "data": {"datapoint_id": str(write_dp_id)},
                },
            ],
            edges=[
                {
                    "id": "host-write",
                    "source": "host",
                    "target": "write",
                    "sourceHandle": "reachable",
                    "targetHandle": "value",
                }
            ],
        )
        mgr, db, event_bus, registry = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()
        registry.get_value = MagicMock(return_value=None)
        worker_calls = 0

        async def _invalidate_during_replay(func):
            nonlocal worker_calls
            worker_calls += 1
            result = func()
            if worker_calls == 2:
                mgr.invalidate_cache("g1")
            return result

        with (
            patch("obs.logic.manager._run_graph_executor_in_worker", side_effect=_invalidate_during_replay),
            patch("obs.logic.manager._ping_host", new=AsyncMock(return_value=(True, 1.0))),
            patch("obs.api.v1.websocket.get_ws_manager") as mock_ws,
        ):
            mock_ws.return_value.has_logic_debug_subscribers.return_value = False
            result = await mgr._execute_graph("g1", "G1", flow, {"host": {"trigger": True}})

        assert worker_calls == 2
        assert result == {}
        event_bus.publish.assert_not_called()

    @pytest.mark.asyncio
    async def test_obsolete_queued_python_replay_skips_worker(self):
        import asyncio

        flow = _make_flow(
            nodes=[
                {
                    "id": "script",
                    "type": "python_script",
                    "position": {"x": 0, "y": 100},
                    "data": {"script": "result = 1"},
                },
                {
                    "id": "host",
                    "type": "host_check",
                    "position": {"x": 0, "y": 0},
                    "data": {"host": "example.com"},
                },
                {
                    "id": "formula",
                    "type": "math_formula",
                    "position": {"x": 200, "y": 0},
                    "data": {"formula": "a"},
                },
            ],
            edges=[
                {
                    "id": "host-formula",
                    "source": "host",
                    "target": "formula",
                    "sourceHandle": "reachable",
                    "targetHandle": "a",
                }
            ],
        )
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()
        ping_started = asyncio.Event()
        release_ping = asyncio.Event()
        second_worker_started = asyncio.Event()
        release_second_worker = asyncio.Event()
        worker_calls = 0

        async def _controlled_ping(*_args):
            ping_started.set()
            await release_ping.wait()
            return True, 1.0

        async def _controlled_worker(func):
            nonlocal worker_calls
            worker_calls += 1
            if worker_calls == 2:
                second_worker_started.set()
                await release_second_worker.wait()
            return func()

        with (
            patch("obs.logic.manager._run_graph_executor_in_worker", side_effect=_controlled_worker),
            patch("obs.logic.manager._ping_host", side_effect=_controlled_ping),
            patch("obs.api.v1.websocket.get_ws_manager") as mock_ws,
        ):
            mock_ws.return_value.has_logic_debug_subscribers.return_value = False
            replaying = asyncio.create_task(mgr._execute_graph("g1", "G1", flow, {"host": {"trigger": True}}))
            await ping_started.wait()
            blocker = asyncio.create_task(mgr._execute_graph("g1", "G1", flow, {}))
            await second_worker_started.wait()
            release_ping.set()
            await asyncio.sleep(0)
            mgr.invalidate_cache("g1")
            release_second_worker.set()
            results = await asyncio.gather(replaying, blocker)

        assert worker_calls == 2
        assert results == [{}, {}]

    @pytest.mark.asyncio
    async def test_execute_graph_writes_datapoint(self):
        """Test that datapoint_write nodes publish events."""
        write_dp_id = uuid.uuid4()
        flow = _make_flow(
            nodes=[
                {
                    "id": "n_write",
                    "type": "datapoint_write",
                    "position": {"x": 200, "y": 0},
                    "data": {"datapoint_id": str(write_dp_id)},
                },
            ],
        )
        mgr, db, event_bus, registry = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        registry.get_value = MagicMock(return_value=None)
        db.execute_and_commit = AsyncMock()

        with patch("obs.api.v1.websocket.get_ws_manager") as mock_ws:
            mock_ws.return_value.broadcast = AsyncMock()
            # Inject value for the write node — executor converts this to _write_value
            await mgr._execute_graph("g1", "G1", flow, {"n_write": {"value": 42.0}})

        # The event_bus.publish should have been called for the write
        assert event_bus.publish.called

    @pytest.mark.asyncio
    async def test_execute_graph_increments_logic_depth_on_write(self):
        write_dp_id = uuid.uuid4()
        flow = _make_flow(
            nodes=[
                {
                    "id": "n_write",
                    "type": "datapoint_write",
                    "position": {"x": 200, "y": 0},
                    "data": {"datapoint_id": str(write_dp_id)},
                },
            ],
        )
        mgr, db, event_bus, registry = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        registry.get_value = MagicMock(return_value=None)
        db.execute_and_commit = AsyncMock()

        with patch("obs.api.v1.websocket.get_ws_manager") as mock_ws:
            mock_ws.return_value.broadcast = AsyncMock()
            await mgr._execute_graph("g1", "G1", flow, {"n_write": {"value": 42.0}}, logic_depth=4)

        published_event = event_bus.publish.await_args.args[0]
        assert published_event.logic_depth == 5

    @pytest.mark.asyncio
    async def test_execute_graph_ws_error_ignored(self):
        """If websocket broadcast fails, execution should still succeed."""
        flow = _make_flow()
        mgr, db, _event_bus, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()

        with patch("obs.api.v1.websocket.get_ws_manager", side_effect=Exception("ws not ready")):
            result = await mgr._execute_graph("g1", "G1", flow, {})
        assert isinstance(result, dict)

    @pytest.mark.asyncio
    async def test_execute_graph_skips_registry_seed_for_invalid_datapoint_id(self):
        """A datapoint_read node whose datapoint_id isn't a valid UUID must not
        blow up graph execution — the registry seed is simply skipped for it."""
        flow = _make_flow(
            nodes=[
                {
                    "id": "n1",
                    "type": "datapoint_read",
                    "position": {"x": 0, "y": 0},
                    "data": {"datapoint_id": "not-a-valid-uuid"},
                },
            ],
        )
        mgr, db, _event_bus, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()

        with patch("obs.api.v1.websocket.get_ws_manager") as mock_ws:
            mock_ws.return_value.broadcast = AsyncMock()
            result = await mgr._execute_graph("g1", "G1", flow, {})

        assert isinstance(result, dict)

    @pytest.mark.asyncio
    async def test_execute_graph_ical_fetch_failure_is_logged(self):
        """An unexpected error while pre-fetching an iCal URL (e.g. building the
        fetch targets) must not blow up graph execution — it's logged per node
        and the graph still produces its normal outputs."""
        flow = _make_flow(
            nodes=[
                {
                    "id": "i1",
                    "type": "ical",
                    "position": {"x": 0, "y": 0},
                    "data": {"url": "https://example.com/cal.ics"},
                },
            ],
        )
        mgr, db, _event_bus, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()

        with (
            patch("obs.logic.manager._build_ical_fetch_targets", side_effect=RuntimeError("blocked")),
            patch("obs.api.v1.websocket.get_ws_manager") as mock_ws,
        ):
            mock_ws.return_value.broadcast = AsyncMock()
            result = await mgr._execute_graph("g1", "G1", flow, {})

        assert isinstance(result, dict)
        assert mgr._hysteresis["g1"]["i1"].get("raw") is None

    @pytest.mark.asyncio
    async def test_execute_graph_ical_uses_configured_payload_limit(self):
        import threading

        from icalendar import Calendar

        from obs.logic.executor import GraphExecutor

        class _Headers(dict):
            def get_list(self, _key):
                return []

        class _Response:
            status_code = 200
            headers = _Headers({"content-type": "text/calendar"})

            def raise_for_status(self):
                return None

        class _Stream:
            async def __aenter__(self):
                return _Response()

            async def __aexit__(self, *_args):
                return None

        class _Client:
            def stream(self, *_args, **_kwargs):
                return _Stream()

            async def aclose(self):
                return None

        flow = _make_flow(
            nodes=[
                {
                    "id": "i1",
                    "type": "ical",
                    "position": {"x": 0, "y": 0},
                    "data": {
                        "url": "https://example.com/cal.ics",
                        "max_payload_size_mb": 8,
                    },
                },
            ],
        )
        mgr, db, _event_bus, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()
        # Persisted fetch metadata intentionally has no runtime-only body.
        # A restart must fetch even though the previous timestamp is fresh.
        mgr._hysteresis["g1"] = {
            "i1": {
                "fetched_url": "https://example.com/cal.ics",
                "last_fetch_ts": 4_102_444_800.0,
            }
        }
        read_body = AsyncMock(return_value=b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n")
        event_loop_thread = threading.get_ident()
        ical_eval_threads = []
        parse_threads = []
        original_eval_node = GraphExecutor._eval_node
        original_from_ical = Calendar.from_ical

        def _record_eval_thread(executor, node, inputs):
            if node.type == "ical":
                ical_eval_threads.append(threading.get_ident())
            return original_eval_node(executor, node, inputs)

        def _record_parse_thread(*args, **kwargs):
            parse_threads.append(threading.get_ident())
            return original_from_ical(*args, **kwargs)

        with (
            patch(
                "obs.logic.manager._build_ical_fetch_targets",
                return_value=(["https://93.184.216.34/cal.ics"], {"Host": "example.com"}, {}),
            ),
            patch("obs.logic.manager.httpx.AsyncClient", return_value=_Client()),
            patch("obs.logic.manager._read_limited_response_body", read_body),
            patch.object(GraphExecutor, "_eval_node", _record_eval_thread),
            patch.object(Calendar, "from_ical", side_effect=_record_parse_thread),
            patch("obs.api.v1.websocket.get_ws_manager") as mock_ws,
        ):
            mock_ws.return_value.broadcast = AsyncMock()
            result = await mgr._execute_graph("g1", "G1", flow, {})
            flow.nodes[0].data["filters"] = '[{"pattern":"holiday"}]'
            await mgr._execute_graph("g1", "G1", flow, {})
            await mgr._execute_graph("g1", "G1", flow, {})

        assert isinstance(result, dict)
        assert read_body.await_args.args[1] == 8 * 1_048_576
        assert ical_eval_threads[0] != event_loop_thread
        assert len(parse_threads) == 2
        assert all(thread_id != event_loop_thread for thread_id in parse_threads)
        assert mgr._ical_result_caches["g1"]["i1"]["key"][0] == '[{"pattern":"holiday"}]'

    @pytest.mark.asyncio
    async def test_ical_precompute_error_is_isolated_to_its_node(self):
        flow = _make_flow(
            nodes=[
                {
                    "id": "i1",
                    "type": "ical",
                    "position": {"x": 0, "y": 0},
                    # Malformed persisted configuration must not escape the
                    # worker precompute and abort the full graph.
                    "data": {"filters": ["not", "json"]},
                },
                {
                    "id": "constant",
                    "type": "const_value",
                    "position": {"x": 200, "y": 0},
                    "data": {"value": 7},
                },
            ],
        )
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()

        with patch("obs.api.v1.websocket.get_ws_manager") as mock_ws:
            mock_ws.return_value.broadcast = AsyncMock()
            result = await mgr._execute_graph("g1", "G1", flow, {})

        assert "strip" in result["i1"]["__error__"]
        assert result["constant"]["value"] == 7.0

    @pytest.mark.asyncio
    async def test_execute_graph_executor_error_returns_empty_dict(self):
        """If GraphExecutor.execute() itself raises, _execute_graph logs the
        failure and returns an empty dict rather than propagating."""
        flow = _make_flow(
            nodes=[
                {
                    "id": "n1",
                    "type": "datapoint_write",
                    "position": {"x": 0, "y": 0},
                    "data": {"datapoint_id": str(uuid.uuid4())},
                },
            ],
        )
        mgr, db, _event_bus, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()

        with (
            patch("obs.logic.manager.GraphExecutor.execute", side_effect=RuntimeError("executor blew up")),
            patch("obs.api.v1.websocket.get_ws_manager") as mock_ws,
        ):
            mock_ws.return_value.broadcast = AsyncMock()
            result = await mgr._execute_graph("g1", "G1", flow, {})

        assert result == {}


class TestStartCronTasks:
    def test_start_cron_tasks_no_croniter(self, monkeypatch):
        """When croniter is not installed, cron tasks are skipped."""
        flow = _make_flow(
            nodes=[
                {
                    "id": "c1",
                    "type": "timer_cron",
                    "position": {"x": 0, "y": 0},
                    "data": {"cron": "0 7 * * *"},
                }
            ]
        )
        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})

        with patch.dict("sys.modules", {"croniter": None}):
            mgr._start_cron_tasks()
        # No tasks created since croniter is missing
        assert len(mgr._cron_tasks) == 0

    @pytest.mark.asyncio
    async def test_start_cron_tasks_creates_tasks(self):
        """With croniter installed, cron tasks are created for enabled graphs."""
        flow = _make_flow(
            nodes=[
                {
                    "id": "c1",
                    "type": "timer_cron",
                    "position": {"x": 0, "y": 0},
                    "data": {"cron": "0 7 * * *"},
                }
            ]
        )
        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        mgr._start_cron_tasks()
        assert ("g1", "c1") in mgr._cron_tasks
        # Clean up
        for task in mgr._cron_tasks.values():
            task.cancel()

    @pytest.mark.asyncio
    async def test_start_cron_tasks_ical_node(self):
        """iCal nodes also get scheduled."""
        flow = _make_flow(
            nodes=[
                {
                    "id": "i1",
                    "type": "ical",
                    "position": {"x": 0, "y": 0},
                    "data": {"url": "https://example.com/cal.ics", "refresh_interval_min": 30},
                }
            ]
        )
        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        mgr._start_cron_tasks()
        assert ("g1", "i1") in mgr._cron_tasks
        for task in mgr._cron_tasks.values():
            task.cancel()

    @pytest.mark.asyncio
    async def test_start_cron_tasks_skips_disabled(self):
        """Cron tasks not created for disabled graphs."""
        flow = _make_flow(
            nodes=[
                {
                    "id": "c1",
                    "type": "timer_cron",
                    "position": {"x": 0, "y": 0},
                    "data": {"cron": "0 7 * * *"},
                }
            ]
        )
        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", False, flow)})
        mgr._start_cron_tasks()
        assert ("g1", "c1") not in mgr._cron_tasks

    @pytest.mark.asyncio
    async def test_cron_loop_logs_and_backs_off_on_error(self):
        """_cron_loop swallows an unexpected exception (e.g. from croniter),
        logs it and backs off for 60s rather than letting the loop die."""
        import asyncio

        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, _make_flow())})

        sleep_calls = []

        async def _fake_sleep(seconds):
            sleep_calls.append(seconds)
            if len(sleep_calls) >= 2:
                raise asyncio.CancelledError()

        with patch("obs.logic.manager.asyncio.sleep", _fake_sleep):
            task = asyncio.create_task(mgr._cron_loop("g1", "c1", "not-a-valid-cron-expression"))
            with pytest.raises(asyncio.CancelledError):
                await task

        assert sleep_calls == [60, 60]

    @pytest.mark.asyncio
    async def test_cron_loop_evaluates_schedule_in_configured_timezone(self):
        """_cron_loop must resolve `now` in the configured app timezone (issue
        #1201), not UTC — otherwise a "Daily at 07:00" trigger fires at 07:00
        UTC instead of 07:00 local time."""
        import asyncio
        from zoneinfo import ZoneInfo

        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, _make_flow())})
        mgr._app_config["timezone"] = "Pacific/Kiritimati"  # UTC+14 — unambiguous vs. UTC

        captured_now = []

        class _FakeCroniter:
            def __init__(self, expr, now):
                captured_now.append(now)

            def get_next(self, ret_type):
                raise asyncio.CancelledError()

        with patch("croniter.croniter", _FakeCroniter):
            task = asyncio.create_task(mgr._cron_loop("g1", "c1", "0 7 * * *"))
            with pytest.raises(asyncio.CancelledError):
                await task

        assert captured_now[0].tzinfo == ZoneInfo("Pacific/Kiritimati")

    @pytest.mark.asyncio
    async def test_cron_loop_falls_back_to_zurich_on_unknown_timezone(self):
        """An unresolvable configured timezone must not crash the cron
        scheduler — it falls back to Europe/Zurich."""
        import asyncio
        from zoneinfo import ZoneInfo

        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, _make_flow())})
        mgr._app_config["timezone"] = "Not/ARealZone"

        captured_now = []

        class _FakeCroniter:
            def __init__(self, expr, now):
                captured_now.append(now)

            def get_next(self, ret_type):
                raise asyncio.CancelledError()

        with patch("croniter.croniter", _FakeCroniter):
            task = asyncio.create_task(mgr._cron_loop("g1", "c1", "0 7 * * *"))
            with pytest.raises(asyncio.CancelledError):
                await task

        assert captured_now[0].tzinfo == ZoneInfo("Europe/Zurich")

    @pytest.mark.asyncio
    async def test_cron_loop_fires_its_node_like_a_debug_fire(self):
        """A due cron tick runs the sheet with the same event overrides the
        debug "fire now" uses (#1276)."""
        import asyncio

        from obs.logic.manager import _cron_fire_overrides

        flow = _make_flow()
        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        mgr._execute_graph = AsyncMock(return_value={})

        sleep_calls = []

        async def _fake_sleep(seconds):
            sleep_calls.append(seconds)
            if len(sleep_calls) >= 2:
                raise asyncio.CancelledError()

        with patch("obs.logic.manager.asyncio.sleep", _fake_sleep):
            task = asyncio.create_task(mgr._cron_loop("g1", "c1", "* * * * *"))
            with pytest.raises(asyncio.CancelledError):
                await task

        mgr._execute_graph.assert_awaited_once_with("g1", "G1", flow, {"c1": {"trigger": True}})
        assert _cron_fire_overrides(["c1"]) == {"c1": {"trigger": True}}

    @pytest.mark.asyncio
    async def test_ical_loop_logs_and_backs_off_on_error(self):
        """_ical_loop swallows an unexpected exception from _execute_graph,
        logs it and backs off for 60s rather than letting the loop die."""
        import asyncio

        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, _make_flow())})
        mgr._execute_graph = AsyncMock(side_effect=RuntimeError("execute failed"))

        sleep_calls = []

        async def _fake_sleep(seconds):
            sleep_calls.append(seconds)
            if len(sleep_calls) >= 2:
                raise asyncio.CancelledError()

        with patch("obs.logic.manager.asyncio.sleep", _fake_sleep):
            task = asyncio.create_task(mgr._ical_loop("g1", "i1", 30))
            with pytest.raises(asyncio.CancelledError):
                await task

        assert sleep_calls == [60, 60]
        assert mgr._execute_graph.await_count == 2
        assert [entry.args[3] for entry in mgr._execute_graph.await_args_list] == [
            {"i1": {}},
            {"i1": {}},
        ]

    @pytest.mark.asyncio
    async def test_start_cron_tasks_sensor_watchdog_node(self):
        """sensor_watchdog nodes also get an autonomous scheduler task."""
        flow = _make_flow(
            nodes=[
                {
                    "id": "w1",
                    "type": "sensor_watchdog",
                    "position": {"x": 0, "y": 0},
                    "data": {"inputs": [{"label": "A", "timeout_s": 10, "fault_value": None}]},
                }
            ]
        )
        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        mgr._start_cron_tasks()
        assert ("g1", "w1") in mgr._cron_tasks
        for task in mgr._cron_tasks.values():
            task.cancel()

    @pytest.mark.asyncio
    async def test_start_cron_tasks_sensor_watchdog_skips_already_running_task(self):
        """A second _start_cron_tasks() call (e.g. from reload()) must not
        replace a still-running watchdog task with a new one."""
        flow = _make_flow(
            nodes=[
                {
                    "id": "w1",
                    "type": "sensor_watchdog",
                    "position": {"x": 0, "y": 0},
                    "data": {"inputs": [{"label": "A", "timeout_s": 10, "fault_value": None}]},
                }
            ]
        )
        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        mgr._start_cron_tasks()
        first_task = mgr._cron_tasks[("g1", "w1")]

        mgr._start_cron_tasks()

        assert mgr._cron_tasks[("g1", "w1")] is first_task
        for task in mgr._cron_tasks.values():
            task.cancel()

    @pytest.mark.asyncio
    async def test_watchdog_loop_logs_and_backs_off_on_error(self):
        """_watchdog_loop swallows an unexpected exception from _execute_graph,
        logs it and backs off for 60s rather than letting the loop die."""
        import asyncio

        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, _make_flow())})
        mgr._execute_graph = AsyncMock(side_effect=RuntimeError("execute failed"))

        sleep_calls = []

        async def _fake_sleep(seconds):
            sleep_calls.append(seconds)
            if len(sleep_calls) >= 2:
                raise asyncio.CancelledError()

        with patch("obs.logic.manager.asyncio.sleep", _fake_sleep):
            task = asyncio.create_task(mgr._watchdog_loop("g1", "w1"))
            with pytest.raises(asyncio.CancelledError):
                await task

        assert sleep_calls == [60, 60]

    @pytest.mark.asyncio
    async def test_watchdog_loop_re_evaluates_the_graph_without_any_external_event(self):
        """The whole point of #1218: the graph must be re-triggered purely on
        a wall-clock schedule, with an empty override — no upstream event, no
        other node in the graph, drives this. sleep_s is derived from the
        node's own shortest configured timeout."""
        import asyncio

        flow = _make_flow(
            nodes=[
                {
                    "id": "w1",
                    "type": "sensor_watchdog",
                    "position": {"x": 0, "y": 0},
                    "data": {"inputs": [{"label": "A", "timeout_s": 10, "fault_value": None}]},
                }
            ]
        )
        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        mgr._execute_graph = AsyncMock(return_value={})

        sleep_calls = []

        async def _fake_sleep(seconds):
            sleep_calls.append(seconds)
            if len(sleep_calls) >= 1:
                raise asyncio.CancelledError()

        with patch("obs.logic.manager.asyncio.sleep", _fake_sleep):
            task = asyncio.create_task(mgr._watchdog_loop("g1", "w1"))
            with pytest.raises(asyncio.CancelledError):
                await task

        mgr._execute_graph.assert_awaited_once_with("g1", "G1", flow, {"w1": {}})
        assert sleep_calls == [2.0]  # min(60, max(1, 10/5))

    @pytest.mark.asyncio
    async def test_watchdog_loop_falls_back_to_default_sleep_without_valid_timeouts(self):
        """No node found / no positive timeout configured → falls back to the
        30s default rather than crashing on an empty min()."""
        import asyncio

        flow = _make_flow(
            nodes=[
                {
                    "id": "w1",
                    "type": "sensor_watchdog",
                    "position": {"x": 0, "y": 0},
                    "data": {"inputs": []},
                }
            ]
        )
        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        mgr._execute_graph = AsyncMock(return_value={})

        sleep_calls = []

        async def _fake_sleep(seconds):
            sleep_calls.append(seconds)
            raise asyncio.CancelledError()

        with patch("obs.logic.manager.asyncio.sleep", _fake_sleep):
            task = asyncio.create_task(mgr._watchdog_loop("g1", "w1"))
            with pytest.raises(asyncio.CancelledError):
                await task

        assert sleep_calls == [30.0]

    @pytest.mark.asyncio
    async def test_watchdog_loop_skips_execution_for_disabled_graph(self):
        """Mirrors _ical_loop: a disabled/missing graph is skipped this tick
        (not executed), and the loop still sleeps at the default interval,
        relying on external cancellation (stop/reload) rather than exiting."""
        import asyncio

        mgr, _, _, _ = _make_logic_manager(graphs={"g1": ("G1", False, _make_flow())})
        mgr._execute_graph = AsyncMock(return_value={})

        sleep_calls = []

        async def _fake_sleep(seconds):
            sleep_calls.append(seconds)
            raise asyncio.CancelledError()

        with patch("obs.logic.manager.asyncio.sleep", _fake_sleep):
            task = asyncio.create_task(mgr._watchdog_loop("g1", "w1"))
            with pytest.raises(asyncio.CancelledError):
                await task

        mgr._execute_graph.assert_not_awaited()
        assert sleep_calls == [30.0]

    @pytest.mark.asyncio
    async def test_concurrent_ical_graph_executions_coalesce_fetch_outcomes(self):
        """Scheduler and event executions share both successful and failed
        refresh attempts."""
        import asyncio

        from icalendar import Calendar

        class _Headers(dict):
            def get_list(self, _key):
                return []

        class _Response:
            status_code = 200
            headers = _Headers({"content-type": "text/calendar"})

            def raise_for_status(self):
                return None

        class _Stream:
            async def __aenter__(self):
                return _Response()

            async def __aexit__(self, *_args):
                return None

        class _Client:
            def stream(self, *_args, **_kwargs):
                return _Stream()

            async def aclose(self):
                return None

        flow = _make_flow(
            nodes=[
                {
                    "id": "i1",
                    "type": "ical",
                    "position": {"x": 0, "y": 0},
                    "data": {"url": "https://example.com/cal.ics"},
                },
            ]
        )
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()
        mgr._ical_result_caches["g1"] = {"removed-node": {"outputs": {}}}
        mgr._hysteresis["g1"] = {"i1": {"_ical_result_cache": {"outputs": {}}}}
        first_started = asyncio.Event()
        release_first = asyncio.Event()
        fetch_count = 0
        fail_fetch = False
        parse_count = 0
        original_from_ical = Calendar.from_ical

        def _count_parse(*args, **kwargs):
            nonlocal parse_count
            parse_count += 1
            return original_from_ical(*args, **kwargs)

        async def _read_body(*_args):
            nonlocal fetch_count
            fetch_count += 1
            first_started.set()
            await release_first.wait()
            if fail_fetch:
                raise RuntimeError("endpoint unavailable")
            return b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"

        with (
            patch(
                "obs.logic.manager._build_ical_fetch_targets",
                return_value=(["https://93.184.216.34/cal.ics"], {"Host": "example.com"}, {}),
            ),
            patch("obs.logic.manager.httpx.AsyncClient", return_value=_Client()),
            patch("obs.logic.manager._read_limited_response_body", side_effect=_read_body),
            patch.object(Calendar, "from_ical", side_effect=_count_parse),
            patch("obs.api.v1.websocket.get_ws_manager") as mock_ws,
        ):
            mock_ws.return_value.broadcast = AsyncMock()
            scheduler_run = asyncio.create_task(mgr._execute_graph("g1", "G1", flow, {"i1": {}}))
            await first_started.wait()
            event_task = asyncio.create_task(mgr._execute_graph("g1", "G1", flow, {"event-node": {"value": 1}}))
            await asyncio.sleep(0)
            assert fetch_count == 1
            release_first.set()
            await asyncio.gather(scheduler_run, event_task)

            assert fetch_count == 1
            assert parse_count == 1

            fail_fetch = True
            first_started = asyncio.Event()
            release_first = asyncio.Event()
            hyst_node = mgr._hysteresis["g1"]["i1"]
            hyst_node.pop("raw")
            hyst_node.pop("_ical_last_attempt_url")
            hyst_node.pop("_ical_last_attempt_ts")

            first_failed_run = asyncio.create_task(mgr._execute_graph("g1", "G1", flow, {"i1": {}}))
            await first_started.wait()
            queued_run = asyncio.create_task(mgr._execute_graph("g1", "G1", flow, {"event-node": {"value": 2}}))
            await asyncio.sleep(0)
            assert fetch_count == 2
            release_first.set()
            await asyncio.gather(first_failed_run, queued_run)

            fail_fetch = False
            flow.nodes[0].data["max_payload_size_mb"] = 8
            await mgr._execute_graph("g1", "G1", flow, {"i1": {}})

        assert fetch_count == 3
        assert mgr._hysteresis["g1"]["i1"]["_ical_last_attempt_limit"] == 8 * 1_048_576
        assert "removed-node" not in mgr._ical_result_caches["g1"]
        assert "_ical_result_cache" not in mgr._hysteresis["g1"]["i1"]

    @pytest.mark.asyncio
    async def test_obsolete_ical_fetch_waiter_stops_after_generation_change(self):
        import asyncio

        class _Headers(dict):
            def get_list(self, _key):
                return []

        class _Response:
            status_code = 200
            headers = _Headers({"content-type": "text/calendar"})

            def raise_for_status(self):
                return None

        class _Stream:
            async def __aenter__(self):
                return _Response()

            async def __aexit__(self, *_args):
                return None

        class _Client:
            def stream(self, *_args, **_kwargs):
                return _Stream()

            async def aclose(self):
                return None

        flow = _make_flow(
            nodes=[
                {
                    "id": "i1",
                    "type": "ical",
                    "position": {"x": 0, "y": 0},
                    "data": {"url": "https://example.com/cal.ics"},
                },
            ],
        )
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()
        first_started = asyncio.Event()
        release_first = asyncio.Event()
        fetch_count = 0

        async def _read_body(*_args):
            nonlocal fetch_count
            fetch_count += 1
            first_started.set()
            await release_first.wait()
            return b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"

        with (
            patch(
                "obs.logic.manager._build_ical_fetch_targets",
                return_value=(["https://93.184.216.34/cal.ics"], {"Host": "example.com"}, {}),
            ),
            patch("obs.logic.manager.httpx.AsyncClient", return_value=_Client()),
            patch("obs.logic.manager._read_limited_response_body", side_effect=_read_body),
            patch("obs.api.v1.websocket.get_ws_manager") as mock_ws,
        ):
            mock_ws.return_value.broadcast = AsyncMock()
            first = asyncio.create_task(mgr._execute_graph("g1", "G1", flow, {"i1": {}}))
            await first_started.wait()
            waiter = asyncio.create_task(mgr._execute_graph("g1", "G1", flow, {"i1": {}}))
            await asyncio.sleep(0)
            mgr.invalidate_cache("g1")
            release_first.set()
            await asyncio.gather(first, waiter)

        assert fetch_count == 1
        assert not mgr._ical_fetch_locks[("g1", "i1")].locked()

    @pytest.mark.asyncio
    async def test_obsolete_ical_precompute_waiter_aborts_before_parsing(self):
        import asyncio

        flow = _make_flow(nodes=[{"id": "i1", "type": "ical", "position": {"x": 0, "y": 0}, "data": {}}])
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()
        mgr._hysteresis["g1"] = {"i1": {"raw": "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"}}
        first_precompute_started = asyncio.Event()
        release_first_precompute = asyncio.Event()
        precompute_calls = 0
        real_to_thread = asyncio.to_thread

        async def _controlled_to_thread(func, *args):
            nonlocal precompute_calls
            if getattr(func, "__name__", "") == "_precompute_ical_node":
                precompute_calls += 1
                first_precompute_started.set()
                await release_first_precompute.wait()
                return func(*args)
            return await real_to_thread(func, *args)

        with (
            patch("obs.logic.manager.asyncio.to_thread", side_effect=_controlled_to_thread),
            patch("obs.api.v1.websocket.get_ws_manager") as mock_ws,
        ):
            mock_ws.return_value.has_logic_debug_subscribers.return_value = False
            first = asyncio.create_task(mgr._execute_graph("g1", "G1", flow, {}))
            await first_precompute_started.wait()
            waiter = asyncio.create_task(mgr._execute_graph("g1", "G1", flow, {}))
            await asyncio.sleep(0)
            mgr.invalidate_cache("g1")
            release_first_precompute.set()
            results = await asyncio.gather(first, waiter)

        assert precompute_calls == 1
        assert results == [{}, {}]

    @pytest.mark.asyncio
    async def test_cancelled_ical_precompute_keeps_lock_until_worker_exits(self):
        import asyncio

        flow = _make_flow(nodes=[{"id": "i1", "type": "ical", "position": {"x": 0, "y": 0}, "data": {}}])
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()
        mgr._hysteresis["g1"] = {"i1": {"raw": "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"}}
        first_precompute_started = asyncio.Event()
        release_first_precompute = asyncio.Event()
        precompute_calls = 0
        real_to_thread = asyncio.to_thread

        async def _controlled_to_thread(func, *args):
            nonlocal precompute_calls
            if getattr(func, "__name__", "") == "_precompute_ical_node":
                precompute_calls += 1
                if precompute_calls == 1:
                    first_precompute_started.set()
                    await release_first_precompute.wait()
                return func(*args)
            return await real_to_thread(func, *args)

        with (
            patch("obs.logic.manager.asyncio.to_thread", side_effect=_controlled_to_thread),
            patch("obs.api.v1.websocket.get_ws_manager") as mock_ws,
        ):
            mock_ws.return_value.has_logic_debug_subscribers.return_value = False
            cancelled = asyncio.create_task(mgr._execute_graph("g1", "G1", flow, {}))
            await first_precompute_started.wait()
            cancelled.cancel()
            replacement = asyncio.create_task(mgr._execute_graph("g1", "G1", flow, {}))
            await asyncio.sleep(0)

            assert precompute_calls == 1
            assert mgr._ical_precompute_locks[("g1", "i1")].locked()

            release_first_precompute.set()
            with pytest.raises(asyncio.CancelledError):
                await cancelled
            await replacement

        assert precompute_calls == 2

    @pytest.mark.asyncio
    async def test_current_ical_cache_skips_precompute_worker_and_lock(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        flow = _make_flow(nodes=[{"id": "i1", "type": "ical", "position": {"x": 0, "y": 0}, "data": {"filters": "[]"}}])
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()
        raw = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"
        mgr._hysteresis["g1"] = {"i1": {"raw": raw}}
        mgr._ical_result_caches["g1"] = {
            "i1": {
                "raw": raw,
                "key": ("[]", "Europe/Zurich", datetime.now(ZoneInfo("Europe/Zurich")).date().isoformat()),
                "outputs": {"events": []},
            }
        }

        with (
            patch("obs.logic.manager.asyncio.to_thread", side_effect=AssertionError("unexpected precompute worker")),
            patch("obs.api.v1.websocket.get_ws_manager") as mock_ws,
        ):
            mock_ws.return_value.has_logic_debug_subscribers.return_value = False
            result = await mgr._execute_graph("g1", "G1", flow, {})

        assert result["i1"]["events"] == []
        assert ("g1", "i1") not in mgr._ical_precompute_locks

    @pytest.mark.asyncio
    async def test_cancelled_ical_fetch_does_not_suppress_replacement_refresh(self):
        import asyncio

        close_count = 0

        class _Headers(dict):
            def get_list(self, _key):
                return []

        class _Response:
            status_code = 200
            headers = _Headers({"content-type": "text/calendar"})

            def raise_for_status(self):
                return None

        class _Stream:
            async def __aenter__(self):
                return _Response()

            async def __aexit__(self, *_args):
                return None

        class _Client:
            def stream(self, *_args, **_kwargs):
                return _Stream()

            async def aclose(self):
                nonlocal close_count
                close_count += 1
                if close_count == 1:
                    raise asyncio.CancelledError()

        flow = _make_flow(
            nodes=[
                {
                    "id": "i1",
                    "type": "ical",
                    "position": {"x": 0, "y": 0},
                    "data": {"url": "https://example.com/cal.ics"},
                },
            ]
        )
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()
        fetch_count = 0

        async def _read_body(*_args):
            nonlocal fetch_count
            fetch_count += 1
            return b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"

        with (
            patch(
                "obs.logic.manager._build_ical_fetch_targets",
                return_value=(["https://93.184.216.34/cal.ics"], {"Host": "example.com"}, {}),
            ),
            patch("obs.logic.manager.httpx.AsyncClient", return_value=_Client()),
            patch("obs.logic.manager._read_limited_response_body", side_effect=_read_body),
            patch("obs.api.v1.websocket.get_ws_manager") as mock_ws,
        ):
            mock_ws.return_value.broadcast = AsyncMock()
            with pytest.raises(asyncio.CancelledError):
                await mgr._execute_graph("g1", "G1", flow, {"i1": {}})

            hyst_node = mgr._hysteresis["g1"]["i1"]
            assert "raw" in hyst_node
            assert "_ical_last_attempt_ts" not in hyst_node
            assert not mgr._ical_fetch_locks[("g1", "i1")].locked()

            await mgr._execute_graph("g1", "G1", flow, {"i1": {}})
            assert "_ical_last_attempt_ts" in mgr._hysteresis["g1"]["i1"]

            hyst_node = mgr._hysteresis["g1"]["i1"]
            for key in ("raw", "_ical_last_attempt_url", "_ical_last_attempt_limit", "_ical_last_attempt_ts"):
                hyst_node.pop(key, None)
            mgr._ical_result_caches["g1"].clear()
            real_to_thread = asyncio.to_thread

            async def _cancel_precompute(func, *args):
                if getattr(func, "__name__", "") == "_precompute_ical_node":
                    func(*args)
                    raise asyncio.CancelledError()
                return await real_to_thread(func, *args)

            with (
                patch("obs.logic.manager.asyncio.to_thread", side_effect=_cancel_precompute),
                pytest.raises(asyncio.CancelledError),
            ):
                await mgr._execute_graph("g1", "G1", flow, {"i1": {}})

            assert mgr._ical_result_caches["g1"] == {}

            async def _invalidate_after_precompute(func, *args):
                if getattr(func, "__name__", "") == "_precompute_ical_node":
                    result = func(*args)
                    mgr.invalidate_cache("g1")
                    mgr._hysteresis.pop("g1", None)
                    mgr._ical_result_caches.pop("g1", None)
                    return result
                return await real_to_thread(func, *args)

            with patch("obs.logic.manager.asyncio.to_thread", side_effect=_invalidate_after_precompute):
                await mgr._execute_graph("g1", "G1", flow, {"i1": {}})

        assert fetch_count == 3
        assert mgr._ical_result_caches.get("g1", {}) == {}

    @pytest.mark.asyncio
    async def test_obsolete_execution_stops_after_ical_precompute(self):
        import asyncio

        write_dp_id = uuid.uuid4()
        flow = _make_flow(
            nodes=[
                {"id": "i1", "type": "ical", "position": {"x": 0, "y": 0}, "data": {}},
                {
                    "id": "write",
                    "type": "datapoint_write",
                    "position": {"x": 200, "y": 0},
                    "data": {"datapoint_id": str(write_dp_id)},
                },
            ]
        )
        mgr, db, event_bus, registry = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()
        registry.get_value = MagicMock(return_value=None)
        mgr._hysteresis["g1"] = {"i1": {"raw": "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"}}
        real_to_thread = asyncio.to_thread

        async def _invalidate_after_precompute(func, *args):
            result = await real_to_thread(func, *args)
            if getattr(func, "__name__", "") == "_precompute_ical_node":
                mgr.invalidate_cache("g1")
            return result

        with (
            patch("obs.logic.manager.asyncio.to_thread", side_effect=_invalidate_after_precompute),
            patch("obs.api.v1.websocket.get_ws_manager") as mock_ws,
        ):
            mock_ws.return_value.has_logic_debug_subscribers.return_value = False
            result = await mgr._execute_graph("g1", "G1", flow, {"write": {"value": 42.0}})

        assert result == {}
        event_bus.publish.assert_not_called()

    @pytest.mark.asyncio
    async def test_ical_snapshot_survives_concurrent_reload_eviction(self):
        import asyncio

        precompute_started = asyncio.Event()
        release_precompute = asyncio.Event()

        flow = _make_flow(
            nodes=[
                {"id": "i1", "type": "ical", "position": {"x": 0, "y": 0}, "data": {}},
            ],
        )
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()
        mgr._hysteresis["g1"] = {"i1": {"raw": "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"}}
        old_cache = {"i1": object()}
        mgr._ical_result_caches["g1"] = old_cache

        real_to_thread = asyncio.to_thread

        async def _pause_precompute(func, *args):
            if getattr(func, "__name__", "") == "_precompute_ical_node":
                precompute_started.set()
                await release_precompute.wait()
            return await real_to_thread(func, *args)

        with (
            patch("obs.logic.manager.asyncio.to_thread", side_effect=_pause_precompute),
            patch("obs.api.v1.websocket.get_ws_manager") as mock_ws,
        ):
            mock_ws.return_value.broadcast = AsyncMock()
            execution = asyncio.create_task(mgr._execute_graph("g1", "G1", flow, {}))
            await precompute_started.wait()
            await mgr.reload()
            release_precompute.set()
            await execution

        assert "g1" not in mgr._ical_result_caches
        assert "i1" in old_cache

    @pytest.mark.asyncio
    async def test_ical_fetch_result_is_discarded_after_graph_removal(self):
        class _Headers(dict):
            def get_list(self, _key):
                return []

        class _Response:
            status_code = 200
            headers = _Headers({"content-type": "text/calendar"})

            def raise_for_status(self):
                return None

        class _Stream:
            async def __aenter__(self):
                return _Response()

            async def __aexit__(self, *_args):
                return None

        class _Client:
            def stream(self, *_args, **_kwargs):
                return _Stream()

            async def aclose(self):
                return None

        flow = _make_flow(
            nodes=[
                {
                    "id": "i1",
                    "type": "ical",
                    "position": {"x": 0, "y": 0},
                    "data": {"url": "https://example.com/cal.ics"},
                },
            ],
        )
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()

        async def _remove_during_fetch(*_args):
            mgr.remove_graph("g1")
            return b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"

        with (
            patch(
                "obs.logic.manager._build_ical_fetch_targets",
                return_value=(["https://93.184.216.34/cal.ics"], {"Host": "example.com"}, {}),
            ),
            patch("obs.logic.manager.httpx.AsyncClient", return_value=_Client()),
            patch("obs.logic.manager._read_limited_response_body", side_effect=_remove_during_fetch),
            patch("obs.api.v1.websocket.get_ws_manager") as mock_ws,
        ):
            mock_ws.return_value.broadcast = AsyncMock()
            await mgr._execute_graph("g1", "G1", flow, {})

        assert "g1" not in mgr._hysteresis
        assert "g1" not in mgr._ical_result_caches
        assert "g1" not in mgr._ical_cache_generations

    @pytest.mark.asyncio
    async def test_ical_result_cache_is_shared_without_copy_for_async_replay(self):
        copy_count = 0

        class _CopyAware:
            def __deepcopy__(self, _memo):
                nonlocal copy_count
                copy_count += 1
                return self

        flow = _make_flow(
            nodes=[
                {"id": "api", "type": "api_client", "position": {"x": 0, "y": 0}, "data": {}},
                {"id": "i1", "type": "ical", "position": {"x": 200, "y": 0}, "data": {}},
            ],
            edges=[
                {
                    "id": "api-i1",
                    "source": "api",
                    "target": "i1",
                    "sourceHandle": "response",
                    "targetHandle": "in",
                }
            ],
        )
        mgr, db, _, _ = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()
        sentinel = _CopyAware()
        mgr._ical_result_caches["g1"] = {"i1": sentinel}

        with patch("obs.api.v1.websocket.get_ws_manager") as mock_ws:
            mock_ws.return_value.broadcast = AsyncMock()
            await mgr._execute_graph("g1", "G1", flow, {})

        assert mgr._ical_result_caches["g1"]["i1"] is sentinel
        assert copy_count == 0

    @pytest.mark.asyncio
    async def test_ical_graph_can_reenter_during_datapoint_publication(self):
        """Publishing a write may synchronously invoke the same graph again;
        iCalendar synchronization must not lock the whole execution."""
        import asyncio

        write_dp_id = uuid.uuid4()
        flow = _make_flow(
            nodes=[
                {"id": "i1", "type": "ical", "position": {"x": 0, "y": 0}, "data": {}},
                {
                    "id": "n_write",
                    "type": "datapoint_write",
                    "position": {"x": 200, "y": 0},
                    "data": {"datapoint_id": str(write_dp_id)},
                },
            ]
        )
        mgr, db, event_bus, registry = _make_logic_manager(graphs={"g1": ("G1", True, flow)})
        db.execute_and_commit = AsyncMock()
        registry.get_value = MagicMock(return_value=None)
        publish_count = 0

        async def _publish_and_reenter(_event):
            nonlocal publish_count
            publish_count += 1
            if publish_count == 1:
                await mgr._execute_graph("g1", "G1", flow, {})

        event_bus.publish.side_effect = _publish_and_reenter
        with patch("obs.api.v1.websocket.get_ws_manager") as mock_ws:
            mock_ws.return_value.broadcast = AsyncMock()
            await asyncio.wait_for(
                mgr._execute_graph("g1", "G1", flow, {"n_write": {"value": 42.0}}),
                timeout=1,
            )

        assert publish_count == 1
