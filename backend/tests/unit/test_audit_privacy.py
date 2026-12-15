"""Synthetic audit checks for new writes and historical JSON/CSV records."""

import json
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.routers.audit_logs import _decrypt_details_batch
from app.services import audit_service, crypto

SENTINEL = "synthetic-private-value"


@pytest.mark.parametrize(
    "action,original,safe",
    [
        (
            "config_add",
            {"properties": {"secret": SENTINEL}},
            {"properties": {"secret": "[redacted]"}},
        ),
        (
            "config_set",
            {"entry_id": "42", "properties": {"key": SENTINEL}},
            {"entry_id": "42", "properties": {"key": "[redacted]"}},
        ),
        ("config_execute", {"command": SENTINEL}, {"command": "[redacted]"}),
        ("config_remove", {"entry_id": "42"}, {"entry_id": "42"}),
    ],
)
async def test_config_audit_write_and_legacy_export(action, original, safe, monkeypatch):
    tenant = uuid.uuid4()
    db = MagicMock()
    db.execute = AsyncMock()
    encrypt = AsyncMock(return_value="vault:v1:synthetic")
    monkeypatch.setattr(crypto, "encrypt_data_transit", encrypt)
    monkeypatch.setattr(
        crypto, "decrypt_data_transit", AsyncMock(return_value=json.dumps(original))
    )
    before = json.dumps(original)
    await audit_service.log_action(
        db, tenant, uuid.uuid4(), action, details=original, transactional=True
    )
    assert json.loads(encrypt.await_args.args[0]) == safe
    assert encrypt.await_args.args[1] == str(tenant)
    params = db.execute.await_args.args[1]
    assert params["details"] == "{}"
    assert params["encrypted_details"] == "vault:v1:synthetic"
    legacy = [
        {"action": action, "details": original},
        {"action": action, "encrypted_details": "vault:v1:legacy"},
    ]
    assert await _decrypt_details_batch(legacy, str(tenant)) == [safe, safe]
    assert json.dumps(original) == before


@pytest.mark.parametrize("fail", [True, False])
async def test_transit_outage_keeps_event_without_payload(fail, monkeypatch):
    db = MagicMock()
    db.execute = AsyncMock()
    encrypt = AsyncMock(side_effect=RuntimeError(SENTINEL) if fail else None, return_value="")
    monkeypatch.setattr(crypto, "encrypt_data_transit", encrypt)
    log = MagicMock()
    monkeypatch.setattr(audit_service, "logger", log)
    await audit_service.log_action(
        db, uuid.uuid4(), uuid.uuid4(), "change", details={"value": SENTINEL}, transactional=True
    )
    params = db.execute.await_args.args[1]
    assert params["action"] == "change"
    assert params["encrypted_details"] is None
    assert json.loads(params["details"]) == {"details_omitted": "encryption_unavailable"}
    log.warning.assert_called_once()
    assert SENTINEL not in repr(log.warning.call_args)
    assert not log.warning.call_args.kwargs.get("exc_info")
