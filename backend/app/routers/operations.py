"""Organization operator decisions and inspection endpoints."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db, set_tenant_context
from app.middleware.rbac import require_tenant_admin_or_above
from app.middleware.tenant_context import CurrentUser
from app.services.audit_service import log_action
from app.services.backup_service import read_backup_file
from app.services.operations import TIMELINE, fleet


async def authorize(
    tenant_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_tenant_admin_or_above),
):
    if not user.is_super_admin and user.tenant_id != tenant_id:
        raise HTTPException(403, "Organization access denied")
    await set_tenant_context(db, str(tenant_id))
    return user


router = APIRouter(prefix="/tenants/{tenant_id}/operations", dependencies=[Depends(authorize)])


@router.get("")
async def overview(
    tenant_id: UUID, minutes: int = Query(5, ge=1, le=1440), db: AsyncSession = Depends(get_db)
):
    return await fleet(db, tenant_id, minutes)


class Timeline(BaseModel):
    devices: list[UUID]


@router.post("/timeline")
async def timeline(tenant_id: UUID, body: Timeline, db: AsyncSession = Depends(get_db)):
    if not 1 <= len(body.devices) <= 10000:
        raise HTTPException(422, "Choose between 1 and 10000 devices")
    result = await db.execute(TIMELINE, {"tenant": tenant_id, "ids": body.devices})
    return [dict(row) for row in result.mappings()]


class Dependency(BaseModel):
    upstream_id: UUID | None


async def audit(db, user, tenant_id, device_id, action, reference):
    await log_action(
        db,
        tenant_id,
        user.user_id,
        action,
        device_id=device_id,
        resource_type="device",
        resource_id=str(reference) if reference else None,
        transactional=True,
    )


@router.put("/{device_id}/dependency")
async def dependency(
    tenant_id: UUID,
    device_id: UUID,
    body: Dependency,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(authorize),
):
    # Serialize edits to the same graph so concurrent assignments cannot form cycles.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"), {"key": str(tenant_id)}
    )
    parents = dict(
        (
            await db.execute(
                text("SELECT id,upstream_id FROM devices WHERE tenant_id=:tenant"),
                {"tenant": tenant_id},
            )
        ).all()
    )
    if device_id not in parents or (body.upstream_id and body.upstream_id not in parents):
        raise HTTPException(404, "Device unavailable")
    current = body.upstream_id
    seen = {device_id}
    while current:
        if current in seen:
            raise HTTPException(409, "This upstream assignment would create a loop")
        seen.add(current)
        current = parents[current]
    await db.execute(
        text("UPDATE devices SET upstream_id=:up WHERE tenant_id=:tenant AND id=:id"),
        {"tenant": tenant_id, "id": device_id, "up": body.upstream_id},
    )
    await audit(db, user, tenant_id, device_id, "dependency_changed", body.upstream_id)
    return {"upstream_id": body.upstream_id}


@router.put("/{device_id}/baseline/{snapshot_id}")
async def baseline(
    tenant_id: UUID,
    device_id: UUID,
    snapshot_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(authorize),
):
    saved = await db.scalar(
        text("""
        UPDATE devices d SET approved_config_hash=s.sha256_hash, config_approved_at=now()
        FROM (SELECT id,sha256_hash FROM router_config_snapshots
              WHERE device_id=:id AND tenant_id=:tenant ORDER BY collected_at DESC,id DESC LIMIT 1) s
        WHERE d.id=:id AND d.tenant_id=:tenant AND s.id=:snapshot RETURNING d.id
    """),
        {"tenant": tenant_id, "id": device_id, "snapshot": snapshot_id},
    )
    if not saved:
        raise HTTPException(
            409, "Snapshot unavailable or changed. Review the latest snapshot first."
        )
    await audit(db, user, tenant_id, device_id, "config_baseline_approved", snapshot_id)
    return {"approved": True}


@router.post("/{device_id}/verify")
async def verify(
    tenant_id: UUID,
    device_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(authorize),
):
    row = (
        await db.execute(
            text("""SELECT commit_sha,encryption_tier FROM config_backup_runs
        WHERE device_id=:id AND tenant_id=:tenant ORDER BY created_at DESC LIMIT 1"""),
            {"tenant": tenant_id, "id": device_id},
        )
    ).first()
    if not row or row.encryption_tier != 2:
        raise HTTPException(409, "No current Transit-protected backup to verify")
    try:
        for binary in (False, True):
            if not await read_backup_file(
                db, str(tenant_id), str(device_id), row.commit_sha, binary=binary
            ):
                raise ValueError("Empty backup")
    except Exception:
        # Commit a failed result too. Never keep showing an old successful check.
        await db.execute(
            text("""UPDATE devices SET verified_backup_sha=:sha,backup_verified_at=NULL
                WHERE id=:id AND tenant_id=:tenant"""),
            {"id": device_id, "tenant": tenant_id, "sha": row.commit_sha},
        )
        await audit(db, user, tenant_id, device_id, "backup_verification_failed", row.commit_sha)
        return JSONResponse(
            status_code=409,
            content={"detail": "Cannot open both files. Check OpenBao and backup storage."},
        )
    await db.execute(
        text("""UPDATE devices SET verified_backup_sha=:sha,backup_verified_at=now()
        WHERE id=:id AND tenant_id=:tenant"""),
        {"id": device_id, "tenant": tenant_id, "sha": row.commit_sha},
    )
    await audit(db, user, tenant_id, device_id, "backup_decryption_verified", row.commit_sha)
    return {"verified": True}
