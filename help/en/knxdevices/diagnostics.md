---
title: KNX diagnostics
---

# KNX diagnostics {#knxdiagnostics}

KNX diagnostics (admins only) shows per KNX adapter instance how healthy the KNX
communication is and which diagnosis depth the connection really delivers. Raw telegrams are
not stored permanently: OBS counts in one-minute aggregates (kept for 7 days) and writes
diagnostic events (30 days, at most 10,000).

The view refreshes every 10 seconds. With more than one KNX instance, pick the instance at the
top; instances stay completely separate.

## Diagnosis depth {#knxdiagnostics-capabilities}

OBS observes every cEMI frame the KNX/IP interface hands to xknx (*cEMI level*). If the
observer cannot be installed, it stays at *telegram level*. The table says for each measure
whether it is, for this connection type,

- **available**,
- only **limited** (e.g. connection losses with routing, which has no connection),
- **interface dependent** (repetitions: many interfaces acknowledge and drop repeated TP
  frames before tunnelling them),
- **not provided by xknx** (tunnel sequence errors, busmonitor mode), or
- **not available**. Collisions, bit errors, bus voltage and a bus load in % are not part of a
  cEMI data frame and are **never estimated**.

With *routing*, xknx generates the confirmation (`L_Data.con`) itself, so confirmation errors
are not available there.

The matrix is derived from the xknx source code and not verified in a lab yet. Below it the
view shows what was actually observed since the start. If every frame carries the repeat flag,
a note says that the interface probably passes on request semantics — repetitions are not
reliable then.

After OBS starts and after every reconnect the **startup delay** applies: active checks only
begin afterwards, staggered and without catching up.

## Rates {#knxdiagnostics-bus}

For the last minute and the last five minutes:

- **Observed frames/s** — every transmission attempt seen. This is *not* an electrically
  measured bus load.
- **Logical telegrams/s** — frames without repetitions.
- **Repeated frames** and **repeat ratio** — only frames whose repeat flag says so. Two
  identical telegrams without that flag are two logical telegrams.
- **OBS' own frames**, of which **check telegrams** of the monitoring (PA checks and group reads) — listed apart.
- **Confirmation errors**, **confirmation timeouts**, **parse/unsupported errors**,
  **undecryptable Data Secure telegrams** and **connection losses**.
- Distribution of **hop count** and **priority**.

When the repeat ratio exceeds the threshold (with enough frames) or confirmation errors pile
up, a note and a diagnostic event appear; the all-clear uses hysteresis.

## Trend {#knxdiagnostics-trend}

Frames per minute, split into logical telegrams and repetitions, for 1, 6 or 24 hours. "As
table" shows the values per minute.

## Top talkers {#knxdiagnostics-talkers}

The sources with the most frames, the sources with the most repetitions and the source →
destination pairs with the most repetitions of the last five minutes. The source address shows
who **sent** a frame — not necessarily who caused the repetition (e.g. a receiver that does not
acknowledge).

## Monitored group addresses {#knxdiagnostics-groupaddresses}

Every group address with monitoring set up, with its name from the ETS project, the
datapoints whose KNX binding uses it, state, cause and last telegram. Setting up, changing and
removing the monitoring and "Check now" work here as at the
[datapoint](../datapoints/detail.md#datapoints-detail-bindings). The group address check is
separate from the device health: it checks a function, not one particular device.

## Unknown addresses {#knxdiagnostics-unknown}

Physical addresses that send on the bus but are not in the imported project. They are shown,
not created as devices.

## Diagnostic events {#knxdiagnostics-events}

State changes of the device and group address monitoring (device unreachable or group
address delivers no values, all-clear, possible address conflict), threshold changes of the bus health, connection loss and restoration, and switching
maintenance mode on and off. Events never flow into datapoints or the monitor.

## Settings {#knxdiagnostics-settings}

Per adapter instance:

- **Maintenance mode** — no active checks; "Check now" is refused. Switching it off schedules
  anew and staggered, nothing is caught up.
- **Max. active checks per minute** — global rate limit for PA checks and group reads of this
  instance.
- **Startup delay** — after start and reconnect.
- **"Silent" after** — default window after which a device of the device list counts as
  "Silent for a while"; can be overridden per device. The passive group address watch has its
  own window.
- **Thresholds** for the repeat ratio (with a minimum number of frames) and confirmation errors.
