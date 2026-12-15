"""Setup retries must retain the credentials that unlock the existing OpenBao store."""

import base64
import importlib.util
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def setup_mod(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location(
        "tod_setup_bao", Path(__file__).resolve().parents[2] / "setup.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ENV_PROD", tmp_path / ".env.prod")
    return module


def config():
    return dict(
        postgres_db="tod",
        postgres_password="pw",
        app_user_password="app",
        poller_user_password="poll",
        jwt_secret="jwt",
        encryption_key="key",
        admin_email="admin@example.com",
        admin_password="pw",
        app_base_url="https://example.com",
        cors_origins="https://example.com",
    )


@pytest.mark.parametrize(
    "existing",
    [
        "OPENBAO_TOKEN=old-token\nBAO_UNSEAL_KEY=old-key==\n",
        "OPENBAO_TOKEN=\"old-token\"\nBAO_UNSEAL_KEY='old-key=='\n",
    ],
)
def test_retry_keeps_existing_openbao_credentials(setup_mod, existing):
    setup_mod.ENV_PROD.write_text(existing)
    setup_mod.write_env_prod(config())
    saved = setup_mod.ENV_PROD.read_text()
    assert "OPENBAO_TOKEN=old-token\n" in saved
    assert "BAO_UNSEAL_KEY=old-key==\n" in saved
    assert setup_mod.ENV_PROD.stat().st_mode & 0o777 == 0o600


def test_first_run_retains_bootstrap_placeholders(setup_mod):
    setup_mod.write_env_prod(config())
    saved = setup_mod.ENV_PROD.read_text()
    assert "OPENBAO_TOKEN=PLACEHOLDER_RUN_SETUP\n" in saved
    assert "BAO_UNSEAL_KEY=PLACEHOLDER_RUN_SETUP\n" in saved


def test_partial_credentials_never_discard_known_unseal_key(setup_mod):
    setup_mod.ENV_PROD.write_text("OPENBAO_TOKEN=PLACEHOLDER_RUN_SETUP\nBAO_UNSEAL_KEY=old-key\n")
    setup_mod.write_env_prod(config())
    assert "BAO_UNSEAL_KEY=old-key\n" in setup_mod.ENV_PROD.read_text()


def test_bootstrap_start_failure_has_specific_reason(setup_mod, monkeypatch):
    monkeypatch.setattr(
        setup_mod,
        "run_compose",
        MagicMock(side_effect=subprocess.CalledProcessError(1, "docker compose")),
    )
    cfg = {}
    assert not setup_mod.bootstrap_openbao(cfg)
    assert cfg["openbao_error"] == "Starting OpenBao containers failed (CalledProcessError)"


KEY = base64.b64encode(b"k" * 32).decode()
TOKEN = "s.secret-test-token"
HANDOFF = "/run/tod-bootstrap/init.json"
PAYLOAD = json.dumps({"unseal_keys_b64": [KEY], "root_token": TOKEN})


@pytest.fixture
def compose(setup_mod, monkeypatch):
    def run(*args, **kwargs):
        assert kwargs["capture"]
        assert "logs" not in args
        return subprocess.CompletedProcess(args, 0, stdout=PAYLOAD if "cat" in args else "")

    mock = MagicMock(side_effect=run)
    monkeypatch.setattr(setup_mod, "run_compose", mock)
    monkeypatch.setattr(
        setup_mod.subprocess,
        "run",
        MagicMock(return_value=subprocess.CompletedProcess([], 0, stdout="healthy\n")),
    )
    return mock


def test_healthy_existing_store_reuses_retained_credentials(setup_mod, compose):
    setup_mod.ENV_PROD.write_text("OPENBAO_TOKEN=old-token\nBAO_UNSEAL_KEY=old-key\n")
    setup_mod.write_env_prod(config())
    compose.side_effect = [subprocess.CompletedProcess([], 0), subprocess.CompletedProcess([], 1)]
    assert setup_mod.bootstrap_openbao({})
    assert compose.call_args.args == ("exec", "-T", "openbao", "test", "-f", HANDOFF)


def test_private_handoff_and_restart(setup_mod, compose, capsys):
    setup_mod.write_env_prod(config())
    cfg = {}
    assert setup_mod.bootstrap_openbao(cfg)
    assert [c.args for c in compose.call_args_list[1:]] == [
        ("exec", "-T", "openbao", "cat", HANDOFF),
        ("up", "-d", "--force-recreate", "--wait", "--no-deps", "openbao"),
        ("exec", "-T", "openbao", "rm", "-f", HANDOFF),
    ]
    saved = setup_mod.ENV_PROD.read_text()
    assert f"OPENBAO_TOKEN={TOKEN}\n" in saved
    assert f"BAO_UNSEAL_KEY={KEY}\n" in saved
    assert setup_mod.ENV_PROD.stat().st_mode & 0o777 == 0o600
    output = str(capsys.readouterr()) + str(cfg)
    assert TOKEN not in output and KEY not in output


@pytest.mark.parametrize(
    "payload",
    ["invalid", "{}", PAYLOAD.replace(KEY, "short"), PAYLOAD.replace(TOKEN, "s.abc\\nINJECT=yes")],
)
def test_invalid_handoff_kept(setup_mod, compose, payload, capsys):
    setup_mod.write_env_prod(config())
    before = setup_mod.ENV_PROD.read_bytes()
    compose.side_effect = [
        subprocess.CompletedProcess([], 0),
        subprocess.CompletedProcess([], 0, stdout=payload),
    ]
    cfg = {}
    assert not setup_mod.bootstrap_openbao(cfg)
    assert setup_mod.ENV_PROD.read_bytes() == before
    output = str(capsys.readouterr()) + str(cfg)
    assert TOKEN not in output and KEY not in output


def test_conflicting_handoff_retained(setup_mod, compose):
    setup_mod.ENV_PROD.write_text("OPENBAO_TOKEN=existing\nBAO_UNSEAL_KEY=existing\n")
    setup_mod.write_env_prod(config())
    before = setup_mod.ENV_PROD.read_bytes()
    assert not setup_mod.bootstrap_openbao({})
    assert "cat" in compose.call_args.args
    assert setup_mod.ENV_PROD.read_bytes() == before


def test_failed_write_keeps_handoff_and_env(setup_mod, compose, monkeypatch):
    setup_mod.write_env_prod(config())
    before = setup_mod.ENV_PROD.read_bytes()
    monkeypatch.setattr(setup_mod.os, "fsync", MagicMock(side_effect=OSError()))
    assert not setup_mod.bootstrap_openbao({})
    assert "cat" in compose.call_args.args
    assert setup_mod.ENV_PROD.read_bytes() == before
    assert list(setup_mod.ENV_PROD.parent.iterdir()) == [setup_mod.ENV_PROD]


@pytest.mark.parametrize("failed", ["--force-recreate", "rm"])
def test_retry_after_persisted_credentials(setup_mod, compose, failed):
    setup_mod.write_env_prod(config())
    run = compose.side_effect

    def fail_once(*args, **kwargs):
        if failed in args:
            raise subprocess.CalledProcessError(1, "docker")
        return run(*args, **kwargs)

    compose.side_effect = fail_once
    assert not setup_mod.bootstrap_openbao({})
    assert failed in compose.call_args.args
    assert TOKEN in setup_mod.ENV_PROD.read_text()
    compose.side_effect = run
    compose.reset_mock()
    setup_mod.write_env_prod(config())
    assert setup_mod.bootstrap_openbao({})
    assert [c.args[3] for c in compose.call_args_list[1:]] == ["test", "cat", "--wait", "rm"]


def test_backup_restricts_old_permissions(setup_mod):
    env = setup_mod.ENV_PROD
    env.write_text("secret")
    env.chmod(0o644)
    setup_mod.check_existing_env(SimpleNamespace(non_interactive=True))
    (backup,) = env.parent.glob(".env.prod.backup.*")
    assert backup.stat().st_mode & 0o777 == 0o600
    assert backup.read_bytes() == env.read_bytes()
