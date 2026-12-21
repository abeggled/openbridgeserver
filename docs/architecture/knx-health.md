# KNX device health and bus diagnostics

Epic #1474 (sub-issues #1576–#1584). How OBS watches KNX devices and the KNX communication
without turning the monitor into an ETS bus monitor: the model, where the data comes from,
what is and is not measurable per connection type, and what still needs a lab.

## Terms

| Term | Meaning |
|---|---|
| Frame | One `L_Data.ind` the KNX/IP interface hands to xknx — a transmission attempt OBS saw. |
| Repeated frame | A frame whose cEMI repeat bit is cleared (3/6/3 §4.1.4.3.2, `CEMIFlags.repeat_on_error`). Nothing else classifies a repetition: two identical frames without the bit are two logical telegrams. |
| Logical telegram | A frame that is not a repetition (`frames_in − repeated_in`). |
| Repeat ratio | repeated frames / frames. |
| Observed frame rate | Frames per second. Never called "bus load %": that is not measurable through KNXnet/IP. |
| Last seen | Last frame from a physical source address (passive). |
| Last checked / reachability | Result of an active check — not of a passive observation. |

## Architecture

```
xknx KNXIPInterface ──raw cEMI──▶ ObservingCEMIHandler ──FrameInfo──▶ InstanceDiagnostics (per adapter instance)
                                   (subclass, then super())             │  BusAggregator (minute buckets)
                                                                        │  passive observations (KnxHealthService)
KnxHealthService ── scheduler ── pa_check / ga_read / ga_passive ───────┘
        │                                         │
        └── store (knx_* health tables) ◀─────────┘── typed DiagnosticEventOut
```

- `obs/knx_health/observer.py` — `install_observer()` replaces `XKNX.cemi_handler` of one xknx
  instance, before `xknx.start()`, with a `CEMIHandler` subclass. It parses each raw cEMI frame
  a second time, reports it, and hands it to `super()` unchanged; it also wraps `send_telegram`
  (own frames, confirmation timeouts, send errors) and `handle_data_secure_key_issue`. Every
  observer call is guarded, so a diagnostics error never breaks the receive or send path. No
  xknx fork or upstream change is needed for xknx 4.1. The contract tests pin the API surface.
- `obs/knx_health/service.py` — `KnxHealthService` singleton, started before the adapters
  (`obs/main.py`). The KNX adapter attaches on every connect (`_attach_health`), reports
  connection state, and detaches on stop. Instances never share counters.
- `obs/knx_health/monitoring.py` — pure hysteresis and scheduling rules.
- `obs/knx_health/checks.py` — the three monitoring methods (one for devices, two for group
  addresses).
- `obs/knx_health/bus_stats.py` — aggregation, top talkers, threshold events.
- `obs/knx_health/store.py` — persistence and retention.
- `obs/api/v1/knx_health.py` — REST API under `/api/v1/knx/health`.

Diagnostics never publish a `DataValueEvent`. The monitor (#36) stays value-based; diagnostic
events live in their own table and view.

## Storage (migrations V57, V58)

| Table | Content | Bound |
|---|---|---|
| `knx_device_observations` | last seen per (instance, PA) | one row per source; ≤ 4096 sources per instance in memory |
| `knx_device_monitoring` | device monitoring per PA: PA check only (survives a re-import) | one row per PA |
| `knx_device_check_state` | active check state per PA | one row per PA |
| `knx_ga_monitoring` | group address monitoring: read or passive watch, optional expected sender | one row per monitored group address |
| `knx_ga_check_state` | active check state per group address | one row per monitored group address |
| `knx_health_instance_settings` | per-instance settings (JSON) | one row per instance |
| `knx_bus_stats` | minute buckets with counters, top 10 talkers, hop count and priority distribution | 7 days |
| `knx_diagnostic_events` | typed events | 30 days and 10 000 rows |

Per-instance tables cascade with `adapter_instances`; the factory reset empties the rest.
Writes are batched every 30 s. The group address columns (`last_group_address`,
`knx_ga_monitoring.group_address`, `knx_ga_check_state.group_address`,
`knx_diagnostic_events.group_address`) hold the internal notation and carry the V56 triggers
(#1296); the data invariant (`tests/knx_group_address_invariant.py`) scans them. No raw frame
is stored. Switching a group address monitoring off (method `none`, disabled) deletes its rows.

V58 split the group address checks off the device: V57 configured them per PA. A V57 row with
`ga_read`/`ga_passive` moves to `knx_ga_monitoring` with the device as expected sender (the
first device wins per address); its check series is dropped, because it described the group
address.
The JSON config export does not carry monitoring configuration yet.

## Passive health

`unknown` (never seen) → `seen` (within `stale_after_s`, default 24 h per instance, overridable
per device) → `stale`. `stale` is not a failure: event-driven devices may be silent for days.
Observations persist across restarts, so a device seen before a restart stays `seen`/`stale` by
time. Unknown source addresses are listed, never created as devices.

## Active monitoring

Off by default — an update adds no bus traffic. Devices and group addresses are monitored
separately: a device by its physical address, a group address by a read or a passive watch. A
group address check tests a function, not a device — any device with the read flag set may
answer, and a cyclic sender may be another device than the one an installer has in mind. So
the device is no target of a group address check, only an optional expectation
(`expected_source`). Both kinds share the scheduler, the rate limit and the hysteresis; a
target is `("pa", address)` or `("ga", address)`. Group address monitoring is configured at a
datapoint's KNX binding and listed in KNX diagnostics; its API is admin-only
(`/api/v1/knx/health/group-addresses`, the address travels in the body or as `?ga=`).

Methods:

- **`pa_check`** — connectionless `A_DeviceDescriptor_Read` through
  `xknx.management.connectionless()` (DMP_Connect_RCl pattern, KNX 03.05.02 §3.2.2). Responses
  are collected 0.5 s past the first; more than one is reported as a possible address conflict
  (`address_conflict` event). xknx hands a repeated frame on like any other, so with the cEMI
  observer only responses whose repeat flag says they are no repetition and that are addressed
  to the instance's own physical address count (`discount_repeated_responses`): one device whose
  response was repeated, or that answered another client's read, is no conflict.
  Without the observer every response counts. A management error is `blocked`, never a device
  failure.
- **`ga_read`** (group address) — a `GroupValueRead` marked as diagnostic. Without an expected
  sender the first `GroupValueResponse` is a success; with one, only its response is, others
  are recorded (`unexpectedResponder`). An encrypted frame on
  the address makes the check `blocked` (`dataSecure`). With the cEMI observer the check starts
  when its read is actually sent (`InstanceDiagnostics.is_diagnostic_outgoing`): a read still in
  the queue takes no response, and one that is not sent within the timeout, or whose send fails
  (`on_send_done`), ends the check `blocked` (`sendFailed`). From that send until 2 s after the
  check ended the address is marked. A KNX response does not say which read it answers, so
  diagnostic and regular reads of one address never overlap: a regular read of OBS (binding or
  periodic read) requested while a check of the address is queued or marked is held back and
  sent once the marking ended — several requests meanwhile become one read
  (`InstanceDiagnostics.regular_read_delay`, `KnxAdapter._deferred_group_value_read`); a check
  waits with its read until no regular read of the address is queued and the last one sent is
  2 s old (`regular_settle_delay`) — a first response does not shorten that, since several
  devices may answer one read — and reports `busy` if that takes longer than its timeout. A `GroupValueResponse` is therefore classified **on receipt**
  (`on_telegram_received`, before xknx hands the telegram on): within the marking it answers the
  check, otherwise a regular read. The classification stays with the telegram until the adapter
  takes it (`is_diagnostic_response`). A diagnostic response is published without write
  propagation and without action triggers (`KnxAdapter._is_diagnostic_response`), so a check
  never starts logic. Without the observer neither send nor receipt is seen: the marking starts
  when the check's read is queued, a queued regular read counts as sent, and the adapter asks
  the time window.
- **`ga_passive`** (group address) — no telegram: was a frame seen on the group address within
  the window — from any device, or from the expected sender if one is set? Only frames received
  through the instance the watch runs through count; a telegram on another instance neither
  overwrites them nor wakes the watch. The window is the period (`monitoring.period_s`);
  `interval_s` is ignored. A frame within the window settles it; silence is a finding only after
  one full window of observation since the last connect (`observing_since`) — a frame from
  before a reconnect says nothing about the gap — so until then the outcome is `blocked`
  (`windowNotElapsed`), never a failure. The last frame per instance and group address is kept
  for every address (bounded by the 16-bit address space), so a new watch knows it at once; a
  telegram on a watched address that is not `reachable` wakes the watch for an evaluation at the
  next tick instead of a window later. Changing method, expected sender or window starts a fresh
  series.

Scheduler per instance: global rate limit (default 6 active checks/min), jitter (≤ 10 % of the
interval, ≤ 300 s), next check always counted from now (no catch-up), startup delay after
start and every reconnect (default 120 s, first checks spread over ≤ 60 s), maintenance mode
(no active checks; leaving it reschedules). Passive watches do not count against the rate
limit. Bus voltage return is not visible through KNXnet/IP; a tunnel reconnect is the closest
signal, and maintenance mode covers planned work.

Events name the device (`device_*`, `address_conflict`) or the group address (`ga_unreachable`,
`ga_recovered`, `ga_state_changed`) and the instance the check ran through. An instance event
names neither, so a device's event list never picks up group address events.

Hysteresis: `fail_threshold` failures in a row → `unreachable` + alarm; fewer → `suspect`;
`recover_threshold` successes in a row clear the alarm. `blocked`/`unsupported` leave both
series and an active alarm untouched. A manual "check now" refused for OBS' own situation
(maintenance, rate limit, disconnected, no instance) is returned without touching the state.
The result of a check — manual or scheduled — is only taken over while the target's monitoring
is still the one it started with; changed or removed meanwhile, the result is dropped.

A SQLite restore (`POST /api/v1/config/import/db`) stops the service before the database is
replaced and rebuilds every state from the restored database before the adapters restart
(`suspend_knx_health` / `resume_knx_health`). A restore that fails after that stop starts the
service again on the database that is back.

## Capability matrix (derived from xknx 4.1.1, not lab-verified)

All five connection types pass every received cEMI frame through
`KNXIPInterface.cemi_received → CEMIHandler.handle_raw_cemi`.

| Measure | Tunneling UDP | Tunneling TCP | Tunneling Secure | Routing | Routing Secure | Source |
|---|---|---|---|---|---|---|
| Frames, source, destination | ✔ | ✔ | ✔ | ✔ | ✔ | `L_Data.ind` |
| Repeat bit | interface | interface | interface | interface | interface | Ctrl1 bit 5; many interfaces drop TP repetitions |
| Hop count, priority | ✔ | ✔ | ✔ | ✔ | ✔ | Ctrl1/Ctrl2 |
| Confirmations incl. confirm error | ✔ | ✔ | ✔ | ✘ | ✘ | routing: `Routing.send_cemi` creates `L_Data.con` locally |
| Confirmation timeouts | ✔ | ✔ | ✔ | ✘ | ✘ | `ConfirmationError` in `send_telegram` |
| Parse / unsupported cEMI | ✔ | ✔ | ✔ | ✔ | ✔ | observer parse |
| Undecryptable Data Secure | ✔ | ✔ | ✔ | ✔ | ✔ | `handle_data_secure_key_issue` |
| Connection losses | ✔ | ✔ | ✔ | limited | limited | xknx connection state |
| Tunnel sequence errors | xknx logs only | xknx logs only | xknx logs only | n/a | n/a | needs an xknx extension |
| PA check (DeviceDescriptorRead) | ✔ | ✔ | ✔ | interface | interface | routers may not route individual frames from IP |
| GA read | ✔ | ✔ | ✔ | ✔ | ✔ | |
| Busmonitor mode | ✘ | ✘ | ✘ | ✘ | ✘ | not implemented by xknx |
| Collisions, bit errors, bus voltage/current, bus load % | ✘ | ✘ | ✘ | ✘ | ✘ | not in cEMI `L_Data` |

The same matrix is served by `GET /api/v1/knx/health/capabilities` and shown per instance in the
Admin GUI (`obs/knx_health/capabilities.py`). The GUI additionally flags a repeat bit set on every
frame as implausible: some IP devices pass request semantics (bit clear = "repeat on error") into
indications.

## Lab test matrix (KNX-QA-01, open)

To be filled with real hardware; until then every cell of the capability matrix carries
`lab_verified: false`.

| Check | Tunneling UDP | Tunneling TCP | Tunneling Secure | Routing | Routing Secure |
|---|---|---|---|---|---|
| Repeated frames reach OBS (force NAK on TP) | | | | | |
| Repeat bit plausible on indications | | | | | |
| `L_Data.con` confirm error on missing ACK | | | | | |
| PA check same line | | | | | |
| PA check across line coupler | | | | | |
| PA check across area coupler / IP router | | | | | |
| PA check to a Secure device | | | | | |
| Two devices on one PA → conflict detected | | | | | |
| GA read answered by expected device | | | | | |
| GA read on Data Secure GA without keys → `blocked` | | | | | |
| Tunnel loss → `connection_lost` / `connection_restored` | | | | | |

Interfaces to cover at least: MDT SCN-IP000.03, Weinzierl KNX IP Interface 731, Gira/ABB IP
router, a KNX Secure interface.

## Tests

`tests/unit/test_knx_health_*.py` (rules, aggregation, observer on a real xknx, checks,
service with an in-memory database, API authorization), `tests/adapters/test_knx_health_hooks.py`
(adapter hooks, suppression of check responses), `tests/contracts/test_xknx_contract.py`
(handler API, cEMI fields, a connectionless DeviceDescriptorRead through the real
`Management`), `tests/integration/test_knx_health_api.py` (API against the app).
