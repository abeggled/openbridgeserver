"""Copies of the configuration database for backup and restore, shared by the API and ``obs-admin``.

Telemetry consent and installation ID (issue #1235) belong to one installation, not to its data:
they never leave with a copy and never arrive with one.
"""

from __future__ import annotations

import sqlite3

_TELEMETRY_ROWS = "FROM app_settings WHERE key LIKE 'telemetry.%'"


def _has_settings(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_settings'").fetchone() is not None


def copy_for_backup(source: sqlite3.Connection, dest: sqlite3.Connection) -> None:
    """Copy ``source`` into ``dest`` without the telemetry state.

    A copy can be started directly as a database, so filtering on restore alone would not be enough.
    """
    source.backup(dest)
    if _has_settings(dest):
        dest.execute(f"DELETE {_TELEMETRY_ROWS}")
        dest.commit()
    # Rebuild the file: a deleted ID, also one deleted in the source long ago, stays readable otherwise.
    dest.execute("VACUUM")


def restore_copy(copy: sqlite3.Connection, live: sqlite3.Connection) -> None:
    """Replace ``live`` with ``copy``, except for the telemetry state.

    ``copy`` is changed first, so there is no moment at which ``live`` holds a foreign consent.
    """
    own = live.execute(f"SELECT key, value {_TELEMETRY_ROWS}").fetchall() if _has_settings(live) else []
    if _has_settings(copy):
        copy.execute(f"DELETE {_TELEMETRY_ROWS}")
        copy.executemany("INSERT INTO app_settings (key, value) VALUES (?,?)", own)
        copy.commit()
    copy.backup(live)
