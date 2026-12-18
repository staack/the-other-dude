import pytest

pytestmark = pytest.mark.integration


async def test_dude_import(client, auth_headers_factory, admin_session):
    auth = await auth_headers_factory(admin_session, role="tenant_admin")
    tenant = str(auth["tenant_id"])
    url = f"/api/tenants/{tenant}/dude"
    h = auth["headers"]
    doc = dict(
        format="tod-dude-v2",
        tenant=tenant,
        devices=[dict(id=1, name="Core", ip="192.0.2.1")],
        maps=[
            dict(
                id=2,
                name="Local",
                nodes=[dict(id=3, ref=1, x=-2, y=5, submap=False)],
                links=[],
                interval=30,
                attempts=3,
                timeout=5,
                notifications=[6],
            )
        ],
        probes=[
            dict(id=4, name="CPU", kind="expression", port=0, oid="", metric="cpu", dialogue=False)
        ],
        services=[dict(id=5, device=1, probe=4, enabled=True, notifications=[])],
        notifications=[
            dict(id=6, name="Lab", kind="email", port=25, enabled=True, transitions=[65538])
        ],
    )
    assert (await client.post(url + "/preview", headers=h, json=doc)).json() == doc
    assert (await client.get(url, headers=h)).json() is None
    for _ in range(2):
        assert (await client.put(url, headers=h, json=doc)).status_code == 200
    other = await auth_headers_factory(admin_session, role="tenant_admin")
    assert (await client.get(url, headers=other["headers"])).status_code == 403
    for bad in (
        dict(doc, tenant=str(other["tenant_id"])),
        dict(doc, notifications=[]),
        dict(doc, probes=[]),
        dict(doc, services=doc["services"] * 2),
        dict(doc, script="ros_command()"),
        dict(
            doc, maps=[dict(doc["maps"][0], links=[dict(id=7, source=3, target=8, interface=None)])]
        ),
    ):
        assert (await client.put(url, headers=h, json=bad)).status_code == 422
    assert (await client.get(url, headers=h)).json() == doc
