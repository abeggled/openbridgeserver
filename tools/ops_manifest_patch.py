#!/usr/bin/env python3
"""Merge a JSON patch into an openbridgeserver-ops channel manifest file.

Used by .github/actions/update-ops-manifest to write the Docker digest and the
LXC bundle info into the same channels/<channel>.json file without either
workflow clobbering the other's block. One channel per kind of build (#1639):

    canary  <- nightly-YYYYMMDD        (nightly-docker.yml, nightly-lxc.yml)
    staging <- YYYY.M.P-RC<n>          (release.yml, lxc-template.yml)
    stable  <- YYYY.M.P                (release.yml, lxc-template.yml)

Every patched block gets the version stamped into it, so a reader can tell
whether the docker and lxc blocks belong to the same build. A version older
than the one the channel already holds (e.g. a patch release of an older
line after a newer stable release) is not written; the channel keeps the
newer build. Rollbacks go through rollback.yml in the ops repository.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

NIGHTLY_RE = re.compile(r"^nightly-(\d{8})$")
RELEASE_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-RC(\d*))?$")

CHANNEL_KIND = {"canary": "nightly", "staging": "rc", "stable": "release"}
BLOCKS = ("docker", "lxc")


class ManifestError(ValueError):
    """The patch does not fit the channel; nothing is written."""


class OlderVersion(ValueError):
    """The channel already holds a newer build; nothing is written."""


def kind_of(version: str) -> str | None:
    """nightly, rc or release; None for anything else."""
    if NIGHTLY_RE.match(version):
        return "nightly"
    match = RELEASE_RE.match(version)
    if match:
        return "rc" if match.group(4) is not None else "release"
    return None


def order_key(version: str) -> tuple:
    """Sort key within one kind: a release sorts after its RCs."""
    nightly = NIGHTLY_RE.match(version)
    if nightly:
        return (int(nightly.group(1)),)
    year, month, patch, rc = RELEASE_RE.match(version).groups()
    return (int(year), int(month), int(patch), math.inf if rc is None else int(rc or 0))


def _block_versions(manifest: dict | None) -> list[str]:
    if not manifest:
        return []
    versions = [manifest.get("version")] + [(manifest.get(block) or {}).get("version") for block in BLOCKS]
    return [version for version in versions if isinstance(version, str)]


def apply_patch(existing: dict | None, patch: dict, *, channel: str, version: str, actor: str, now: str) -> dict:
    expected = CHANNEL_KIND.get(channel)
    if expected is None:
        raise ManifestError(f"unknown channel {channel!r}, expected one of {', '.join(CHANNEL_KIND)}")
    if kind_of(version) != expected:
        raise ManifestError(f"{version!r} is no {expected} build and does not belong into the {channel} channel")
    if not patch or set(patch) - set(BLOCKS) or not all(isinstance(value, dict) for value in patch.values()):
        raise ManifestError(f"the patch must hold only the blocks {' and '.join(BLOCKS)}, each as an object")
    # Only builds of the same kind compare: the first nightly replaces an RC
    # that canary held before #1639.
    newer = [old for old in _block_versions(existing) if kind_of(old) == expected and order_key(old) > order_key(version)]
    if newer:
        raise OlderVersion(f"the {channel} channel already holds {max(newer, key=order_key)}, newer than {version}")

    result = dict(existing) if existing else {}
    for key, value in patch.items():
        result[key] = {**value, "version": version}
    result["channel"] = channel
    result["version"] = version
    result["promoted_at"] = now
    result["promoted_by"] = actor
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--file", required=True, help="Path to channels/<channel>.json to update (created if missing)")
    parser.add_argument("--patch-json", required=True, help="JSON object with a docker and/or lxc block, e.g. '{\"docker\": {...}}'")
    parser.add_argument("--channel", required=True, choices=sorted(CHANNEL_KIND))
    parser.add_argument("--version", required=True)
    parser.add_argument("--actor", required=True)
    args = parser.parse_args(argv)

    try:
        patch = json.loads(args.patch_json)
    except json.JSONDecodeError as exc:
        print(f"Error: --patch-json is not valid JSON: {exc}", file=sys.stderr)
        return 1
    if not isinstance(patch, dict):
        print("Error: --patch-json must be a JSON object", file=sys.stderr)
        return 1

    path = Path(args.file)
    existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    try:
        result = apply_patch(existing, patch, channel=args.channel, version=args.version, actor=args.actor, now=now)
    except OlderVersion as exc:
        # Not an error of the release: a patch of an older line is published,
        # only the channel stays on the newer build.
        print(f"::warning::{path} left unchanged: {exc}")
        return 0
    except ManifestError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")

    print(f"Wrote {path}: version={result['version']}, channel={result['channel']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
