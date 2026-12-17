"""What a telemetry ping contains (issues #1237, #1240).

``ALLOWED_KEYS`` and, with the second consent, ``ALLOWED_FEATURE_KEYS`` below
``features`` are the complete list. The server validates against the same
list (``tests/contracts/telemetry-ping.schema.json``), and the privacy policy
and the help page name every key: adding one means changing all of them and
asking for consent again.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from obs.core import platform_info
from obs.update.versions import parse_version

SCHEMA_VERSION = 1

ALLOWED_KEYS = frozenset({"schema", "installation_id", "version", "channel", "platform", "arch", "os_id", "python"})
ALLOWED_FEATURE_KEYS = frozenset({"adapters", "datapoints_bucket", "history_backend", "logic_graphs_bucket"})

# (exclusive upper bound, label); anything from the last bound up gets the final label.
DATAPOINT_BUCKETS = ((100, "<100"), (1_000, "<1k"), (10_000, "<10k"))
DATAPOINT_BUCKET_TOP = ">=10k"
LOGIC_GRAPH_BUCKETS = ((1, "0"), (10, "<10"), (50, "<50"))
LOGIC_GRAPH_BUCKET_TOP = ">=50"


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


def _bucket(count: int, buckets: tuple[tuple[int, str], ...], top: str) -> str:
    return next((label for bound, label in buckets if count < bound), top)


def build_features_payload(*, adapter_types: Iterable[str], datapoints: int, history_backend: str, logic_graphs: int) -> dict[str, Any]:
    """Type names and size classes only — no names, no addresses, no exact counts."""
    return {
        "adapters": sorted({adapter_type.lower() for adapter_type in adapter_types}),
        "datapoints_bucket": _bucket(datapoints, DATAPOINT_BUCKETS, DATAPOINT_BUCKET_TOP),
        "history_backend": history_backend,
        "logic_graphs_bucket": _bucket(logic_graphs, LOGIC_GRAPH_BUCKETS, LOGIC_GRAPH_BUCKET_TOP),
    }


async def collect_features_payload(db: Any) -> dict[str, Any]:
    from obs.adapters import registry as adapter_registry
    from obs.core.system_datapoints import SYSTEM_DATAPOINTS
    from obs.history.factory import get_history_backend

    rows = await db.fetchall("SELECT DISTINCT adapter_type FROM adapter_instances WHERE enabled=1")
    datapoints = await db.fetchone("SELECT COUNT(*) AS c FROM datapoints")
    graphs = await db.fetchone("SELECT COUNT(*) AS c FROM logic_graphs")
    return build_features_payload(
        # Only types this version knows: a leftover row must not put free text into the payload.
        adapter_types={row["adapter_type"] for row in rows} & set(adapter_registry.all_types()),
        datapoints=max(0, datapoints["c"] - len(SYSTEM_DATAPOINTS)),
        history_backend=await get_history_backend(db),
        logic_graphs=graphs["c"],
    )
