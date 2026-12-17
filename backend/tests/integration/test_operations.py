from uuid import UUID
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text

from app.routers import operations


@pytest.mark.asyncio
async def test_organization_operations(
    client, test_app, admin_session, auth_headers_factory, create_test_device, monkeypatch
):
    test_app.include_router(operations.router, prefix="/api")
    auth = await auth_headers_factory(admin_session)
    other = await auth_headers_factory(admin_session)
    tenant = UUID(auth["tenant_id"])
    parent = await create_test_device(admin_session, tenant, hostname="Parent")
    child = await create_test_device(admin_session, tenant, hostname="Child")
    outsider = await create_test_device(admin_session, UUID(other["tenant_id"]))
    for device in (parent, child):
        await admin_session.execute(
            text("""INSERT INTO alert_events(tenant_id,device_id,status,metric,severity)
                    VALUES(:t,:d,'firing','offline','critical')"""),
            {"t": tenant, "d": device.id},
        )

    async def snapshot(value):
        return await admin_session.scalar(
            text("""INSERT INTO router_config_snapshots
        (tenant_id,device_id,sha256_hash,config_text) VALUES(:t,:d,:hash,'private') RETURNING id"""),
            {"t": tenant, "d": child.id, "hash": value * 64},
        )

    initial = await snapshot("a")
    await admin_session.execute(
        text("""INSERT INTO config_backup_runs
            (tenant_id,device_id,commit_sha,trigger_type,encryption_tier) VALUES(:t,:d,'fixture','manual',2)"""),
        {"t": tenant, "d": child.id},
    )
    await admin_session.commit()
    path = f"/api/tenants/{tenant}/operations"
    headers = auth["headers"]
    assert (await client.get(path, headers=other["headers"])).status_code == 403
    response = await client.get(path, headers=headers)
    assert response.status_code == 200, response.text
    assert len(response.json()["devices"]) == 2
    assert len(response.json()["incidents"]) == 2
    assert "private" not in response.text

    async def assign(a, b):
        return await client.put(
            f"{path}/{a.id}/dependency", headers=headers, json={"upstream_id": str(b.id)}
        )

    assert (await assign(child, outsider)).status_code == 404
    assert (await assign(child, parent)).status_code == 200
    assert (await assign(parent, child)).status_code == 409
    url = f"{path}/{child.id}/baseline/{initial}"
    assert (await client.put(url, headers=headers)).status_code == 200
    await snapshot("b")
    await admin_session.commit()
    assert (await client.put(url, headers=headers)).status_code == 409
    read = AsyncMock(return_value=b"never return these bytes")
    monkeypatch.setattr(operations, "read_backup_file", read)
    verify = await client.post(f"{path}/{child.id}/verify", headers=headers)
    assert verify.json() == {"verified": True}
    assert read.await_count == 2
    report = (await client.get(path, headers=headers)).json()
    assert len(report["incidents"]) == 1
    assert report["incidents"][0]["root"] == str(parent.id)
    assert report["devices"][0]["drift"] == "Changed"
    assert report["devices"][0]["verified_at"]
    timeline = await client.post(
        path + "/timeline", headers=headers, json={"devices": [str(child.id), str(outsider.id)]}
    )
    assert timeline.status_code == 200, timeline.text
    assert len(timeline.json()) == 2
    assert all(event["device_id"] == str(child.id) for event in timeline.json())

    read.side_effect = RuntimeError("sensitive")
    failure = await client.post(f"{path}/{child.id}/verify", headers=headers)
    assert failure.status_code == 409 and "sensitive" not in failure.text
    after = (await client.get(path, headers=headers)).json()["devices"][0]
    assert after["backup"] == "Verification failed" and not after["verified_at"]
