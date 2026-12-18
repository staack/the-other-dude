"""Import a sanitized monitoring layout, independent of active polling and delivery."""

from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from app.database import get_db
from app.middleware.rbac import require_scope, require_tenant_admin_or_above
from app.middleware.tenant_context import CurrentUser, get_current_user
from app.routers.devices import _check_tenant_access
from app.schemas.dude import ImportDocument

router = APIRouter(prefix="/tenants/{tenant_id}/dude", tags=["topology"])


@router.get("", dependencies=[require_scope("devices:read")])
async def read(
    tenant_id: UUID,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ImportDocument | None:
    await _check_tenant_access(user, tenant_id, db)
    return await db.scalar(
        text("SELECT document FROM dude_imports WHERE tenant_id=:tenant"), {"tenant": tenant_id}
    )


@router.post(
    "/preview",
    dependencies=[Depends(require_tenant_admin_or_above), require_scope("devices:write")],
)
async def preview(
    tenant_id: UUID,
    document: ImportDocument,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ImportDocument:
    await _check_tenant_access(user, tenant_id, db)
    if document.tenant != tenant_id:
        raise HTTPException(422, "Wrong organization")
    if len(document.model_dump_json().encode()) > 2097152:
        raise HTTPException(413, "Import exceeds 2 MiB")
    return document


@router.put(
    "", dependencies=[Depends(require_tenant_admin_or_above), require_scope("devices:write")]
)
async def save(
    document: ImportDocument = Depends(preview), db: AsyncSession = Depends(get_db)
) -> ImportDocument:
    await db.execute(
        text("""INSERT INTO dude_imports (tenant_id,document) VALUES (:tenant,CAST(:doc AS jsonb))
        ON CONFLICT (tenant_id) DO UPDATE SET document=excluded.document"""),
        {"tenant": document.tenant, "doc": document.model_dump_json()},
    )
    return document


@router.get("/bindings", dependencies=[require_scope("devices:read")])
async def bindings(
    tenant_id: UUID,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Link saved original addresses with enrolled devices, never by private IP alone."""
    await _check_tenant_access(user, tenant_id, db)
    result = await db.execute(
        text("""SELECT v.address,v.alias,v.device_id FROM vpn_targets v
        JOIN devices d ON d.id=v.device_id AND d.tenant_id=v.tenant_id AND d.ip_address=v.alias
        WHERE v.tenant_id=:t"""),
        {"t": tenant_id},
    )
    return [dict(row) for row in result.mappings()]
