"""What a telemetry ping contains (issue #1237).

``ALLOWED_KEYS`` is the complete list. The server validates against the same
list (``tests/contracts/telemetry-ping.schema.json``), and the privacy policy
and the help page name every key: adding one means changing all of them and
asking for consent again.
"""

from __future__ import annotations

from typing import Any

from obs.core import platform_info
from obs.update.versions import parse_version

SCHEMA_VERSION = 1

ALLOWED_KEYS = frozenset({"schema", "installation_id", "version", "channel", "platform", "arch", "os_id", "python"})


def release_channel(version: str) -> str:
    """``stable``, ``rc`` or ``nightly``; ``dev`` for anything that is no release."""
    parsed = parse_version(version)
    return parsed.kind if parsed is not None else "dev"


def build_basic_payload(
    installation_id: str | None,
    *,
    version: str,
    install_kind: str,
    arch: str,
    os_id: str,
    python: str,
) -> dict[str, Any]:
    return {
        "schema": SCHEMA_VERSION,
        "installation_id": installation_id,
        "version": version,
        "channel": release_channel(version),
        "platform": install_kind,
        "arch": arch,
        "os_id": os_id,
        "python": python,
    }


def collect_basic_payload(installation_id: str | None, version: str) -> dict[str, Any]:
    """The basic payload of this installation. May start a subprocess: call it off the event loop."""
    return build_basic_payload(
        installation_id,
        version=version,
        install_kind=platform_info.detect_install_kind(),
        arch=platform_info.detect_arch(),
        os_id=platform_info.detect_os_id(),
        python=platform_info.detect_python(),
    )
