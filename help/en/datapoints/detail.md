---
title: Data Point Detail
---

# Data Point Detail

Shows a single data point in full: its live value, all properties, and every place it's
connected to — adapter bindings, Logic usage, and hierarchy assignments. Reached by clicking
a data point's name in the **Data Points** list.

## Current value {#datapoints-detail}

Shows the live value (updated over the WebSocket connection), its timestamp, and the MQTT
topic (plus alias, if set). A write control appears — a true/false toggle for BOOLEAN data
points, otherwise a text field — as soon as at least one enabled binding can accept
writes. The area is disabled only when at least one such binding exists and none of them
writes. Disabled bindings and those of the message adapter do not count: a data point that
has only those — or no bindings at all — stays writable, and its value then lives only in
OBS. Writing goes through the same path as any other write source.

## Properties {#datapoints-detail-properties}

Name, data type, unit, tags, and the "Persist value" / "Record history" settings, plus the
creation and last-update timestamps. "Edit" opens the same form used when creating a data
point; "History" jumps to the **History** page pre-filtered to this data point.

## Hierarchy assignments {#datapoints-detail-hierarchy}

Shows which hierarchy nodes this data point is currently assigned to, and lets an admin add
or remove assignments by searching the hierarchy tree — see the hierarchy documentation
under **Settings** for how the hierarchy itself is managed.

## Adapter bindings {#datapoints-detail-bindings}

Every adapter binding for this data point, with its direction (read/write/read-write) and
enabled state. A KNX binding additionally shows the group address(es) involved, the KNX
device(s) known to send or receive on them, and their communication objects, where that
context is available. "Add binding" opens the binding form for a new adapter connection;
each existing binding can be edited or deleted from here.

Besides the group address, a KNX binding takes an optional **feedback group address**, for
example for a switch actuator that receives commands on `1/2/3` and reports its state on
`1/2/4`. With "Read" and "Read/Write", the data point takes values from both addresses, and
read requests from OBS go to the feedback address. Writing always uses the group address. To
remove the feedback address, clear the field and save.

Admins additionally see the **health** of every group address of a KNX binding (#1474) and
can have it monitored:

- *Watch passively* — sends nothing; expects a telegram on the group address within the
  window. The gentlest option for functions that send cyclically (temperatures, meters). A
  telegram reports "Delivers values" at once; the watch is evaluated once per window, there is
  no own interval. "Delivers no values" needs one full observed window — after a start or a
  reconnect "Check now" tells how long that still takes. Only telegrams received through the checking
  adapter instance count.
- *Read actively* — sends a `GroupValueRead`; a device with the read flag set answers. The
  response updates the value but neither propagates nor triggers logic.
- *Expected sender* (optional) — empty counts every device; with an address only that device
  counts: a passive watch ignores telegrams of others, and for an active read an answer from
  other devices only counts as a failure. Changing the method, window or expected sender
  starts the evaluation afresh.

Failures in a row raise an alarm after the configured threshold; the all-clear needs the
configured number of successes. "Check now" runs the configured method right away, without
monitoring a read. All monitored group addresses are listed in **KNX diagnostics**.

## Logic bindings {#datapoints-detail-logic}

Every Logic graph node that reads from or writes to this data point, with a link that opens
the graph in the **Logic** editor.
