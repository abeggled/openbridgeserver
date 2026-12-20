---
title: KNX Devices
---

# KNX Devices {#knxdevices}

This view shows all physical KNX devices from the last imported KNX project (ETS export),
including their communication objects and group addresses — regardless of whether they
already have data point bindings in OBS.

## Device list {#knxdevices-list}

The header shows the number of imported devices and a note that this is a snapshot of the
last imported KNX project — a new import replaces this snapshot entirely. "Import KNX
project" (visible to admins only) leads to **Settings → Data Management**, where an ETS
project file is uploaded.

## Search and filters {#knxdevices-filters}

- **Search field** — searches PA (physical address), name, manufacturer, and order number.
- **Manufacturer** and **Order number** — further narrow down by exact or partial match.
- **Hierarchy** — filters to devices assigned to a specific node/branch of the data point
  hierarchy.

All filters combine (logical AND); "Search" applies them.

## Table {#knxdevices-table}

Clicking a row opens the device in the detail panel on the right. The **Hierarchies**
column shows the device's assigned hierarchy paths as chips; **Application** shows the
reference to the KNX application program ID from the ETS export.

## Device details {#knxdevices-detail}

Once a device is selected, the panel shows:

- **Basic data** — manufacturer, order number, application reference.
- **Hierarchy assignment** — which node(s)/branch(es) of the data point hierarchy this
  device is assigned to. Admins can edit and save this assignment directly here.
- **Communication objects** — each of the device's communication objects with its data
  point type (DPT) and linked group addresses. For each group address, "Bound data points"
  shows which OBS data points read (Read), write (Write), or both via it, and whether that
  binding is currently enabled or disabled.

If no device is selected yet, the panel stays empty with a corresponding hint.

## Device health {#knxdevices-health}

Below the master data the panel shows the **device health** (#1474). It is live state and
never overwrites the imported ETS data.

- **Passive** — OBS watches every telegram on the bus for the whole adapter, bound or not,
  without sending anything. *Not observed* means no telegram from this device was ever seen.
  *Seen* means active within the window (24 h by default, can be
  changed per device in the monitoring). *Silent for a while* only means
  nothing was observed since — event-driven devices may be silent for a long time, so it is
  **no proof of a failure**.
- **Last telegram** — service (e.g. `GroupValueWrite`), destination, Data Secure and repeat
  marks, and the adapter instance it came through.
- **Active check** — the result of checks, not of observation: *Reachable*, *Suspect*
  (single failures), *Unreachable* (alarm after the configured number of failures in a row),
  *Check blocked* or *Check not possible* (e.g. Data Secure, maintenance mode, connection
  down). The all-clear needs the configured number of successes in a row.
- **Check now** (admins) — runs a PA check right away. The adapter instance's rate limit
  applies here as well.
- **Monitoring** (admins) — off by default. A device is checked by its physical address:
  connectionless `DeviceDescriptorRead`; more than one response hints at an address conflict.

Group addresses are **not** monitored here but at a datapoint's KNX binding (see
[Adapter bindings](../datapoints/detail.md#datapoints-detail-bindings)): any device with the
read flag set may answer on a group address, and a cyclic sender may be another device. A
group address check therefore tells something about the function, not about one device.
