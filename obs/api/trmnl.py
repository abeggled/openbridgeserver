"""Local TRMNL BYOS endpoints for a single prepared image."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Response
from fastapi.responses import JSONResponse

from obs.config import TrmnlSettings
from obs.db.database import Database, get_db
from obs.eink import Display, DisplaySettings, normalize_mac, page_is_renderable, read_display_settings
from obs.eink_render import DisplayRenderer

_IMAGE_PATH = "/api/trmnl/image"
_MAX_IMAGE_BYTES = 750_000
_NO_CACHE = {"Cache-Control": "no-store"}


@dataclass(frozen=True)
class Screen:
    data: bytes
    media_type: str
    width: int
    height: int
    filename: str


def _read_screen(path: Path) -> Screen:
    try:
        with path.open("rb") as image:
            data = image.read(_MAX_IMAGE_BYTES + 1)
            modified = int(os.fstat(image.fileno()).st_mtime)
    except OSError as exc:
        raise HTTPException(503, "TRMNL image is unavailable") from exc

    if len(data) > _MAX_IMAGE_BYTES:
        raise HTTPException(503, "TRMNL image exceeds the size limit")

    if len(data) >= 62 and data.startswith(b"BM"):
        width, height, planes, depth, compression = struct.unpack_from("<iiHHI", data, 18)
        pixel_offset = struct.unpack_from("<I", data, 10)[0]
        if (width, height, planes, depth, compression) != (800, 480, 1, 1, 0) or (
            pixel_offset != 62 or len(data) != 48_062 or struct.unpack_from("<I", data, 14)[0] != 40
        ):
            raise HTTPException(503, "TRMNL requires an uncompressed 800 × 480 one-bit BMP")
        media_type = "image/bmp"
    elif len(data) >= 45 and data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"):
        width, height = struct.unpack_from(">II", data, 16)
        if not width or not height or not data.endswith(b"\x00\x00\x00\x00IEND\xaeB`\x82"):
            raise HTTPException(503, "TRMNL PNG is incomplete or invalid")
        media_type = "image/png"
    else:
        raise HTTPException(503, "TRMNL image must be a prepared BMP or PNG")

    fingerprint = hashlib.sha256(data).hexdigest()[:6]
    # A constant screen prefix lets the firmware remove earlier versions from flash.
    filename = f"screen-000000-{fingerprint}-{modified:010d}"
    return Screen(data, media_type, width, height, filename)


def _device_id(header: str) -> str:
    try:
        return normalize_mac(header)
    except ValueError as exc:
        raise HTTPException(400, "TRMNL request requires a MAC address in the ID header") from exc


async def _managed_settings() -> tuple[Database | None, DisplaySettings | None]:
    try:
        db = get_db()
    except RuntimeError:
        return None, None
    return db, await read_display_settings(db)


def create_router(settings: TrmnlSettings, secret: str, renderer: DisplayRenderer) -> APIRouter:
    router = APIRouter(include_in_schema=False)

    def api_key(mac: str) -> str:
        payload = f"obs:trmnl:device:{mac}".encode()
        return hmac.digest(secret.encode(), payload, "sha256").hex()[:32]

    def authenticate(mac: str, token: str) -> None:
        if not hmac.compare_digest(token.encode(), api_key(mac).encode()):
            raise HTTPException(403, "Invalid TRMNL device token")

    async def resolve(device: str, *, needs_page: bool = True) -> tuple[str, str, Display | None]:
        db, managed = await _managed_settings()
        base_url = settings.base_url if managed is None else managed.base_url
        if not base_url:
            raise HTTPException(404, "TRMNL is not configured")
        mac = _device_id(device)
        profile = None
        if managed is not None:
            renderer.discard_unconfigured(managed.devices)
            profile = next((item for item in managed.devices if item.mac == mac), None)
            if profile is None:
                raise HTTPException(403, "TRMNL device is not configured")
            if needs_page and not await page_is_renderable(db, profile.page_id):
                raise HTTPException(403, "Visu page is not available for rendering")
        return mac, f"{base_url}{_IMAGE_PATH}", profile

    @router.get("/api/setup")
    @router.get("/api/setup/")
    async def setup(device: Annotated[str, Header(alias="ID")] = "") -> JSONResponse:
        mac, image_url, profile = await resolve(device)
        if profile is not None:
            rendered, _ = renderer.get(profile, refresh=True)
            if rendered is None:
                image_url = ""
        return JSONResponse(
            {
                "status": 200,
                "api_key": api_key(mac),
                "friendly_id": mac[-6:],
                "is_paired": True,
                "image_url": image_url,
                "filename": "obs-setup",
                "message": "Connected to open bridge server",
            },
            headers=_NO_CACHE,
        )

    @router.get("/api/display")
    async def display(
        device: Annotated[str, Header(alias="ID")] = "",
        token: Annotated[str, Header(alias="Access-Token")] = "",
        width: Annotated[int | None, Header()] = None,
        height: Annotated[int | None, Header()] = None,
    ) -> JSONResponse:
        mac, image_url, profile = await resolve(device)
        authenticate(mac, token)
        refresh_rate = settings.refresh_rate
        if profile is None:
            screen = await asyncio.to_thread(_read_screen, settings.image_path)
        else:
            refresh_rate = profile.refresh_rate
            if (width is not None and width != profile.width) or (height is not None and height != profile.height):
                raise HTTPException(503, "TRMNL image dimensions do not match the device")
            rendered, created_at = renderer.get(profile, refresh=True)
            if rendered is None:
                return JSONResponse({"status": 202, "refresh_rate": 60}, headers=_NO_CACHE)
            fingerprint = hashlib.sha256(rendered.data).hexdigest()[:6]
            screen = Screen(rendered.data, rendered.media_type, profile.width, profile.height, f"screen-000000-{fingerprint}-{created_at:010d}")
        if (width is not None and width != screen.width) or (height is not None and height != screen.height):
            raise HTTPException(503, "TRMNL image dimensions do not match the device")
        if (screen.width, screen.height) == (800, 480) and len(screen.data) > 90_000:
            raise HTTPException(503, "TRMNL OG image exceeds 90000 bytes")
        return JSONResponse(
            {
                "status": 0,
                "image_url": image_url,
                "image_url_timeout": 30,
                "filename": screen.filename,
                "refresh_rate": refresh_rate,
                "reset_firmware": False,
                "update_firmware": False,
                "special_function": "none",
            },
            headers=_NO_CACHE,
        )

    @router.get(_IMAGE_PATH)
    async def image(device: Annotated[str, Header(alias="ID")] = "", token: Annotated[str, Header(alias="Access-Token")] = "") -> Response:
        _, managed = await _managed_settings()
        if managed is None:
            if not settings.base_url:
                raise HTTPException(404, "TRMNL is not configured")
            screen = await asyncio.to_thread(_read_screen, settings.image_path)
            return Response(screen.data, media_type=screen.media_type, headers=_NO_CACHE)
        mac, _, profile = await resolve(device)
        authenticate(mac, token)
        rendered, _ = renderer.get(profile, refresh=False)
        if rendered is None:
            raise HTTPException(503, "Visu image is not ready")
        return Response(rendered.data, media_type=rendered.media_type, headers=_NO_CACHE)

    @router.post("/api/log")
    @router.post("/api/logs")
    async def logs(
        device: Annotated[str, Header(alias="ID")] = "",
        token: Annotated[str, Header(alias="Access-Token")] = "",
    ) -> Response:
        mac, _, _ = await resolve(device, needs_page=False)
        authenticate(mac, token)
        return Response(status_code=204)

    return router
