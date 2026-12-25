"""Consistent copies of the configuration database, shared by the API export and ``obs-admin``."""

from __future__ import annotations

import sqlite3


def copy_for_backup(source: sqlite3.Connection, dest: sqlite3.Connection) -> None:
    """Copy ``source`` into ``dest`` without the telemetry state (issue #1235).

    Consent and installation ID belong to one installation. A copy can be started
    directly as a database, so filtering on restore alone would not be enough.
    """
    source.backup(dest)
    # Overwrite the deleted rows: without it the ID stays readable in the file.
    dest.execute("PRAGMA secure_delete=ON")
    if dest.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_settings'").fetchone():
        dest.execute("DELETE FROM app_settings WHERE key LIKE 'telemetry.%'")
    dest.commit()
