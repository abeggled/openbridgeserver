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
| **Alarm** | True = the alarm condition is present. An empty value changes nothing. A pulse, e.g. from a **Trigger**, an **Edge Detection** or the **Changed** output, reports a new alarm every time after an acknowledgement, if it gets through to the input: if it is stopped on its way, e.g. by an **AND** whose other input is false, it reports nothing, even when **Alarm** is true because of an object beside it. What counts is whether the pulse really makes the value true on its way: two **NOT**s, or two **XOR**s beside a fixed true, in a row pass it on, a single **NOT** turns it into a dip that reports no new alarm, and a closed **Gate** stops it, even while it holds a true value. A **Memory** never passes a pulse on in the same run. The **Report** and **Acknowledged** outputs of an alarm before it, and **Finished** and **Aborted** of a **Countdown**, count as pulses too. If **Alarm** comes from pulses only, such an alarm ends only with the acknowledgement; if an object joins them, e.g. through **OR**, its value false still ends an alarm with *Alarm clears by itself*. |
| **Acknowledge** | Acknowledges on a change from false to true. An object that stays true does not acknowledge a later alarm; it has to become false first. If the object had no value so far, its first value is only a starting point and does not acknowledge. A pulse, e.g. from a **Trigger**, acknowledges every time, also when it arrives through an **OR** beside an object that is true. |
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

- **Repeat interval (minutes)**: time between two reports, at least 1 minute and at most
  525,600 minutes (one year); the same applies to the **Interval (min)** input. Missed repetitions
  are not caught up; the next one follows one interval after the last.
- **Maximum repetitions**: number of repetitions after the first report, 0 = unlimited. After
  that the alarm stays unacknowledged but is no longer reported.
- **When the alarm ends before it is acknowledged**: *Alarm stays until acknowledged* keeps
  reporting until someone acknowledges. *Alarm clears by itself* ends the alarm and its
  repetitions as soon as **Alarm** becomes false.
- **Message on acknowledgement** and **Message when the alarm ends**: sent through
  **Report**/**Text** when they are not empty. If **Alarm** is already false when the alarm is
  acknowledged, the alarm ends with the acknowledgement. If the acknowledgement and the end of
  the alarm happen together, the acknowledgement message is sent.

If **Alarm** becomes true again after the acknowledgement, a new alarm starts with a first
report. If it becomes true while the previous alarm is still unacknowledged, it stays the same
alarm.

The block schedules its repetitions itself and needs no timer block. An open alarm survives a
restart and a new save of the logic sheet without being reported again. A repetition that fell
due during a restart follows once afterwards. After a start, the block compares an open alarm
once with its **Alarm** input: if the object reports false by then, an alarm with *Alarm clears
by itself* or one already acknowledged ends instead of being repeated. This applies only when
**Alarm** comes from objects or fixed values and each of these objects already has a value — a
comparison with a sensor that has not reported anything since the restart is no all-clear; the resting value of a **Trigger** between two
pulses is no all-clear, nor is that of the **Changed** output of **Read Object** between two
telegrams. A repetition being sent when the logic sheet is saved still goes out. A repetition
and the comparison after a start act only on the blocks reached from the block: the other
branches of the logic sheet write nothing then, send no request, Wake-on-LAN, host check or
message, and start no value sequence and no delay or pulse timer. Their blocks keep their state:
a **Change Filter**, for example, sees a change only with its own telegram, and a **Host Check**
passes on its last result.

If the alarm is already present when the logic sheet is saved or at start, the block reports it
only with the object's next telegram. A stored value alone does not trigger a first report.

### Example: water detector with acknowledgement

**Create the objects.** Besides the alarm object (e.g. the water detector, BOOLEAN) you need an
acknowledgement object of type BOOLEAN. A new acknowledgement object has no value yet; its first
value is only a starting point. Best write `false` to it once, otherwise only the second tap
acknowledges.

**Build the logic:**

1. **Read Object** with the alarm object: output **Value** → input **Alarm**.
2. **Read Object** with the acknowledgement object: output **Value** → input **Acknowledge**.
3. **Report** → **Trigger** and **Text** → **Message** of a
   [Notification](#logic-block-notify-message); choose the adapter and targets there.
4. Optionally write **Unacknowledged** or **Active** to a status object with **Write Object** to
   show the state in the Visu, or use **Acknowledged** for a confirmation.

**Acknowledging.** The block acknowledges only on a change from false to true. Every source must
therefore set the object to true and afterwards back to false:

- **Visu:** a **Button group** widget on the acknowledgement object, **Send value** `true`, turn
  on **Reset**, **Reset value** `false`, **Delay (ms)** e.g. `1000`. One tap acknowledges, and
  the object is false again afterwards. A **Switch** works too, but it toggles on every tap, so it
  sometimes needs two taps. A **Value display** on the status object from step 4 shows the state.
- **KNX push button:** set it in ETS to send `1` on press and `0` on release. A button that only
  sends `1` acknowledges only once; then reset the object after the acknowledgement: a **Write
  Object** on the acknowledgement object, a **Constant** `false` on its **Value** input and
  **Acknowledged** on its **Trigger** input.
- **MQTT, Home Assistant, ioBroker, API:** write `true` first, then `false`, e.g. two calls to
  `POST /api/v1/datapoints/{id}/value`. Other clients write through the MQTT alias only if
  **Allow external write** is set on the object.

Acknowledging in a push app (e.g. Pushover with priority 2) does not reach OBS and does not
acknowledge the alarm here.
