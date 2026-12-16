"""What OBS runs on: installation kind, architecture, distribution, Python (issue #1236).

The installation kind comes from a marker the build leaves behind; heuristics
only answer for installations that predate the marker or were set up by hand.
"""

from __future__ import annotations

import os
import platform
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

import obs

UNKNOWN = "unknown"
INSTALL_KINDS = frozenset({"docker", "lxc", "native"})

# Set by the Dockerfile.
INSTALL_KIND_ENV = "OBS_INSTALL_KIND"
# Written next to the obs package by the LXC template build.
INSTALL_KIND_FILE = Path(obs.__file__).resolve().parent.parent / "install-kind"
DOCKERENV_FILE = Path("/.dockerenv")

# Values of the `container` variable that OCI runtimes set for their main process.
_OCI_CONTAINER_VALUES = frozenset({"docker", "oci", "podman"})
# os-release falls back to ID=linux when the file names no distribution.
_OS_ID_RE = re.compile(r"(?!linux$)[a-z0-9._-]{1,32}")


def _install_kind_marker() -> str | None:
    try:
        file_marker = INSTALL_KIND_FILE.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        file_marker = ""
    for marker in (os.environ.get(INSTALL_KIND_ENV, ""), file_marker):
        kind = marker.strip().lower()
        if kind in INSTALL_KINDS:
            return kind
    return None


@lru_cache(maxsize=1)
def _systemd_container() -> str:
    """The container manager systemd sees; empty without systemd. Cannot change at run time."""
    try:
        result = subprocess.run(["systemd-detect-virt", "--container"], capture_output=True, text=True, timeout=2, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip()


def detect_install_kind() -> str:
    """``docker``, ``lxc``, ``native`` or ``unknown``."""
    marker = _install_kind_marker()
    if marker is not None:
        return marker
    if platform.system() != "Linux":
        return UNKNOWN
    container = os.environ.get("container", "").lower()
    if DOCKERENV_FILE.exists() or container in _OCI_CONTAINER_VALUES:
        return "docker"
    if container == "lxc" or _systemd_container() == "lxc":
        return "lxc"
    return "native"


def detect_arch() -> str:
    return platform.machine() or UNKNOWN


def detect_os_id() -> str:
    """The distribution's ``ID`` from os-release, nothing else from that file."""
    try:
        os_id = platform.freedesktop_os_release().get("ID", "")
    except (OSError, UnicodeDecodeError):
        return UNKNOWN
    return os_id if _OS_ID_RE.fullmatch(os_id) else UNKNOWN


def detect_python() -> str:
    return f"{sys.version_info[0]}.{sys.version_info[1]}"
