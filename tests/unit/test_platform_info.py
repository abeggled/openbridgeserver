"""Platform detection: build markers first, heuristics second (issue #1236)."""

from __future__ import annotations

import platform
import subprocess
import sys
from pathlib import Path

import pytest

from obs.core import platform_info

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def bare_linux(monkeypatch, tmp_path):
    """A Linux host without any marker or container hint."""
    monkeypatch.delenv(platform_info.INSTALL_KIND_ENV, raising=False)
    monkeypatch.delenv("container", raising=False)
    monkeypatch.setattr(platform_info, "INSTALL_KIND_FILE", tmp_path / "install-kind")
    monkeypatch.setattr(platform_info, "DOCKERENV_FILE", tmp_path / "dockerenv")
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    _virt(monkeypatch, "none\n")
    yield
    platform_info._systemd_container.cache_clear()


def _virt(monkeypatch, stdout: str | None = None, error: Exception | None = None) -> None:
    def run(cmd, **_kwargs):
        if error is not None:
            raise error
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    platform_info._systemd_container.cache_clear()
    monkeypatch.setattr(platform_info.subprocess, "run", run)


def test_docker_marker_from_the_environment(monkeypatch):
    monkeypatch.setenv(platform_info.INSTALL_KIND_ENV, "docker")
    assert platform_info.detect_install_kind() == "docker"


def test_lxc_marker_file_beats_the_heuristics():
    platform_info.INSTALL_KIND_FILE.write_text("lxc\n")
    platform_info.DOCKERENV_FILE.touch()
    assert platform_info.detect_install_kind() == "lxc"


def test_unknown_marker_falls_back_to_the_heuristics(monkeypatch):
    monkeypatch.setenv(platform_info.INSTALL_KIND_ENV, "spaceship")
    platform_info.INSTALL_KIND_FILE.write_bytes(b"\xff\xfe")
    assert platform_info.detect_install_kind() == "native"


def test_marker_also_counts_off_linux(monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    assert platform_info.detect_install_kind() == "unknown"
    monkeypatch.setenv(platform_info.INSTALL_KIND_ENV, "native")
    assert platform_info.detect_install_kind() == "native"


def test_dockerenv_file():
    platform_info.DOCKERENV_FILE.touch()
    assert platform_info.detect_install_kind() == "docker"


@pytest.mark.parametrize(
    ("container", "expected"),
    [("podman", "docker"), ("oci", "docker"), ("lxc", "lxc"), ("systemd-nspawn", "native")],
)
def test_container_variable(monkeypatch, container, expected):
    monkeypatch.setenv("container", container)
    assert platform_info.detect_install_kind() == expected


def test_systemd_reports_lxc(monkeypatch):
    _virt(monkeypatch, "lxc\n")
    assert platform_info.detect_install_kind() == "lxc"


@pytest.mark.parametrize("error", [None, FileNotFoundError(), subprocess.TimeoutExpired("systemd-detect-virt", 2)])
def test_native(monkeypatch, error):
    _virt(monkeypatch, "none\n", error)
    assert platform_info.detect_install_kind() == "native"


def test_arch(monkeypatch):
    monkeypatch.setattr(platform, "machine", lambda: "aarch64")
    assert platform_info.detect_arch() == "aarch64"
    monkeypatch.setattr(platform, "machine", lambda: "")
    assert platform_info.detect_arch() == "unknown"


@pytest.mark.parametrize(
    ("release", "expected"),
    [({"ID": "debian"}, "debian"), ({"ID": "linux"}, "unknown"), ({}, "unknown"), ({"ID": "My Home Server"}, "unknown")],
)
def test_os_id(monkeypatch, release, expected):
    monkeypatch.setattr(platform, "freedesktop_os_release", lambda: release)
    assert platform_info.detect_os_id() == expected


def test_os_id_without_readable_os_release(monkeypatch):
    def missing():
        raise OSError("no os-release")

    monkeypatch.setattr(platform, "freedesktop_os_release", missing)
    assert platform_info.detect_os_id() == "unknown"


def test_python_is_major_minor_only():
    assert platform_info.detect_python() == ".".join(map(str, sys.version_info[:2]))


@pytest.mark.parametrize("install_kind", ["docker", "lxc", "native"])
def test_support_export_uses_the_detection(monkeypatch, install_kind):
    from obs.api.v1 import support

    monkeypatch.setenv(platform_info.INSTALL_KIND_ENV, install_kind)
    assert support._build_installation_info()["installation_type"] == install_kind
    environment = support._detect_runtime_environment()
    assert (environment["docker"], environment["lxc"]) == (install_kind == "docker", install_kind == "lxc")


def test_builds_leave_their_marker():
    assert "ENV OBS_INSTALL_KIND=docker" in (ROOT / "Dockerfile").read_text()
    workflow = (ROOT / ".github/workflows/lxc-template.yml").read_text()
    assert 'echo "lxc" | sudo tee "$ROOTFS/opt/obs/install-kind"' in workflow
    assert 'echo "lxc" | tee "$ROOTFS/opt/obs/install-kind"' in (ROOT / "tools/_lxc-inner.sh").read_text()
    # One mention only: the marker is in the template, not in the app bundle.
    assert workflow.count("install-kind") == 1
    assert "install-kind" not in (ROOT / "scripts/obs-update").read_text()
