"""Warn clearly before the disk holding the main database runs full (#1555).

SQLite reports a full disk only indirectly: as ``disk I/O error`` while it checkpoints
the WAL, or as ``database or disk is full``. On a full LXC rootfs OBS then failed at
start-up with nothing but that error, and a failed login looked like a wrong password.
The guard checks the free space at start-up and with every DB maintenance run, and
names the cause and the usual remedies once it drops below a minimum.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

logger = logging.getLogger(__name__)

# Below this, the next history writes, a backup or a WAL checkpoint can fill the disk.
LOW_DISK_SPACE_BYTES = 100 * 1024 * 1024


def _existing_directory(path: Path) -> Path:
    """The directory of *path*, or its closest existing parent before the first start."""
    directory = path.parent
    while not directory.exists() and directory != directory.parent:
        directory = directory.parent
    return directory


class DiskSpaceGuard:
    """Logs once when the free space drops below the minimum, and once when it recovers."""

    def __init__(self, db_path: str, minimum_bytes: int = LOW_DISK_SPACE_BYTES) -> None:
        from obs.ringbuffer.ringbuffer import _is_sqlite_memory_path, _sqlite_filesystem_path

        # The file SQLite really opens: a file: URI read like Database reads it, and a
        # symlink followed to its target, which may lie on another volume.
        self._directory = (
            None if _is_sqlite_memory_path(db_path) else _existing_directory(Path(_sqlite_filesystem_path(db_path)).expanduser().resolve())
        )
        self._minimum = minimum_bytes
        self._low = False

    def check(self) -> int | None:
        """Return the free bytes next to the database; ``None`` for a memory DB or an unreadable file system."""
        if self._directory is None:
            return None
        try:
            free = shutil.disk_usage(self._directory).free
        except OSError as exc:
            logger.warning("Free disk space of %s could not be read: %s", self._directory, exc)
            return None
        low = free < self._minimum
        if low and not self._low:
            logger.error(
                "Disk nearly full: only %d MiB free on the file system of %s (minimum %d MiB). "
                "Once it is full, SQLite fails with 'disk I/O error' or 'database or disk is full' and OBS cannot start. "
                "Free space, e.g. shrink the system journal (journalctl --vacuum-size=200M), remove old log files and backups, "
                "or lower the log level (obs-admin loglevel set WARNING).",
                free // (1024 * 1024),
                self._directory,
                self._minimum // (1024 * 1024),
            )
        elif not low and self._low:
            logger.info("Disk space recovered: %d MiB free on the file system of %s", free // (1024 * 1024), self._directory)
        self._low = low
        return free
