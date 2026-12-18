"""Exercise the release gate offline without pushing an image or using a token."""

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
VERSION = (ROOT / "VERSION").read_text().strip()
FLOW = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
VERIFY = FLOW["jobs"]["verify"]
PUBLISH = FLOW["jobs"]["publish"]
STEPS = VERIFY["steps"]
SERVICES = ["api", "poller", "frontend", "winbox-worker"]


def step(name):
    return next(s["run"] for s in STEPS if s.get("name") == name)


def shell(script, **env):
    return subprocess.run(
        ["bash", "-c", script], env={**os.environ, **env}, cwd=ROOT, text=True, capture_output=True
    )


def test_release_separates_publication_and_verifies_inputs():
    assert FLOW["permissions"] == {}
    assert VERIFY["permissions"] == {"contents": "read"}
    assert PUBLISH["permissions"] == {"packages": "write"}
    assert PUBLISH["needs"] == "verify"
    assert PUBLISH["if"] == "github.event_name == 'push' && github.ref_type == 'tag'"
    for item in STEPS + PUBLISH["steps"]:
        if "uses" in item:
            assert re.search(r"@[0-9a-f]{40}$", item["uses"])
        if "run" in item:
            subprocess.run(["bash", "-n"], input=item["run"], text=True, check=True)
    assert all("continue-on-error" not in s and "if" not in s for s in STEPS)
    scripts = "\n".join(s.get("run", "") for s in STEPS)
    assert "docker push" not in scripts and "docker login" not in scripts
    assert (
        scripts.index("trivy image") < scripts.index("smoke_test.sh") < scripts.index("docker save")
    )
    assert scripts.index("-t tod-frontend:release .") < scripts.index(
        "tod-frontend:release nginx -t"
    )
    assert FLOW["env"]["SERVICES"].split() == SERVICES
    assert all(f"-t tod-{service}:release " in scripts for service in SERVICES)
    publish = "\n".join(s.get("run", "") for s in PUBLISH["steps"])
    assert "docker build" not in publish
    assert (
        publish.index("sha256sum --check")
        < publish.index("docker load")
        < publish.index("docker push")
    )


def test_ci_exercises_deployment_database_and_openbao_versions():
    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]
    chart = yaml.safe_load((ROOT / "infrastructure/helm/values.yaml").read_text())
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    for name in ("postgres", "openbao", "redis", "wireguard"):
        image = chart[name]["image"]
        assert services[name]["image"] == f"{image['repository']}:{image['tag']}"
        assert services[name]["image"] == f"tod-local/{name}:{VERSION}"
        recipe = ROOT / "infrastructure/dependencies" / services[name]["build"]["dockerfile"]
        for line in recipe.read_text().splitlines():
            if line.startswith("FROM "):
                assert re.search(r"@sha256:[0-9a-f]{64}$", line.split()[1])
    assert services["nats-ready"]["image"] == services["redis"]["image"]
    for job in (VERIFY, ci["build"], ci["backend-test"]):
        steps = "\n".join(item.get("run", "") for item in job["steps"])
        assert "infrastructure/dependencies/Dockerfile.$service" in steps
        assert f"tod-local/$service:{VERSION}" in steps


def test_release_tag_must_match_version(tmp_path):
    version = (ROOT / "VERSION").read_text().strip()
    output = tmp_path / "output"
    for tag in ["vlatest", "v1/other", "v0.0.0-mismatch", f"v{version}-rc1", f"v{version}\nx=y"]:
        result = shell(
            step("Validate stable release tag"),
            GITHUB_EVENT_NAME="push",
            GITHUB_REF_NAME=tag,
            GITHUB_OUTPUT=str(output),
        )
        assert result.returncode and not output.exists()
    result = shell(
        step("Validate stable release tag"),
        GITHUB_REF_NAME="v" + version,
        GITHUB_OUTPUT=str(output),
    )
    assert result.returncode == 0, result.stderr
    assert output.read_text() == f"version={version}\n"


DEPENDENCIES = ["postgres", "redis", "openbao", "prometheus", "wireguard", "mailpit"]
IMAGES = [f"tod-{s}:release" for s in SERVICES] + [f"tod-local/{s}:{VERSION}" for s in DEPENDENCIES]


def test_release_scans_all_local_compose_dependencies():
    dependencies = set()
    for filename in ("docker-compose.yml", "docker-compose.observability.yml"):
        services = yaml.safe_load((ROOT / filename).read_text())["services"]
        for name, service in services.items():
            if service.get("build", {}).get("context") == "./infrastructure/dependencies":
                assert service["image"] == f"tod-local/{name}:{VERSION}"
                assert (
                    ROOT / service["build"]["context"] / service["build"]["dockerfile"]
                ).is_file()
                dependencies.add(name)
    assert dependencies == set(DEPENDENCIES)


@pytest.mark.parametrize("failure", [None, *IMAGES])
def test_release_collects_every_scan_and_blocks_any_failure(failure):
    result = shell(
        'trivy() { echo "$*"; [[ "${!#}" != "$FAIL_IMAGE" ]]; }\n' + step("Scan all local images"),
        SERVICES=FLOW["env"]["SERVICES"],
        FAIL_IMAGE=failure or "",
    )
    assert result.returncode == int(failure is not None)
    assert result.stdout.splitlines() == [
        "image --image-src docker --scanners vuln,secret --severity HIGH,CRITICAL "
        f"--exit-code 1 {name}"
        for name in IMAGES
    ]


def test_publish_targets_version_before_latest():
    script = PUBLISH["steps"][-1]["run"]
    result = shell(
        'docker() { case "$1" in login) cat >/dev/null ;; push) echo "$2" ;; esac; }\n' + script,
        **FLOW["env"],
        VERSION=VERSION,
        GHCR_TOKEN="fixture",
        GITHUB_ACTOR="fixture",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        f"{FLOW['env']['IMAGE_PREFIX']}/{name}:{tag}"
        for tag in (VERSION, "latest")
        for name in SERVICES
    ]
