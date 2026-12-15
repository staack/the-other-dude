"""Offline chart checks using synthetic values, Helm and PyYAML."""

import json
import subprocess
from pathlib import Path

import yaml

CHART = Path(__file__).resolve().parents[1]
EXTERNAL = {
    "enabled": False,
    "externalUrl": "postgresql+asyncpg://admin:synthetic@db/tod",
    "externalServiceUrl": "postgresql+asyncpg://tod_service:synthetic@db/tod",
    "externalAppUrl": "postgresql+asyncpg://app_user:synthetic@db/tod",
    "externalPollerUrl": "postgres://poller_user:synthetic@db/tod",
}


def render(values, error=None):
    values = {
        **values,
        "nats": {
            "apiPassword": "synthetic-api",
            "pollerPassword": "synthetic-poller",
            "externalPollerUrl": "nats://poller:synthetic@bus",
            **values.get("nats", {}),
        },
    }
    result = subprocess.run(
        ["helm", "template", "tod", str(CHART), "-f", "-"],
        input=yaml.safe_dump(values),
        capture_output=True,
        text=True,
        timeout=30,
    )
    if error:
        assert result.returncode and error in result.stderr, result.stderr
        assert "synthetic" not in result.stderr
        return
    result.check_returncode()
    docs = {}
    for doc in yaml.safe_load_all(result.stdout):
        if not doc:
            continue
        if doc["kind"] != "Secret":
            assert "synthetic" not in str(doc)
        docs[doc["kind"], doc["metadata"]["name"]] = doc
    return docs


def refs(container):
    return {
        item["name"]: item["valueFrom"]["secretKeyRef"]
        for item in container["env"]
        if "secretKeyRef" in item.get("valueFrom", {})
    }


def check():
    bundled = render(
        {
            "secrets": {
                k: "synthetic@+ /%"
                for k in (
                    "dbPassword",
                    "dbAppPassword",
                    "dbServicePassword",
                    "dbPollerPassword",
                )
            },
            "redis": {"enabled": False, "externalUrl": "redis://:synthetic@cache/0"},
            "nats": {"enabled": False, "externalUrl": "nats://user:synthetic@bus"},
        }
    )
    external = render({"postgres": EXTERNAL})
    for docs in (bundled, external):
        config = docs["ConfigMap", "tod"]
        for key in ("TOD_VPN_SITE_ROUTES", "NOTIFICATION_DESTINATIONS"):
            assert json.loads(config["data"][key]) == {}
            assert key not in config["metadata"]
        paths = docs["Ingress", "tod"]["spec"]["rules"][0]["http"]["paths"]
        assert "/metrics" not in [p["path"] for p in paths]
        data = docs["Secret", "tod-secrets"]["stringData"]
        assert "BAO_UNSEAL_KEY" not in data and "OPENBAO_TOKEN" not in data
        api = docs["Deployment", "tod-api"]["spec"]["template"]["spec"]
        poller = docs["Deployment", "tod-poller"]["spec"]["template"]["spec"]
        api_env, poll_env = refs(api["containers"][0]), refs(poller["containers"][0])
        assert api_env["APP_USER_DATABASE_URL"]["key"] == "APP_USER_DATABASE_URL"
        assert api_env["DATABASE_URL"]["key"] == "DATABASE_URL"
        assert poll_env["DATABASE_URL"]["key"] == "POLLER_DATABASE_URL"
        assert "APP_USER_DATABASE_URL" not in poll_env
        assert api_env["OPENBAO_TOKEN"]["name"] == "tod-openbao-api"
        assert poll_env["OPENBAO_TOKEN"]["name"] == "tod-openbao-poller"
        migration = next(c for c in api["initContainers"] if c["name"] == "migrations")
        assert refs(migration)["DATABASE_URL"]["key"] == "MIGRATION_DATABASE_URL"
        assert refs(migration)["TOD_SERVICE_DATABASE_URL"]["key"] == "DATABASE_URL"
        assert "MIGRATION_DATABASE_URL" not in api_env
        wg = docs["Deployment", "tod-wireguard"]["spec"]["template"]["spec"]
        assert not wg["containers"][0]["securityContext"]["privileged"]
        assert not any("hostPath" in v for v in wg["volumes"])

    assert (
        "synthetic%40%2B%20%2F%25"
        in bundled["Secret", "tod-secrets"]["stringData"]["DATABASE_URL"]
    )
    postgres = bundled["StatefulSet", "tod-postgres"]["spec"]["template"]["spec"][
        "containers"
    ][0]
    for probe in ("startupProbe", "readinessProbe", "livenessProbe"):
        assert postgres[probe]["exec"]["command"][:3] == [
            "pg_isready",
            "-h",
            "127.0.0.1",
        ]
    assert (
        postgres["startupProbe"]["periodSeconds"]
        * postgres["startupProbe"]["failureThreshold"]
        >= 240
    )
    data = external["Secret", "tod-secrets"]["stringData"]
    assert data["DATABASE_URL"] == EXTERNAL["externalServiceUrl"]
    assert data["MIGRATION_DATABASE_URL"] == EXTERNAL["externalUrl"]
    assert data["APP_USER_DATABASE_URL"] == EXTERNAL["externalAppUrl"]
    assert data["POLLER_DATABASE_URL"] == EXTERNAL["externalPollerUrl"]
    for key in (
        "externalAppUrl",
        "externalPollerUrl",
        "externalServiceUrl",
        "externalUrl",
    ):
        render({"postgres": {**EXTERNAL, key: ""}}, f"postgres.{key}")
    render(
        {"postgres": {**EXTERNAL, "externalAppUrl": EXTERNAL["externalUrl"]}},
        "distinct",
    )
    render(
        {"postgres": {**EXTERNAL, "externalPollerUrl": "postgres://admin@db/tod"}},
        "distinct",
    )
    render({"secrets": {"openbaoToken": "synthetic"}}, "Remove secrets.openbaoToken")
    render(
        {"openbao": {"apiTokenSecret": "same", "pollerTokenSecret": "same"}}, "distinct"
    )
    print("Bundled and external renders passed, invalid configurations rejected.")


if __name__ == "__main__":
    check()
