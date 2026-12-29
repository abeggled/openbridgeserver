from __future__ import annotations

import json
import math

import pytest

from tools.ops_manifest_patch import ManifestError, OlderVersion, apply_patch, kind_of, main, order_key

IMAGE = "ghcr.io/open-bridge-project/openbridgeserver"
DOCKER = {"docker": {"image": IMAGE, "digest": "sha256:abc"}}
LXC = {"lxc": {"asset_url": "https://example.invalid/bundle.tar.gz", "sha256": "def"}}


def patch(existing, block, channel, version, now="2026-07-24T10:00:00Z"):
    return apply_patch(existing, block, channel=channel, version=version, actor="release-ci", now=now)


def test_apply_patch_merges_docker_block_into_empty_manifest():
    result = patch(None, DOCKER, "stable", "2026.8.0")

    assert result == {
        "docker": {"image": IMAGE, "digest": "sha256:abc", "version": "2026.8.0"},
        "channel": "stable",
        "version": "2026.8.0",
        "promoted_at": "2026-07-24T10:00:00Z",
        "promoted_by": "release-ci",
    }


def test_apply_patch_preserves_docker_block_when_patching_lxc():
    existing = patch({"channel": "stable", "version": None, "docker": None, "lxc": None}, DOCKER, "stable", "2026.8.0")

    result = patch(existing, LXC, "stable", "2026.8.0", now="2026-07-24T10:05:00Z")

    assert result["docker"] == existing["docker"]
    assert result["lxc"] == {"asset_url": "https://example.invalid/bundle.tar.gz", "sha256": "def", "version": "2026.8.0"}
    assert result["promoted_at"] == "2026-07-24T10:05:00Z"


def test_every_patched_block_carries_the_version_it_was_built_as():
    """#1639: a stale version in the patch is overwritten, so the blocks can be compared."""
    result = patch(None, {"lxc": {**LXC["lxc"], "version": "2026.7.0"}}, "stable", "2026.8.0")

    assert result["lxc"]["version"] == "2026.8.0"


def test_apply_patch_does_not_mutate_existing_dict_or_patch():
    existing = {"channel": "canary", "version": None, "docker": None, "lxc": None, "promoted_at": None, "promoted_by": None}
    block = {"docker": {"image": "x", "digest": "sha256:y"}}

    patch(existing, block, "canary", "nightly-20261228")

    assert existing["docker"] is None
    assert block == {"docker": {"image": "x", "digest": "sha256:y"}}


@pytest.mark.parametrize(
    ("channel", "version"),
    [("canary", "nightly-20261228"), ("staging", "2027.1.0-RC3"), ("staging", "2027.1.0-RC"), ("stable", "2027.1.0")],
)
def test_each_channel_takes_its_kind_of_build(channel, version):
    assert patch(None, DOCKER, channel, version)["version"] == version


@pytest.mark.parametrize(
    ("channel", "version"),
    [
        ("stable", "2027.1.0-RC3"),  # no RC in stable
        ("stable", "nightly-20261228"),  # no nightly in stable
        ("staging", "nightly-20261228"),  # no nightly in staging
        ("staging", "2027.1.0"),  # staging is the RC channel
        ("canary", "2027.1.0-RC3"),  # canary is the nightly channel
        ("canary", "nightly-2026122"),
        ("stable", "v2027.1.0"),
        ("stable", "dev-version"),
    ],
)
def test_a_build_of_another_kind_is_refused(channel, version):
    with pytest.raises(ManifestError, match="does not belong"):
        patch(None, DOCKER, channel, version)


def test_an_unknown_channel_is_refused():
    with pytest.raises(ManifestError, match="unknown channel"):
        patch(None, DOCKER, "beta", "2027.1.0")


@pytest.mark.parametrize("block", [{}, {"helm": {}}, {"docker": "sha256:abc"}, {"docker": {}, "extra": {}}])
def test_a_patch_with_anything_but_the_two_blocks_is_refused(block):
    with pytest.raises(ManifestError, match="only the blocks"):
        patch(None, block, "stable", "2027.1.0")


def test_a_version_never_goes_back():
    current = patch(patch(None, DOCKER, "stable", "2027.1.0"), LXC, "stable", "2027.1.0")

    # A patch release of the older line after the newer release: the channel keeps 2027.1.0.
    with pytest.raises(OlderVersion, match="already holds 2027.1.0"):
        patch(current, DOCKER, "stable", "2026.12.1")
    # The same version again (a re-run) and a newer one are written.
    assert patch(current, DOCKER, "stable", "2027.1.0")["version"] == "2027.1.0"
    assert patch(current, DOCKER, "stable", "2027.1.1")["version"] == "2027.1.1"


def test_a_newer_block_counts_even_when_the_top_level_version_is_older():
    half = {"channel": "staging", "version": "2027.1.0-RC2", "lxc": {"version": "2027.1.0-RC3"}, "docker": None}

    with pytest.raises(OlderVersion, match="RC3"):
        patch(half, DOCKER, "staging", "2027.1.0-RC2")


def test_rc_and_nightly_order():
    with pytest.raises(OlderVersion):
        patch(patch(None, DOCKER, "staging", "2027.1.0-RC10"), DOCKER, "staging", "2027.1.0-RC9")
    with pytest.raises(OlderVersion):
        patch(patch(None, DOCKER, "canary", "nightly-20261228"), DOCKER, "canary", "nightly-20261227")


def test_a_build_of_another_kind_already_in_the_channel_is_replaced():
    """#1639: canary held RCs before; the first nightly replaces them, no comparison across kinds."""
    old_canary = {"channel": "canary", "version": "2027.1.0-RC3", "docker": {"image": IMAGE, "digest": "sha256:old"}, "lxc": None}

    result = patch(old_canary, DOCKER, "canary", "nightly-20261228")

    assert result["version"] == result["docker"]["version"] == "nightly-20261228"


def test_kind_of_and_order_key():
    assert [kind_of(v) for v in ("nightly-20261228", "2027.1.0-RC3", "2027.1.0", "latest")] == ["nightly", "rc", "release", None]
    assert order_key("2027.1.0") == (2027, 1, 0, math.inf)
    assert order_key("2027.1.0-RC") == (2027, 1, 0, 0)
    assert order_key("2027.1.0-RC2") < order_key("2027.1.0") < order_key("2027.1.1-RC1")
    assert order_key("nightly-20261228") == (20261228,)


# ── CLI ──────────────────────────────────────────────────────────────────


def run(target, block, channel, version):
    return main(["--file", str(target), "--patch-json", json.dumps(block), "--channel", channel, "--version", version, "--actor", "release-ci"])


def test_cli_writes_and_merges_across_two_invocations(tmp_path, capsys):
    target = tmp_path / "channels" / "staging.json"

    assert run(target, DOCKER, "staging", "2027.1.0-RC3") == 0
    assert run(target, LXC, "staging", "2027.1.0-RC3") == 0

    written = json.loads(target.read_text(encoding="utf-8"))
    assert written["docker"]["version"] == written["lxc"]["version"] == written["version"] == "2027.1.0-RC3"
    assert "Wrote" in capsys.readouterr().out


def test_cli_leaves_the_file_alone_for_an_older_version_and_succeeds(tmp_path, capsys):
    target = tmp_path / "stable.json"
    assert run(target, DOCKER, "stable", "2027.1.0") == 0
    before = target.read_text(encoding="utf-8")

    assert run(target, DOCKER, "stable", "2026.12.1") == 0

    assert target.read_text(encoding="utf-8") == before
    assert "::warning::" in capsys.readouterr().out


def test_cli_refuses_a_build_of_another_kind(tmp_path, capsys):
    target = tmp_path / "stable.json"

    assert run(target, DOCKER, "stable", "2027.1.0-RC3") == 1

    assert "does not belong" in capsys.readouterr().err
    assert not target.exists()


@pytest.mark.parametrize(("raw", "message"), [("{not json", "not valid JSON"), ("[1]", "must be a JSON object")])
def test_cli_rejects_invalid_patch_json(tmp_path, capsys, raw, message):
    target = tmp_path / "canary.json"

    code = main(["--file", str(target), "--patch-json", raw, "--channel", "canary", "--version", "nightly-20261228", "--actor", "a"])

    assert code == 1
    assert message in capsys.readouterr().err
    assert not target.exists()


def test_cli_offers_only_the_three_channels(tmp_path):
    with pytest.raises(SystemExit):
        main(["--file", str(tmp_path / "x.json"), "--patch-json", "{}", "--channel", "beta", "--version", "1", "--actor", "a"])


def test_the_script_runs_standalone_as_the_action_calls_it(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    script = Path(__file__).resolve().parents[2] / "tools" / "ops_manifest_patch.py"
    target = tmp_path / "canary.json"
    args = ["--file", str(target), "--patch-json", json.dumps(DOCKER), "--channel", "canary", "--version", "nightly-20261228", "--actor", "a"]

    result = subprocess.run([sys.executable, str(script), *args], check=False, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert json.loads(target.read_text(encoding="utf-8"))["docker"]["version"] == "nightly-20261228"
