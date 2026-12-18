from unittest.mock import AsyncMock
from uuid import UUID
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker
from app import database
from app.services import vpn_service, device, snmp_proxy

pytestmark = pytest.mark.integration


async def test_vpn_targets(
    client,
    admin_session,
    create_test_device,
    service_engine,
    auth_headers_factory,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("WIREGUARD_CONFIG_PATH", str(tmp_path))
    monkeypatch.setattr(
        database,
        "AdminAsyncSessionLocal",
        async_sessionmaker(service_engine, expire_on_commit=False),
    )
    auth = await auth_headers_factory(admin_session)
    tid = UUID(auth["tenant_id"])
    h = auth["headers"]
    await vpn_service.setup_vpn(admin_session, tid)
    aliases = set()
    for i in range(2):
        gw = await create_test_device(admin_session, tid)
        peer = await vpn_service.add_peer(admin_session, tid, gw.id)
        url = f"/api/tenants/{tid}/vpn/peers/{peer.id}/targets"
        row = {"name": f"Core-{i}", "address": "192.168.25.11"}
        response = await client.post(url, json=row, headers=h)
        assert response.status_code == 200, response.text
        item = response.json()
        assert item == (await client.post(url, json=row, headers=h)).json()
        assert item["alias"] not in aliases
        aliases.add(item["alias"])
        assert item["alias"] + "/32" in (tmp_path / "wg_confs" / "wg0.conf").read_text()
        assert len(item["apply"]) == 8
        assert (
            await client.post(url, json=dict(row, address="10.10.1.9"), headers=h)
        ).status_code == 422
    other = await auth_headers_factory(admin_session)
    assert (await client.get(url, headers=other["headers"])).status_code == 403
    viewer = await auth_headers_factory(admin_session, existing_tenant_id=tid, role="viewer")
    assert (await client.get(url, headers=viewer["headers"])).status_code == 403
    path = url + "/" + item["id"]
    probe = AsyncMock(return_value={"sys_object_id": "1.3.6", "sys_name": "Core"})
    monkeypatch.setattr(snmp_proxy, "snmp_discover", probe)
    monkeypatch.setattr(
        device, "encrypt_credentials_transit", AsyncMock(return_value="vault:v1:fixture")
    )
    resp = await client.post(
        path + "/probe", headers=h, json={"community": "fixture", "enroll": True}
    )
    assert resp.status_code == 200, resp.text
    assert "fixture" not in resp.text
    assert probe.call_args.args[0] == item["alias"]
    did = UUID(resp.json()["device_id"])
    assert (
        await admin_session.scalar(
            text("SELECT upstream_id FROM devices WHERE id=:id"), {"id": did}
        )
    ) == gw.id
    bindings = await client.get(f"/api/tenants/{tid}/dude/bindings", headers=h)
    assert bindings.json() == [
        dict(device_id=str(did), address=item["address"], alias=item["alias"])
    ]
    from app.services import alert_evaluator

    monkeypatch.setattr(alert_evaluator, "AdminAsyncSessionLocal", database.AdminAsyncSessionLocal)
    assert not await alert_evaluator._vpn_parent_firing(str(did), str(tid))
    await admin_session.execute(
        text("""INSERT INTO alert_events(id,device_id,tenant_id,status,severity,metric,message,fired_at,is_flapping)
        VALUES(gen_random_uuid(),:id,:t,'firing','critical','offline','test',now(),false)"""),
        {"id": gw.id, "t": tid},
    )
    await admin_session.commit()
    assert await alert_evaluator._vpn_parent_firing(str(did), str(tid))
    assert not await alert_evaluator._vpn_parent_firing(str(did), other["tenant_id"])
    assert (await client.delete(path, headers=h)).status_code == 409
    await admin_session.execute(text("DELETE FROM devices WHERE id=:d"), {"d": did})
    await admin_session.commit()
    assert (await client.delete(path, headers=h)).status_code == 204
    assert item["alias"] + "/32" not in (tmp_path / "wg_confs" / "wg0.conf").read_text()
