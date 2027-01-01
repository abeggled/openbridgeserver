---
title: Adapter Instances
---

# Adapter Instances {#adapters}

Adapters connect external systems (KNX, Modbus, MQTT, 1-Wire, Home Assistant, ioBroker,
SNMP, scheduling, presence simulation, and more) to OBS as **instances**. Each instance has
a type, its own configuration, and any number of bindings to data points.

## Instance list {#adapters-list}

Each card shows an adapter instance with:

- **Status dot** — summarizes the connection state by color:

  | Color | Meaning |
  |---|---|
  | gray | instance inactive/stopped |
  | green | running and connected |
  | yellow, pulsing | running but not (yet) connected |
  | yellow | warning (degraded operation) |
  | red | error |

- **Type badge** — the adapter type (e.g. KNX, MODBUS_TCP).
- **Status badge** — text form of the status dot (Connected / Running / Degraded /
  Inactive / Error).
- **Bindings** — number of data point bindings this instance has.

On warning or error, a detail message with the exact cause appears as well. Clicking the
arrow on the right expands the instance to show its configuration and actions (see below).

## Create a new instance {#adapters-create}

"+ New instance" opens a form: first choose the **adapter type** and **name**, then the
type-specific configuration mask appears (e.g. host/port for KNX or Modbus TCP, broker
address for MQTT). Bindings to data points can only be created once the instance exists.

## Instance actions {#adapters-instance-actions}

When an instance is expanded:

- **Test connection** — checks the currently entered configuration without saving.
- **Save** — applies changes and reconnects the adapter.
- **Reconnect** — disconnects and reconnects using the existing configuration, without
  changing it.
- **Import** (ioBroker and Home Assistant) — imports states or entities as new OBS objects
  with a binding; for Home Assistant see [Home Assistant](#adapters-homeassistant).
- **Manage objects** (presence simulation only) — selects simulated Boolean/Integer objects
  and manages their bindings.
- **Migrate bindings** — moves all of this instance's bindings to another instance of the
  same adapter type; bindings already present at the target are skipped.
- **Delete instance** — deletes the instance irreversibly, including all of its bindings.

"Enabled" turns the instance off entirely without deleting it — a disabled instance keeps
its configuration and bindings but does not connect.

## Home Assistant {#adapters-homeassistant}

The `HOME_ASSISTANT` adapter connects an existing Home Assistant instance. Home Assistant stays
the runtime for the device integrations (e.g. Sonos, Velux); OBS stays in charge of objects,
logic, permissions, history and visualization. Several instances are possible.

### Connection and token

- **Host/port/SSL** — address of the Home Assistant instance (default port 8123).
- **Access token** — a *long-lived access token* from the Home Assistant profile. A regular
  user is enough for entity states and actions. Home Assistant only returns device, area and
  integration data in the entity browser to an **administrator** token; without it everything
  else works unchanged and the browser says so.
- The token is only sent to Home Assistant, never logged, and never shown to users without
  administrator rights in OBS.

The status only switches to *Connected* after a successful login. OBS keeps a single
WebSocket connection per instance, checks it with a ping every 30 s, and reconnects after a
failure with a growing delay (1 s to 60 s). An invalid token is shown as *Token invalid*.

### Synchronization and quality

OBS only subscribes to the entities needed by reading bindings (source/both). After every
connect and every change of the bindings, Home Assistant sends a full snapshot: a new binding
gets its value immediately, and changes during a connection loss are not missed.

| Home Assistant state | Value in OBS | Quality |
|---|---|---|
| normal state | new value | good |
| `unknown`, transitional state (e.g. `locking`, `opening`) | object's value is kept | uncertain |
| `unavailable`, fault state (e.g. `jammed`), entity removed | object's value is kept | bad |
| connection to Home Assistant lost | object's value is kept | bad |

After an OBS restart the object's stored value counts as the last stable value, even while
Home Assistant is unreachable. Changing bindings does not re-send unchanged values to other
adapters.

Only new values with quality *good* are passed on to other bindings and trigger logic; a
quality change alone only updates the object's display.

### Importing entities

**Import** on the instance opens the entity browser of the connected instance:

1. Search entities and filter by domain, area, integration, device and availability.
2. Tick the proposed entry of an entity, or expand it and choose precisely: the state with a
   matching **profile**, the state without a profile (read only), or individual
   **attributes** (e.g. `current_position`, `volume_level`). An attribute is always imported
   read only; to control the device tick the matching profile (e.g. *Position*).
3. **Preview** shows without any change what would be created: name, data type, unit,
   direction, tags, read mapping, actions and the Boolean convention (e.g. *true = locked*).
4. The **name** of a new object can be changed right in the preview; the arrow icon restores the
   proposal.
5. **Import** only creates entries with status *new*.

The import can be repeated: entities already bound show as *exists* and are skipped. If an
entity was renamed in Home Assistant, OBS recognizes it by its registry identity and reports a
*conflict* instead of creating a duplicate. It is also a *conflict* when the same state or
attribute is already bound manually (without a profile; write-only bindings do not count) or
appears twice in the same selection. Existing objects and bindings are never overwritten. The
data type of an imported state follows its current value (`on`/`off` → Boolean, number →
number, otherwise text), and the binding later reads the value as exactly that type.

### Profiles

A profile declares how a state is read and which Home Assistant action a write triggers —
without templates or expressions.

| Profile | OBS value | Action | Read |
|---|---|---|---|
| Locked (`lock`) | true/false | `lock.lock` / `lock.unlock` | `locked` → true; `unlocked`, `open` → false |
| Open (`lock`) | command | `lock.open` | — |
| Open/closed (`cover`, `valve`) | true/false | `open_cover`/`close_cover` or `open_valve`/`close_valve` | `open` → true; `closed` → false |
| Position (`cover`, `valve`) | 0–100 | `set_cover_position` / `set_valve_position`, field `position` | attribute `current_position` |
| Stop (`cover`, `valve`, `media_player`) | command | `stop_cover` / `stop_valve` / `media_stop` | — |
| On/off (`switch`, `input_boolean`, `fan`, `light`) | true/false | `turn_on` / `turn_off` | `on` → true |
| Brightness (`light`) | 0–255 | `light.turn_on`, field `brightness` | attribute `brightness`; off → 0 |
| Number value (`number`, `input_number`) | number | `set_value`, field `value` | state |
| Selected option (`select`, `input_select`) | text | `select_option`, field `option` | state |
| Text (`text`, `input_text`) | text | `set_value`, field `value` | state |
| Press (`button`) / scene (`scene`) | command | `button.press` / `scene.turn_on` | — |
| Media player | state, volume (0–1), mute, source, title, artist, play/pause, power, next/previous | `media_play`/`media_pause`, `volume_set`, `volume_mute`, `select_source`, … | state or attributes |

**Command profiles** only trigger their action on `true`; `false` does nothing. On a numeric
object 1 and 0 count as `true` and `false`; a value without a mapped action counts as a failed
write. When a profile's data type does not fit the object, the binding form says so. A profile is
only offered when the entity reports the required feature. Ambiguous domains (alarm panel,
climate, vacuum, lawn mower, media playback versus power) never get a silent write mapping:
without an explicitly chosen profile they are imported read only.

Examples: a **Velux** roof window becomes fully controllable with *Open/closed*, the attribute
`current_position` (profile *Position*) and *Stop*. A **Sonos** player with *State*, *Volume*,
*Mute*, *Play/pause* and *Next*/*Previous*.

### Editing a binding

The binding form shows and edits the profile, the attribute and the **resolved mapping**.
Entity ID, attribute, service domain, service name and service data key are searchable: while
typing, OBS suggests the entities, attributes, domains, actions and data fields of the selected,
connected instance. Free input stays possible, e.g. while Home Assistant is unreachable. The
entity browser in the import dialog also searches while you type. The
manual fields *Service domain*, *Service name* and *Service data key* work as before and take
precedence over a profile — existing bindings therefore behave unchanged, no migration is
needed. *Advanced mapping (JSON)* additionally accepts:

- `action` — one action `{"domain", "name", "target", "data", "value_path"}`; the object's
  value goes into the field `value_path`;
- `write_actions` — value-dependent actions, e.g.
  `{"true": {"domain": "lock", "name": "lock"}, "false": {"domain": "lock", "name": "unlock"}}`;
  an empty `{}` counts as not set, the profile's actions stay;
- `state_map`, `transitional_states`, `fault_states` — custom read normalization. With an
  attribute, `state_map` applies to its value; values that are not text are looked up as JSON
  (`true`, `1`, `null`). An empty `state_map` `{}` counts as not set.
  An own attribute replaces the profile's value together with its type and mapping; the
  profile's actions stay.

**Read as** sets the type the value is converted to (Boolean, number, text or automatic); a
value that does not fit keeps the last value with quality *uncertain*. Read as text, values that
are not text appear in Home Assistant's JSON form (`true`, `[255, 0]`). A profile must fit the
direction: a read-only profile cannot write and a command profile cannot read — OBS rejects such
bindings when saving. Invalid JSON in the advanced mapping prevents saving.

The action is chosen from the typed object value; the binding's formula and value map only
change the value sent, never which action runs.

### Limitations and troubleshooting

- If Home Assistant rejects an action, the write counts as failed and the instance shows the
  warning *Home Assistant rejected …* until an action succeeds again.
- Complex actions (e.g. `play_media`, grouping, queues) and action responses are not mapped.
- *Token invalid*: create a new token in Home Assistant and enter it in the instance.
- Entity IDs must follow the Home Assistant format `domain.name` (lowercase letters, digits,
  `_` – but no `_` at the start or end of a part and no double `__`); an invalid binding is skipped, the others keep running.
- No device/area data in the browser: use an administrator's token.
- An object shows quality *bad*: check the entity in Home Assistant (`unavailable`, removed)
  or the instance's connection.

## Camera servers: go2rtc and Frigate {#adapters-camera-servers}

The `GO2RTC` adapter provides live camera streams for the Visu
[camera widget](../visu/widgets#widget-kamera), from a standalone go2rtc instance or from Frigate.
Both speak the same protocol: Frigate ships go2rtc and passes its streams through. The
**Server type** says which of the two it is. The adapter has no bindings; it gives the widget the
list of cameras and streams and brokers the connection setup. The credentials stay on the OBS
server and never reach the browser.

**Video does not flow through OBS.** With WebRTC only the signalling (a few kB while connecting)
passes through OBS; the video goes straight from the camera server to the browser. MSE, the
fallback when WebRTC cannot get through, depends on **MSE transport**:

- **direct** (default) — the browser fetches the stream from the camera server itself. No load on
  OBS. Only works without a login on the camera server and not from a Visu opened via HTTPS (the
  browser blocks `ws://` there).
- **proxy** — OBS relays the stream. For access from outside, an HTTPS Visu or a camera server
  with login. Costs the stream's bandwidth (typically 1–3 Mbit/s) per viewer and stream.

If **Port** is left empty, the server type's default applies: 1984 for go2rtc, 5000 for
Frigate.

### Server type go2rtc {#adapters-go2rtc}

For a standalone go2rtc instance: **Host**, **Port** (default 1984) and, if go2rtc sets
`api.username`/`api.password`, the same credentials. Every stream of the go2rtc configuration is
offered in the widget; tile and full-screen stream are chosen freely.

### Server type Frigate {#adapters-frigate}

- **Port 5000** — Frigate's internal API without login. Leave the username empty.
- **Port 8971** — with login, usually with **SSL/TLS**. Enter user and password of a Frigate user;
  for a self-signed certificate turn **Verify certificate** off.

The widget offers Frigate's cameras and proposes the sub stream for the tile and the main stream
for full screen (from the camera's `live.streams` in Frigate).

Frigate publishes events, occupancy, PTZ and switches such as detection or recording via MQTT
(e.g. `frigate/<camera>/person`, `frigate/<camera>/ptz`, `frigate/<camera>/detect/set`). Bind
those to objects with the MQTT adapter, not through this adapter.

### Setting up WebRTC on the LAN

go2rtc has to offer the browser an address on the LAN for port 8555. Without one it often only
announces the public IP; WebRTC then fails on the LAN and the widget falls back to MSE. In the
go2rtc or Frigate configuration:

```yaml
go2rtc:
  webrtc:
    candidates:
      - 192.168.1.20:8555          # LAN IP address of the camera server
      - stun:8555                  # for access from outside
```

Enter the **IP address** here, not a host name: go2rtc passes a host name on to the browser
unchanged, and only Chrome resolves it. Firefox drops it and falls back to MSE. The camera server
therefore needs a fixed IP (e.g. a DHCP reservation).

Frigate's port 5000 and the go2rtc API on port 1984 have no login. They should only be reachable
from the LAN, ideally only for the OBS host.

## Webhook: an incoming HTTP call as a source {#adapters-webhook}

Many devices can only **call a URL** when something happens — no custom headers, no body, no
MQTT. A door station calls a configured URL when the bell is pressed, an IP push button when
a key is pressed, a camera on motion. The **WEBHOOK** adapter type turns such a call into a
value on an object. From there it behaves like any other source: an additional DEST binding
(KNX, for example) on the same object puts the telegram on the bus, which the chime, the Visu
and the Logic engine react to.

### Setting up an instance

| Field | Meaning |
|---|---|
| **Path prefix** | The path the instance is reachable under. Default `/hook`. At most three segments; `api`, `assets`, `help`, `setup` and `visu` are taken. |
| **Trust X-Forwarded-For** | Only enable this behind a reverse proxy. Without one, any caller could claim an allowed source address. |
| **Rate limit** | Accepted calls per minute and source IP. Beyond that the endpoint answers `429`. |

Two instances cannot claim the same prefix; the second reports an error and stays
disconnected.

### Creating a binding

A webhook binding is created like any other: pick the webhook instance under **Bindings** on
the object. The direction is always **read (SOURCE)** — a webhook is an entry point.

| Field | Meaning |
|---|---|
| **Slug** | The path segment of the call URL, e.g. `front-door-bell`. Lower-case letters, digits, `-` and `_`; unique per instance. |
| **Allowed HTTP methods** | `GET`, `POST` or both. Devices that can only call a URL use `GET`. |
| **Value source** | **Fixed value** for push buttons and doorbells (`true`), or **value from the request**. |
| **Parameter / field name** | For *value from the request*: the query parameter for `GET` (`?value=1`), or the field of the same name in the JSON body for `POST`. Default `value`. The name `token` is not allowed — that parameter carries the credential. |
| **Allowed networks (CIDR)** | Which caller addresses may trigger this slug — the fixed address of exactly this door station, for example. Entries are managed one row at a time. Empty = no restriction. |
| **Debounce (ms)** | Further calls within this window are acknowledged with `204` but do not set the value again. `0` = off. |
| **Auto-reset** | Optional: sets the datapoint back to the reset value after the configured time — see below. |

### Allowed networks

Which caller addresses may trigger a webhook is configured **per binding**, not
on the instance: it is a property of the one device behind that slug, not of the
endpoint as a whole. Each binding gets exactly its own device's address; an empty
list does not restrict anything. The instance keeps only what is genuinely
endpoint-wide — the path prefix, how the caller address is determined, and the
rate limit.

::: warning Careful behind a reverse proxy
With a reverse proxy (nginx, Caddy) in front of OBS, every call arrives with
the proxy's address — `127.0.0.1` for a proxy on the same host. The allowlist
then no longer does what it looks like it does. Enable **Trust X-Forwarded-For**
in that case, *and* make sure the proxy sets that header itself and overwrites
one sent by the client.
:::

The value is converted to the object's data type — `1`, `true`, `on` and `yes` become `true`
on a Boolean object, `0`, `false`, `off` and `no` become `false`. If the value does not fit
the data type, the endpoint answers `400` and nothing is set. The formula and value mapping
from the *Transformation* tab apply just as for any other source.

### Auto-reset: turning the webhook into a trigger

A doorbell reports an *event*, not a state. Left alone, the datapoint would stay
at `true` forever after the first ring, and the second press would produce no
edge at all — the chime, the Visu and the Logic engine would see nothing.

With **auto-reset** the adapter sends the **reset value** by itself after the
configured **reset delay**. One call then puts two values on the bus — `1`,
shortly after `0` — and the next press is a fresh edge again.

- Both values take the same path: type coercion, formula and value map apply to
  the reset value exactly as they do to the triggered one. A value map turning
  `true` into `on` therefore maps the reset `false` to `off`, not to something
  else.
- The reset reaches the DEST bindings of the same object like any other source
  value — which is what puts the `1`/`0` pair on KNX.
- **Retriggerable:** another call while the timer runs restarts it rather than
  adding a second one. Ringing twice keeps the value until the configured time
  after the *last* press. This applies only to calls that are accepted: a call
  inside the **Debounce** window is confirmed with `204` but ignored — it does
  not restart the timer. With a debounce window longer than the reset delay the
  pulse therefore always ends after the delay of the *first* accepted call.
- A delay of `0` resets immediately — a pure pulse.
- Changing the reset behaviour of the binding (or its value map, formula or
  object) or stopping the instance discards a pending reset. It belongs to the
  configuration it was armed under; rotating a token does not affect it.

The binding's direction stays **read (SOURCE)**: the adapter still only ever
feeds values *into* OBS and never writes out to a protocol endpoint. The reset
is one more value from that source — on its own clock rather than on a call, no
different in kind from a polling adapter reporting a second reading.

### Call URL and token

On creation the server issues **a separate token per binding**. After saving, the form shows
the ready-to-copy call URL in two variants:

```
http://obs:8080/hook/front-door-bell?token=<secret>
http://obs:8080/hook/front-door-bell/<secret>
```

The second variant helps with devices whose configuration field does not accept query
parameters. Both behave the same:

| Response | Meaning |
|---|---|
| `204` | Value accepted (or deliberately discarded by the debounce) |
| `400` | Value missing or incompatible with the object's data type |
| `404` | Unknown slug, wrong token, method not allowed, or blocked source address — deliberately indistinguishable |
| `429` | The instance's rate limit was exceeded |

::: tip The URL is built from the address the Admin GUI is currently open on
Administering OBS via `http://localhost:8080` yields a `localhost` URL to copy —
and a call from there arrives as `127.0.0.1`. If the allowlist only names the
LAN in the binding's allowlist (say `10.38.0.0/16`), that very test call is rejected with `404` even though
the slug and the token are correct. The form points this out as soon as the
allowlist does not cover the caller currently in use; to test, either add
`127.0.0.1` or open the GUI through the LAN address.
:::

Below the URL the form also shows this binding's **calls**, **values set** and **last call**.
These counters live in the running process and start at zero again after a restart; the
values themselves appear in the Monitor and the history as always, there with `WEBHOOK` as
the source.

Rejected calls appear next to them with their **reason and caller address** —
rate limit, address not in the allowlist, unknown slug, wrong token, or a
method that is not allowed. Because the outward answer stays
an indistinguishable `404` on purpose, this display is the only place a silent
failure can be recognised at all. Both are shown in a binding's form, below its call URL: that
binding's own counters first, then — in a separate box — the instance-wide total of turned-away calls. That total also
contains the calls the server could not match to any binding (an unknown slug, a wrong token) and
the rate limit, so it overlaps with the binding's own counters.

**Issue a new token** revokes the previous URL immediately and hands out a new one — when a
device is replaced, for instance, or when its configuration ended up in the wrong hands.
Other bindings and integrations are untouched.

::: warning The token is part of the URL — and therefore of logs
Both URL variants carry the token in clear text, as `?token=…` or as the last path
segment. OBS masks it as `[redacted]` in its own access log (the journal or
`docker logs`); the caller address, method, slug and status code stay visible for
troubleshooting. Everything **in front of** OBS still sees the unmodified URL and
often logs it: an upstream reverse proxy (nginx, Caddy, Traefik), the calling
device itself, and any log shipping that collects those logs.

- Restrict access to these logs and limit how long they are retained.
- If a token has been exposed in a log or a device configuration, use **Issue a new
  token** — the old URL stops working immediately.
:::

### Why a token per binding instead of an API key

An API key may write every object. In a device mounted outside the house, whose configuration
is often stored in clear text, that would be a real risk — all the more so because tokens end
up in device and proxy logs. A webhook token, by contrast, authorizes **exactly this one
object with exactly this value mapping**: a compromised device can only ring the bell.

For the same reason a webhook binding **cannot** point at an object of control class
`central_plant` — the same boundary the Visu's anonymous write path draws. If an object is
reclassified afterwards, the endpoint refuses the call with `403`.

Creating and rotating a binding, on the other hand, stays an ordinary configuration change:
it requires write permission (role *operator*) on the adapter instance and is only possible
with a user login, never with an API key.

## HTTP API: connect devices and services through a profile {#adapters-http-api}

The **HTTP_API** adapter type connects an HTTP API without a dedicated adapter. A
**profile** describes what the API offers: how OBS signs in, which requests exist and where
the value sits in the answer. Typical examples are electricity prices (Tibber), PV forecasts
or a device with a REST interface.

An instance consists of a **profile and instance data**. The profile can be shared and never
holds credentials. The instance data (base URL, token, password) stays on this server.

### Set up an instance

| Field | Meaning |
|---|---|
| **Base URL** | Target of every request, e.g. `https://api.tibber.com`. It may contain a path prefix, but no credentials, query or fragment. |
| **Verify TLS certificate** | Turn off only for devices with a self-signed certificate. |
| **Profile** | The profile as JSON, pasted or loaded from a file. The server checks it on save. |
| **Instance data** | The fields the profile asks for. Secret fields appear as password fields. |

Every target passes the same check as the API client: a device on the local network or on
`localhost` needs an entry in the **URL Target Allowlist** under *Settings → Security*.

### Structure of a profile

```json
{
  "schema": 1,
  "name": "Tibber",
  "version": "1.0",
  "author": "Example",
  "instance_fields": { "token": { "secret": true, "label": "API token" } },
  "auth": { "type": "bearer", "token": "${instance.token}" },
  "capabilities": {
    "price": {
      "kind": "poll",
      "label": "Current electricity price",
      "request": {
        "method": "POST",
        "path": "/v1-beta/gql",
        "body": { "query": "{ viewer { homes { currentSubscription { priceInfo { current { total } } } } } }" }
      },
      "value": "data.viewer.homes[0].currentSubscription.priceInfo.current.total",
      "interval_s": 900,
      "data_type": "FLOAT",
      "unit": "CHF/kWh"
    }
  }
}
```

- **`instance_fields`**: fields of the instance, with `type` (`string`, `integer`, `number`,
  `boolean`), `secret`, `required`, `default`, `label` and `description`. A secret field has
  no default.
- **`auth`**: `none`, `basic` (user and password), `bearer` (token) or `api_key` with
  `location` `header`, `query` or `path`. A credential must reference a secret instance field.
  With `path` the path carries the key itself, e.g. `"/${instance.key}/estimate"`.
- **`binding_fields`**: parameters a binding sets, e.g. a relay number, optionally with
  `options`.
- **`capabilities`**: a capability is either `poll` (read) or `command` (write). `request`
  holds `method` (`GET`, `POST`, `PUT`, `PATCH`, `DELETE`), `path`, `query`, `headers` and, for
  `POST`, `PUT` and `PATCH`, a fixed JSON `body`. Header values consist of ASCII characters only,
  also once the placeholders are filled in.
- **For `poll` only**:
  - `value`: path to the value, in the same notation as the *JSON Extractor* block, e.g.
    `items[0].price`. Empty means the whole answer.
  - `interval_s`: poll interval, at least 60 s.
  - `response`: `json` or `text`.
  - `data_type`: `auto`, `BOOLEAN`, `INTEGER`, `FLOAT` or `STRING`.
  - `unit`: unit of the value.
  - `current_slot`: instead of `value`, the current entry of a time series, see below.
- **`objects`**: proposed objects, see
  [Share and update profiles](#adapters-http-api-sharing).

**Placeholders.** The only dynamic parts are `${instance.<field>}`, `${binding.<field>}`, in a
command `${value}` (the written value), and in value paths and query values `${date.today}`
and `${date.tomorrow}` (the date in the time zone from *Settings*, e.g. `2026-12-25`).
Placeholders are inserted as values and never
evaluated. A placeholder that is the whole JSON string of a body value keeps its type:
`{"on": "${value}"}` sends `{"on": true}`.

**What a profile cannot do.** A path starts with `/` and has no host, query, `..` segments or
`//`. OBS sets the `Host` and `Authorization` headers and the transport headers itself. There
is no code, no expression and no file loaded from elsewhere.

### Time series: the current entry

Electricity price and PV forecast APIs answer with a time series. The current value is the
entry whose **slot** holds the current time. For this, a `poll` capability has a
`current_slot` instead of `value`:

```json
"current_slot": {
  "series": "prices",
  "value": "feed_in[0].value",
  "slot": { "start": "start_timestamp", "end": "end_timestamp" }
}
```

- **`series`**: path to the list or object of entries. Up to four paths in a list are read one
  after another, e.g. Tibber's `today` and `tomorrow`. If one of them is missing from the answer,
  the others count; it is an error only when none is there.
- **`value`**: path within the entry. Empty means the entry itself.
- **`slot`**, in one of three forms:

| Form | Example | Slot |
|---|---|---|
| `start` and `end` | BKW: `{"start": "start_timestamp", "end": "end_timestamp"}` | from start to end |
| `start` or `end` with `duration` or `duration_field` | Tibber: `{"start": "startsAt", "duration": "PT1H"}`, Solcast: `{"end": "period_end", "duration_field": "period"}` | a fixed duration or one from the entry, from the start or up to the end |
| `keys` | forecast.solar: `{"keys": true}` with `"series": "result.watts"` | the object's keys are the times, a slot lasts until the next key |

Times may be ISO 8601 with or without offset, or epoch in seconds or milliseconds. A time
without offset is in the time zone from *Settings*; restart the instance after changing it
there. A duration is ISO 8601 (`PT15M`, `PT1H`, `P1D`) or a number of seconds. The start
belongs to the slot, the end does not. The last key of the `keys` form opens no slot. With
several objects (e.g. `["today", "tomorrow"]`) each counts on its own: its last key reaches the
first key of the next object only if the gap between them is at most its own last step. A wider
gap stays a gap.

If `value` points to a list or an object instead of a single value, e.g. `result.watts`, the
whole time series is delivered as JSON. Use an object of type `UNKNOWN` for it, or `data_type`
`STRING` for the JSON text.

### Create a binding

On the object under **Bindings**, choose the HTTP API instance and a **capability**. The
capability decides the direction: `poll` reads, `command` writes. Formula and value mapping on
the *Transformation* tab work as with other adapters.

### Polling, cache and errors

- Bindings on the same capability with the same parameters share **one** request.
- When several capabilities send the same request at the same time, e.g. several values of a
  device's status file, OBS sends it only **once** and reads every value from that answer.
- An instance sends **one request after the other**, never several at once. Small devices on
  the local network often refuse a second connection while the first is open.
- The last answer of every capability is stored and **survives a restart**. After a start, OBS
  first delivers the stored value and asks again only when the interval has passed. A restart
  thus spends none of the API's quota.
- **Errors**:
  - After an error OBS waits 60 s, then twice as long each time, at most one interval.
  - On `429`, `Retry-After` applies, at least one interval. The wait also holds when bindings
    are added or changed.
  - Redirects are not followed.
  - An answer may be at most 1 MB.
- If a new fetch fails, the object keeps its last value. If an answer does not fit the value
  path or the data type, the value is reported as *bad*. This includes a number that gives no
  finite decimal number, such as `1e999` for `FLOAT`; the next fetch follows as usual.
- OBS evaluates **time series** again at every slot boundary, and value paths with `${date.*}`
  at midnight, both without a new request. A new request still follows only the interval.
- When the request itself names a date (`${date.*}` in `query`), its answer holds for that date,
  also when it arrives after midnight, and at every later evaluation, e.g. at a slot boundary or
  after a restart.
- If no slot holds the current time, e.g. because the stored answer is out of date or the
  series has a gap, OBS makes up no value: the object keeps its last value, and the status names
  the capability with "no current data". With forecast.solar this happens at night before the
  first entry of a day.
- The instance status names the affected capabilities. A capability stays there while one of its
  requests fails, even when the same capability answers with other parameters. Secret values
  appear neither there nor in the log or the support package.

## HTTP API: share and update profiles {#adapters-http-api-sharing}

Under **Adapters**, **Profile & objects** on an HTTP API instance opens a dialog for three
tasks: creating objects from the profile, exporting the profile and importing another one.

### Objects in a profile

A profile can propose ready objects under `objects`. Each names a `capability`, a `name` and
optionally `data_type`, `unit`, `tags`, `params` (the values of the `binding_fields`),
`value_formula` and `value_map`. Creating them makes one datapoint per object with a binding to
the capability; the direction follows from the capability.

```json
{
  "schema": 1,
  "name": "Shelly Pro 2",
  "version": "1.0",
  "author": "Example",
  "description": "Two relays with power metering, local RPC API without password",
  "binding_fields": {
    "relay": { "type": "integer", "options": [0, 1], "default": 0, "label": "Channel" }
  },
  "capabilities": {
    "power": {
      "kind": "poll",
      "label": "Power",
      "request": { "path": "/rpc/Switch.GetStatus", "query": { "id": "${binding.relay}" } },
      "value": "apower",
      "interval_s": 60,
      "data_type": "FLOAT",
      "unit": "W"
    },
    "switch": {
      "kind": "command",
      "label": "Switch",
      "request": { "method": "POST", "path": "/rpc/Switch.Set", "body": { "id": "${binding.relay}", "on": "${value}" } }
    }
  },
  "objects": {
    "power_1": { "capability": "power", "name": "Power channel 1", "data_type": "FLOAT", "unit": "W", "params": { "relay": 0 }, "tags": ["energy"] },
    "power_2": { "capability": "power", "name": "Power channel 2", "data_type": "FLOAT", "unit": "W", "params": { "relay": 1 }, "tags": ["energy"] },
    "switch_1": { "capability": "switch", "name": "Relay channel 1", "data_type": "BOOLEAN", "params": { "relay": 0 } },
    "switch_2": { "capability": "switch", "name": "Relay channel 2", "data_type": "BOOLEAN", "params": { "relay": 1 } }
  }
}
```

- On the **first** creation every object is proposed.
- OBS remembers which objects it created. An existing object stays untouched, even if you
  renamed or moved it or disabled its binding. A binding you made yourself on the same
  capability with the same parameters counts as existing too.
- A **deleted** object only comes back if you choose *Restore deleted objects*. If only its
  binding was deleted, the existing DataPoint gets it back; logic and Visu that use it keep
  working.
- A user with the `operator` role on the instance may create objects without being an admin.

### Export a profile

**Export profile** downloads `<name>-<version>.json`. The file holds the profile only: no base
URL, no values of the instance fields and no credentials. The export aborts if

- a secret value of the instance is in the profile, e.g. a token in the description or written
  into a path. Remove the value and put it in through a secret instance field,
- the instance's base URL is in the profile, or
- the profile has no `author`.

The message names the place in the profile, never the value.

### Import and update a profile

**Import profile** reads a JSON file and shows a preview before anything changes. Only admins
may do this, as the profile decides what the instance sends. The preview shows

- name, version and author, and for an update the previous version,
- every capability with method, path, query fields and interval, marked *New*, *Changed*,
  *Unchanged* or *Removed*,
- instance fields the new profile requires that have no value yet, or whose stored value it no
  longer accepts (e.g. text in a field that is now a number). A field with a default or an
  optional field may stay empty; it then takes the profile's default or no value,
- the profile's objects, and
- bindings the new profile no longer accepts: their capability is removed or has another
  direction, or a parameter is no longer allowed (e.g. a channel that drops out of the options).
  Likewise bindings whose target moves because they leave a parameter to its default and the new
  profile has another default.

A profile is checked as strictly on import as when the instance is saved: a path with a host,
a hard-coded credential, an interval below 60 s, unknown fields or an oversized profile are
refused.

An **update** keeps the instance's base URL and existing values; values of fields the new
profile no longer has are dropped. New objects are offered, not created automatically, also when
no object was created from the previous profile yet. Bindings the new profile no longer accepts
stay but deliver nothing. This has to be confirmed before taking the profile over; the preview
gives the reason for each. If the capability is gone, the binding is then marked **Capability
missing** on its object. An active
instance restarts after the profile is taken over.

## HTTP API: profile catalog and test data {#adapters-http-api-catalog}

Users write profiles for users; the OBS team does not maintain them itself. They live in the
community repository
[open-bridge-project/openbridgeserver-profiles](https://github.com/open-bridge-project/openbridgeserver-profiles).
You share a profile of your own in one of three ways:

1. hand on the file, which others take over with **Import profile**;
2. send it with the **Submit a profile** form in the repository, no Git needed; the team turns
   it into a pull request;
3. open a pull request in the repository yourself.

### Take a profile from the catalog

**From catalog** lists the catalog's profiles, searchable by manufacturer, device or author. Only
admins can use it. The button is in two places:

- **When you create or edit an instance**, next to **Load file**: **Preview** puts the profile
  into the form. OBS checks the catalog entry again when you save.
- **In the Profile & objects dialog** of an existing instance: **Preview** shows the same preview
  as a file import, and nothing changes before you confirm. This is the way to update.

- OBS fetches the catalog itself, not the browser, and only when someone opens it. OBS never
  asks in the background.
- A profile is taken over only if its checksum (SHA-256) matches the catalog index. Then every
  check of the file import applies.
- A profile whose schema version this OBS does not know is marked **Needs a newer OBS** and
  cannot be taken over.
- The instance remembers which catalog entry its profile came from. When the catalog has a
  newer version, the entry shows **Update available**. Nothing is ever updated on its own; an
  update goes through the same preview as above. **Changed locally** means the instance's
  profile was edited after it was taken over.

Under **Settings** an admin switches the catalog off, for example on an installation without
internet access, or sets another index URL, such as a fork or an internal catalog. The URL must
start with `https://`. The file import always works, also with the catalog switched off.

### Export test data

So that the check in the repository can see that every object finds its value, a submitted
profile comes with a `fixtures.json` of recorded device answers. **Export test data** builds it
from the instance's last answers and shows it before the download.

The answers are **trimmed to the values the profile reads**. Everything else is removed, such
as the device's serial number, IP addresses or wireless network name. Like the profile export,
the export stops when a secret value of the instance or the base URL is in it. For capabilities
whose answer OBS has not stored yet, the preview names them; let the instance poll once and
export again. The same goes for a stored answer to an earlier form of the request, e.g. after
you changed the path, query or body in the profile, and for a value path the instance can no
longer build, e.g. because the optional field in it is empty.

If a value path uses an instance field such as `${instance.meter}`, its value goes into the test
data under `instance`, so the check reads the answers the way your instance does. Secret fields
never go in. The file may have at most 2,000,000 bytes and at most 256 answers, one per
capability and set of parameters; if it gets larger, the export stops and names the size or the
number of answers.

Each answer carries under `fetched_at` the time its request was made for. If OBS last read it for
another time, that time is under `evaluated_at`: a request for the 25th, sent a moment before
midnight and answered after it, gives the slot after midnight, and a stored series gives its next
slot at a later slot boundary without a new request. The check reads the answer for the same two
times.

### Layout of the repository

```
profiles/<manufacturer>/<device>/
    profile.json      # the exported profile
    fixtures.json     # the exported test data
    README.md         # device, tested firmware, notes
index.json            # generated by CI, never by hand
```

CI checks every profile with OBS itself:

```bash
python -m obs.adapters.http_api.check profile.json --fixtures fixtures.json
```

It checks the profile as the import does and evaluates every object against the test data. The
exit code is not 0 when anything fails, so you can also check a profile locally before you
submit it.

## MESSAGE: Pushover options {#adapters-message-pushover}

When a MESSAGE binding or the **Notification** logic block has at least one Pushover target
selected, the **Pushover options** section appears. The options apply to the Pushover targets
only — Telegram, seven.io and other providers send unchanged. Empty fields are not sent to
Pushover.

| Option | Effect |
|---|---|
| **Image URL** | OBS downloads the image and sends it as an attachment (one image, max. 5 MB, JPEG/PNG/GIF/WebP). |
| **URL**, **URL title** | Additional clickable URL with its own title. A URL title without a URL is invalid; if a template renders an empty URL at runtime, the message is sent without a link. |
| **Priority** | `-2` lowest up to `2` emergency. **Default** equals the normal priority `0`. |
| **Retry**, **Expire** | Only for priority `2`, and then required: retry at least 30 seconds, expire at most 10800 seconds. |
| **Sound** | Overrides the target's default sound. Pick one of the Pushover sounds or type the name of a custom sound. |
| **Formatting** | Plain text, HTML or monospace — only one at a time. With HTML the template is HTML; inserted values are HTML-escaped for Pushover. |
| **TTL** | Lifetime in seconds; Pushover deletes the message afterwards (ignored for priority `2`). |
| **Timestamp** | A different message time as Unix time in seconds. |

In a binding, image URL, URL and URL title support the same placeholders as the message template
(`###DP###`, `###DPN###`, `###DPU###`, `###DPI###`, `###TS###`, `###DATE###`, `###TIME###`). In image URL and URL, OBS encodes characters a URL cannot carry directly (spaces, `+`, umlauts …); URL delimiters such as `/`, `?`, `&` and `#` are kept so that an object can also supply a complete URL. Values containing `&` or `#` therefore do not belong in a query parameter. In
the logic block, the connected **URL**, **URL title** and **Image URL** inputs override the
static values.

### Image sources and the URL Target Allowlist

- **External image sources** must use HTTPS, e.g. `https://camera.example/snapshot.jpg`.
- **Internal cameras** in private address ranges may use HTTP or HTTPS but must be released in
  the **URL Target Allowlist** under *Settings → Security* — as an IP address or network, e.g.
  `192.168.1.50/32` for `http://192.168.1.50/snapshot.jpg`. For a hostname the resolved IP
  address counts; an entry with only the hostname is not enough.
- Credentials in the image URL (`http://user:password@…`) are only sent once the camera asks for them — via Digest when it offers Digest, otherwise via Basic.
- The release only lifts the block on that target. OBS still connects only to the checked IP
  address (DNS rebinding protection), re-checks every redirect, verifies content type, image
  content and size, and aborts after fixed timeouts.

If the image cannot be loaded safely, delivery to that target counts as failed: the message is
not sent without the image, the error appears in the log, the adapter status and on the logic
block, and its **Sent** output does not fire. Credentials from the image URL, the API token and
the user key never appear in error messages.

## Modbus TCP: TLS {#adapters-modbus-tls}

A MODBUS_TCP instance can connect encrypted when the device requires secured Modbus.
Existing instances stay unencrypted until **Use TLS** is switched on.

- **Framing:** OBS speaks Modbus/TCP Security — the regular MBAP header (as in Modbus TCP)
  inside a TLS connection. Devices or TLS gateways (e.g. stunnel in front of a Modbus TCP
  device) that expect exactly that work. RTU or ASCII framing inside TLS is not supported.
- **Port:** When TLS is switched on, the form suggests port **802** (the Modbus/TCP Security
  default); a custom port is kept.
- **Verify server certificate** (default: on) checks the certificate chain, validity and
  hostname. The hostname is checked against the **Host** field — for an IP address the
  certificate must list that IP as a Subject Alternative Name. With a **CA file**, OBS trusts
  only that CA, otherwise the system certificate store.
- **Verification disabled:** The connection is still encrypted, but the server's identity is
  not verified. Self-signed or expired certificates and mismatching hostnames are accepted —
  an attacker on the network could impersonate the device. Use it only when no CA can be
  configured.
- **Client certificate (mTLS):** Optionally give a client certificate and private key (PEM);
  encrypted keys need their password. The client certificate is sent even when server
  verification is disabled.

**Certificate files** are given as paths on the OBS host and must be readable by the OBS
process. For Docker and the LXC container, `/data/certs/` is recommended (it lives in the
data volume and survives updates). With Docker you can also mount a host directory, e.g. in
`docker-compose.yml` under `obs` → `volumes`: `- ./certs:/certs:ro`, then enter
`/certs/ca.pem` as the CA file.

Example configuration:

```json
{
  "host": "plc.example.lan",
  "port": 802,
  "tls": true,
  "tls_verify": true,
  "tls_ca_file": "/data/certs/ca.pem",
  "tls_client_cert_file": "/data/certs/obs-client.pem",
  "tls_client_key_file": "/data/certs/obs-client.key"
}
```

If the TLS setup fails, the adapter status shows why, e.g. *TLS certificate of …:802
rejected: certificate has expired* or *… Hostname mismatch*; unreadable files or a wrong key
password appear as *Invalid TLS configuration*. OBS never falls back to unencrypted Modbus
TCP. Reconnects use TLS again with the same settings. Key contents and the key password
never appear in the log.

Limitation with mTLS: if a server using TLS 1.3 rejects the client certificate (missing, wrong
or from an unknown CA), OBS only learns about it after the connection is set up, and without a
reason. The status then alternates between *Connected* and a generic connection error, and the
values have quality *bad*. In that case check the client certificate, the key and the CA
configured on the server. **Test connection** shows the other TLS errors with their cause. If
the server rejects the client certificate, the test reports *TLS connection established, but no
Modbus response*.

## Modbus TCP: connection test and unit ID scan {#adapters-modbus-unit-check}

For Modbus TCP, **Test connection** uses read requests only to check that the server really
answers Modbus. Which unit ID it asks:

- **Unit ID for the test** filled in: only that unit ID.
- Field empty, with TLS: every unit ID of this instance's enabled bindings, one request each. The
  test reads the register of a reading binding, otherwise holding register 0. Without an enabled
  binding it asks unit ID 1.
- Field empty, without TLS: only the connection itself is checked.

The result lists the unit IDs separately:

- **Answer** — the device answered. A Modbus exception counts too, for example because the register
  does not exist.
- **Gateway answers, target device unreachable** — the gateway reports that the device behind it
  does not answer (Modbus exception 10 or 11). The connection to the gateway works; check the
  device's unit ID, wiring and bus parameters.
- **No answer** — nothing came back within the configured timeout.
- **Not checked** — the test ends after about 30 seconds or when the server closes the connection.

The test succeeds as soon as the device, one of several devices or the gateway answers.

**Scan for unit ID** asks unit IDs 1 to 247 one after another at the configured host and port: one
read request per unit ID, at most 0.5 seconds of waiting, no retries. It takes up to about two
minutes and can be cancelled at any time. Clicking a unit ID that was found uses it for the test.
The scan can miss slow devices: enter the unit ID by hand then, the test waits for the full
timeout. The scan puts load on the bus; running polls of other bindings may be delayed meanwhile.

## Modbus: text registers {#adapters-modbus-string}

Some devices store texts such as the model name, serial number or firmware version in
several consecutive 16-bit registers. The data format **Text (ASCII)** reads such a block
into an object of type **STRING**. It works the same for Modbus TCP and RTU.

- **Object and direction** — The format is only offered for objects of type STRING and
  only with direction **Read (from adapter)** (SOURCE). OBS writes no text to a device.
- **Register type** — holding or input registers. Coils and discrete inputs hold no text.
- **Register count** — size of the text block, 1 to 125 registers. Each register holds two
  characters, so 20 characters take 10 registers. The block is read from the start address
  in a single request and must lie completely within the address range 0–65535.
- **Byte order** — order of the two characters in a register. With **Big endian** the high
  byte is the first character: `0x5348` reads `SH`. **Little endian** swaps the two
  characters of every register.
- **Word order** — order in which the registers are joined into the text: **Ascending
  addresses** (default) or **Descending addresses**.
- **Character set** — printable ASCII (0x20–0x7E). Spaces and leading zeros in the text are
  kept.
- **End of the text** — The text ends at the first NUL byte (0x00). This supports both
  NUL-terminated and NUL-padded texts. Without a NUL the text fills the whole block.
- **Scale** — only applies to numbers and is hidden for text.

Example: the registers `0x5348 0x3230 0x5400` read as the text `SH20T` with big endian and
ascending addresses.

If the device returns fewer registers than requested, or the text holds a byte outside
printable ASCII, the read counts as failed: the object gets the quality **Bad**. If the
characters come out swapped in pairs, the byte order usually does not match.

## Scheduling {#adapters-zeitschaltuhr}

The scheduling adapter is a pure **source**: it writes to objects at defined points in time
but never reads from them. One binding is exactly **one schedule point** — for several
switching times on the same object, create several bindings.

| Schedule type | Switches |
|---|---|
| Daily | every day, or on selected weekdays |
| Annual | in selected months (no selection = all), optionally on a fixed day of the month |
| Holiday | on selected holidays (no selection = all holidays) |
| Metadata | not a schedule point — publishes the holiday/vacation status automatically |

The switching time is either a fixed time of day or tied to the position of the sun
(sunrise, sunset, solar noon, or a solar altitude angle), each with an offset in minutes.
A schedule point can also repeat on a cadence — hourly at the given minute, or every minute.
Holidays and vacations can be ignored, skipped, switched exclusively, or treated like a
Sunday, per schedule point.

### Output value {#adapters-zeitschaltuhr-value}

The **output value** is parsed against the type of the bound object — so a schedule can
drive any object type, not just on/off:

| Object type | Input control | Accepted values |
|---|---|---|
| Yes/No | On/Off select | `1`/`0`, `true`/`false`, `on`/`off`, `ein`/`aus` |
| Whole number | Number field | whole number, e.g. `50` |
| Decimal number | Number field with unit | decimal number, e.g. `21.5` |
| Text | Text field | taken literally — including `1`, `0`, `on` or `ein` |
| Date | Date picker | ISO 8601, e.g. `2026-12-24` |
| Time | Time picker | ISO 8601, e.g. `08:00:00` |
| Timestamp | Date/time picker | ISO 8601, e.g. `2026-12-24T08:00:00` |
| Unknown | Text field | heuristic: yes/no literal → whole number → decimal number → text |

The input control therefore follows the object: a blind position object of type decimal
number gets a number field with its unit, a yes/no object gets an On/Off select.

If the value does not fit the object type, the error appears directly below the field and
**saving is rejected**. The mistake surfaces while the schedule point is being created
rather than hours later when it fires. If a value that was already stored still cannot be
converted at switching time — because the object type was changed afterwards, say — OBS logs
a warning, records a `type_mismatch` diagnostic on the object, and skips the switch.

Metadata bindings have no output value: they publish the holiday/vacation status themselves.
