"""Ownership and exactly-once-per-interval checks against migrated PostgreSQL."""

import asyncio
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.services import alert_evaluator_site, device, site_alert_service


async def check_monitoring_boundaries(factory, worker_factory=None):
    worker_factory = worker_factory or factory
    tenants = [uuid4(), uuid4()]
    sites = [uuid4(), uuid4()]
    rules = [uuid4(), uuid4()]
    profile_id = uuid4()
    async with factory.begin() as session:
        for index, (tenant_id, site_id, rule_id) in enumerate(zip(tenants, sites, rules)):
            values = {
                "tenant": tenant_id,
                "site": site_id,
                "rule": rule_id,
                "name": f"monitor-{tenant_id}",
            }
            await session.execute(
                text("INSERT INTO tenants (id, name) VALUES (:tenant, :name)"), values
            )
            await session.execute(
                text("INSERT INTO sites (tenant_id, id, name) VALUES (:tenant, :site, 'site')"),
                values,
            )
            await session.execute(
                text("""
                INSERT INTO devices (tenant_id, site_id, hostname, ip_address, status)
                VALUES (:tenant, :site, 'router', '192.0.2.1', :status)
            """),
                {**values, "status": "online" if index else "offline"},
            )
            await session.execute(
                text("""
                INSERT INTO site_alert_rules (tenant_id, site_id, id, name, rule_type, threshold_value, threshold_unit)
                VALUES (:tenant, :site, :rule, 'offline count', 'device_offline_count', 0, 'count')
            """),
                values,
            )
        await session.execute(
            text("""
            INSERT INTO credential_profiles (id, tenant_id, name, credential_type)
            VALUES (:id, :tenant, 'test', 'routeros')
        """),
            {"id": profile_id, "tenant": tenants[0]},
        )
        await site_alert_service._require_rule_location(session, tenants[0], sites[0], None)
        assert await device._require_credential_profile(session, tenants[0], profile_id)
        for call in (
            site_alert_service._require_rule_location(session, tenants[1], sites[0], None),
            device._require_credential_profile(session, tenants[1], profile_id),
        ):
            with pytest.raises(HTTPException) as exc:
                await call
            assert exc.value.status_code == 404

    async def evaluate(rule):
        async with worker_factory.begin() as session:
            await alert_evaluator_site._evaluate_rule(session, rule, 300)

    await asyncio.gather(evaluate(rules[0]), evaluate(rules[0]), evaluate(rules[1]))
    async with factory.begin() as session:
        events = (
            await session.execute(
                text("""
            SELECT tenant_id, consecutive_hits FROM site_alert_events
            WHERE rule_id IN (:offline, :online)
        """),
                {"offline": rules[0], "online": rules[1]},
            )
        ).all()
        assert events == [(tenants[0], 1)]
        await session.execute(
            text("""
            UPDATE site_alert_rules SET next_evaluation_at = now() WHERE id = :id
        """),
            {"id": rules[0]},
        )
    await evaluate(rules[0])
    async with factory.begin() as session:
        hits = (
            await session.execute(
                text("""
            SELECT consecutive_hits FROM site_alert_events WHERE rule_id = :id
        """),
                {"id": rules[0]},
            )
        ).scalar_one()
        assert hits == 2


@pytest.mark.asyncio
async def test_monitoring_tenant_boundaries(admin_engine, admin_session, service_engine):
    # admin_session runs the shared integration cleanup after the committed transactions.
    await check_monitoring_boundaries(
        async_sessionmaker(admin_engine), async_sessionmaker(service_engine)
    )


@pytest.mark.asyncio
async def test_sector_signal_uses_rule_location(admin_session):
    from types import SimpleNamespace

    tenant_id, site_id, sector_id, device_id = (uuid4() for _ in range(4))
    params = {
        "tenant": tenant_id,
        "name": str(tenant_id),
        "site": site_id,
        "sector": sector_id,
        "device": device_id,
    }
    await admin_session.execute(
        text("INSERT INTO tenants(id, name) VALUES (:tenant, :name)"), params
    )
    await admin_session.execute(
        text("INSERT INTO sites(id,tenant_id,name) VALUES (:site,:tenant,'site')"), params
    )
    await admin_session.execute(
        text(
            "INSERT INTO sectors(id,site_id,tenant_id,name) VALUES (:sector,:site,:tenant,'sector')"
        ),
        params,
    )
    await admin_session.execute(
        text("""
        INSERT INTO devices(id,site_id,sector_id,tenant_id,hostname,ip_address)
        VALUES (:device,:site,:sector,:tenant,'router','192.0.2.15')
    """),
        params,
    )
    await admin_session.execute(
        text("""
        INSERT INTO wireless_registrations(time, device_id, tenant_id, interface, mac_address, signal_strength)
        VALUES (now(),:device,:tenant,'wlan1','00:00:5e:00:53:01',-80)
    """),
        params,
    )
    rule = SimpleNamespace(
        tenant_id=tenant_id,
        site_id=site_id,
        sector_id=sector_id,
        rule_type="sector_signal_avg",
        threshold_value=-70,
    )
    assert await alert_evaluator_site._evaluate_condition(admin_session, rule)
    rule.tenant_id = uuid4()
    assert not await alert_evaluator_site._evaluate_condition(admin_session, rule)


@pytest.mark.asyncio
async def test_service_login_privileges(service_engine):
    import os

    if not os.environ.get("TEST_SERVICE_DATABASE_URL"):
        pytest.skip("requires the separately provisioned service login")
    async with service_engine.connect() as db:
        row = (
            await db.execute(
                text("""
            SELECT rolbypassrls, rolsuper, rolcreatedb, rolcreaterole,
                has_schema_privilege('public', 'CREATE') AS schema_ddl,
                has_table_privilege(current_user, 'users', 'INSERT') AS account_insert,
                has_table_privilege(current_user, 'users', 'TRUNCATE') AS account_truncate,
                has_table_privilege(current_user, 'alembic_version', 'UPDATE') AS migration_update
            FROM pg_roles WHERE rolname = current_user
        """)
            )
        ).one()
        assert row.rolbypassrls and row.account_insert
        assert not any(
            (
                row.rolsuper,
                row.rolcreatedb,
                row.rolcreaterole,
                row.schema_ddl,
                row.account_truncate,
                row.migration_update,
            )
        )
