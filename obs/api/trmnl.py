"""Local TRMNL BYOS endpoints for a single prepared image."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Response
from fastapi.responses import JSONResponse

from obs.config import TrmnlSettings

_IMAGE_PATH = "/api/trmnl/image"
_MAX_IMAGE_BYTES = 750_000
_MAC_ADDRESS = re.compile(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}|[0-9a-f]{12}", re.ASCII | re.IGNORECASE)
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
    if not _MAC_ADDRESS.fullmatch(header):
        raise HTTPException(400, "TRMNL request requires a MAC address in the ID header")
    return header.replace(":", "").upper()


def create_router(settings: TrmnlSettings, secret: str) -> APIRouter:
    router = APIRouter(include_in_schema=False)
    image_url = f"{settings.base_url}{_IMAGE_PATH}"

    def api_key(mac: str) -> str:
        payload = f"obs:trmnl:device:{mac}".encode()
        return hmac.digest(secret.encode(), payload, "sha256").hex()[:32]

    def authenticate(device: str, token: str) -> None:
        expected = api_key(_device_id(device))
        if not hmac.compare_digest(token.encode(), expected.encode()):
            raise HTTPException(403, "Invalid TRMNL device token")

    @router.get("/api/setup")
    @router.get("/api/setup/")
    def setup(device: Annotated[str, Header(alias="ID")] = "") -> JSONResponse:
        mac = _device_id(device)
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
    def display(
        device: Annotated[str, Header(alias="ID")] = "",
        token: Annotated[str, Header(alias="Access-Token")] = "",
        width: Annotated[int | None, Header()] = None,
        height: Annotated[int | None, Header()] = None,
    ) -> JSONResponse:
        authenticate(device, token)
        screen = _read_screen(settings.image_path)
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
                "refresh_rate": settings.refresh_rate,
                "reset_firmware": False,
                "update_firmware": False,
                "special_function": "none",
            },
            headers=_NO_CACHE,
        )

    @router.get(_IMAGE_PATH)
    def image() -> Response:
        screen = _read_screen(settings.image_path)
        return Response(screen.data, media_type=screen.media_type, headers=_NO_CACHE)

    @router.post("/api/log")
    @router.post("/api/logs")
    def logs(
        device: Annotated[str, Header(alias="ID")] = "",
        token: Annotated[str, Header(alias="Access-Token")] = "",
    ) -> Response:
        authenticate(device, token)
        return Response(status_code=204)

    return router
