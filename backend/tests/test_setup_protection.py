"""Check the installer without network access or real container ownership changes."""

import errno
import importlib.util
import socket
import stat
from pathlib import Path
from unittest.mock import MagicMock, call

import pytest


@pytest.fixture
def wizard(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[2] / "setup.py"
    spec = importlib.util.spec_from_file_location("setup_protection", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(module, "ENV_PROD", tmp_path / ".env.prod")
    monkeypatch.setattr(module, "INIT_SQL_PROD", tmp_path / module.INIT_SQL_RELATIVE)
    return module


def test_preflight_uses_transports_and_reports_udp_conflicts(wizard, monkeypatch):
    factory = MagicMock()
    probe = factory.return_value.__enter__.return_value
    probe.bind.side_effect = [None, None, OSError(errno.EADDRINUSE, "in use")]
    monkeypatch.setattr(socket, "socket", factory)
    monkeypatch.setattr(wizard, "warn", MagicMock())
    wizard.check_ports()
    assert factory.call_args_list == [
        call(socket.AF_INET, socket.SOCK_STREAM),
        call(socket.AF_INET, socket.SOCK_STREAM),
        call(socket.AF_INET, socket.SOCK_DGRAM),
    ]
    probe.bind.assert_called_with(("0.0.0.0", 51820))
    wizard.warn.assert_called_once_with("Port 51820 (WireGuard (UDP)) is already in use")


def test_sql_installation_private_parent_and_container_readability(wizard, tmp_path):
    sql = wizard.INIT_SQL_PROD
    sql.parent.mkdir(parents=True)
    sql.parent.chmod(0o755)
    target = tmp_path / "original"
    target.write_text("untouched")
    sql.symlink_to(target)
    wizard.write_init_sql_prod(
        dict(app_user_password="fake", poller_user_password="demo", postgres_db="tod")
    )
    assert target.read_text() == "untouched"
    assert stat.S_IMODE(sql.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(sql.stat().st_mode) == 0o644
    assert "CREATE ROLE app_user" in sql.read_text()
    assert list(sql.parent.iterdir()) == [sql]


def test_wireguard_permissions_are_directory_only(wizard, monkeypatch, tmp_path):
    shared = tmp_path / "docker-data/wireguard/wg_confs"
    shared.mkdir(parents=True)
    private = shared / "wg0.conf"
    private.touch(mode=0o600)
    chown = MagicMock()
    monkeypatch.setattr(wizard.os, "chown", chown)
    # macOS filesystems can discard setgid on directories. Assert the exact
    # request as well as effective access bits on the filesystem under test.
    chmod = MagicMock(side_effect=wizard.os.chmod)
    monkeypatch.setattr(wizard.os, "chmod", chmod)
    wizard.prepare_data_dirs()
    assert any(c.args[:2] == (shared, 0o2770) for c in chmod.call_args_list)
    chown.assert_any_call(shared, 1000, 1001)
    assert stat.S_IMODE(shared.stat().st_mode) & 0o777 == 0o770
    assert stat.S_IMODE(private.stat().st_mode) == 0o600


@pytest.mark.parametrize(
    "proxy,suffix",
    [
        ("apache", ".conf"),
        ("nginx", ".conf"),
        ("traefik", ".yaml"),
        ("haproxy", ".cfg"),
        ("caddy", ".caddy"),
    ],
)
def test_proxy_drafts_are_private_and_noninteractive(wizard, proxy, suffix, capsys):
    args = wizard._build_parser().parse_args(
        [
            "--non-interactive",
            "--domain",
            "demo.example.org",
            "--proxy",
            proxy,
            "--generate-postgres-password",
        ]
    )
    config = {}
    wizard.wizard_database(config, args)
    wizard.wizard_admin(config, args)
    wizard.wizard_domain(config, args)
    wizard.wizard_reverse_proxy(config, args)
    draft = Path(config["proxy_path"])
    assert draft.parent == wizard.PROJECT_ROOT / "proxy-drafts"
    assert draft.suffix == suffix
    assert stat.S_IMODE(draft.stat().st_mode) == 0o600
    content = draft.read_text()
    assert "YOUR_TOD_HOST" not in content and "tod.example.com" not in content
    assert "demo.example.org" in content and "127.0.0.1" in content
    wizard.wizard_reverse_proxy(config, args)
    assert Path(config["proxy_path"]) != draft and draft.read_text() == content
    text = capsys.readouterr().out
    for key in ["postgres_password", "app_user_password", "poller_user_password", "admin_password"]:
        assert config[key][:8] not in text
        assert config[key][:8] not in wizard.mask_secret(config[key])


def test_unattended_setup_checks_domain_and_existing_installation(wizard):
    args = wizard._build_parser().parse_args(
        [
            "--non-interactive",
            "--generate-postgres-password",
            "--domain",
            "bad host",
            "--proxy",
            "nginx",
        ]
    )
    with pytest.raises(SystemExit):
        wizard.wizard_domain({}, args)
    with pytest.raises(SystemExit):
        wizard.wizard_reverse_proxy({"app_base_url": "http://demo.example.org"}, args)
    wizard.ENV_PROD = wizard.PROJECT_ROOT / ".env.prod"
    wizard.ENV_PROD.touch()
    with pytest.raises(SystemExit):
        wizard.wizard_database({}, args)


def test_health_timeout_is_not_success(wizard, monkeypatch, capsys):
    clock = MagicMock()
    clock.time.side_effect = [0, 61]
    monkeypatch.setattr(wizard, "time", clock)
    assert wizard.health_check({}) is False
    output = capsys.readouterr().out
    assert "Setup Complete" not in output
    assert "logs winbox-worker" in output


def test_unattended_lan_address_needs_no_https_proxy(wizard):
    args = wizard._build_parser().parse_args(
        [
            "--non-interactive",
            "--no-https",
            "--domain",
            "192.0.2.1:3000",
        ]
    )
    config = {}
    wizard.wizard_domain(config, args)
    wizard.wizard_reverse_proxy(config, args)
    assert config["app_base_url"] == "http://192.0.2.1:3000"
    assert not config["proxy_configured"]


def test_diagnostics_require_consent_and_never_send_exception_text(wizard, monkeypatch):
    connection = MagicMock()
    monkeypatch.setattr(wizard.http.client, "HTTPSConnection", connection)
    sender = wizard.SetupTelemetry()
    sender.step("wizard", "failure", error_message="sensitive text")
    connection.assert_not_called()
    monkeypatch.setattr(wizard, "_TELEMETRY_TOKEN", "synthetic")
    monkeypatch.setattr(wizard, "_collect_environment", lambda: {})
    monkeypatch.setattr(wizard, "_get_app_version", lambda: ("test", "test"))
    connection.return_value.getresponse.return_value.__enter__.return_value.status = 204
    sender.enable()
    sender.step("wizard", "failure", error_message="sensitive text", error_code="ValueError")
    connection.assert_called_once_with("telemetry.theotherdude.net", timeout=10)
    request = connection.return_value.request.call_args
    assert request.args == ("POST", "/api/v1/ingest")
    assert request.kwargs["headers"]["Authorization"] == "Bearer synthetic"
    body = request.kwargs["body"]
    assert b"sensitive text" not in body and b"ValueError" in body


def test_installer_rejects_symlink_before_chown(wizard, tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    outside.mkdir()
    path = wizard.PROJECT_ROOT / wizard.API_WRITABLE_DIRS[0]
    path.parent.mkdir(exist_ok=True, parents=True)
    path.symlink_to(outside, target_is_directory=True)
    chown = MagicMock()
    monkeypatch.setattr(wizard.os, "chown", chown)
    with pytest.raises(PermissionError):
        wizard.prepare_data_dirs()
    chown.assert_not_called()
