---
title: "Blocks: Notification"
---

# Blocks: Notification

Blocks for sending notifications, for repeating an alarm until it is acknowledged and for
writing messages into a message archive.

## Notification {#logic-block-notify-message}

Sends a message via a configured MESSAGE adapter. Once an adapter is selected, the block shows
that adapter instance's active, configured **targets** as checkboxes — only the checked targets
receive the message. Title and message are fallback values: if the **Message** input is
connected, its value is sent instead of the fallback text. Without data point context in the
logic block, MESSAGE placeholders in the text are sent unchanged.

When a Pushover target is selected, the block offers the
[Pushover options](../adapters/list#adapters-message-pushover): image URL, URL, URL title,
priority (-2 to 2, with retry and expire for 2), sound, formatting, TTL and timestamp. The
additional **URL**, **URL title** and **Image URL** inputs override the static values, which
support the same variables as the title; inserted values are URL-encoded in URL and image URL. With HTML formatting, inserted variable values and a message arriving on the input are HTML-escaped for Pushover; HTML markup belongs in the fallback message. Other providers are unaffected. A stored priority 2 without retry and expire is sent as priority 1, as before, and noted in the log. **Sent** fires only
when every target was delivered successfully — an image that cannot be loaded fails the send.

**Title** and **fallback message** support variables: date/time (`###HH###`, `###DATE###`,
`###TS###` …) and objects assigned under **Variables** (`###OBS1###` …), list: [JSON Extractor](./blocks-integration#logic-block-json-extractor). The message
text connected via the input is not evaluated. If an `###OBSn###` slot is unconfigured or has no
value, nothing is sent and the error is shown on the block.

The block fires automatically as soon as a value arrives on the **Message** input, or the
**Trigger** input becomes true.

## Message Archive {#logic-block-message-archive}

Writes a message into a selected message archive. **Message type** and **Severity** control
how the message is categorized in the archive. Title and message are fallback values, used only
when the corresponding inputs (**Title**/**Message**) aren't connected — a connected input
overrides the fallback text.

The fallback texts support the same variables as the notification (date/time and `###OBSn###`,
see [JSON Extractor](./blocks-integration#logic-block-json-extractor)); with an unresolvable slot nothing is archived and the error is shown.

The block fires automatically as soon as a value arrives on the **Message** input, or the
**Trigger** input becomes true.

## Alarm with Acknowledgement {#logic-block-alarm-ack}

Reports an alarm again at the set interval until it is acknowledged. When the **Alarm** input
becomes true, the block sends the first report straight away: **Report** fires and **Text**
carries the message. After that it repeats the report every **Repeat interval** minutes until
the **Acknowledge** input changes from false to true.

Connect **Report** to the trigger and **Text** to the message input of a
[Notification](#logic-block-notify-message). The block itself sends nothing.

| Input | Meaning |
|---|---|
| **Alarm** | True = the alarm condition is present. An empty value changes nothing. |
| **Acknowledge** | Acknowledges on a change from false to true. An object that stays true does not acknowledge a later alarm; it has to become false first. |
| **Message** | Replaces the configured message text while it has a value. |
| **Interval (min)** | Replaces the configured repeat interval while it holds a number greater than 0. |

| Output | Meaning |
|---|---|
| **Report** | Fires on every report. |
| **Text** | Text of the report, only together with **Report**. |
| **Active** | True while the alarm is present. |
| **Unacknowledged** | True while the alarm has not been acknowledged. |
| **Count** | How often this alarm was reported, including the first report. |
| **Acknowledged** | Fires once when an open alarm is acknowledged. |

Settings:

- **Repeat interval (minutes)**: time between two reports, at least 1 minute. Missed repetitions
  are not caught up; the next one follows one interval after the last.
- **Maximum repetitions**: number of repetitions after the first report, 0 = unlimited. After
  that the alarm stays unacknowledged but is no longer reported.
- **When the alarm ends before it is acknowledged**: *Alarm stays until acknowledged* keeps
  reporting until someone acknowledges. *Alarm clears by itself* ends the alarm and its
  repetitions as soon as **Alarm** becomes false.
- **Message on acknowledgement** and **Message when the alarm ends**: sent through
  **Report**/**Text** when they are not empty. If the acknowledgement and the end of the alarm
  happen together, the acknowledgement message is sent.

If **Alarm** becomes true again after the acknowledgement, a new alarm starts with a first
report. If it becomes true while the previous alarm is still unacknowledged, it stays the same
alarm.

The block schedules its repetitions itself and needs no timer block. An open alarm survives a
restart and a new save of the logic sheet without being reported again. A repetition that fell
due during a restart follows once afterwards.
