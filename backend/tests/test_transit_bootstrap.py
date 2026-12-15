"""Offline checks of the Compose startup script with synthetic OpenBao responses."""

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "infrastructure/openbao/init.sh"


@pytest.fixture
def start(tmp_path):
    for service in ("api", "poller"):
        (tmp_path / f"tod-{service}").mkdir()
    bao = tmp_path / "bao"
    bao.write_text(
        """#!/bin/sh
case "$1 $2" in
    "status -format=json") echo "$STATUS"; exit 2 ;;
    "operator init")
        echo initialized >> calls
        printf '%s\\n' '{"unseal_keys_b64": [' ' "secret-key"' '], "ignored": 1,' '"root_token": "secret-root"}' ;;
    "write sys/unseal") test "$3" = key=- && test "$(cat)" = secret-key ;;
    "secrets enable") test "$BAO_TOKEN" = secret-root ;;
    "policy write") cat > "$3" ;;
    "token create")
        test "$BAO_TOKEN" = secret-root || exit 1
        echo "secret-$3" ;;
    *) exit 1 ;;
esac
"""
    )
    bao.chmod(0o755)
    wget = tmp_path / "wget"
    wget.write_text("#!/bin/sh\nexit 0\n")
    wget.chmod(0o755)
    sleep = tmp_path / "sleep"
    sleep.write_text("#!/bin/sh\nexit 1\n")
    sleep.chmod(0o755)

    def run(status='{"initialized":false,"sealed":true}', **extra):
        result = subprocess.run(
            ["sh", str(SCRIPT)],
            cwd=tmp_path,
            text=True,
            env={
                "PATH": f"{tmp_path}:{os.environ['PATH']}",
                "TOD_RUN_DIR": str(tmp_path),
                "STATUS": status,
                **extra,
            },
            capture_output=True,
            timeout=5,
        )
        assert "secret-" not in result.stdout + result.stderr
        return result.returncode

    return run


def test_bootstrap_resume_and_restart(tmp_path, start):
    assert start() == 0
    pending = tmp_path / "tod-bootstrap/init.json"
    assert pending.stat().st_mode & 0o777 == 0o600
    assert pending.parent.stat().st_mode & 0o777 == 0o700
    assert start() != 0
    sealed = '{"initialized": true, "sealed": true}'
    assert start(sealed) == 0
    assert start(sealed, BAO_TOKEN="wrong") != 0
    pending.unlink()
    assert start(sealed) != 0
    assert start(sealed, BAO_TOKEN="secret-root", BAO_UNSEAL_KEY="secret-key") == 0
    assert (tmp_path / "calls").read_text().splitlines() == ["initialized"]
    for role in ("api", "poller"):
        path = tmp_path / f"tod-{role}/token"
        assert path.read_text().strip() == f"secret--policy={role}-policy"
        policy = (tmp_path / f"{role}-policy").read_text()
        assert "delete" not in policy and "transit/*" not in policy
        assert ("transit/keys/" in policy) == (role == "api")


def test_uncertain_storage_never_initialized(tmp_path, start):
    assert start("garbage") != 0
    assert start(BAO_UNSEAL_KEY="secret-key") != 0
    assert start(BAO_TOKEN="secret-root") != 0
    assert not (tmp_path / "calls").exists()


@pytest.mark.asyncio
async def test_service_rereads_token_without_fallback(monkeypatch, tmp_path):
    from app.services.openbao_service import OpenBaoTransitService, settings

    path = tmp_path / "token"
    monkeypatch.setattr(settings, "OPENBAO_TOKEN_FILE", str(path))
    monkeypatch.setattr(settings, "OPENBAO_TOKEN", "unused")
    service = OpenBaoTransitService()
    try:
        for token in ("one", "two"):
            path.write_text(token)
            client = await service._get_client()
            assert client.headers["X-Vault-Token"] == token
        path.write_text("bad\nvalue")
        with pytest.raises(ValueError):
            await service._get_client()
        path.unlink()
        with pytest.raises(OSError):
            await service._get_client()
    finally:
        await service.close()
