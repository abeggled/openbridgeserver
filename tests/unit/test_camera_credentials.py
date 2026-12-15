"""Schwärzen und Wiederherstellen der Kamera-Zugangsdaten (#1504)."""

from __future__ import annotations

import pytest

from obs.api.v1.camera_credentials import (
    find_camera_config,
    is_camera_widget,
    iter_camera_configs,
    normalize_camera_auth_type,
    redact_camera_secrets,
    restore_camera_secrets,
)
from obs.api.v1.redaction import REDACTED
from obs.models.visu import PageConfig

URL = "http://192.0.2.10/mjpeg"


def _camera(widget_id: str = "cam-1", **config) -> dict:
    return {"id": widget_id, "type": "Kamera", "config": {"url": URL, **config}}


def _grundriss(*mini_widgets: dict) -> dict:
    return {"id": "plan", "type": "Grundriss", "config": {"miniWidgets": list(mini_widgets)}}


def _mini_camera(mini_id: str = "mini-1", **config) -> dict:
    return {"id": mini_id, "widgetType": "Kamera", "config": {"url": URL, **config}}


def _page(*widgets: dict) -> PageConfig:
    return PageConfig.model_validate({"widgets": list(widgets)})


def _configs(page: PageConfig) -> dict:
    return dict(iter_camera_configs(page.model_dump(mode="json")))


# ── Erkennung ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("widget", "expected"),
    [
        ({"type": "Kamera"}, True),
        ({"type": "camera"}, True),
        ({"widgetType": "Kamera"}, True),
        ({"type": "Grundriss"}, False),
        ({}, False),
    ],
)
def test_is_camera_widget(widget, expected):
    assert is_camera_widget(widget) is expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("basic", "basic"),
        ("Basic Auth (Benutzername / Passwort)", "basic"),
        ("apikey", "apikey"),
        ("API-Key (Query-Parameter)", "apikey"),
        ("none", "none"),
        (None, "none"),
    ],
)
def test_normalize_camera_auth_type(raw, expected):
    assert normalize_camera_auth_type(raw) == expected


@pytest.mark.parametrize(
    "page_config",
    ["{not json", "[]", {"widgets": "nope"}, {"widgets": ["nope", {"type": "Kamera", "config": "nope"}]}],
)
def test_iter_camera_configs_ignores_malformed_input(page_config):
    assert list(iter_camera_configs(page_config)) == []


def test_iter_camera_configs_reads_json_and_falls_back_to_index_keys():
    page = '{"widgets": [{"type": "Kamera", "config": {"url": "u"}}]}'
    assert list(iter_camera_configs(page)) == [(("#0",), {"url": "u"})]


def test_iter_camera_configs_includes_mini_widgets():
    keys = [key for key, _ in iter_camera_configs({"widgets": [_grundriss(_mini_camera())]})]
    assert keys == [("plan", "mini-1")]


# ── Schwärzen ────────────────────────────────────────────────────────────────


def test_redact_replaces_set_secrets_in_widgets_and_mini_widgets():
    page = _page(
        _camera(authType="basic", username="admin", password="pw"),
        _grundriss(_mini_camera(authType="apikey", apiKeyParam="token", apiKeyValue="key")),
    )

    redacted = _configs(redact_camera_secrets(page))

    assert redacted[("cam-1",)]["password"] == REDACTED
    assert redacted[("cam-1",)]["username"] == "admin"
    assert redacted[("plan", "mini-1")]["apiKeyValue"] == REDACTED
    assert redacted[("plan", "mini-1")]["apiKeyParam"] == "token"
    # Das Original bleibt unverändert.
    assert _configs(page)[("cam-1",)]["password"] == "pw"


def test_redact_keeps_page_without_secrets_as_is():
    page = _page(_camera(password="", apiKeyValue=None), {"id": "x", "type": "Schalter", "config": {"password": "not-a-camera"}})
    assert redact_camera_secrets(page) is page


# ── Wiederherstellen ─────────────────────────────────────────────────────────


def test_restore_keeps_stored_secret_for_same_widget_and_target():
    stored = _page(
        _camera(authType="basic", username="admin", password="pw"),
        _grundriss(_mini_camera(authType="apikey", apiKeyParam="token", apiKeyValue="key")),
    )

    restored = _configs(restore_camera_secrets(redact_camera_secrets(stored), stored))

    assert restored[("cam-1",)]["password"] == "pw"
    assert restored[("plan", "mini-1")]["apiKeyValue"] == "key"


def test_restore_clears_secret_when_url_changed():
    stored = _page(_camera(password="pw"))
    incoming = _page({"id": "cam-1", "type": "Kamera", "config": {"url": "http://attacker.example/", "password": REDACTED}})

    assert _configs(restore_camera_secrets(incoming, stored))[("cam-1",)]["password"] == ""


def test_restore_clears_api_key_when_parameter_changed():
    stored = _page(_camera(apiKeyParam="token", apiKeyValue="key"))
    incoming = _page(_camera(apiKeyParam="other", apiKeyValue=REDACTED))

    assert _configs(restore_camera_secrets(incoming, stored))[("cam-1",)]["apiKeyValue"] == ""


def test_restore_clears_secret_without_stored_widget():
    incoming = _page(_camera("new-widget", password=REDACTED))

    assert _configs(restore_camera_secrets(incoming, _page(_camera(password="pw"))))[("new-widget",)]["password"] == ""
    assert _configs(restore_camera_secrets(incoming, None))[("new-widget",)]["password"] == ""


def test_restore_keeps_page_without_placeholders_as_is():
    page = _page(_camera(password="new-pw"))
    assert restore_camera_secrets(page, _page(_camera(password="pw"))) is page


# ── Zuordnung im Proxy ───────────────────────────────────────────────────────


def test_find_camera_config_matches_trimmed_url():
    page = {"widgets": [_camera(password="pw")]}
    assert find_camera_config(page, f"  {URL} ")["password"] == "pw"
    assert find_camera_config(page, "http://192.0.2.99/") is None
    assert find_camera_config(page, "  ") is None


def test_find_camera_config_selects_the_widget_by_its_path():
    page = {
        "widgets": [
            _camera("cam-1", password="first"),
            _camera("cam-2", password="second"),
            {**_grundriss(_mini_camera(password="mini")), "type": "Grundriss"},
        ]
    }
    assert find_camera_config(page, URL)["password"] == "first"
    assert find_camera_config(page, URL, ["cam-2"])["password"] == "second"
    assert find_camera_config(page, URL, ("plan", "mini-1"))["password"] == "mini"
    assert find_camera_config(page, URL, ["mini-1"]) is None
    assert find_camera_config(page, "http://192.0.2.99/", ["cam-2"]) is None


# ── Antworten der Visu-API (visu.py) ─────────────────────────────────────────


def test_visu_node_responses_redact_for_non_admins_only():
    from obs.api.auth import Principal
    from obs.api.v1.visu import _node_for, _page_config_for
    from obs.models.visu import VisuNode

    admin = Principal(subject="admin", type="user", is_admin=True)
    user = Principal(subject="alice", type="user", is_admin=False)
    page = _page(_camera(password="pw"))
    node = VisuNode(name="Kamera", page_config=page)
    folder = VisuNode(name="Ordner", type="LOCATION")

    assert _node_for(admin, node) is node
    assert _node_for(user, folder) is folder
    assert _configs(_node_for(user, node).page_config)[("cam-1",)]["password"] == REDACTED
    assert _page_config_for(admin, page) is page
    assert _configs(_page_config_for(None, page))[("cam-1",)]["password"] == REDACTED
