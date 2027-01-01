"""Check an HTTP_API profile as OBS imports it, and against its test data (#1627).

    python -m obs.adapters.http_api.check profile.json [--fixtures fixtures.json]

The CI of the community profile repository runs this, so a profile is checked
by the same code that later imports it, not by a copy of the schema. The exit
code is 1 when anything fails.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from obs.adapters.http_api.fixtures import MAX_FIXTURES_BYTES, check_fixtures
from obs.adapters.http_api.profile import MAX_PROFILE_BYTES, ProfileError, parse_profile


def _read(path: Path, limit: int) -> object:
    data = path.read_bytes()
    if len(data) > limit:
        raise ValueError(f"{path} exceeds {limit} bytes")
    return json.loads(data)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m obs.adapters.http_api.check", description="Check an HTTP_API profile.")
    parser.add_argument("profile", type=Path)
    parser.add_argument("--fixtures", type=Path, help="recorded answers: every object must find its value in them")
    args = parser.parse_args(argv)

    try:
        profile = parse_profile(_read(args.profile, MAX_PROFILE_BYTES))
    except (OSError, ValueError, ProfileError, ValidationError) as exc:  # json and pydantic errors are ValueErrors
        print(f"FAIL {args.profile}: {exc}")
        return 1
    print(f"OK   {args.profile}: {profile.name} {profile.version}")
    if args.fixtures is None:
        return 0
    try:
        raw = _read(args.fixtures, MAX_FIXTURES_BYTES)
    except (OSError, ValueError) as exc:
        print(f"FAIL {args.fixtures}: {exc}")
        return 1
    checked, problems = check_fixtures(profile, raw)
    for line in checked:
        print(f"OK   {line}")
    for line in problems:
        print(f"FAIL {line}")
    return 1 if problems else 0


if __name__ == "__main__":  # pragma: no cover - the entry point of `python -m`
    sys.exit(main())
