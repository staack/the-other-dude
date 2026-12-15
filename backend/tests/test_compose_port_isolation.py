"""Check effective port bindings without running containers or using real secrets."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
INTERNAL = {"postgres": [5432], "redis": [6379], "nats": [4222, 8222], "openbao": [8200]}


@pytest.mark.parametrize("overlay", ["override", "prod", "staging"])
def test_compose_port_isolation(tmp_path, overlay):
    if (
        not shutil.which("docker")
        or subprocess.run(["docker", "compose", "version"], capture_output=True).returncode
    ):
        pytest.skip("requires Docker Compose v2")

    # Render copies so a local .env or .env.prod is never read or logged.
    files = ["docker-compose.yml", f"docker-compose.{overlay}.yml"]
    command = ["docker", "compose", "-p", "tod-port-test"]
    for name in files:
        shutil.copyfile(ROOT / name, tmp_path / name)
        command += ["-f", name]
    for filename in (".env", ".env.prod", ".env.staging"):
        (tmp_path / filename).write_text(
            "BAO_UNSEAL_KEY=private-key\nOPENBAO_TOKEN=private-token\nJWT_SECRET_KEY=private-jwt\n"
        )
    env = {
        "DATABASE_URL": "postgresql+asyncpg://postgres:fixture@postgres:5432/tod",
        "TOD_SERVICE_DATABASE_URL": "postgresql+asyncpg://tod_service:fixture@postgres:5432/tod",
        "NATS_API_PASSWORD": "synthetic-api",
        "NATS_POLLER_PASSWORD": "synthetic-poller",
        "PATH": os.environ["PATH"],
        "HOME": str(Path.home()),
    }
    for name in (
        "STAGING_APP_PASSWORD",
        "STAGING_POLLER_PASSWORD",
        "WINBOX_WORKER_TOKEN",
        "JWT_SECRET_KEY",
        "POLLER_DATABASE_URL",
        "CREDENTIAL_ENCRYPTION_KEY",
        "BAO_UNSEAL_KEY",
        "OPENBAO_TOKEN",
    ):
        env[name] = "test-value"

    raw = subprocess.check_output(
        [*command, "config", "--format", "json"], env=env, cwd=tmp_path, text=True, timeout=30
    )
    services = json.loads(raw)["services"]
    assert services["api"]["environment"]["DATABASE_URL"] == env["TOD_SERVICE_DATABASE_URL"]
    assert services["api"]["environment"]["SYNC_DATABASE_URL"] == ""
    assert services["migrate"]["environment"]["DATABASE_URL"] == env["DATABASE_URL"]
    assert services["api"]["depends_on"]["migrate"]["condition"] == "service_completed_successfully"
    probe = services["nats-ready"]
    assert probe["image"] == services["redis"]["image"]
    assert probe["healthcheck"]["test"][0] == "CMD"
    assert probe["healthcheck"]["test"][-1].startswith("http://nats:8222/healthz")
    assert set(probe["depends_on"]) == {"nats"}
    for name in ("api", "poller"):
        assert services[name]["depends_on"]["nats-ready"]["condition"] == "service_healthy"
    for role in ("api", "poller"):
        service = services[role]
        environment = service["environment"]
        assert not environment.get("BAO_UNSEAL_KEY")
        assert not environment.get("OPENBAO_TOKEN")
        assert environment["OPENBAO_TOKEN_FILE"] == "/run/tod-transit/token"
        assert service["depends_on"]["openbao"]["condition"] == "service_healthy"
        mounts = [v for v in service["volumes"] if v["target"].startswith("/run/tod")]
        assert len(mounts) == 1 and mounts[0]["source"] == "bao_" + role
        assert mounts[0]["read_only"]
    assert "JWT_SECRET_KEY" not in services["poller"]["environment"]
    assert "JWT_SECRET_KEY" not in services["openbao"]["environment"]
    if overlay == "prod":
        for source in ("scripts/init-postgres-prod.sql", "docker-data/postgres-init/init.sql"):
            if source.startswith("docker-data/"):
                env["TOD_INIT_SQL_PATH"] = "./" + source
                raw = subprocess.check_output(
                    [*command, "config", "--format", "json"],
                    env=env,
                    cwd=tmp_path,
                    text=True,
                    timeout=30,
                )
            mounts = json.loads(raw)["services"]["postgres"]["volumes"]
            init = [m for m in mounts if m["target"] == "/docker-entrypoint-initdb.d/init.sql"]
            assert len(init) == 1
            assert (
                init[0]["read_only"]
                and Path(init[0]["source"]).resolve() == (tmp_path / source).resolve()
            )

    for name, ports in INTERNAL.items():
        actual = [
            (port.get("host_ip"), int(port["published"]), port["target"])
            for port in services[name].get("ports", [])
        ]
        expected = [("127.0.0.1", p, p) for p in ports] if overlay == "override" else []
        assert sorted(actual) == expected, name
