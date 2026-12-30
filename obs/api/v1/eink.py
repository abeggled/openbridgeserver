"""Admin configuration for e-ink displays."""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError

from obs.api.audit import AuditLogWriter, build_audit_context
from obs.api.auth import get_admin_user
from obs.config import get_settings
from obs.db.database import Database, get_db
from obs.eink import SETTINGS_KEY, DisplaySettings, page_is_renderable, read_display_settings

router = APIRouter(tags=["eink"])


@router.get("/eink-displays", response_model=DisplaySettings)
async def get_eink_displays(db: Database = Depends(get_db), _admin: str = Depends(get_admin_user)) -> DisplaySettings:
    settings = await read_display_settings(db)
    if settings is not None:
        return settings
    try:
        return DisplaySettings(base_url=get_settings().trmnl.base_url)
    except ValidationError:
        # The YAML address may contain a path, which managed displays do not support.
        return DisplaySettings()


@router.put("/eink-displays", response_model=DisplaySettings)
async def update_eink_displays(
    body: DisplaySettings, request: Request, db: Database = Depends(get_db), _admin: str = Depends(get_admin_user)
) -> DisplaySettings:
    async with db.transaction():
        for page_id in {device.page_id for device in body.devices}:
            if not await page_is_renderable(db, page_id):
                raise HTTPException(422, "Display pages must exist and permit anonymous read access")
        await db.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)", (SETTINGS_KEY, body.model_dump_json()))
        writer = AuditLogWriter(db, build_audit_context(request, _admin))
        await writer.write_contract("PUT", "/api/v1/system/eink-displays", resource_id="global", commit=False)
    return body
