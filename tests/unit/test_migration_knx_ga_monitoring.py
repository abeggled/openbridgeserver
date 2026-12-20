"""Migration V58 (#1474): group address monitoring apart from device health.

A database at V57 may hold group address checks configured on a device. They
move to the group address, the device becomes the expected sender, and their
check series — it described the group address — is dropped.
"""

from __future__ import annotations

import pytest

from obs.db import database
from obs.db.database import Database, _migration_v58_knx_ga_monitoring

NOW = "2026-12-20T12:00:00+00:00"


async def _v57_db(monkeypatch) -> Database:
    monkeypatch.setattr(database, "MIGRATIONS", [m for m in database.MIGRATIONS if m[0] <= 57])
    db = Database(":memory:")
    await db.connect()
    monkeypatch.undo()
    return db


async def _insert_v57_monitoring(db: Database, pa: str, method: str, *, group_address=None, window=None, enabled=1) -> None:
    await db.execute(
        """INSERT INTO knx_device_monitoring (individual_address, method, enabled, interval_s, timeout_s, fail_threshold,
               recover_threshold, group_address, passive_window_s, stale_after_s, updated_at)
           VALUES (?, ?, ?, 900, 2, 4, 1, ?, ?, 7200, ?)""",
        (pa, method, enabled, group_address, window, NOW),
    )
    await db.execute(
        "INSERT INTO knx_device_check_state (individual_address, state, updated_at) VALUES (?, 'suspect', ?)",
        (pa, NOW),
    )


@pytest.mark.asyncio
async def test_group_address_checks_move_to_the_group_address(monkeypatch):
    db = await _v57_db(monkeypatch)
    try:
        await _insert_v57_monitoring(db, "1.1.5", "ga_passive", group_address="1/2/3", window=600)
        await _insert_v57_monitoring(db, "1.1.6", "ga_read", group_address="1/2/3")  # same address: the first one wins
        await _insert_v57_monitoring(db, "1.1.7", "ga_read", group_address="1/2/4", enabled=0)
        await _insert_v57_monitoring(db, "1.1.8", "pa_check")
        await _insert_v57_monitoring(db, "1.1.9", "none")
        await db.commit()

        await _migration_v58_knx_ga_monitoring(db.conn)
        await db.conn.commit()

        ga_rows = {row["group_address"]: dict(row) for row in await db.fetchall("SELECT * FROM knx_ga_monitoring")}
        assert set(ga_rows) == {"1/2/3", "1/2/4"}
        assert ga_rows["1/2/3"]["method"] == "ga_passive" and ga_rows["1/2/3"]["expected_source"] == "1.1.5"
        assert ga_rows["1/2/3"]["passive_window_s"] == 600 and ga_rows["1/2/3"]["interval_s"] == 900
        assert ga_rows["1/2/4"]["enabled"] == 0 and ga_rows["1/2/4"]["expected_source"] == "1.1.7"

        devices = {row["individual_address"]: dict(row) for row in await db.fetchall("SELECT * FROM knx_device_monitoring")}
        assert set(devices) == {"1.1.5", "1.1.6", "1.1.7", "1.1.8", "1.1.9"}
        assert devices["1.1.8"]["method"] == "pa_check" and devices["1.1.8"]["enabled"] == 1
        assert devices["1.1.5"]["method"] == "none" and devices["1.1.5"]["enabled"] == 0
        assert devices["1.1.5"]["stale_after_s"] == 7200  # the passive device setting stays
        assert "group_address" not in devices["1.1.5"]

        states = {row["individual_address"] for row in await db.fetchall("SELECT individual_address FROM knx_device_check_state")}
        assert states == {"1.1.8", "1.1.9"}

        with pytest.raises(Exception, match="CHECK constraint"):
            await db.execute(
                "INSERT INTO knx_device_monitoring (individual_address, method, updated_at) VALUES ('1.1.10', 'ga_read', ?)",
                (NOW,),
            )
        with pytest.raises(Exception, match="interner Schreibweise"):
            await db.execute("INSERT INTO knx_ga_monitoring (group_address, updated_at) VALUES ('1/515', ?)", (NOW,))
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_a_device_table_without_group_address_checks_keeps_its_devices(monkeypatch):
    db = await _v57_db(monkeypatch)
    try:
        await _insert_v57_monitoring(db, "1.1.8", "pa_check")
        await _insert_v57_monitoring(db, "1.1.9", "ga_read")  # a group address check without an address
        await db.commit()

        await _migration_v58_knx_ga_monitoring(db.conn)
        await db.conn.commit()

        assert await db.fetchall("SELECT * FROM knx_ga_monitoring") == []
        devices = {row["individual_address"]: row["method"] for row in await db.fetchall("SELECT * FROM knx_device_monitoring")}
        assert devices == {"1.1.8": "pa_check", "1.1.9": "none"}
        states = {row["individual_address"] for row in await db.fetchall("SELECT individual_address FROM knx_device_check_state")}
        assert states == {"1.1.8"}
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_running_v58_again_changes_nothing():
    db = Database(":memory:")
    await db.connect()
    try:
        await db.execute(
            "INSERT INTO knx_device_monitoring (individual_address, method, enabled, updated_at) VALUES ('1.1.8', 'pa_check', 1, ?)",
            (NOW,),
        )
        await db.commit()

        await _migration_v58_knx_ga_monitoring(db.conn)
        await db.conn.commit()

        rows = await db.fetchall("SELECT individual_address, method, enabled FROM knx_device_monitoring")
        assert [dict(row) for row in rows] == [{"individual_address": "1.1.8", "method": "pa_check", "enabled": 1}]
    finally:
        await db.disconnect()
