---
title: "Blocks: Math"
---

# Blocks: Math

Calculation, statistics, and counter blocks.

## Formula {#logic-block-math-formula}

Evaluates an expression using the variables `a` (= IN 1) and `b` (= IN 2), e.g. `a + b` or
`(a - b) * 2`. An additional **output transformation** can be defined — a second formula using the
variable `x` (= the main formula's result), e.g. for a unit conversion after the actual
calculation. Both formulas offer presets for multiplying/dividing plus `abs`, `round`, `min`,
`max`, `sqrt`, `floor`, `ceil`, and every `math.*` function; empty = no transformation.

## Calculation rules {#logic-block-math-rules}

Calculates one result from **2–20 inputs** with one or more **calculation rules**. One block thus
replaces a whole chain of Formula blocks, e.g. to add up ten objects:
`in1 + in2 + in3 + in4 + in5 + in6 + in7 + in8 + in9 + in10`.

- **Number of inputs** sets the inputs and with them the variables `in1` to `inN`. Every rule can
  use all of them.
- The rules run **from top to bottom**. From rule 2 on, `x` is the result of the rule directly
  above. The last rule provides the **Result** output.
- Drag a rule by its handle to change the order. One rule always remains.
- Operators and functions are the same as in the **Formula** block.

| Rule | Expression | Result for in1 = 4, in2 = 6, in3 = 3 |
| --- | --- | --- |
| 1 | `in1 + in2` | 10 |
| 2 | `x * in3` | 30 |
| 3 | `x + 2` | 32 |

With the second and third rule swapped, the result is 36.

Whenever an input changes, the calculation starts again at rule 1 with the current input values.
Nothing is carried over from an earlier run.

**Invalid variables** are shown directly at the affected rule, e.g. `in11` with ten inputs or `x` in
the first rule, also after moving a rule or reducing the number of inputs.

**Missing values and calculation errors:** the block outputs **nothing**, not even an intermediate
result, and a directly connected **Write Object** does not write. This applies when

- an input used in a rule is not connected, has no value yet or does not deliver a number (unlike in
  the **Formula** block, it does not count as 0). This includes an input in the branch of a
  condition that is not needed at the moment;
- an output in use sends a value only at the moment of its event and is idle: the **Output** of
  **Edge detection**, and **Report** and **Acknowledged** of **Alarm with acknowledgement**. The
  trigger outputs of Edge detection and Surplus control count as 0 while they are idle;
- a rule cannot be calculated, e.g. because of a division by zero;
- a result or intermediate result is not a finite number.

**Whole numbers:** inputs are decimal numbers. Functions that require whole numbers therefore need
`floor`, e.g. `gcd(floor(in1), floor(in2))` or `round(in1, floor(in2))`.

**Triggers on the inputs:** while a trigger output of **Edge detection**, **Change filter**,
**Delay**, **Countdown** or **Surplus control** is idle, a **Write Object** only writes results this
trigger could not change, e.g. for `max(in1, in2)` with a trigger on `in1` and the value 50 on
`in2`. The block **Trigger** and the output **Changed** of **Read Object** however count as 0 while
idle, and the result is written. The check covers up to eight independent triggers, or five **Edge detection** blocks with
both edges connected. With more triggers it only writes when one of them fires.

**Take care with a further block behind it:** blocks such as **Limiter**, **Scale** or **NOT** carry
on with 0 or false when they have no input value, as behind any other block without a result. A
**Write Object** behind them then writes that value. Limit or convert in a last rule instead, e.g.
`max(0, min(100, x))`. Otherwise a **Change Filter** directly before the **Write Object** holds the
value back.

**Before an alarm with acknowledgement:** connect the calculation rules directly to **Alarm** or
**Acknowledge** and put the comparison into the last rule, e.g. `x > 50`. A missing result then
changes nothing about the alarm. With another block in between, e.g. **Comparison** or **NOT**, it can
raise, end or acknowledge an alarm.

In debug mode the error message names the number of the rule. Inputs that no rule uses can stay
empty.

## Scale {#logic-block-math-map}

Linearly scales a value from an input range (**min/max**) to an output range (**min/max**) — e.g.
converting a raw sensor value of 0–1023 to 0–100%.

## Clamp {#logic-block-clamp}

Limits the input value to a range [**min**, **max**]. Values outside are set to the respective
limit (not cut off or discarded).

## Random Value {#logic-block-random-value}

Outputs a random value between **minimum** and **maximum** on every **trigger** signal. **Data
type** "int" produces a whole number, "float" a decimal number with configurable **decimal
places**.

## Statistics {#logic-block-statistics}

Continuously computes minimum, maximum, average, and count across every value received since the
last reset. The **reset** input resets all four outputs.

## Average {#logic-block-avg-multi}

Computes the current average of 2–20 inputs, plus **moving averages** over fixed time windows
(1 minute, 1 hour, 1 day, 7/14/30/180/365 days) — each as its own output. Every newly received
value is stored with a timestamp; "Restore state after restart" determines whether this time
series survives a server restart.

## Min/Max Tracker {#logic-block-min-max-tracker}

Tracks a value's minimum and maximum across several time periods simultaneously (daily, weekly,
monthly, yearly, plus absolute since the beginning) — each period as its own output pair. The
period-bound values reset automatically at the respective period boundary (day/week/month/year
change); only "absolute" accumulates indefinitely. An initial value can optionally be set for each
period.

## Consumption Counter {#logic-block-consumption-counter}

Computes per-period consumption values — daily, weekly, monthly, yearly — from a continuously
increasing meter reading (e.g. a total electricity meter value), plus the respective **previous
period's** value for comparison (previous day, previous week, previous month, previous year). An
initial value can optionally be set for the meter reading and each period, e.g. when first setting
this up with an already-running meter.

Only finite numbers count as a meter reading (a boolean counts as 1 or 0). Empty values, text,
`NaN` and infinity are ignored; the last valid reading stays the baseline. A reading **below** the
baseline is not taken over at once but held as pending. If the meter then rises back to at most
10 % below the baseline or above it, the low reading was an outlier: the baseline stays, and only
what goes beyond it is counted. If it instead rises from further down, that counts as a meter
replacement or reset, and only that rise is counted from there — unobserved consumption before the
first low reading is not estimated. A genuine meter replacement whose first rise already lands
within the 10 % band is therefore only counted once the meter passes the old baseline.

## Summer/Winter (DIN) {#logic-block-heating-circuit}

Summer/winter switchover for heating control per DIN (Mannheim method), based on outside
temperature at the input. Three fixed measurement times per day (07:00, 14:00, 21:00) produce a
weighted **daily average** (`(T1 + T2 + 2×T3) / 4`); a moving **monthly average** over the last 31
daily averages smooths further. The **heating mode** output switches ON when the daily average
falls below the **threshold temperature**, and only OFF once threshold + **hysteresis** is
exceeded (prevents frequent switching). Missing measurement times are backfilled from history on
startup where possible; state survives a restart.
