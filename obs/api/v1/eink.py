"""Admin configuration for e-ink displays."""

from fastapi import APIRouter, Depends, HTTPException, Request

from obs.api.audit import AuditLogWriter, build_audit_context
from obs.api.auth import get_admin_user
from obs.db.database import Database, get_db
from obs.eink import SETTINGS_KEY, DisplaySettings, DisplaySettingsRevision, page_is_renderable, read_display_settings

router = APIRouter(tags=["eink"])


async def _current(db: Database) -> DisplaySettingsRevision:
    return DisplaySettingsRevision.of(await read_display_settings(db) or DisplaySettings())


@router.get("/eink-displays", response_model=DisplaySettingsRevision)
async def get_eink_displays(db: Database = Depends(get_db), _admin: str = Depends(get_admin_user)) -> DisplaySettingsRevision:
    return await _current(db)


@router.put("/eink-displays", response_model=DisplaySettingsRevision)
async def update_eink_displays(
    body: DisplaySettingsRevision, request: Request, db: Database = Depends(get_db), _admin: str = Depends(get_admin_user)
) -> DisplaySettingsRevision:
    settings = body.settings()
    async with db.transaction():
        if body.revision is not None and body.revision != (await _current(db)).revision:
            raise HTTPException(409, "Display settings changed; reload before saving")
        for page_id in {device.page_id for device in body.devices}:
            if not await page_is_renderable(db, page_id):
                raise HTTPException(422, "Display pages must exist and permit anonymous read access")
        await db.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)", (SETTINGS_KEY, settings.model_dump_json()))
        writer = AuditLogWriter(db, build_audit_context(request, _admin))
        await writer.write_contract("PUT", "/api/v1/system/eink-displays", resource_id="global", commit=False)
    return DisplaySettingsRevision.of(settings)
