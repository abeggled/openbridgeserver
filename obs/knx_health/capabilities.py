"""Capability matrix of the KNX diagnostics per connection type (#1474, KNX-BUS-01).

Derived from the xknx 4.1 source, not measured in a lab: every cell carries
``lab_verified=False`` until the hardware columns of
``docs/architecture/knx-health.md`` are filled in. A value that is not
available is shown as such and never estimated.

Findings from the code analysis:

* All five connection types hand every received cEMI frame to
  ``CEMIHandler.handle_raw_cemi`` (``KNXIPInterface.cemi_received``), so the
  observer sees control field 1/2 of every ``L_Data.ind``: repeat bit, hop
  count, priority, source and destination.
* Whether repeated frames reach OBS at all is up to the KNX/IP interface or
  router: many acknowledge and drop TP repetitions before tunnelling them.
  Only the repeat bit classifies a repetition; two identical frames without it
  are two logical telegrams.
* ``L_Data.con`` with its confirm-error bit comes from the tunnelling server.
  For routing xknx generates the confirmation locally
  (``Routing.send_cemi``), so confirmations and their timeouts carry no
  information there.
* Tunnel sequence errors are only logged by xknx, not exposed as structured
  signals; busmonitor mode (``L_Busmon.ind``) is not implemented by xknx.
* Collisions, bit errors, bus voltage, bus current and bus load in percent are
  not part of a cEMI ``L_Data`` frame and therefore unavailable everywhere.
"""

from __future__ import annotations

from obs.knx_health.models import CapabilityCell

CONNECTION_TYPES = ("tunneling", "tunneling_tcp", "tunneling_secure", "routing", "routing_secure")
_TUNNELING = frozenset({"tunneling", "tunneling_tcp", "tunneling_secure"})

CAPABILITY_KEYS = (
    "frames",
    "repeat_flag",
    "hop_count",
    "priority",
    "confirmations",
    "confirmation_timeouts",
    "parse_errors",
    "secure_undecodable",
    "connection_losses",
    "tunnel_sequence_errors",
    "pa_check",
    "ga_read",
    "busmonitor",
    "collisions",
    "bit_errors",
    "bus_voltage",
    "bus_load_percent",
)


def capability_matrix(connection_type: str) -> dict[str, CapabilityCell]:
    """Return the capability cells for one connection type (unknown types count as tunnelling UDP)."""
    tunneling = connection_type in _TUNNELING or connection_type not in CONNECTION_TYPES
    cells = {
        "frames": "available",
        "repeat_flag": "interface_dependent",
        "hop_count": "available",
        "priority": "available",
        "confirmations": "available" if tunneling else "unavailable",
        "confirmation_timeouts": "available" if tunneling else "unavailable",
        "parse_errors": "available",
        "secure_undecodable": "available",
        "connection_losses": "available" if tunneling else "limited",
        "tunnel_sequence_errors": "not_exposed" if tunneling else "unavailable",
        "pa_check": "available" if tunneling else "interface_dependent",
        "ga_read": "available",
        "busmonitor": "not_exposed",
        "collisions": "unavailable",
        "bit_errors": "unavailable",
        "bus_voltage": "unavailable",
        "bus_load_percent": "unavailable",
    }
    return {key: CapabilityCell(availability=cells[key]) for key in CAPABILITY_KEYS}  # type: ignore[arg-type]


def full_matrix() -> dict[str, dict[str, CapabilityCell]]:
    """The matrix for every supported connection type, for the documentation and the API."""
    return {connection_type: capability_matrix(connection_type) for connection_type in CONNECTION_TYPES}
