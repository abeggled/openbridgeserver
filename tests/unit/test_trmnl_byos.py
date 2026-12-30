"""Exercise the TRMNL firmware's request sequence through the OBS app."""

import struct
import zlib

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from obs.config import Settings, TrmnlSettings
from obs.main import create_app

_DEVICE = {"ID": "02:11:22:33:44:55"}


def _bmp(pixel=0):
    return (
        struct.pack("<2sIHHI", b"BM", 48062, 0, 0, 62)
        + struct.pack("<IiiHHIIiiII", 40, 800, 480, 1, 1, 0, 48000, 0, 0, 2, 0)
        + b"\x00\x00\x00\x00\xff\xff\xff\x00"
        + bytes([pixel]) * 48000
    )


def _png(width, height, extra=b""):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    pixels = bytes(1 + ((width + 7) // 8)) * height
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 1, 0, 0, 0, 0))
        + extra
        + chunk(b"IDAT", zlib.compress(pixels))
        + chunk(b"IEND", b"")
    )


@pytest.fixture
def build_client(monkeypatch, tmp_path):
    def build(*, enabled=True, needs_owner=False):
        image = tmp_path / "screen.bmp"
        settings = Settings(security={"jwt_secret": "unit-test-obs-secret-of-at-least-32-characters"})
        settings.trmnl = TrmnlSettings()  # ignore a developer's own config.yaml
        if enabled:
            settings.trmnl = TrmnlSettings(base_url="http://obs.lan:8080/", image_path=image, refresh_rate=120)
        monkeypatch.setattr("obs.config._settings", settings)
        monkeypatch.setattr("obs.api.setup.setup_required", lambda: needs_owner)
        return TestClient(create_app(), base_url="http://obs.lan:8080"), image

    return build


@pytest.mark.parametrize("setup_path", ["/api/setup", "/api/setup/"])
def test_trmnl_fresh_device_and_changed_image(build_client, setup_path):
    client, image = build_client()
    image.write_bytes(_bmp())
    reply = client.get(setup_path, headers=_DEVICE, follow_redirects=False)
    assert reply.status_code == 200
    assert reply.headers["cache-control"] == "no-store"
    setup = reply.json()
    assert setup["is_paired"] and setup["status"] == 200
    assert setup["friendly_id"] == "334455"
    assert setup["image_url"] == "http://obs.lan:8080/api/trmnl/image"
    assert client.get(setup["image_url"]).content == _bmp()
    headers = {**_DEVICE, "Access-Token": setup["api_key"], "Width": "800", "Height": "480"}

    display = client.get("/api/display", headers=headers, follow_redirects=False)
    assert display.status_code == 200
    metadata = display.json()
    assert metadata["status"] == 0 and metadata["refresh_rate"] == 120
    assert not metadata["update_firmware"] and not metadata["reset_firmware"]
    bitmap = client.get(metadata["image_url"])
    assert bitmap.headers["content-type"] == "image/bmp" and bitmap.content == _bmp()
    assert client.get("/api/display", headers=headers).json()["filename"] == metadata["filename"]
    assert len(metadata["filename"]) <= 31

    new_image = image.with_suffix(".new")
    new_image.write_bytes(_bmp(255))
    new_image.replace(image)
    restarted, _ = build_client()
    assert restarted.get("/api/setup", headers={"ID": "021122334455"}).json()["api_key"] == setup["api_key"]
    current = restarted.get("/api/display", headers=headers).json()
    assert current["filename"] != metadata["filename"]
    assert restarted.get(current["image_url"]).content == _bmp(255)
    for endpoint in ("/api/log", "/api/logs"):
        assert restarted.post(endpoint, headers=headers, json={"logs": []}).status_code == 204


def test_optional_routes_and_device_validation(build_client):
    disabled, _ = build_client(enabled=False)
    assert disabled.get("/api/setup", headers=_DEVICE).status_code == 404
    assert disabled.get("/api/trmnl/image").status_code == 404
    gated, _ = build_client(needs_owner=True)
    assert gated.get("/api/setup", headers=_DEVICE).status_code == 503
    client, _ = build_client()
    assert client.get("/api/setup").status_code == 400
    assert client.get("/api/setup", headers={"ID": "invalid"}).status_code == 400
    assert client.get("/api/display", headers=_DEVICE).status_code == 403
    assert client.post("/api/log", headers={**_DEVICE, "Access-Token": "invalid"}).status_code == 403


@pytest.mark.parametrize(
    "data",
    [None, b"empty", b"x" * 750001, _bmp()[:-1], _png(800, 480)[:-1], _png(0, 480)],
)
def test_unavailable_screen(build_client, data):
    client, image = build_client()
    if data is not None:
        image.write_bytes(data)
    token = client.get("/api/setup", headers=_DEVICE).json()["api_key"]
    assert client.get("/api/display", headers={**_DEVICE, "Access-Token": token}).status_code == 503
    assert client.get("/api/trmnl/image").status_code == 503


def test_png_dimensions_and_size(build_client):
    client, image = build_client()
    token = client.get("/api/setup", headers=_DEVICE).json()["api_key"]
    headers = {**_DEVICE, "Access-Token": token}
    image.write_bytes(_png(1872, 1404))
    assert client.get("/api/display", headers=headers).status_code == 200
    assert client.get("/api/display", headers={**headers, "Width": "800"}).status_code == 503
    assert client.get("/api/display", headers={**headers, "Width": "1872", "Height": "480"}).status_code == 503
    assert client.get("/api/trmnl/image").headers["content-type"] == "image/png"
    image.write_bytes(_png(800, 480, b"x" * 90000))
    assert client.get("/api/display", headers=headers).status_code == 503


def test_optional_base_url_may_not_contain_request_parameters():
    assert TrmnlSettings(base_url=None).base_url is None
    with pytest.raises(ValidationError, match="credentials, a query or a fragment"):
        TrmnlSettings(base_url="http://obs.lan/?query=value")
