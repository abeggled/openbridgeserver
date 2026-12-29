import io
import json
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path


def _workflow_text() -> str:
    root = Path(__file__).resolve().parents[2]
    return (root / ".github" / "workflows" / "lxc-template.yml").read_text(encoding="utf-8")


def _release_workflow_text() -> str:
    root = Path(__file__).resolve().parents[2]
    return (root / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")


def _ops_manifest_action_text() -> str:
    root = Path(__file__).resolve().parents[2]
    return (root / ".github" / "actions" / "update-ops-manifest" / "action.yml").read_text(encoding="utf-8")


def _nightly_docker_text() -> str:
    root = Path(__file__).resolve().parents[2]
    return (root / ".github" / "workflows" / "nightly-docker.yml").read_text(encoding="utf-8")


def _nightly_lxc_text() -> str:
    root = Path(__file__).resolve().parents[2]
    return (root / ".github" / "workflows" / "nightly-lxc.yml").read_text(encoding="utf-8")


def _obs_update_text() -> str:
    root = Path(__file__).resolve().parents[2]
    return (root / "scripts" / "obs-update").read_text(encoding="utf-8")


def _extract_checksum_injection_script(workflow: str) -> str:
    """Extract the Python HEREDOC used for checksum injection."""
    m = re.search(r"python3 <<'PYEOF'[^\n]*\n(.*?)\n[ \t]*PYEOF", workflow, re.DOTALL)
    assert m, "Could not find PYEOF block"
    return textwrap.dedent(m.group(1))


def _extract_channel_info_script(obs_update: str) -> str:
    """Extract the channel-manifest-parsing Python snippet embedded in `python3 -c "..."`."""
    m = re.search(r'CHANNEL_INFO=\$\(echo "\$MANIFEST" \| python3 -c "\n(.*?)\n"\)', obs_update, re.DOTALL)
    assert m, "Could not find CHANNEL_INFO python block"
    return textwrap.dedent(m.group(1))


def _extract_asset_info_script(obs_update: str, target: str) -> str:
    """Extract the asset-selection Python snippet embedded in `python3 -c "..."`."""
    m = re.search(r'ASSET_INFO=\$\(echo "\$ALL_RELEASES" \| python3 -c "\n(.*?)\n"\)', obs_update, re.DOTALL)
    assert m, "Could not find ASSET_INFO python block"
    return m.group(1).replace("'${TARGET}'", repr(target))


def test_updater_uses_release_bundle_filename_for_download_and_extract():
    obs_update = _obs_update_text()

    assert 'BUNDLE_FILENAME=$(basename "$BUNDLE_URL")' in obs_update
    assert 'curl -fL "$BUNDLE_URL" -o "$TMP/$BUNDLE_FILENAME"' in obs_update
    assert 'tar -xzf "$TMP/$BUNDLE_FILENAME" -C "$INSTALL_DIR"' in obs_update
    assert '"$TMP/app-bundle.tar.gz"' not in obs_update


def test_updater_verifies_checksum_against_downloaded_filenames():
    obs_update = _obs_update_text()

    # Primary path: SHA-256 embedded in release notes body (stable/RC)
    assert "sha256:" in obs_update
    assert "sha256sum -c -" in obs_update
    # Secondary path: .sha256 sidecar asset (nightly builds)
    assert "sha256url:" in obs_update
    assert "sha256sum -c" in obs_update
    # Fallback path: legacy .sha512 release asset for releases predating the
    # SHA-256 migration (enables rollback/downgrade to older versions)
    assert "sha512url:" in obs_update
    assert "sha512sum -c" in obs_update
    # All paths are dispatched from the same CHECKSUM_LINE variable
    assert "CHECKSUM_LINE" in obs_update


def test_release_lxc_workflow_packages_obs_admin():
    workflow = _workflow_text()
    obs_update = _obs_update_text()

    # Bundle creation and initial rootfs install are in the workflow
    assert "requirements.txt obs-update -C scripts obs-admin" in workflow
    assert 'sudo cp    scripts/obs-admin   "$ROOTFS/opt/obs/"' in workflow
    assert 'sudo cp scripts/obs-admin "$ROOTFS/usr/local/bin/obs-admin"' in workflow
    # Self-update logic lives in scripts/obs-update
    assert 'tar -tzf "$TMP/$BUNDLE_FILENAME" > "$TMP/bundle-files.txt"' in obs_update
    assert "BUNDLE_HAS_OBS_ADMIN=false" in obs_update
    assert "grep -Eq '^(\\./)?obs-admin$'" in obs_update
    assert 'if [[ "$BUNDLE_HAS_OBS_ADMIN" == "true" ]]; then' in obs_update
    # Self-update writes to a temp file and renames atomically (no in-place
    # overwrite of a binary that may still be executing) — see issue #942 P1.
    assert "TMP_ADMIN=$(mktemp /usr/local/bin/obs-admin.XXXXXX)" in obs_update
    assert 'install -m 755 "$INSTALL_DIR/obs-admin" "$TMP_ADMIN"' in obs_update
    assert 'mv -f "$TMP_ADMIN" /usr/local/bin/obs-admin' in obs_update


def test_updater_supports_nightly_flag():
    obs_update = _obs_update_text()

    # Default-off
    assert "SHOW_NIGHTLIES=false" in obs_update
    # Both long and short flag are accepted
    assert "--nightly|-n) SHOW_NIGHTLIES=true" in obs_update
    # Nightly tags use the date-based naming pattern
    assert "nightly-" in obs_update
    assert r"nightly-(\d{4})(\d{2})(\d{2})" in obs_update
    # Menu labels carry no type suffix — the tag name itself (stable "X.Y.Z",
    # RC "X.Y.Z-RCn", nightly "nightly-YYYYMMDD") already makes the type
    # obvious; only the installed version gets a "(current)" marker.
    assert 'MARKER="  (current)"' in obs_update
    assert 'LABELS+=("$TAG${MARKER}")' in obs_update


def test_updater_fails_closed_when_sha256_missing():
    """obs-update must abort (exit 1) when no SHA-256 is found, not warn-and-continue."""
    obs_update = _obs_update_text()
    # The fail-open warning line must be gone
    assert "skipping integrity check" not in obs_update
    # The fail-closed error and exit must be present
    assert "Integrity check is required" in obs_update
    assert "exit 1" in obs_update


def test_asset_info_script_does_not_crash_when_bundle_asset_missing():
    """A release with no app-bundle asset (e.g. still uploading) must degrade to
    empty output, not crash with an unhandled TypeError on bundle['name']."""
    obs_update = _obs_update_text()
    script = _extract_asset_info_script(obs_update, "1.2.3")

    releases = [
        {
            "tag_name": "1.2.3",
            "assets": [{"name": "openbridgeserver-lxc_1.2.3_amd64.tar.zst", "browser_download_url": "https://example/x"}],
            "body": "Release notes without an embedded sha256 block",
        }
    ]

    old_stdin, old_stdout = sys.stdin, sys.stdout
    sys.stdin = io.StringIO(json.dumps(releases))
    buf = io.StringIO()
    sys.stdout = buf
    try:
        exec(script, {})  # noqa: S102
    finally:
        sys.stdin, sys.stdout = old_stdin, old_stdout

    lines = buf.getvalue().splitlines()
    assert lines == ["", ""], "missing bundle asset must yield empty BUNDLE_URL/CHECKSUM_LINE, not a crash"


def test_checksum_injection_is_idempotent(tmp_path):
    """Running the checksum injection step twice must not produce duplicate sections."""
    workflow = _workflow_text()
    script = _extract_checksum_injection_script(workflow)

    marker = "<!-- LXC_INSERT -->"
    fake_hash = "a" * 64
    fake_name = "openbridgeserver-app-bundle_1.0.0.tar.gz"

    sha_file = tmp_path / f"{fake_name}.sha256"
    sha_file.write_text(f"{fake_hash}  {fake_name}\n")

    release_body_path = tmp_path / "release_body.txt"
    release_body_path.write_text(f"# Release\n\n{marker}\n")

    def run_script(input_body: str) -> str:
        release_body_path.write_text(input_body)
        ns: dict = {}
        patched = script.replace(
            "glob.glob('artifacts/**/*.sha256', recursive=True)",
            f"glob.glob('{tmp_path}/**/*.sha256', recursive=True)",
        ).replace(
            "'/tmp/release_body.txt'",
            f"'{release_body_path}'",
        )
        buf = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = buf
        try:
            exec(patched, ns)  # noqa: S102
        finally:
            sys.stdout = old_stdout
        return buf.getvalue()

    first_run = run_script(f"# Release\n\n{marker}\n")
    assert first_run.count("### Checksums") == 1
    assert first_run.count("**App Bundle**") == 1
    assert re.search(r"App Bundle.*?```\s*" + fake_hash, first_run, re.DOTALL)
    assert first_run.count(fake_hash) == 1

    second_run = run_script(first_run)
    assert second_run.count("### Checksums") == 1, "Duplicate checksum section on second run"
    assert second_run.count(fake_hash) == 1


RELEASE_CHANNEL = "channel: ${{ contains(github.ref_name, '-RC') && 'staging' || 'stable' }}"


def test_release_workflow_writes_docker_digest_to_the_channel_of_the_tag():
    workflow = _release_workflow_text()

    # docker/build-push-action needs an id for steps.build.outputs.digest to exist
    assert "id: build\n        uses: docker/build-push-action@v7" in workflow
    assert "uses: ./.github/actions/update-ops-manifest" in workflow
    # #1639: an RC tag writes staging, a release tag stable; canary is the nightlies' channel.
    assert RELEASE_CHANNEL in workflow
    assert "channel: canary" not in workflow
    assert "ssh-key: ${{ secrets.OPS_REPO_DEPLOY_KEY }}" in workflow
    assert '"digest": "${{ steps.build.outputs.digest }}"' in workflow
    assert '"image": "ghcr.io/${{ github.repository }}"' in workflow


def test_release_workflow_skips_manifest_update_without_secret():
    workflow = _release_workflow_text()

    # secrets context is not allowed in `if:` — guard must go through a job-level env var
    assert "HAS_OPS_DEPLOY_KEY: ${{ secrets.OPS_REPO_DEPLOY_KEY != '' }}" in workflow
    assert "if: ${{ env.HAS_OPS_DEPLOY_KEY == 'true' }}" in workflow


def test_lxc_workflow_skips_manifest_update_without_deploy_key():
    workflow = _workflow_text()

    assert "HAS_OPS_DEPLOY_KEY: ${{ secrets.OPS_REPO_DEPLOY_KEY != '' }}" in workflow
    assert "if: ${{ env.HAS_OPS_DEPLOY_KEY == 'true' }}" in workflow
    assert "ssh-key: ${{ secrets.OPS_REPO_DEPLOY_KEY }}" in workflow


def test_no_workflow_still_uses_the_personal_ops_token():
    # The ops repo is written via a deploy key owned by that repo (#1337); a
    # personal access token broke the release after the move to the org.
    for text in (_workflow_text(), _release_workflow_text(), _ops_manifest_action_text()):
        assert "OPS_REPO_TOKEN" not in text
        assert "HAS_OPS_TOKEN" not in text


def test_ops_manifest_action_checks_out_via_deploy_key():
    action = _ops_manifest_action_text()

    assert "repository: open-bridge-project/openbridgeserver-ops" in action
    assert "ssh-key: ${{ inputs.ssh-key }}" in action
    assert "ref: main" in action
    assert "token:" not in action
    # The push must reuse the key that checkout configured.
    assert "persist-credentials: false" not in action
    assert "git push origin HEAD:main" in action


def test_lxc_workflow_writes_bundle_info_to_the_channel_of_the_tag():
    workflow = _workflow_text()

    assert RELEASE_CHANNEL in workflow
    assert "channel: canary" not in workflow

    assert "OPS_REPO: open-bridge-project/openbridgeserver-ops" in workflow
    assert 'BUNDLE_FILE="openbridgeserver-app-bundle_${VERSION}.tar.gz"' in workflow
    assert "uses: ./.github/actions/update-ops-manifest" in workflow
    assert '"lxc": {"version": "${{ steps.bundle-info.outputs.version }}"' in workflow
    # This job downloads artifacts but previously never checked out the repo —
    # the composite action reference (./.github/actions/...) requires it to exist locally.
    assert "uses: actions/checkout@v7" in workflow


def test_lxc_workflow_substitutes_ops_repo_placeholder_in_obs_update():
    workflow = _workflow_text()
    obs_update = _obs_update_text()

    assert "s|__OPS_REPO__|${{ env.OPS_REPO }}|g" in workflow
    assert 'OPS_REPO="__OPS_REPO__"' in obs_update


def test_updater_supports_channel_flag():
    obs_update = _obs_update_text()

    assert 'CHANNEL=""' in obs_update
    assert '--channel=*) CHANNEL="${arg#--channel=}" ;;' in obs_update
    assert "raw.githubusercontent.com/${OPS_REPO}/main/channels/${CHANNEL}.json" in obs_update
    # Channel mode reuses the existing sha256 verification path (CHECKSUM_LINE
    # dispatch already handles the "sha256:<hex>" prefix for the interactive flow).
    assert 'CHECKSUM_LINE="sha256:${CHANNEL_SHA256}"' in obs_update


def test_updater_errors_clearly_when_channel_has_no_published_version():
    obs_update = _obs_update_text()

    assert "Error: channel '$CHANNEL' has no published version yet." in obs_update
    assert 'if [[ -z "$TARGET" ]]; then' in obs_update


def _run_channel_info_script(obs_update: str, manifest: dict) -> list[str]:
    script = _extract_channel_info_script(obs_update)
    old_stdin, old_stdout = sys.stdin, sys.stdout
    sys.stdin = io.StringIO(json.dumps(manifest))
    buf = io.StringIO()
    sys.stdout = buf
    try:
        exec(script, {})  # noqa: S102
    finally:
        sys.stdin, sys.stdout = old_stdin, old_stdout
    return buf.getvalue().splitlines()


def test_channel_info_script_extracts_lxc_fields_from_full_manifest():
    obs_update = _obs_update_text()
    manifest = {
        "channel": "stable",
        "version": "2026.7.0",
        "docker": {"image": "ghcr.io/open-bridge-project/openbridgeserver", "digest": "sha256:abc"},
        "lxc": {
            "version": "2026.7.0",
            "asset_url": "https://example.invalid/openbridgeserver-app-bundle_2026.7.0.tar.gz",
            "sha256": "d" * 64,
        },
        "promoted_at": "2026-07-15T10:00:00Z",
        "promoted_by": "starwarsfan",
    }

    lines = _run_channel_info_script(obs_update, manifest)

    assert lines == [
        "2026.7.0",
        "https://example.invalid/openbridgeserver-app-bundle_2026.7.0.tar.gz",
        "d" * 64,
        "2026.7.0",
    ]


def test_channel_info_script_yields_empty_lines_when_lxc_not_yet_published():
    obs_update = _obs_update_text()
    manifest = {"channel": "canary", "version": None, "docker": None, "lxc": None, "promoted_at": None, "promoted_by": None}

    lines = _run_channel_info_script(obs_update, manifest)

    assert lines == ["", "", "", ""]


# ── update channels, one per kind of build (#1639) ───────────────────────


def test_nightly_docker_writes_its_digest_to_canary():
    workflow = _nightly_docker_text()

    assert "id: build\n        uses: docker/build-push-action@v7" in workflow
    assert "HAS_OPS_DEPLOY_KEY: ${{ secrets.OPS_REPO_DEPLOY_KEY != '' }}" in workflow
    assert "if: ${{ env.HAS_OPS_DEPLOY_KEY == 'true' }}" in workflow
    assert "channel: canary" in workflow
    # The day's tag, the same version nightly-lxc.yml publishes the bundle under.
    assert "version: nightly-${{ steps.nightly.outputs.date }}" in workflow
    assert '"digest": "${{ steps.build.outputs.digest }}"' in workflow
    assert "ssh-key: ${{ secrets.OPS_REPO_DEPLOY_KEY }}" in workflow


def test_nightly_lxc_writes_the_published_bundle_to_canary():
    workflow = _nightly_lxc_text()

    # The composite action and tools/ops_manifest_patch.py need the checkout.
    assert "uses: actions/checkout@v7" in workflow
    assert "channel: canary" in workflow
    assert 'VERSION="nightly-${NIGHTLY_DATE}"' in workflow
    assert 'BUNDLE_FILE="openbridgeserver-app-bundle_${VERSION}.tar.gz"' in workflow
    assert "releases/download/${VERSION}/${BUNDLE_FILE}" in workflow
    assert "if: ${{ success() && env.HAS_OPS_DEPLOY_KEY == 'true' }}" in workflow
    # Written after the release exists, so the asset URL resolves.
    assert workflow.index("name: Publish nightly release") < workflow.index("name: Update canary channel manifest (lxc)")


def test_channel_info_script_hands_over_the_manifest_version():
    manifest = {"version": "nightly-20261228", "lxc": {"version": "nightly-20261227", "asset_url": "u", "sha256": "s"}}

    assert _run_channel_info_script(_obs_update_text(), manifest) == ["nightly-20261227", "u", "s", "nightly-20261228"]


def _run_obs_update(tmp_path, *args, manifest=None):
    """Run obs-update up to the version check against a fake curl; nothing gets installed."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    curl = bindir / "curl"
    if manifest is None:
        curl.write_text("#!/bin/sh\nexit 22\n")
    else:
        (tmp_path / "manifest.json").write_text(json.dumps(manifest))
        curl.write_text(f"#!/bin/sh\ncat {tmp_path / 'manifest.json'}\n")
    curl.chmod(0o755)
    script = tmp_path / "obs-update"
    # The version check comes before anything touches /opt/obs: a missing
    # version file reads as "unknown".
    script.write_text(_obs_update_text().replace('INSTALL_DIR="/opt/obs"', f'INSTALL_DIR="{tmp_path / "obs"}"'))
    (tmp_path / "obs").mkdir(exist_ok=True)
    (tmp_path / "obs" / "version").write_text("nightly-20261228\n")
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"}
    return subprocess.run(["bash", str(script), *args], capture_output=True, text=True, env=env, check=False)


def test_updater_help_and_unknown_options(tmp_path):
    shown = _run_obs_update(tmp_path, "--help")
    assert shown.returncode == 0
    assert "--channel=<name>" in shown.stdout and "canary   the latest nightly build" in shown.stdout

    unknown = _run_obs_update(tmp_path, "--chanel=stable")
    assert unknown.returncode == 1
    assert "unknown option '--chanel=stable'" in unknown.stderr


def test_updater_refuses_an_unknown_channel_and_an_unreachable_manifest(tmp_path):
    unknown = _run_obs_update(tmp_path, "--channel=beta")
    assert unknown.returncode == 1 and "unknown channel 'beta'" in unknown.stderr

    unreachable = _run_obs_update(tmp_path, "--channel=stable")
    assert unreachable.returncode == 1 and "could not fetch the manifest of channel 'stable'" in unreachable.stderr


def test_updater_refuses_a_half_written_channel(tmp_path):
    """#1639: the docker block already names tonight's nightly, the LXC bundle is still last night's."""
    manifest = {"version": "nightly-20261229", "lxc": {"version": "nightly-20261228", "asset_url": "u", "sha256": "s"}}

    result = _run_obs_update(tmp_path, "--channel=canary", "--nightly", manifest=manifest)

    assert result.returncode == 1
    assert "Note: --nightly has no effect together with --channel." in result.stdout
    assert "channel 'canary' is being updated (manifest names nightly-20261229, the LXC bundle is nightly-20261228)" in result.stderr


def test_updater_accepts_a_consistent_channel(tmp_path):
    # The installed version equals the channel's, so it stops before downloading.
    manifest = {"version": "nightly-20261228", "lxc": {"version": "nightly-20261228", "asset_url": "u", "sha256": "s"}}

    result = _run_obs_update(tmp_path, "--channel=canary", manifest=manifest)

    assert result.returncode == 0, result.stderr
    assert "nightly-20261228 is already installed." in result.stdout


def test_updater_without_a_published_version_in_the_channel(tmp_path):
    result = _run_obs_update(tmp_path, "--channel=stable", manifest={"version": None, "lxc": None})

    assert result.returncode == 1
    assert "channel 'stable' has no published version yet" in result.stderr


def _run_version_list_script(releases: list[dict], *, show_nightlies: bool) -> list[str]:
    """Run the VERSION_LIST Python snippet as bash would hand it to python3."""
    m = re.search(
        r'VERSION_LIST=\$\(echo "\$ALL_RELEASES" \| SHOW_NIGHTLIES="\$SHOW_NIGHTLIES" python3 -c "\n(.*?)\n"\)', _obs_update_text(), re.DOTALL
    )
    assert m, "Could not find VERSION_LIST python block"
    # Inside bash double quotes `\$` reaches python3 as a plain `$`.
    script = m.group(1).replace("\\$", "$")

    old_stdin, old_stdout = sys.stdin, sys.stdout
    old_env = os.environ.get("SHOW_NIGHTLIES")
    os.environ["SHOW_NIGHTLIES"] = "true" if show_nightlies else "false"
    sys.stdin = io.StringIO(json.dumps(releases))
    buf = io.StringIO()
    sys.stdout = buf
    try:
        exec(script, {})  # noqa: S102
    finally:
        sys.stdin, sys.stdout = old_stdin, old_stdout
        if old_env is None:
            del os.environ["SHOW_NIGHTLIES"]
        else:
            os.environ["SHOW_NIGHTLIES"] = old_env
    return buf.getvalue().splitlines()


def _release(tag: str, published_at: str | None, *, prerelease: bool = False) -> dict:
    return {"tag_name": tag, "draft": False, "prerelease": prerelease, "published_at": published_at}


def test_version_list_orders_release_above_same_month_nightlies():
    """#1323: 2026.10.0 published after nightly-20261008 must be listed first,
    not below every nightly of October (patch 0 vs day of month 8)."""
    releases = [
        _release("nightly-20261008", "2026-10-08T09:10:57Z", prerelease=True),
        _release("2026.10.0", "2026-10-08T19:40:34Z"),
        _release("nightly-20261007", "2026-10-07T08:53:09Z", prerelease=True),
        _release("nightly-20261001", "2026-10-01T09:06:15Z", prerelease=True),
        _release("nightly-20260930", "2026-09-30T08:43:49Z", prerelease=True),
        _release("2026.9.1", "2026-09-08T20:22:13Z"),
        _release("2026.9.0", "2026-09-07T19:57:15Z"),
    ]

    lines = _run_version_list_script(releases, show_nightlies=True)

    assert lines == [
        "stable 2026.10.0",
        "nightly nightly-20261008",
        "nightly nightly-20261007",
        "nightly nightly-20261001",
        "nightly nightly-20260930",
        "stable 2026.9.1",
    ]


def test_version_list_without_nightlies_keeps_two_stables_newest_first():
    releases = [
        _release("nightly-20261008", "2026-10-08T09:10:57Z", prerelease=True),
        _release("2026.9.1", "2026-09-08T20:22:13Z"),
        _release("2026.10.0", "2026-10-08T19:40:34Z"),
        _release("2026.10.1-RC1", "2026-10-09T10:00:00Z", prerelease=True),
        _release("2026.9.0", "2026-09-07T19:57:15Z"),
    ]

    lines = _run_version_list_script(releases, show_nightlies=False)

    assert lines == ["rc 2026.10.1-RC1", "stable 2026.10.0", "stable 2026.9.1"]


def test_version_list_puts_release_without_published_at_last():
    releases = [
        _release("2026.9.1", None),
        _release("2026.10.0", "2026-10-08T19:40:34Z"),
    ]

    lines = _run_version_list_script(releases, show_nightlies=False)

    assert lines == ["stable 2026.10.0", "stable 2026.9.1"]


def test_updater_follows_redirects_of_transferred_repos():
    """A transferred repo answers the API with 301 + JSON body; -f alone lets it through (#1322)."""
    obs_update = _obs_update_text()

    assert 'ALL_RELEASES=$(curl -sfL "https://api.github.com/repos/${REPO}/releases")' in obs_update
    assert 'MANIFEST=$(curl -sfL "https://raw.githubusercontent.com/' in obs_update
    assert not re.search(r"curl -sf ", obs_update)


def _run_version_recovery(tmp_path: Path, version: str | None, stamp: str | None) -> tuple[str, str | None]:
    """Run the startup block of obs-update (up to the migration recovery) against a fake install dir."""
    obs_update = _obs_update_text()
    m = re.search(r"^CURRENT=\$\(cat .*?^fi\n", obs_update, re.DOTALL | re.MULTILINE)
    assert m, "Could not find CURRENT / migration recovery block"
    install_dir = tmp_path / "opt-obs"
    (install_dir / "obs").mkdir(parents=True)
    if version is not None:
        (install_dir / "version").write_text(version + "\n")
    if stamp is not None:
        (install_dir / "obs" / "version").write_text(stamp + "\n")
    script = f'set -euo pipefail\nINSTALL_DIR="{install_dir}"\n{m.group(0)}printf "%s" "$CURRENT"\n'
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
    version_file = install_dir / "version"
    return result.stdout, version_file.read_text().strip() if version_file.exists() else None


def test_version_recovery_restores_real_version_after_migration_patch(tmp_path):
    current, written = _run_version_recovery(tmp_path, "2026.99.0", "2026.10.0")

    assert current == "2026.10.0"
    assert written == "2026.10.0"


def test_version_recovery_leaves_regular_version_untouched(tmp_path):
    current, written = _run_version_recovery(tmp_path, "2026.11.0", "2026.10.0")

    assert current == "2026.11.0"
    assert written == "2026.11.0"


def test_version_recovery_keeps_patch_tag_without_version_stamp(tmp_path):
    current, written = _run_version_recovery(tmp_path, "2026.99.0", None)

    assert current == "2026.99.0"
    assert written == "2026.99.0"


# ---------------------------------------------------------------------------
# Version stamp of nightly LXC builds (#1370)
# ---------------------------------------------------------------------------


def _stamp_step_script() -> str:
    import yaml

    steps = yaml.safe_load(_workflow_text())["jobs"]["build"]["steps"]
    (step,) = [s for s in steps if s.get("name") == "Stamp version file"]
    assert step["env"] == {"NIGHTLY_DATE": "${{ inputs.nightly_date }}"}
    return step["run"].replace("${{ steps.meta.outputs.version }}", "manual-run")


def _throwaway_repo_env(**extra: str) -> dict[str, str]:
    """Without GIT_* a hook's GIT_DIR cannot point git at the developer's repo (#1427)."""
    return {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, **extra}


def _run_stamp(tmp_path: Path, nightly_date: str) -> tuple[int, str]:
    (tmp_path / "obs").mkdir()
    (tmp_path / "RELEASENOTES.md").write_text("# Release Notes\n\n## 2026.11.0\n", encoding="utf-8")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    env = _throwaway_repo_env(NIGHTLY_DATE=nightly_date)
    subprocess.run([*git, "init", "-q"], cwd=tmp_path, env=env, check=True)
    subprocess.run([*git, "add", "."], cwd=tmp_path, env=env, check=True)
    subprocess.run([*git, "commit", "-q", "-m", "x"], cwd=tmp_path, env=env, check=True)
    result = subprocess.run(["bash", "-e", "-c", _stamp_step_script()], cwd=tmp_path, env=env, capture_output=True, text=True, check=False)
    version = tmp_path / "obs" / "version"
    return result.returncode, version.read_text(encoding="utf-8").strip() if version.exists() else ""


def test_nightly_build_is_stamped_with_the_date_of_its_release_tag(tmp_path):
    code, version = _run_stamp(tmp_path, "20261019")
    assert code == 0
    assert re.fullmatch(r"nightly-20261019-[0-9a-f]{7}", version)


def test_a_manual_build_without_nightly_date_is_no_nightly(tmp_path):
    code, version = _run_stamp(tmp_path, "")
    assert (code, version) == (0, "2026.11.0")


def _run_meta(tmp_path: Path, nightly_date: str, *, ref: str = "refs/heads/main", tag: str | None = None) -> tuple[int, dict[str, str]]:
    """Run the "Set template metadata" step in a throwaway repo; returns its exit code and outputs."""
    import yaml

    steps = yaml.safe_load(_workflow_text())["jobs"]["build"]["steps"]
    (step,) = [s for s in steps if s.get("name") == "Set template metadata"]
    assert step["env"]["NIGHTLY_DATE"] == "${{ inputs.nightly_date }}"
    script = step["run"].replace("${{ env.TEMPLATE_NAME }}", "openbridgeserver").replace("${{ matrix.arch }}", "amd64")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    output = tmp_path / "github_output"
    env = _throwaway_repo_env(
        NIGHTLY_DATE=nightly_date,
        GITHUB_REF_SAFE=ref,
        GITHUB_REF_NAME_SAFE=ref.rsplit("/", 1)[-1],
        GITHUB_OUTPUT=str(output),
    )
    subprocess.run([*git, "init", "-q"], cwd=tmp_path, env=env, check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], cwd=tmp_path, env=env, check=True)
    if tag:
        subprocess.run([*git, "tag", tag], cwd=tmp_path, env=env, check=True)
    result = subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, check=False)
    lines = output.read_text(encoding="utf-8").splitlines() if output.exists() else []
    return result.returncode, dict(line.split("=", 1) for line in lines)


def test_an_invalid_nightly_date_fails_the_build(tmp_path):
    code, outputs = _run_meta(tmp_path, "2026-10-19")
    assert (code, outputs) == (1, {})


def test_a_nightly_on_an_already_tagged_commit_is_named_after_its_own_tag(tmp_path):
    """/opt/obs/version gets this value and wins over obs/version (PR #1371 Codex review)."""
    code, outputs = _run_meta(tmp_path, "20261020", tag="nightly-20261019")
    assert code == 0
    assert outputs["version"] == "nightly-20261020"
    assert outputs["app_bundle_file"] == "openbridgeserver-app-bundle_nightly-20261020.tar.gz"


def test_a_tag_push_and_a_manual_run_keep_their_versions(tmp_path):
    code, outputs = _run_meta(tmp_path, "", ref="refs/tags/2026.11.0")
    assert (code, outputs["version"]) == (0, "2026.11.0")
    manual = tmp_path / "manual"
    manual.mkdir()
    code, outputs = _run_meta(manual, "", tag="2026.10.0")
    assert (code, outputs["version"]) == (0, "2026.10.0")


def test_the_throwaway_repos_never_touch_the_repo_pytest_runs_in(tmp_path, monkeypatch):
    """A pre-push hook in a linked worktree exports GIT_DIR (#1427)."""
    outer = tmp_path / "outer"
    outer.mkdir()
    git = ["git", "-c", "user.name=o", "-c", "user.email=o@example.invalid"]
    clean = _throwaway_repo_env()
    subprocess.run([*git, "init", "-q"], cwd=outer, env=clean, check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "outer"], cwd=outer, env=clean, check=True)
    monkeypatch.setenv("GIT_DIR", str(outer / ".git"))
    for name in ("stamp", "meta"):
        (tmp_path / name).mkdir()
    stamp = _run_stamp(tmp_path / "stamp", "20261019")
    # No nightly date: only then the meta step asks git (`git describe`).
    meta = _run_meta(tmp_path / "meta", "", tag="2026.10.0")

    def read(*args: str, repo: Path = outer) -> str:
        return subprocess.run(["git", *args], cwd=repo, env=clean, capture_output=True, text=True, check=True).stdout

    # The steps must also read the throwaway repo, not the one GIT_DIR names.
    assert stamp == (0, f"nightly-20261019-{read('rev-parse', '--short=7', 'HEAD', repo=tmp_path / 'stamp').strip()}")
    assert (meta[0], meta[1].get("version")) == (0, "2026.10.0")
    log, tags, bare = read("log", "--format=%s"), read("tag"), read("config", "core.bare")
    assert (log, tags, bare) == ("outer\n", "", "false\n")


def test_the_template_root_marker_carries_the_metadata_version():
    assert 'echo "${{ steps.meta.outputs.version }}" | sudo tee "$ROOTFS/opt/obs/version"' in _workflow_text()


def test_nightly_dispatcher_uses_one_date_for_stamp_and_release_tag():
    root = Path(__file__).resolve().parents[2]
    nightly = (root / ".github" / "workflows" / "nightly-lxc.yml").read_text(encoding="utf-8")
    assert '-f nightly_date="$NIGHTLY_DATE"' in nightly
    assert "NIGHTLY_DATE: ${{ steps.dispatch.outputs.nightly_date }}" in nightly
    assert 'TAG="nightly-${NIGHTLY_DATE}"' in nightly
    assert "date -u +%Y%m%d)" not in nightly.split("Publish nightly release", 1)[1]
