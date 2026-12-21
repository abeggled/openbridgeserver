"""KNX device health, active reachability checks and bus diagnostics (#1474).

See ``docs/architecture/knx-health.md`` for the model, the capability matrix
and the lab test matrix.
"""

from obs.knx_health.service import KnxHealthService, get_knx_health, init_knx_health, try_get_knx_health

__all__ = ["KnxHealthService", "get_knx_health", "init_knx_health", "try_get_knx_health"]
