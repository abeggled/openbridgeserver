"""Local TRMNL BYOS endpoints for the displays configured in the Admin GUI."""

from __future__ import annotations

import hashlib
import hmac
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Query, Response
from fastapi.responses import JSONResponse

from obs.db.database import get_db
from obs.eink import Display, normalize_mac, page_is_renderable, read_display_settings
from obs.eink_render import DisplayRenderer

_IMAGE_PATH = "/api/trmnl/image"
_NO_CACHE = {"Cache-Control": "no-store"}


def _device_id(header: str) -> str:
    try:
        return normalize_mac(header)
    except ValueError as exc:
        raise HTTPException(400, "TRMNL request requires a MAC address in the ID header") from exc


def create_router(secret: str, renderer: DisplayRenderer) -> APIRouter:
    router = APIRouter(include_in_schema=False)

    def api_key(mac: str) -> str:
        payload = f"obs:trmnl:device:{mac}".encode()
        return hmac.digest(secret.encode(), payload, "sha256").hex()[:32]

    def image_key(mac: str) -> str:
        """Grant access to the image only, so the device key stays out of URLs and access logs."""
        payload = f"obs:trmnl:image:{mac}".encode()
        return hmac.digest(secret.encode(), payload, "sha256").hex()[:32]

    def authenticate(token: str, expected: str) -> None:
        if not hmac.compare_digest(token.encode(), expected.encode()):
            raise HTTPException(403, "Invalid TRMNL device token")

    async def resolve(header: str, *, needs_page: bool = True) -> tuple[Display, str]:
        db = get_db()
        settings = await read_display_settings(db)
        if settings is None or not settings.base_url:
            raise HTTPException(404, "TRMNL is not configured")
        mac = _device_id(header)
        renderer.discard_unconfigured(settings.devices)
        device = next((item for item in settings.devices if item.mac == mac), None)
        if device is None:
            raise HTTPException(403, "TRMNL device is not configured")
        if needs_page and not await page_is_renderable(db, device.page_id):
            raise HTTPException(403, "Visu page is not available for rendering")
        # The firmware omits its headers during setup and when its server address differs from ours.
        return device, f"{settings.base_url}{_IMAGE_PATH}?device={device.mac}&key={image_key(device.mac)}"

    @router.get("/api/setup")
    @router.get("/api/setup/")
    async def setup(device_id: Annotated[str, Header(alias="ID")] = "") -> JSONResponse:
        device, image_url = await resolve(device_id)
        rendered, _ = renderer.get(device, refresh=True)
        return JSONResponse(
            {
                "status": 200,
                "api_key": api_key(device.mac),
                "friendly_id": device.mac[-6:],
                "is_paired": True,
                "image_url": image_url if rendered else "",
                "filename": "obs-setup",
                "message": "Connected to open bridge server",
            },
            headers=_NO_CACHE,
        )

    @router.get("/api/display")
    async def display(
        device_id: Annotated[str, Header(alias="ID")] = "",
        token: Annotated[str, Header(alias="Access-Token")] = "",
        width: Annotated[int | None, Header()] = None,
        height: Annotated[int | None, Header()] = None,
    ) -> JSONResponse:
        device, image_url = await resolve(device_id)
        authenticate(token, api_key(device.mac))
        if (width is not None and width != device.width) or (height is not None and height != device.height):
            raise HTTPException(503, "TRMNL image dimensions do not match the device")
        # Never answer with status 202: the firmware takes it for an unregistered device.
        frame = await renderer.frame(device)
        fingerprint = hashlib.sha256(frame.image.data).hexdigest()[:6]
        return JSONResponse(
            {
                "status": 0,
                "image_url": image_url,
                "image_url_timeout": 30,
                # A constant screen prefix lets the firmware remove earlier versions from flash.
                "filename": f"screen-000000-{fingerprint}-{frame.created_at:010d}",
                "refresh_rate": frame.refresh_rate,
                "reset_firmware": False,
                "update_firmware": False,
                "special_function": "none",
            },
            headers=_NO_CACHE,
        )

    @router.get(_IMAGE_PATH)
    async def image(
        device_id: Annotated[str, Header(alias="ID")] = "",
        token: Annotated[str, Header(alias="Access-Token")] = "",
        url_device: Annotated[str, Query(alias="device")] = "",
        url_key: Annotated[str, Query(alias="key")] = "",
    ) -> Response:
        if url_key:
            device, _ = await resolve(url_device)
            authenticate(url_key, image_key(device.mac))
        else:
            device, _ = await resolve(device_id)
            authenticate(token, api_key(device.mac))
        rendered = renderer.announced(device)
        if rendered is None:
            raise HTTPException(503, "Visu image is not ready")
        return Response(rendered.data, media_type=rendered.media_type, headers=_NO_CACHE)

    @router.post("/api/log")
    @router.post("/api/logs")
    async def logs(
        device_id: Annotated[str, Header(alias="ID")] = "",
        token: Annotated[str, Header(alias="Access-Token")] = "",
    ) -> Response:
        device, _ = await resolve(device_id, needs_page=False)
        authenticate(token, api_key(device.mac))
        return Response(status_code=204)

    return router
