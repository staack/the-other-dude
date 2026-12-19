"""Centralized audit logging service.

Provides a fire-and-forget ``log_action`` coroutine that inserts a row into
the ``audit_logs`` table.  Uses raw SQL INSERT (not ORM) for minimal overhead.

The function is wrapped in a try/except so that a logging failure **never**
breaks the parent operation.

Phase 30: When details are non-empty, they are encrypted via OpenBao Transit
(per-tenant data key) and stored in encrypted_details. The plaintext details
column is set to '{}' for column compatibility. If Transit encryption fails
(e.g., OpenBao unavailable), record only the event metadata and an omission marker.

By default log_action uses an independent admin session for calls made after a
commit. Callers holding resource row locks must pass transactional=True to write
in their own transaction. A savepoint keeps a failed audit insert from aborting
the edit. Independent inserts use a bounded lock wait.
"""

import json
import uuid
from typing import Any, Optional

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = structlog.get_logger("audit")


def redact_config_details(action: str, details: dict[str, Any]) -> dict[str, Any]:
    """Keep audit field names without persisting or re-exporting RouterOS values."""
    if action == "device_update" and isinstance(details.get("changes"), dict):
        return {
            **details,
            "changes": {
                key: "[redacted]"
                if any(
                    word in key.lower()
                    for word in ("password", "private_key", "community", "secret", "passphrase")
                )
                else value
                for key, value in details["changes"].items()
            },
        }
    if action == "config_execute" and "command" in details:
        return {**details, "command": "[redacted]"}
    if action in {"config_add", "config_set"} and "properties" in details:
        properties = details["properties"]
        names = properties if isinstance(properties, dict) else {}
        return {**details, "properties": dict.fromkeys(names, "[redacted]")}
    return details


async def log_action(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: Optional[uuid.UUID],
    action: str,
    resource_type: Optional[str] = None,
    resource_id: Optional[str] = None,
    device_id: Optional[uuid.UUID] = None,
    details: Optional[dict[str, Any]] = None,
    ip_address: Optional[str] = None,
    transactional: bool = False,
) -> None:
    """Best-effort audit insert, optionally atomic with the caller's edit.

    Transactional entries persist only if the caller commits. Default entries
    self-commit for callers that already completed their operation.
    """
    try:
        from app.database import AdminAsyncSessionLocal

        details_dict = redact_config_details(action, details or {})
        details_json = "{}"
        encrypted_details: Optional[str] = None

        # Attempt Transit encryption for non-empty details
        if details_dict:
            try:
                from app.services.crypto import encrypt_data_transit

                encrypted_details = await encrypt_data_transit(
                    json.dumps(details_dict), str(tenant_id)
                )
                if not encrypted_details:
                    raise ValueError("Transit returned no ciphertext")
            except Exception:
                # Never put the original payload or exception text in the DB or logs.
                details_json = json.dumps({"details_omitted": "encryption_unavailable"})
                logger.warning(
                    "audit_transit_encryption_failed",
                    action=action,
                    tenant_id=str(tenant_id),
                )
                encrypted_details = None

        async def insert(audit_db: AsyncSession) -> None:
            await audit_db.execute(
                text(
                    "INSERT INTO audit_logs "
                    "(tenant_id, user_id, action, resource_type, resource_id, "
                    "device_id, details, encrypted_details, ip_address) "
                    "VALUES (:tenant_id, :user_id, :action, :resource_type, "
                    ":resource_id, :device_id, CAST(:details AS jsonb), "
                    ":encrypted_details, :ip_address)"
                ),
                {
                    "tenant_id": str(tenant_id),
                    # None for entries the system writes on its own account.
                    "user_id": str(user_id) if user_id else None,
                    "action": action,
                    "resource_type": resource_type,
                    "resource_id": resource_id,
                    "device_id": str(device_id) if device_id else None,
                    "details": details_json,
                    "encrypted_details": encrypted_details,
                    "ip_address": ip_address,
                },
            )

        if transactional:
            async with db.begin_nested():
                await insert(db)
        else:
            async with AdminAsyncSessionLocal() as audit_db:
                await audit_db.execute(text("SET LOCAL lock_timeout = '5s'"))
                await insert(audit_db)
                await audit_db.commit()
    except Exception as exc:
        logger.warning(
            "audit_log_insert_failed",
            action=action,
            tenant_id=str(tenant_id),
            error_type=type(exc).__name__,
        )
