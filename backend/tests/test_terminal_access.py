"""Exercise the actual fleet route dependencies without a live inventory."""

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.database import get_db
from app.middleware.tenant_context import CurrentUser, get_current_user
from app.routers.metrics import router


@pytest.mark.parametrize(
    "scopes, same_org, expected",
    [
        (["alerts:read"], True, 403),
        (["devices:read"], False, 403),
        (["devices:read"], True, 200),
    ],
)
def test_fleet_summary_permissions(scopes, same_org, expected):
    tenant = uuid4()
    user = CurrentUser(uuid4(), tenant if same_org else uuid4(), "api_key", scopes)
    app = FastAPI()
    app.include_router(router, prefix="/api")
    db = AsyncMock()
    result = MagicMock()
    result.mappings.return_value.all.return_value = []
    db.execute.return_value = result
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = lambda: db

    with TestClient(app) as client:
        response = client.get(f"/api/tenants/{tenant}/fleet/summary")
    assert response.status_code == expected
    assert db.execute.await_count == int(expected == 200)
