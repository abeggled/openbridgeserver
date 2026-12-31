"""Saved e-ink display configuration, independent of the device protocol."""

from __future__ import annotations

import hashlib
import re
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, HttpUrl, field_validator, model_validator

from obs.db.database import Database

SETTINGS_KEY = "eink.displays"
MAC_PATTERN = re.compile(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}|[0-9a-f]{12}", re.ASCII | re.IGNORECASE)


def normalize_mac(value: str) -> str:
    value = value.strip()
    if not MAC_PATTERN.fullmatch(value):
        raise ValueError("Invalid MAC address")
    return value.replace(":", "").upper()


class Display(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    mac: str
    protocol: Literal["trmnl"] = "trmnl"
    page_id: UUID
    width: int = Field(default=800, ge=64, le=2400)
    height: int = Field(default=480, ge=64, le=2400)
    aspect_ratio: str = Field(default="native", pattern=r"^(native|[1-9][0-9]?:[1-9][0-9]?)$")
    refresh_rate: int = Field(default=300, ge=60, le=86400)

    @field_validator("mac")
    @classmethod
    def validate_mac(cls, value: str) -> str:
        return normalize_mac(value)

    @field_validator("name", mode="before")
    @classmethod
    def trim_name(cls, value: str) -> str:
        return value.strip() if isinstance(value, str) else value

    def viewport(self) -> tuple[int, int]:
        if self.aspect_ratio == "native":
            return self.width, self.height
        horizontal, vertical = map(int, self.aspect_ratio.split(":"))
        return min(self.width, max(1, self.height * horizontal // vertical)), min(self.height, max(1, self.width * vertical // horizontal))


class DisplaySettings(BaseModel):
    base_url: str | None = None
    devices: list[Display] = Field(default_factory=list, max_length=50)

    @field_validator("base_url")
    @classmethod
    def normalize_url(cls, value: str | None) -> str | None:
        if not value:
            return None
        url = HttpUrl(value)
        if url.path not in (None, "/") or any(part is not None for part in (url.username, url.password, url.query, url.fragment)):
            raise ValueError("Use an HTTP origin without a path, credentials, a query or a fragment")
        return str(url).rstrip("/")

    @model_validator(mode="after")
    def validate_devices(self) -> DisplaySettings:
        if self.devices and not self.base_url:
            raise ValueError("An OBS server address is required for display devices")
        if len({device.mac for device in self.devices}) != len(self.devices):
            raise ValueError("Display MAC addresses must be unique")
        return self


class DisplaySettingsRevision(DisplaySettings):
    """The settings with a fingerprint of the saved state they are based on.

    Sending the revision back lets a save detect that somebody else has changed
    the settings in the meantime. Without one the settings are replaced as sent.
    """

    revision: str | None = None

    @classmethod
    def of(cls, settings: DisplaySettings) -> DisplaySettingsRevision:
        revision = hashlib.sha256(settings.model_dump_json().encode()).hexdigest()
        return cls(base_url=settings.base_url, devices=settings.devices, revision=revision)

    def settings(self) -> DisplaySettings:
        return DisplaySettings(base_url=self.base_url, devices=self.devices)


async def read_display_settings(db: Database) -> DisplaySettings | None:
    row = await db.fetchone("SELECT value FROM app_settings WHERE key = ?", (SETTINGS_KEY,))
    return DisplaySettings.model_validate_json(row["value"]) if row else None


async def page_is_renderable(db: Database, page_id: UUID) -> bool:
    from obs.api.v1.visu import _resolve_access_with_node_overrides

    node = await db.fetchone("SELECT type FROM visu_nodes WHERE id = ?", (str(page_id),))
    if not node or node["type"] != "PAGE":
        return False
    access, _ = await _resolve_access_with_node_overrides(db, str(page_id))
    return access in {"public", "readonly"}
