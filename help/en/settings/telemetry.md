---
title: Usage statistics
---

# Usage statistics

You find the usage statistics in the Admin GUI under **Settings → Usage statistics**. Only
administrators see this tab.

## Anonymous usage statistics {#settings-telemetry}

open bridge server can report once a day that this installation exists and what it runs on. The
feature is **off** until an administrator agrees. Without consent not a single request leaves the
server for it.

**Why** — downloads can be counted, running installations cannot. The numbers help to decide which
platforms and versions stay supported and which adapters deserve the most attention.

**When you are asked** — during first-run setup, in a step of its own; on existing installations
once, after an administrator logs in. After **No** or **Later** the question does not return; the
choice can be changed here in the tab at any time.

### What is sent

**Basic:**

| Field | Content | Example |
|---|---|---|
| `schema` | version of the data format | `1` |
| `installation_id` | random ID, created only once you agree | `9f2c…` (UUID) |
| `version` | installed OBS version | `2026.12.0` |
| `channel` | kind of version | `stable`, `rc`, `nightly`, `dev` |
| `platform` | kind of installation | `docker`, `lxc`, `native`, `unknown` |
| `arch` | processor architecture | `x86_64`, `aarch64` |
| `os_id` | name of the operating system | `debian`, `ubuntu` |
| `python` | Python version | `3.14` |

**Feature usage** — a second, separate consent that requires "Basic":

| Field | Content | Example |
|---|---|---|
| `adapters` | types of the enabled adapters, without a count | `knx`, `mqtt` |
| `datapoints_bucket` | size class of the data points | `<100`, `<1k`, `<10k`, `>=10k` |
| `history_backend` | kind of history backend | `sqlite`, `influxdb`, `timescaledb`, `none` |
| `logic_graphs_bucket` | size class of the logic sheets | `0`, `<10`, `<50`, `>=50` |

**Never sent** are names, host names, IP or MAC addresses, users, data points, group addresses,
values, settings, time zone or language. **Show transmitted data** shows exactly the JSON that is
transmitted.

### Where to and for how long

The only recipient is `telemetry.open-bridge.io`, a server of the project in Switzerland
(Infomaniak). Data is sent encrypted, right after you agree and then every 24 hours (± 2 hours).
The IP address is not stored there. Each installation has only its latest state and no history; it
is deleted by the next daily clean-up after 90 days without a report. Only aggregated numbers are published, and groups of
fewer than five installations do not appear on their own.

The operator of the project is responsible; contact and your rights are in the
[privacy policy](https://www.open-bridge.io/en/privacy/).

### Switching off and deleting

- **Withdraw consent** — switch "Basic" off. OBS deletes the installation ID and tells the server
  to delete the record. If the server cannot be reached at that moment, OBS remembers the old ID
  for this deletion only and tries again after every restart and about once a day. After 97 days
  without success OBS gives up: the server itself deletes the record in the next daily clean-up after
  90 days without a report, and the extra week covers clean-ups that failed. Agreeing again later
  creates a new ID.
- **Reset ID** — replaces the ID with a new one and deletes the record of the old one.
- **For good, by configuration** — for fleets and hosts without a user interface. OBS then sends
  nothing, not even a deletion request, and does not ask:

```yaml
telemetry:
  enabled: false
```

As an environment variable: `OBS_TELEMETRY__ENABLED=false`, in the `.env` of the bundled
`docker-compose.yml`: `OBS_TELEMETRY_ENABLED=false`. `true` does not turn the statistics on; that
always takes the consent in the Admin GUI.

Consent and ID belong to this installation: configuration export and import, database backups
(including `obs-admin db backup`) and a restored database do not carry them over.
