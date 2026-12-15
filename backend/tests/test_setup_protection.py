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
