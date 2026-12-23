"""Integration: Kamera-Zugangsdaten verlassen den Server nur zu Admins (#1504).

Abgedeckt:
  1. Anonymer Betrachter einer öffentlichen Seite bekommt Passwort und API-Key
     geschwärzt, auch in Grundriss-Mini-Widgets und über ``widget-ref``.
  2. Admin bekommt die Klartextwerte (Widget-Editor).
  3. Nicht-Admin auf einer ``user``-Seite bekommt geschwärzte Werte.
  4. Speichert ein Nicht-Admin die geschwärzte Seite zurück, bleiben die Werte
     erhalten; ändert er dabei die URL, wird das Passwort verworfen.
  5. Export: Admin behält die Werte, Nicht-Admin bekommt sie geschwärzt; der
     Import eines geschwärzten Exports speichert keine Platzhalter.
  6. Kopie durch einen Nicht-Admin: Antwort geschwärzt, Kopie behält die Werte.
"""

from __future__ import annotations

import uuid

import pytest

from obs.api.v1.redaction import REDACTED

pytestmark = pytest.mark.integration

PASSWORD = "S3cr3t-cam-pw"
API_KEY = "API-KEY-123"
MINI_PASSWORD = "mini-pw"


def _page_config() -> dict:
    return {
        "grid_cols": 12,
        "grid_row_height": 80,
        "grid_cell_width": 80,
        "background": None,
        "widgets": [
            {
                "id": "cam-basic",
                "name": "Kamera",
                "type": "Kamera",
                "x": 0,
                "y": 0,
                "w": 4,
                "h": 3,
                "config": {
                    "url": "http://192.0.2.10/mjpeg",
                    "streamType": "mjpeg",
                    "authType": "basic",
                    "username": "camadmin",
                    "password": PASSWORD,
                    "useProxy": True,
                },
            },
            {
                "id": "cam-apikey",
                "name": "Kamera2",
                "type": "Kamera",
                "x": 4,
                "y": 0,
                "w": 4,
                "h": 3,
                "config": {
                    "url": "http://192.0.2.11/snap.jpg",
                    "streamType": "snapshot",
                    "authType": "apikey",
                    "apiKeyParam": "token",
                    "apiKeyValue": API_KEY,
                    "useProxy": True,
                },
            },
            {
                "id": "plan",
                "name": "Grundriss",
                "type": "Grundriss",
                "x": 0,
                "y": 3,
                "w": 8,
                "h": 6,
                "config": {
                    "miniWidgets": [
                        {
                            "id": "mini-cam",
                            "widgetType": "Kamera",
                            "config": {
                                "url": "http://192.0.2.12/mjpeg",
                                "authType": "basic",
                                "username": "door",
                                "password": MINI_PASSWORD,
                            },
                        }
                    ]
                },
            },
        ],
    }


def _assert_no_secret(text: str) -> None:
    for secret in (PASSWORD, API_KEY, MINI_PASSWORD):
        assert secret not in text


def _configs(page_config: dict) -> dict[str, dict]:
    out = {w["id"]: w["config"] for w in page_config["widgets"]}
    out["mini-cam"] = out["plan"]["miniWidgets"][0]["config"]
    return out


async def _create_page(client, auth_headers, access: str = "public") -> str:
    resp = await client.post(
        "/api/v1/visu/nodes",
        json={"name": f"cam-secret-{uuid.uuid4().hex[:6]}", "type": "PAGE", "order": 999, "access": access},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    page_id = resp.json()["id"]
    resp = await client.put(f"/api/v1/visu/pages/{page_id}", json=_page_config(), headers=auth_headers)
    assert resp.status_code == 204, resp.text
    return page_id


async def _non_admin(client, auth_headers, *, owner_of: str | None = None) -> tuple[str, dict]:
    username = f"cam-user-{uuid.uuid4().hex[:6]}"
    resp = await client.post(
        "/api/v1/auth/users",
        json={"username": username, "password": "pw-123456", "is_admin": False, "mqtt_enabled": False},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    if owner_of is not None:
        from obs.db.database import get_db

        await get_db().execute_and_commit(
            """
            INSERT INTO authz_node_roles (principal_type, principal_id, node_type, node_id, role, effect)
            VALUES ('user', ?, 'visu_page', ?, 'owner', 'allow')
            """,
            (username, owner_of),
        )
    from obs.api.auth import create_access_token

    return username, {"Authorization": f"Bearer {create_access_token(username)}"}


async def _stored(client, auth_headers, page_id: str) -> dict[str, dict]:
    resp = await client.get(f"/api/v1/visu/pages/{page_id}", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    return _configs(resp.json())


async def test_anonymous_viewer_gets_redacted_camera_credentials(client, auth_headers):
    page_id = await _create_page(client, auth_headers)
    try:
        resp = await client.get(f"/api/v1/visu/pages/{page_id}")
        assert resp.status_code == 200
        _assert_no_secret(resp.text)
        configs = _configs(resp.json())
        assert configs["cam-basic"]["password"] == REDACTED
        assert configs["cam-basic"]["username"] == "camadmin"
        assert configs["cam-apikey"]["apiKeyValue"] == REDACTED
        assert configs["mini-cam"]["password"] == REDACTED

        ref = await client.get(f"/api/v1/visu/widget-ref/{page_id}")
        assert ref.status_code == 200
        _assert_no_secret(ref.text)
    finally:
        await client.delete(f"/api/v1/visu/nodes/{page_id}", headers=auth_headers)


async def test_admin_gets_plain_camera_credentials(client, auth_headers):
    page_id = await _create_page(client, auth_headers)
    try:
        configs = await _stored(client, auth_headers, page_id)
        assert configs["cam-basic"]["password"] == PASSWORD
        assert configs["cam-apikey"]["apiKeyValue"] == API_KEY
        assert configs["mini-cam"]["password"] == MINI_PASSWORD
    finally:
        await client.delete(f"/api/v1/visu/nodes/{page_id}", headers=auth_headers)


async def test_assigned_user_gets_redacted_camera_credentials(client, auth_headers):
    page_id = await _create_page(client, auth_headers, access="user")
    try:
        username, headers = await _non_admin(client, auth_headers)
        resp = await client.put(f"/api/v1/visu/nodes/{page_id}/users", json={"usernames": [username]}, headers=auth_headers)
        assert resp.status_code == 204, resp.text

        resp = await client.get(f"/api/v1/visu/pages/{page_id}", headers=headers)
        assert resp.status_code == 200, resp.text
        _assert_no_secret(resp.text)
        ref = await client.get(f"/api/v1/visu/widget-ref/{page_id}", headers=headers)
        assert ref.status_code == 200, ref.text
        _assert_no_secret(ref.text)
    finally:
        await client.delete(f"/api/v1/visu/nodes/{page_id}", headers=auth_headers)


async def test_non_admin_save_keeps_stored_credentials_unless_target_changes(client, auth_headers):
    page_id = await _create_page(client, auth_headers)
    try:
        _, headers = await _non_admin(client, auth_headers, owner_of=page_id)
        redacted = (await client.get(f"/api/v1/visu/pages/{page_id}", headers=headers)).json()
        _assert_no_secret(str(redacted))

        resp = await client.put(f"/api/v1/visu/pages/{page_id}", json=redacted, headers=headers)
        assert resp.status_code == 204, resp.text
        configs = await _stored(client, auth_headers, page_id)
        assert configs["cam-basic"]["password"] == PASSWORD
        assert configs["cam-apikey"]["apiKeyValue"] == API_KEY
        assert configs["mini-cam"]["password"] == MINI_PASSWORD

        # Neue URL + Platzhalter: die Zugangsdaten dürfen nicht an das neue Ziel gehen.
        redacted["widgets"][0]["config"]["url"] = "http://attacker.example/"
        resp = await client.put(f"/api/v1/visu/pages/{page_id}", json=redacted, headers=headers)
        assert resp.status_code == 204, resp.text
        configs = await _stored(client, auth_headers, page_id)
        assert configs["cam-basic"]["password"] == ""
        assert configs["cam-apikey"]["apiKeyValue"] == API_KEY
    finally:
        await client.delete(f"/api/v1/visu/nodes/{page_id}", headers=auth_headers)


async def test_export_keeps_credentials_for_admin_and_redacts_for_others(client, auth_headers):
    page_id = await _create_page(client, auth_headers)
    imported_id = None
    try:
        admin_export = await client.get(f"/api/v1/visu/nodes/{page_id}/export", headers=auth_headers)
        assert admin_export.status_code == 200
        assert PASSWORD in admin_export.text
        assert API_KEY in admin_export.text

        _, headers = await _non_admin(client, auth_headers, owner_of=page_id)
        user_export = await client.get(f"/api/v1/visu/nodes/{page_id}/export", headers=headers)
        assert user_export.status_code == 200, user_export.text
        _assert_no_secret(user_export.text)

        resp = await client.post(
            "/api/v1/visu/nodes/import",
            json={**user_export.json(), "target_parent_id": None},
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        imported_id = resp.json()["id"]
        imported = (await client.get(f"/api/v1/visu/pages/{imported_id}", headers=auth_headers)).json()
        cameras = [w["config"] for w in imported["widgets"] if w["type"] == "Kamera"]
        assert {c.get("password", "") for c in cameras} == {""}
        assert {c.get("apiKeyValue", "") for c in cameras} == {""}
        assert REDACTED not in str(imported)
    finally:
        await client.delete(f"/api/v1/visu/nodes/{page_id}", headers=auth_headers)
        if imported_id is not None:
            await client.delete(f"/api/v1/visu/nodes/{imported_id}", headers=auth_headers)


async def test_non_admin_copy_redacts_response_but_keeps_stored_credentials(client, auth_headers):
    page_id = await _create_page(client, auth_headers)
    resp = await client.post(
        "/api/v1/visu/nodes",
        json={"name": f"cam-folder-{uuid.uuid4().hex[:6]}", "type": "LOCATION", "order": 999, "access": "public"},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    folder_id = resp.json()["id"]
    copy_id = None
    try:
        username, headers = await _non_admin(client, auth_headers, owner_of=page_id)
        from obs.db.database import get_db

        await get_db().execute_and_commit(
            """
            INSERT INTO authz_node_roles (principal_type, principal_id, node_type, node_id, role, effect)
            VALUES ('user', ?, 'visu_page', ?, 'owner', 'allow')
            """,
            (username, folder_id),
        )
        resp = await client.post(
            f"/api/v1/visu/nodes/{page_id}/copy",
            json={"target_parent_id": folder_id, "new_name": "cam-copy"},
            headers=headers,
        )
        assert resp.status_code == 201, resp.text
        copy_id = resp.json()["id"]
        _assert_no_secret(resp.text)

        copied = (await client.get(f"/api/v1/visu/pages/{copy_id}", headers=auth_headers)).json()
        cameras = [w["config"] for w in copied["widgets"] if w["type"] == "Kamera"]
        assert {c.get("password") for c in cameras} == {PASSWORD, None}
        assert API_KEY in str(copied)
    finally:
        await client.delete(f"/api/v1/visu/nodes/{page_id}", headers=auth_headers)
        if copy_id is not None:
            await client.delete(f"/api/v1/visu/nodes/{copy_id}", headers=auth_headers)
        await client.delete(f"/api/v1/visu/nodes/{folder_id}", headers=auth_headers)
