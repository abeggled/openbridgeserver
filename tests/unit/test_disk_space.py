"""A nearly full disk is named in the log before SQLite fails on it (#1555)."""

from __future__ import annotations

import asyncio
import logging
import re
from collections import namedtuple
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml

from obs.db import disk_space
from obs.db.disk_space import LOW_DISK_SPACE_BYTES, DiskSpaceGuard
from obs.db.maintenance import DatabaseMaintenanceScheduler, init_db_maintenance_scheduler

ROOT = Path(__file__).resolve().parents[2]
_Usage = namedtuple("_Usage", "total used free")


@pytest.fixture
def free_bytes(monkeypatch):
    """Set the free space shutil.disk_usage reports; records the directories asked for."""
    state = {"free": 10 * LOW_DISK_SPACE_BYTES, "asked": []}

    def usage(directory):
        state["asked"].append(Path(directory))
        return _Usage(0, 0, state["free"])

    monkeypatch.setattr(disk_space.shutil, "disk_usage", usage)
    return state


def _messages(caplog, level):
    return [r.getMessage() for r in caplog.records if r.name == "obs.db.disk_space" and r.levelno == level]


def test_enough_free_space_logs_nothing(tmp_path, free_bytes, caplog):
    guard = DiskSpaceGuard(str(tmp_path / "obs.db"))

    with caplog.at_level(logging.INFO):
        assert guard.check() == 10 * LOW_DISK_SPACE_BYTES

    assert caplog.records == []
    assert free_bytes["asked"] == [tmp_path]


def test_low_disk_space_is_logged_once_and_its_recovery_too(tmp_path, free_bytes, caplog):
    guard = DiskSpaceGuard(str(tmp_path / "obs.db"))
    free_bytes["free"] = 5 * 1024 * 1024

    with caplog.at_level(logging.INFO):
        guard.check()
        guard.check()
        free_bytes["free"] = 10 * LOW_DISK_SPACE_BYTES
        guard.check()
        guard.check()

    errors = _messages(caplog, logging.ERROR)
    assert len(errors) == 1
    assert "Disk nearly full: only 5 MiB free" in errors[0]
    assert "disk I/O error" in errors[0]
    assert "journalctl --vacuum-size" in errors[0]
    assert len(_messages(caplog, logging.INFO)) == 1
    assert "Disk space recovered" in _messages(caplog, logging.INFO)[0]


def test_missing_database_directory_checks_its_closest_existing_parent(tmp_path, free_bytes):
    DiskSpaceGuard(str(tmp_path / "not" / "yet" / "obs.db")).check()

    assert free_bytes["asked"] == [tmp_path]


@pytest.mark.parametrize("path", [":memory:", "file::memory:?cache=shared"])
def test_memory_database_is_not_checked(path, free_bytes):
    assert DiskSpaceGuard(path).check() is None
    assert free_bytes["asked"] == []


def test_unreadable_file_system_is_a_warning(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(disk_space.shutil, "disk_usage", MagicMock(side_effect=PermissionError("denied")))

    with caplog.at_level(logging.INFO):
        assert DiskSpaceGuard(str(tmp_path / "obs.db")).check() is None

    assert "could not be read" in _messages(caplog, logging.WARNING)[0]


@pytest.mark.asyncio
async def test_maintenance_checks_the_disk_before_each_checkpoint():
    db = MagicMock()
    db.checkpoint = AsyncMock()
    guard = MagicMock()
    scheduler = DatabaseMaintenanceScheduler(db, interval_seconds=0.01, disk_guard=guard)

    scheduler.start()
    for _ in range(50):
        await asyncio.sleep(0.01)
        if guard.check.call_count >= 2:
            break
    await scheduler.stop()

    assert guard.check.call_count >= 2
    assert db.checkpoint.await_count >= 2


@pytest.mark.asyncio
async def test_init_passes_the_disk_guard_to_the_scheduler():
    db = MagicMock()
    db.checkpoint = AsyncMock()
    guard = MagicMock()

    scheduler = init_db_maintenance_scheduler(db, interval_seconds=10, disk_guard=guard)
    await asyncio.sleep(0)
    await scheduler.stop()

    guard.check.assert_called_once_with()


# ---------------------------------------------------------------------------
# LXC template: a capped journal and no second copy in /var/log/syslog
# ---------------------------------------------------------------------------


def _journald_dropin(text: str) -> list[str]:
    m = re.search(r"cat > /etc/systemd/journald\.conf\.d/obs\.conf << 'EOF'\n(.*?)\n\s*EOF\n", text, re.DOTALL)
    assert m, "LXC template must install a journald drop-in"
    return [line.strip() for line in m.group(1).splitlines()]


def _lxc_install_scripts() -> dict[str, str]:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "lxc-template.yml").read_text(encoding="utf-8"))
    steps = [step.get("run", "") for job in workflow["jobs"].values() for step in job.get("steps", [])]
    install = [run for run in steps if "<<'INSTALL'" in run]
    assert len(install) == 1
    return {"local build": (ROOT / "tools" / "_lxc-inner.sh").read_text(encoding="utf-8"), "release workflow": install[0]}


@pytest.mark.parametrize("build", ["local build", "release workflow"])
def test_lxc_template_caps_the_journal_and_drops_rsyslog(build):
    script = _lxc_install_scripts()[build]

    assert _journald_dropin(script) == ["[Journal]", "SystemMaxUse=200M", "ForwardToSyslog=no"]
    assert "apt-get purge -y rsyslog" in script


@pytest.mark.asyncio
@pytest.mark.parametrize("path_style", ["plain_path", "sqlite_uri", "file_symlink"])
async def test_guard_checks_the_filesystem_used_by_sqlite(tmp_path, monkeypatch, caplog, path_style):
    """Review on PR #1560: a file: URI and a symlinked DB are checked where SQLite writes."""
    from obs.db.database import Database

    data_dir = (tmp_path / "mounted-data").resolve()
    data_dir.mkdir()
    target = data_dir / "obs.db"
    target.touch()
    monkeypatch.chdir(tmp_path)
    if path_style == "plain_path":
        configured = str(target)
    elif path_style == "sqlite_uri":
        configured = f"{target.as_uri()}?mode=rwc"
    else:
        link = tmp_path / "obs.db"
        link.symlink_to(target)
        configured = str(link)

    database = Database(configured)
    await database.connect()
    try:
        row = await database.fetchone("PRAGMA database_list")
        assert Path(row["file"]).resolve() == target
        checked = []

        def disk_usage(directory):
            directory = Path(directory).resolve()
            checked.append(directory)
            return _Usage(0, 0, 5 * 1024**2 if directory == data_dir else 500 * 1024**2)

        monkeypatch.setattr(disk_space.shutil, "disk_usage", disk_usage)
        with caplog.at_level(logging.ERROR):
            DiskSpaceGuard(configured).check()

        assert checked == [data_dir]
        assert "only 5 MiB free" in _messages(caplog, logging.ERROR)[0]
    finally:
        await database.disconnect()


def test_guard_falls_back_to_an_existing_parent_of_a_uri_before_the_first_start(tmp_path, monkeypatch):
    checked = []
    monkeypatch.setattr(disk_space.shutil, "disk_usage", lambda d: checked.append(Path(d)) or _Usage(0, 0, 500 * 1024**2))

    DiskSpaceGuard(f"{(tmp_path / 'new' / 'obs.db').as_uri()}?mode=rwc").check()

    assert checked == [tmp_path.resolve()]
