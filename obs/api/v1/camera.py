"""Kamera-Proxy — leitet Kamera-Streams vom Backend weiter.

GET /api/v1/camera/proxy   Proxyt einen HTTP-Stream zur Kamera

SSRF-Schutz:
  - Nur HTTP/HTTPS-Schemas erlaubt
  - Hostname wird per DNS aufgelöst und zentral gegen öffentliche Ziele bzw.
    die operatorgepflegte URL-Target-Allowlist geprüft
  - follow_redirects=False im Stream-Client verhindert Redirect-basiertes SSRF
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Sequence
from typing import Annotated, Any
from urllib.parse import quote, urlsplit, urlunsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse

from obs.api.auth import decode_token
from obs.api.v1.camera_credentials import find_camera_config, normalize_camera_auth_type
from obs.api.v1.sessions import validate_session
from obs.db.database import Database, get_db
from obs.security.url_targets import UrlTargetBlockedError, build_pinned_url_targets

router = APIRouter(tags=["camera"])


async def _build_fetch_targets(url: str) -> tuple[list[str], dict[str, str], dict[str, str]]:
    try:
        return await asyncio.to_thread(build_pinned_url_targets, url)
    except UrlTargetBlockedError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=exc.decision.api_detail()) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


def _append_query_param(url: str, param: str, value: str) -> str:
    parts = urlsplit(url)
    pair = f"{quote(param, safe='')}={quote(value, safe='')}"
    query = f"{parts.query}&{pair}" if parts.query else pair
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


# ── Authentifizierung ──────────────────────────────────────────────────────────


async def _camera_auth(
    request: Request,
    _token: str = Query("", alias="_token", description="JWT als Query-Parameter"),
    db: Database = Depends(get_db),
) -> str | None:
    """Akzeptiert JWT entweder als 'Authorization: Bearer …'-Header
    oder als URL-Query-Parameter '?_token=…' (nötig für <img>/<video>-Tags).
    """

    async def existing_user(token: str) -> str:
        username = decode_token(token)
        if not await db.fetchone("SELECT 1 FROM users WHERE username=?", (username,)):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")
        return username

    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        return await existing_user(auth_header[7:])
    if _token:
        try:
            return await existing_user(_token)
        except HTTPException:
            if request.query_params.get("page_id"):
                return None
            raise
    return None


def _camera_request(config: dict[str, Any]) -> tuple[str, tuple[str, str] | None]:
    """Ziel-URL und Basic-Auth eines Kamera-Widgets aus dessen Konfiguration."""
    target = str(config.get("url", "")).strip()
    auth_type = normalize_camera_auth_type(config.get("authType"))
    if auth_type == "apikey":
        # Wie das Widget: fehlt der Parametername, heißt er ``token``; leer bleibt leer.
        raw_param = config.get("apiKeyParam")
        api_key_param = "token" if raw_param is None else str(raw_param).strip()
        api_key_value = str(config.get("apiKeyValue", ""))
        if api_key_param and api_key_value:
            target = _append_query_param(target, api_key_param, api_key_value)
    username = str(config.get("username", "")).strip()
    if auth_type == "basic" and username:
        return target, (username, str(config.get("password", "")))
    return target, None


async def _ensure_camera_page_scope(
    db: Database,
    page_id: str,
    url: str,
    user: str | None,
    session_token: str = "",
    widget_path: Sequence[str] = (),
) -> dict[str, Any]:
    """Prüft den Seitenzugriff und liefert die gespeicherte Konfiguration der Kamera *url*.

    *widget_path* wählt das Widget (bzw. Grundriss und Mini-Widget) auf der Seite aus.
    Die Zugangsdaten stammen ausschließlich aus dieser Konfiguration, nie vom Client (#1504).
    """
    page_config = await _ensure_camera_page_access(db, page_id, user, session_token)
    config = find_camera_config(page_config, url, widget_path)
    if config is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Kamera nicht gefunden")
    return config


async def _ensure_camera_page_access(db: Database, page_id: str, user: str | None, session_token: str = "") -> Any:
    """Prüft, ob der Aufrufer die Visu-Seite sehen darf, und liefert deren ``page_config``."""
    row = await db.fetchone(
        "SELECT page_config FROM visu_nodes WHERE id = ? AND type = 'PAGE'",
        (page_id,),
    )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Kamera nicht gefunden")

    from obs.api.v1.visu import _check_user_access, _resolve_access_with_node

    access, defining_node_id = await _resolve_access_with_node(db, page_id)
    if access == "protected" and user is None:
        validate_id = defining_node_id or page_id
        if not session_token or not validate_session(session_token, validate_id):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Valid session token required")
    if access == "user" and user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Provide Authorization: Bearer {token} or ?_token=",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if access == "user" and not await _check_user_access(db, page_id, user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Zugriff verweigert")
    return row["page_config"]


async def _ensure_camera_editor_preview_access(db: Database, user: str | None) -> None:
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Provide Authorization: Bearer {token} or ?_token=",
            headers={"WWW-Authenticate": "Bearer"},
        )
    row = await db.fetchone("SELECT is_admin FROM users WHERE username=?", (user,))
    if not row or not row["is_admin"]:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required")


# ── Proxy-Endpunkt ─────────────────────────────────────────────────────────────


@router.get("/proxy")
async def proxy_camera(
    url: str = Query(..., description="Kamera-URL wie im Widget gespeichert (http://…)"),
    username: str = Query("", description="Nur Editor-Vorschau: Basic-Auth Benutzername"),
    password: str = Query("", description="Nur Editor-Vorschau: Basic-Auth Passwort"),
    apikey_param: str = Query("", description="Nur Editor-Vorschau: API-Key Query-Parameter-Name"),
    apikey_value: str = Query("", description="Nur Editor-Vorschau: API-Key Wert"),
    page_id: str = Query("", description="Visu-Seite, die das Kamera-Widget enthält"),
    widget_id: Annotated[
        tuple[str, ...],
        Query(description="Widget-ID des Kamera-Widgets; bei einem Mini-Widget zuerst die ID des Grundrisses"),
    ] = (),
    session_token: str = Query("", description="PIN-Session-Token für geschützte Visu-Seiten"),
    editor_preview: bool = False,
    _user: str | None = Depends(_camera_auth),
    db: Database = Depends(get_db),
) -> StreamingResponse:
    """Proxyt den Kamera-Stream vom Backend aus.
    Ermöglicht HTTPS-Browser → Server → HTTP-Kamera (Mixed-Content-Bypass).

    Im Viewer liest der Proxy Ziel und Zugangsdaten aus der gespeicherten Seite;
    Zugangsdaten im Query-String werden dort ignoriert (#1504). Nur die
    Editor-Vorschau (Admin) darf Entwurfswerte mitschicken, die noch nicht
    gespeichert sind.
    """
    # 1. Schema-Validierung
    if not url.startswith(("http://", "https://")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Nur HTTP/HTTPS-URLs erlaubt",
        )

    # 2. + 3. Verpflichtender Visu-Page-Scope für Viewer-Widgets.
    # Admin-Editor-Previews dürfen Draft-URLs testen, die noch nicht in
    # visu_nodes.page_config gespeichert sind.
    if editor_preview:
        await _ensure_camera_editor_preview_access(db, _user)
        draft = {
            "url": url,
            "authType": "basic" if username.strip() else "apikey",
            "username": username,
            "password": password,
            "apiKeyParam": apikey_param,
            "apiKeyValue": apikey_value,
        }
        target, auth = _camera_request(draft)
    elif not isinstance(page_id, str) or not page_id.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Kamera-Page-Scope erforderlich",
        )
    else:
        stored = await _ensure_camera_page_scope(db, page_id.strip(), url, _user, session_token, widget_id)
        target, auth = _camera_request(stored)

    # 4. SSRF-Prüfung und DNS-Pinning auf validierte Ziel-IP
    request_urls, pinned_headers, request_extensions = await _build_fetch_targets(target)

    # 5. HEAD-Request: Erreichbarkeit prüfen + Content-Type holen
    content_type = "application/octet-stream"
    stream_target = request_urls[0]
    try:
        async with httpx.AsyncClient(
            timeout=5.0,
            follow_redirects=False,  # Redirects nicht folgen (SSRF via Redirect)
        ) as hc:
            last_error: httpx.RequestError | None = None
            for request_url in request_urls:
                try:
                    head = await hc.head(
                        request_url,
                        auth=auth,
                        headers=pinned_headers,
                        extensions=request_extensions,
                    )
                    stream_target = request_url
                    break
                except httpx.RequestError as exc:
                    last_error = exc
            else:
                assert last_error is not None
                raise last_error

        if head.status_code in (301, 302, 307, 308):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Kamera-URL leitet weiter — Redirects sind nicht erlaubt",
            )
        if head.status_code == 401:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Kamera: Authentifizierung fehlgeschlagen (401)",
            )
        # 405 = HEAD nicht unterstützt → optimistisch weiterfahren
        if head.status_code != 405 and head.status_code >= 400:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Kamera antwortet mit {head.status_code}",
            )
        ct = head.headers.get("content-type", "")
        if ct:
            # Header-Injection verhindern
            content_type = ct.split("\n")[0].split("\r")[0]

    except HTTPException:
        raise
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Kamera nicht erreichbar: {exc}",
        ) from exc

    # 6. Streaming-Generator (kein follow_redirects)
    async def _stream() -> AsyncGenerator[bytes]:
        async with httpx.AsyncClient(
            timeout=None,
            follow_redirects=False,
        ) as hc:
            try:
                async with hc.stream(
                    "GET",
                    stream_target,
                    auth=auth,
                    headers=pinned_headers,
                    extensions=request_extensions,
                ) as resp:
                    async for chunk in resp.aiter_bytes(chunk_size=8192):
                        yield chunk
            except httpx.RequestError:
                return  # Verbindung unterbrochen — Stream still beenden

    return StreamingResponse(_stream(), media_type=content_type)
