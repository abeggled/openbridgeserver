"""Record croniter 6.2 fire times for the cron migration oracle test (#1567).

Up to release 2026.11.0 OBS handed Trigger expressions to croniter 6.2. The
migration in ``obs/logic/cron_migration.py`` must keep each expression's schedule;
``tests/unit/logic/test_cron_migration.py`` checks it against the fire times this
script records with the real croniter 6.2.4. Run it with an interpreter that has
exactly that version, never the project venv:

    python3 -m venv /tmp/croniter62 && /tmp/croniter62/bin/pip install croniter==6.2.4
    /tmp/croniter62/bin/python -I tools/generate_cron_migration_golden.py \
        > tests/unit/logic/fixtures/cron_croniter62_golden.json

The output is deterministic (fixed seed and start time).
"""

from __future__ import annotations

import json
import random
import sys
from datetime import UTC, datetime

import croniter as croniter_module
from croniter import croniter

START = datetime(2026, 12, 16, 0, 0, 0, tzinfo=UTC)
RUNS = 8
RANDOM_EXPRESSIONS = 400

# Hand-picked: the presets of the cron builder, every quirk the migration
# reproduces, and expressions croniter 6.2 accepted that the dialect cannot express.
CURATED = [
    "* * * * *",
    "*/5 * * * *",
    "*/15 * * * *",
    "0 * * * *",
    "0 */2 * * *",
    "0 7 * * *",
    "0 6,18 * * *",
    "0 8,12,18 * * *",
    "0 6 * * 1-5",
    "0 8-17 * * 1-5",
    "0 9 * * 1",
    "0 0 * * 0",
    "0 0 1 * *",
    "0 0 1 1 *",
    "*/5 8-18 * * 1-5",
    "59/15 * * * *",
    "059/15 * * * *",
    "0 23/6 * * *",
    "0 0 31/5 * *",
    "0 0 1 12/3 *",
    "0 0 1 dec/3 *",
    "* * * * 6/1",
    "0 0 * * sat/2",
    "0 0 * * 7/2",
    "0 0 * * 7",
    "0 0 * * 5-7",
    "0 0 * * 0-7",
    "0 0 * * mon-fri",
    "0 0 * * fri-mon",
    "0 0 1 jan-mar *",
    "0 0 1 nov-feb *",
    "50-10/15 * * * *",
    "45-15/10 * * * *",
    "0 22-2 * * *",
    "0 22-2/3 * * *",
    "5-5 * * * *",
    "10-10/20 * * * *",
    "0 0 0-5 * *",
    "0 0 0-30 * *",
    "0 0 */5 * 0-6",
    "0 0 1-5 * 0-6",
    "0 0 13 * 5",
    "0 0 13 * fri",
    "0 0 1,15 * 1",
    "0 0 * * *,1",
    "0 0 ? * 1",
    "0 0 1 * ?",
    "0 0 1-l * *",
    "*/15 * * * * *",
    "0 0 * * * 30",
    "0 0 * * * */20",
    "30 7 * * * 15",
    "0 0 0 * * *",
    "0 0 1 1 * 0 *",
    "0 0 1 1 * 0 2099",
    "0 12 0 * * 0",
    "0 12 31-0 * * 0",
    "0 12 0 * * 0 *",
    "0 12 31-0 * * 0 *",
    "0 0 0-5 * * 0 *",
    "@daily",
    "@hourly",
    "@weekly",
    "@monthly",
    "@yearly",
    "@annually",
    "@midnight",
    "0 0 L * *",
    "0 0 15W * *",
    "0 0 * * 5#3",
    "0 0 * * L5",
    "0 0 * * 0 7",
    "0 0 31 2 *",
    "61 * * * *",
    "not a cron",
    "",
]

_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7), (0, 59))
_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
_WEEKDAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"]


def _random_expressions(rnd: random.Random, count: int) -> list[str]:
    def value(field: int) -> str:
        low, high = _RANGES[field]
        number = rnd.randint(0 if field in (2, 3) and rnd.random() < 0.1 else low, high)
        if field == 3 and number >= 1 and rnd.random() < 0.2:
            return _MONTHS[number - 1]
        if field == 4 and number <= 6 and rnd.random() < 0.2:
            return _WEEKDAYS[number]
        return ("0" if rnd.random() < 0.05 else "") + str(number)

    def item(field: int) -> str:
        kind, step = rnd.random(), rnd.choice([1, 2, 3, 4, 5, 7, 10, 15, 20, 25])
        if kind < 0.2:
            return value(field)
        if kind < 0.4:
            return f"{value(field)}-{value(field)}"
        if kind < 0.6:
            return f"{value(field)}-{value(field)}/{step}"
        if kind < 0.7:
            return f"*/{step}"
        if kind < 0.8:
            same = value(field)
            return f"{same}-{same}" + (f"/{step}" if rnd.random() < 0.5 else "")
        if kind < 0.9:
            return f"{_RANGES[field][1]}/{step}"
        return f"{value(field)}/{step}"

    def field_text(field: int, star: float) -> str:
        if rnd.random() < star:
            return rnd.choice(["*", "*", "?"]) if field in (2, 4) else "*"
        return ",".join(item(field) for _ in range(rnd.randint(1, 3)))

    found: list[str] = []
    while len(found) < count:
        parts = [field_text(0, 0.2), field_text(1, 0.3), field_text(2, 0.5), field_text(3, 0.7), field_text(4, 0.5)]
        kind = rnd.random()
        if kind < 0.3:
            parts.append(field_text(5, 0.4))
        elif kind < 0.35:
            parts += [field_text(5, 0.5), "*"]
        expression = " ".join(parts)
        if expression not in found and croniter.is_valid(expression):
            found.append(expression)
    return found


def _fire_times(expression: str) -> list[str] | None:
    try:
        iterator = croniter(expression, START)
        return [iterator.get_next(datetime).isoformat() for _ in range(RUNS)]
    except Exception:  # noqa: BLE001 - recorded as "croniter 6.2 rejected it"
        return None


def main() -> None:
    version = getattr(croniter_module, "__version__", None)
    if version is None:
        from importlib.metadata import version as dist_version

        version = dist_version("croniter")
    if not version.startswith("6.2."):
        sys.exit(f"croniter 6.2.x required, found {version}")
    expressions = CURATED + _random_expressions(random.Random(1567), RANDOM_EXPRESSIONS)
    golden = {
        "croniter": version,
        "start": START.isoformat(),
        "cases": [{"expression": expression, "fires": _fire_times(expression)} for expression in expressions],
    }
    json.dump(golden, sys.stdout, indent=1)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
