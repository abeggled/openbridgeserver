"""Exercise the TRMNL firmware's request sequence through the OBS app."""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from obs.config import Settings
from obs.eink import Display, DisplaySettings
from obs.eink_render import Frame, RenderedImage
from obs.main import create_app

_DEVICE = {"ID": "02:11:22:33:44:55"}
_BASE_URL = "http://obs.lan:8080"


@pytest.fixture
def build_client(monkeypatch):
    def build(displays=None, *, needs_owner=False, image=None):
        settings = Settings(security={"jwt_secret": "unit-test-obs-secret-of-at-least-32-characters"})
        monkeypatch.setattr("obs.config._settings", settings)
        monkeypatch.setattr("obs.api.setup.setup_required", lambda: needs_owner)
        monkeypatch.setattr("obs.api.trmnl.get_db", lambda: None)
        monkeypatch.setattr("obs.api.trmnl.read_display_settings", AsyncMock(return_value=displays))
        monkeypatch.setattr("obs.api.trmnl.page_is_renderable", AsyncMock(return_value=True))
        app = create_app()
        renderer = app.state.eink_renderer
        monkeypatch.setattr(renderer, "get", lambda _device, *, refresh: (image, 12))
        monkeypatch.setattr(renderer, "frame", AsyncMock(return_value=Frame(image, 12, 120)))
        monkeypatch.setattr(renderer, "announced", lambda _device: image)
        return TestClient(app, base_url=_BASE_URL)

    return build


def _displays(**overrides):
    return DisplaySettings(base_url=_BASE_URL, devices=[Display(name="Flur", mac=_DEVICE["ID"], page_id=uuid4(), **overrides)])


@pytest.mark.parametrize("setup_path", ["/api/setup", "/api/setup/"])
def test_fresh_device_receives_changed_images(build_client, setup_path):
    client = build_client(_displays(), image=RenderedImage(b"first", "image/bmp"))
    reply = client.get(setup_path, headers=_DEVICE, follow_redirects=False)
    assert reply.status_code == 200
    assert reply.headers["cache-control"] == "no-store"
    setup = reply.json()
    assert setup["is_paired"] and setup["status"] == 200
    assert setup["friendly_id"] == "334455"
    assert setup["image_url"].startswith(f"{_BASE_URL}/api/trmnl/image?device=021122334455&key=")
    assert setup["api_key"] not in setup["image_url"]
    # The firmware downloads the setup image without any of its headers.
    assert client.get(setup["image_url"]).content == b"first"
    headers = {**_DEVICE, "Access-Token": setup["api_key"], "Width": "800", "Height": "480"}

    display = client.get("/api/display", headers=headers, follow_redirects=False)
    assert display.status_code == 200
    metadata = display.json()
    assert metadata["status"] == 0 and metadata["refresh_rate"] == 120
    assert not metadata["update_firmware"] and not metadata["reset_firmware"]
    assert len(metadata["filename"]) <= 31
    bitmap = client.get(metadata["image_url"], headers=headers)
    assert bitmap.headers["content-type"] == "image/bmp" and bitmap.content == b"first"
    assert client.get("/api/display", headers=headers).json()["filename"] == metadata["filename"]

    # The key survives a restart, and a new image gets a new name.
    restarted = build_client(_displays(), image=RenderedImage(b"second", "image/bmp"))
    assert restarted.get("/api/setup", headers={"ID": "021122334455"}).json()["api_key"] == setup["api_key"]
    current = restarted.get("/api/display", headers=headers).json()
    assert current["filename"] != metadata["filename"]
    assert restarted.get(current["image_url"], headers=headers).content == b"second"
    for endpoint in ("/api/log", "/api/logs"):
        assert restarted.post(endpoint, headers=headers, json={"logs": []}).status_code == 204


@pytest.mark.parametrize("displays", [None, DisplaySettings()])
def test_routes_are_off_without_configured_displays(build_client, displays):
    client = build_client(displays)
    for path in ("/api/setup", "/api/display", "/api/trmnl/image"):
        assert client.get(path, headers=_DEVICE).status_code == 404


def test_device_validation(build_client):
    assert build_client(_displays(), needs_owner=True).get("/api/setup", headers=_DEVICE).status_code == 503
    client = build_client(_displays())
    assert client.get("/api/setup").status_code == 400
    assert client.get("/api/setup", headers={"ID": "invalid"}).status_code == 400
    assert client.get("/api/setup", headers={"ID": "02:11:22:33:44:66"}).status_code == 403
    invalid = {**_DEVICE, "Access-Token": "invalid"}
    assert client.get("/api/display", headers=_DEVICE).status_code == 403
    assert client.get("/api/trmnl/image", headers=invalid).status_code == 403
    assert client.post("/api/log", headers=invalid).status_code == 403


def test_image_address_only_grants_its_own_image(build_client):
    client = build_client(_displays(), image=RenderedImage(b"page", "image/bmp"))
    setup = client.get("/api/setup", headers=_DEVICE).json()
    headers = {**_DEVICE, "Access-Token": setup["api_key"]}
    url = client.get("/api/display", headers=headers).json()["image_url"]
    assert client.get(url).content == b"page"
    key = url.rpartition("=")[2]
    assert client.get("/api/display", headers={**_DEVICE, "Access-Token": key}).status_code == 403
    assert client.get("/api/trmnl/image").status_code == 400
    assert client.get("/api/trmnl/image", params={"key": key}).status_code == 400
    assert client.get("/api/trmnl/image", params={"device": "021122334455", "key": "invalid"}).status_code == 403
    assert client.get("/api/trmnl/image", params={"device": "021122334466", "key": key}).status_code == 403


def test_reported_size_has_to_match_the_configured_display(build_client):
    client = build_client(_displays(width=1872, height=1404), image=RenderedImage(b"png", "image/png"))
    token = client.get("/api/setup", headers=_DEVICE).json()["api_key"]
    headers = {**_DEVICE, "Access-Token": token}
    assert client.get("/api/display", headers=headers).status_code == 200
    assert client.get("/api/display", headers={**headers, "Width": "1872", "Height": "1404"}).status_code == 200
    assert client.get("/api/display", headers={**headers, "Width": "800"}).status_code == 503
    assert client.get("/api/display", headers={**headers, "Width": "1872", "Height": "480"}).status_code == 503
    assert client.get("/api/trmnl/image", headers=headers).headers["content-type"] == "image/png"


def test_setup_offers_no_image_before_the_first_render(build_client):
    client = build_client(_displays())
    setup = client.get("/api/setup", headers=_DEVICE).json()
    assert setup["image_url"] == ""
    headers = {**_DEVICE, "Access-Token": setup["api_key"]}
    assert client.get("/api/trmnl/image", headers=headers).status_code == 503
