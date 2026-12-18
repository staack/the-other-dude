"""An administrator explicitly selects each host before any network contact."""

from ipaddress import IPv4Address
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from app.database import get_db
from app.middleware.rbac import require_human
from app.middleware.tenant_context import CurrentUser
from app.models.vpn import VpnPeer
from app.models.device import Device
from app.routers.vpn import _check_tenant_access, _can_disclose_peer_keys
from app.schemas.device import DeviceCreate
from app.services import vpn_service as vpn, snmp_proxy, device
from app.services.vpn_targets import allocate, commands, validate_target
from app.config import settings


async def context(
    tenant_id: UUID,
    peer_id: UUID,
    user: CurrentUser = Depends(require_human),
    db: AsyncSession = Depends(get_db),
):
    await _check_tenant_access(user, tenant_id, db)
    if not _can_disclose_peer_keys(user):
        raise HTTPException(403, "Administrator required")
    config = await vpn.get_vpn_config(db, tenant_id)
    peer = await db.scalar(
        select(VpnPeer).where(VpnPeer.id == peer_id, VpnPeer.tenant_id == tenant_id)
    )
    if not config or not peer:
        raise HTTPException(404, "Peer unavailable")
    return config, peer


router = APIRouter(prefix="/tenants/{tenant_id}/vpn/peers/{peer_id}/targets", tags=["vpn"])


class Host(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=128, pattern=r"^[^\p{Cc}\p{Cf}]+$")
    address: IPv4Address


class Probe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    community: SecretStr = Field(min_length=1, max_length=255)
    enroll: bool = False


def enabled(config, peer):
    if not config.is_enabled or not peer.is_enabled:
        raise HTTPException(409, "Enable the VPN peer first")


def display(config, row):
    return {**row, **commands(config.subnet, row["alias"], row["address"])}


@router.get("")
async def targets(ctx=Depends(context), db: AsyncSession = Depends(get_db)):
    config, peer = ctx
    rows = await db.execute(
        text("SELECT * FROM vpn_targets WHERE peer_id=:p ORDER BY name"), {"p": peer.id}
    )
    return [display(config, row) for row in rows.mappings()]


@router.post("")
async def reserve(data: Host, ctx=Depends(context), db: AsyncSession = Depends(get_db)):
    config, peer = ctx
    enabled(config, peer)
    await vpn.lock_allocation(db, config.tenant_id)
    existing = (
        (
            await db.execute(
                text("SELECT * FROM vpn_targets WHERE peer_id=:p AND address=:ip"),
                {"p": peer.id, "ip": str(data.address)},
            )
        )
        .mappings()
        .first()
    )
    if existing:
        if data.name != existing["name"]:
            raise HTTPException(409, "This gateway already has a mapping for that address")
        result = display(config, existing)
        await vpn._commit_and_sync(db)
        return result
    used = await vpn.used_addresses(db, config.tenant_id)
    try:
        target = validate_target(data.address)
        alias = allocate(config.subnet, used)
    except ValueError as e:
        raise HTTPException(422, str(e))
    row = (
        (
            await db.execute(
                text("""INSERT INTO vpn_targets(tenant_id,peer_id,name,address,alias)
        VALUES (:t,:p,:n,:a,:v) RETURNING *"""),
                dict(t=config.tenant_id, p=peer.id, n=data.name, a=target, v=alias),
            )
        )
        .mappings()
        .one()
    )
    result = display(config, row)
    await vpn._commit_and_sync(db)
    return result


@router.post("/{target_id}/probe")
async def probe(
    target_id: UUID, data: Probe, ctx=Depends(context), db: AsyncSession = Depends(get_db)
):
    config, peer = ctx
    enabled(config, peer)
    row = (
        (
            await db.execute(
                text("SELECT * FROM vpn_targets WHERE peer_id=:p AND id=:id FOR UPDATE"),
                dict(p=peer.id, id=target_id),
            )
        )
        .mappings()
        .first()
    )
    if not row:
        raise HTTPException(404, "Unknown target")
    result = await snmp_proxy.snmp_discover(
        row["alias"], site_ping=True, community=data.community.get_secret_value()
    )
    if result.get("error") or not result.get("sys_object_id"):
        if not data.enroll:
            return dict(
                ping=result.get("ping"),
                error="No SNMP response. Check peer, firewall and credentials.",
            )
        raise HTTPException(502, "Could not verify SNMP before enrollment")
    device_id = row["device_id"]
    if data.enroll and not device_id:
        if await db.scalar(
            select(Device.id).where(
                Device.tenant_id == config.tenant_id,
                (Device.ip_address == row["alias"]) | (Device.hostname == row["name"]),
            )
        ):
            raise HTTPException(409, "Device name or alias already in use")
        gateway = await db.get(Device, peer.device_id)
        created = await device.create_device(
            db,
            config.tenant_id,
            DeviceCreate(
                hostname=row["name"],
                ip_address=row["alias"],
                device_type="snmp",
                snmp_version="v2c",
                community=data.community.get_secret_value(),
            ),
            settings.get_encryption_key_bytes(),
        )
        device_id = created.id
        await db.execute(
            text(
                "UPDATE devices SET upstream_id=:parent,site_id=:site WHERE id=:id AND tenant_id=:t"
            ),
            dict(parent=gateway.id, site=gateway.site_id, id=device_id, t=config.tenant_id),
        )
        await db.execute(
            text("UPDATE vpn_targets SET device_id=:d WHERE id=:id"),
            dict(d=device_id, id=target_id),
        )
    return dict(
        device_id=device_id,
        ping=result.get("ping"),
        sys_name=result.get("sys_name"),
        sys_object_id=result["sys_object_id"],
    )


@router.delete("/{target_id}", status_code=204)
async def remove(target_id: UUID, ctx=Depends(context), db: AsyncSession = Depends(get_db)):
    _, peer = ctx
    deleted = await db.scalar(
        text(
            "DELETE FROM vpn_targets WHERE id=:id AND peer_id=:p AND device_id IS NULL RETURNING id"
        ),
        dict(id=target_id, p=peer.id),
    )
    if not deleted:
        raise HTTPException(409, "Remove the enrolled device first or refresh targets")
    await vpn._commit_and_sync(db)
