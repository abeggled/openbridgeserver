"""Integration Tests — Kamera-Proxy

GET /api/v1/camera/proxy

Abgedeckt:
  1.  Kein Page-Scope → 400
  2.  Ungültiger Token → 401
  3.  Ungültiges URL-Schema (ftp://) → 400
  4.  Kamera erreichbar → 200, Stream + Content-Type weitergeleitet
  5.  Kamera nicht erreichbar (kein offener Port) → 502
  6.  Kamera antwortet 401 → 502
  7.  Kamera antwortet 404 → 502
  8.  Auth via ?_token= Query-Param (statt Authorization-Header)
  9.  Basic-Auth-Credentials aus der gespeicherten Seite werden an Kamera weitergeleitet,
      Zugangsdaten im Query-String ignoriert (#1504)
  10. API-Key aus der gespeicherten Seite wird an die Kamera-URL angehängt (#1504);
      ohne gespeicherten Parameternamen heißt er wie im Widget ``token``
  11. HEAD antwortet 405 (nicht unterstützt) → Proxy fährt trotzdem fort

SSRF-Schutz:
  12. Loopback IPv4 (127.0.0.1) → 400
  13. Loopback via localhost-Hostname → 400
  14. Link-local / Cloud-Metadata (169.254.169.254) → 400
  15. Loopback IPv6 (::1) → 400
"""

from __future__ import annotations

import base64
import threading
import unittest.mock
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

import obs.api.v1.camera as _camera_module

pytestmark = pytest.mark.integration


@pytest.fixture
def bypass_ssrf():
    """Deaktiviert SSRF-Blocking für Tests die einen lokalen Mock-Server auf
    127.0.0.1 verwenden. Die SSRF-Tests (12–15) dürfen diese Fixture NICHT nutzen.
    """
    with unittest.mock.patch.object(
        _camera_module,
        "build_pinned_url_targets",
        side_effect=lambda url: ([url], {}, {}),
    ):
        yield


def _stored_camera(**config):
    """Ersetzt den Seiten-Scope durch ein gespeichertes Kamera-Widget mit *config*."""

    async def _scope(db, page_id, url, user, session_token="", widget_path=()):
        return {"url": url, **config}

    return unittest.mock.patch.object(_camera_module, "_ensure_camera_page_scope", new=_scope)


@pytest.fixture
def bypass_page_scope():
    with _stored_camera():
        yield


# ── Hilfs-HTTP-Server ──────────────────────────────────────────────────────────


class _MockCameraServer:
    """Einfacher HTTP-Server in einem Daemon-Thread der Testanfragen der Kamera simuliert.
    Über `status` und `content_type` lässt sich das Verhalten pro Test steuern.
    """

    def __init__(
        self,
        status: int = 200,
        content_type: str = "image/jpeg",
        body: bytes = b"\xff\xd8\xff\xe0JFIF",
        head_status: int | None = None,
    ):
        self.status = status
        self.content_type = content_type
        self.body = body
        # head_status=None → gleicher Status wie GET
        self.head_status = head_status if head_status is not None else status

        # Letzte empfangene Request-Daten (für Assertions)
        self.last_path: str = ""
        self.last_headers: dict[str, str] = {}

        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_HEAD(self):
                outer.last_path = self.path
                outer.last_headers = {k.lower(): v for k, v in self.headers.items()}
                self.send_response(outer.head_status)
                self.send_header("Content-Type", outer.content_type)
                self.end_headers()

            def do_GET(self):
                outer.last_path = self.path
                outer.last_headers = {k.lower(): v for k, v in self.headers.items()}
                self.send_response(outer.status)
                self.send_header("Content-Type", outer.content_type)
                self.end_headers()
                if outer.status < 400:
                    self.wfile.write(outer.body)

            def log_message(self, fmt, *args):
                pass  # Logs unterdrücken

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"

        thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        thread.start()

    def shutdown(self):
        self._server.shutdown()


# ── Tests ──────────────────────────────────────────────────────────────────────


# 1. Kein Page-Scope
async def test_proxy_without_page_scope_returns_400(client):
    resp = await client.get("/api/v1/camera/proxy?url=http://example.com/cam")
    assert resp.status_code == 400


# 2. Ungültiger Token
async def test_proxy_invalid_token_returns_401(client):
    resp = await client.get("/api/v1/camera/proxy?url=http://example.com/cam&_token=not.a.valid.jwt")
    assert resp.status_code == 401


# 3. Ungültiges URL-Schema
async def test_proxy_invalid_scheme_returns_400(client, auth_headers):
    resp = await client.get(
        "/api/v1/camera/proxy?url=ftp://example.com/cam",
        headers=auth_headers,
    )
    assert resp.status_code == 400
    assert "HTTP/HTTPS" in resp.json().get("detail", "")


# 4. Kamera erreichbar → 200 + Stream
async def test_proxy_streams_camera_response(client, auth_headers, bypass_ssrf, bypass_page_scope):
    cam = _MockCameraServer(body=b"\xff\xd8\xff\xe0JFIF", content_type="image/jpeg")
    try:
        resp = await client.get(
            f"/api/v1/camera/proxy?url={cam.base_url}/snapshot.jpg&page_id=page-camera",
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert "image/jpeg" in resp.headers.get("content-type", "")
        assert b"\xff\xd8" in resp.content
    finally:
        cam.shutdown()


# 5. Kamera nicht erreichbar → 502
async def test_proxy_camera_unreachable_returns_502(client, auth_headers, bypass_ssrf, bypass_page_scope):
    # Port 19979 sollte nichts laufen haben
    resp = await client.get(
        "/api/v1/camera/proxy?url=http://127.0.0.1:19979/cam&page_id=page-camera",
        headers=auth_headers,
    )
    assert resp.status_code == 502
    assert "erreichbar" in resp.json().get("detail", "").lower()


# 6. Kamera antwortet 401 → 502
async def test_proxy_camera_401_returns_502(client, auth_headers, bypass_ssrf, bypass_page_scope):
    cam = _MockCameraServer(status=401)
    try:
        resp = await client.get(
            f"/api/v1/camera/proxy?url={cam.base_url}/cam&page_id=page-camera",
            headers=auth_headers,
        )
        assert resp.status_code == 502
        detail = resp.json().get("detail", "")
        assert "401" in detail or "Authentifizierung" in detail
    finally:
        cam.shutdown()


# 7. Kamera antwortet 404 → 502
async def test_proxy_camera_404_returns_502(client, auth_headers, bypass_ssrf, bypass_page_scope):
    cam = _MockCameraServer(status=404)
    try:
        resp = await client.get(
            f"/api/v1/camera/proxy?url={cam.base_url}/cam&page_id=page-camera",
            headers=auth_headers,
        )
        assert resp.status_code == 502
        assert "404" in resp.json().get("detail", "")
    finally:
        cam.shutdown()


# 8. Auth via ?_token= Query-Param
async def test_proxy_auth_via_query_token(client, auth_headers, bypass_ssrf, bypass_page_scope):
    token = auth_headers["Authorization"].removeprefix("Bearer ")
    cam = _MockCameraServer()
    try:
        resp = await client.get(
            f"/api/v1/camera/proxy?url={cam.base_url}/cam&_token={token}&page_id=page-camera",
            # Bewusst kein Authorization-Header
        )
        assert resp.status_code == 200
    finally:
        cam.shutdown()


# 9. Basic-Auth-Credentials werden weitergeleitet
async def test_proxy_basic_auth_forwarded(client, auth_headers, bypass_ssrf):
    cam = _MockCameraServer()
    try:
        with _stored_camera(authType="basic", username="testuser", password="s3cr3t"):
            resp = await client.get(
                f"/api/v1/camera/proxy?url={cam.base_url}/cam&username=evil&password=client-value&page_id=page-camera",
                headers=auth_headers,
            )
        assert resp.status_code == 200
        auth_val = cam.last_headers.get("authorization", "")
        assert auth_val.startswith("Basic ")
        decoded = base64.b64decode(auth_val[6:]).decode()
        assert decoded == "testuser:s3cr3t"
    finally:
        cam.shutdown()


# 10. API-Key als Query-Parameter angehängt
async def test_proxy_apikey_appended_to_url(client, auth_headers, bypass_ssrf):
    cam = _MockCameraServer()
    try:
        with _stored_camera(authType="apikey", apiKeyParam="token", apiKeyValue="secret123"):
            resp = await client.get(
                f"/api/v1/camera/proxy?url={cam.base_url}/cam&page_id=page-camera",
                headers=auth_headers,
            )
        assert resp.status_code == 200
        params = parse_qs(urlparse(cam.last_path).query)
        assert params.get("token") == ["secret123"]
    finally:
        cam.shutdown()


# 10b. Gespeicherte Seite ohne ``apiKeyParam``: wie das Widget ``token`` (#1504, Review)
async def test_proxy_apikey_defaults_to_token_parameter_for_a_saved_page(client, auth_headers, bypass_ssrf):
    cam = _MockCameraServer()
    created = await client.post("/api/v1/visu/nodes", json={"name": "Kamera-Key-Default", "type": "PAGE"}, headers=auth_headers)
    assert created.status_code == 201, created.text
    page_id = created.json()["id"]
    try:
        url = f"{cam.base_url}/image"
        page = {
            "grid_cols": 12,
            "grid_row_height": 80,
            "grid_cell_width": 80,
            "background": None,
            "widgets": [
                {
                    "id": "cam-key",
                    "name": "Kamera",
                    "type": "Kamera",
                    "x": 0,
                    "y": 0,
                    "w": 4,
                    "h": 3,
                    "config": {"url": url, "streamType": "snapshot", "authType": "apikey", "apiKeyValue": "test-key", "useProxy": False},
                }
            ],
        }
        saved = await client.put(f"/api/v1/visu/pages/{page_id}", json=page, headers=auth_headers)
        assert saved.status_code == 204, saved.text

        resp = await client.get("/api/v1/camera/proxy", params={"url": url, "page_id": page_id})
        assert resp.status_code == 200, resp.text
        assert parse_qs(urlparse(cam.last_path).query).get("token") == ["test-key"], cam.last_path
    finally:
        cam.shutdown()
        await client.delete(f"/api/v1/visu/nodes/{page_id}", headers=auth_headers)


# 10c. Gleiche URL, verschiedene Zugangsdaten: der Proxy nimmt das anfragende Widget (#1504, Review)
async def test_proxy_uses_the_requesting_widgets_configuration(client, auth_headers, bypass_ssrf):
    cam = _MockCameraServer()
    created = await client.post("/api/v1/visu/nodes", json={"name": "Kamera-Auswahl", "type": "PAGE"}, headers=auth_headers)
    assert created.status_code == 201, created.text
    page_id = created.json()["id"]
    try:
        url = f"{cam.base_url}/snapshot"

        def camera(widget_id: str, key: str) -> dict:
            config = {"url": url, "streamType": "snapshot", "authType": "apikey", "apiKeyParam": "token", "apiKeyValue": key, "useProxy": True}
            return {"id": widget_id, "type": "Kamera", "config": config}

        page = {
            "widgets": [
                {**camera("camera-a", "key-a"), "name": "A", "x": 0, "y": 0, "w": 4, "h": 3},
                {**camera("camera-b", "key-b"), "name": "B", "x": 4, "y": 0, "w": 4, "h": 3},
                {
                    "id": "plan",
                    "name": "Grundriss",
                    "type": "Grundriss",
                    "x": 0,
                    "y": 3,
                    "w": 8,
                    "h": 6,
                    "config": {"miniWidgets": [{**camera("mini", "key-mini"), "widgetType": "Kamera"}]},
                },
            ],
        }
        saved = await client.put(f"/api/v1/visu/pages/{page_id}", json=page, headers=auth_headers)
        assert saved.status_code == 204, saved.text

        async def token_for(*widget_path: str) -> str:
            params = [("url", url), ("page_id", page_id), *(("widget_id", widget_id) for widget_id in widget_path)]
            resp = await client.get("/api/v1/camera/proxy", params=params)
            assert resp.status_code == 200, resp.text
            return parse_qs(urlparse(cam.last_path).query)["token"][0]

        assert await token_for("camera-a") == "key-a"
        assert await token_for("camera-b") == "key-b"
        assert await token_for("plan", "mini") == "key-mini"
        # Ältere Clients ohne Widget-ID bekommen weiterhin das erste Widget mit dieser URL.
        assert await token_for() == "key-a"

        unknown = await client.get("/api/v1/camera/proxy", params={"url": url, "page_id": page_id, "widget_id": "mini"})
        assert unknown.status_code == 404, unknown.text
    finally:
        cam.shutdown()
        await client.delete(f"/api/v1/visu/nodes/{page_id}", headers=auth_headers)


# 11. HEAD antwortet 405 (nicht unterstützt) → Proxy fährt fort
async def test_proxy_head_405_proceeds(client, auth_headers, bypass_ssrf, bypass_page_scope):
    # HEAD → 405, GET → 200 (z. B. alte IP-Kameras)
    cam = _MockCameraServer(status=200, head_status=405)
    try:
        resp = await client.get(
            f"/api/v1/camera/proxy?url={cam.base_url}/cam&page_id=page-camera",
            headers=auth_headers,
        )
        assert resp.status_code == 200
    finally:
        cam.shutdown()


# ── SSRF-Schutz ────────────────────────────────────────────────────────────────


# 12. Loopback IPv4 direkt als IP-Literal
async def test_proxy_ssrf_loopback_ipv4_blocked(client, auth_headers, bypass_page_scope):
    resp = await client.get(
        "/api/v1/camera/proxy?url=http://127.0.0.1:8080/secret&page_id=page-camera",
        headers=auth_headers,
    )
    assert resp.status_code == 400
    assert resp.json()["detail"]["code"] == "url_target_blocked"


# 13. Loopback via localhost-Hostname
async def test_proxy_ssrf_localhost_blocked(client, auth_headers, bypass_page_scope):
    resp = await client.get(
        "/api/v1/camera/proxy?url=http://localhost/secret&page_id=page-camera",
        headers=auth_headers,
    )
    assert resp.status_code == 400
    assert resp.json()["detail"]["code"] == "url_target_blocked"


# 14. Link-local / Cloud-Metadata-Endpunkt (AWS IMDSv1)
async def test_proxy_ssrf_metadata_ip_blocked(client, auth_headers, bypass_page_scope):
    resp = await client.get(
        "/api/v1/camera/proxy?url=http://169.254.169.254/latest/meta-data/&page_id=page-camera",
        headers=auth_headers,
    )
    assert resp.status_code == 400
    assert resp.json()["detail"]["code"] == "url_target_blocked"


# 15. Loopback IPv6
async def test_proxy_ssrf_loopback_ipv6_blocked(client, auth_headers, bypass_page_scope):
    resp = await client.get(
        "/api/v1/camera/proxy?url=http://[::1]/secret&page_id=page-camera",
        headers=auth_headers,
    )
    assert resp.status_code == 400
    assert resp.json()["detail"]["code"] == "url_target_blocked"
