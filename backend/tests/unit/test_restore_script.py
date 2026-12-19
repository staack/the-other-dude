"""Pre-flight checks and the post-reset script for a history restore.

A history restore resets the router and runs a stored export on the empty
configuration. These tests cover the two decisions made before that happens:
whether the export would bring TOD's own access back, and what the router is
told to run. The exports are the lab routers' (RouterOS 7.23.7 CHR).
"""

import pytest

from app.services.restore_script import (
    CarriedCertificate,
    RestoreFacts,
    build_run_script,
    build_stage_script,
    certificate_references,
    comparable,
    issuers_first,
    logical_lines,
    management_problems,
    prepare_export,
    safe_name,
    sections,
)

EXPORT = """# 2026-12-19 07:30:07 by RouterOS 7.23.7
# system id = G91O6O+kWGA
#
/interface ethernet
set [ find default-name=ether1 ] disable-running-check=no
/user group
add name=tod policy="ssh,read,api,!local,!telnet,!ftp,!reboot,!write,!poli\\
    cy,!test,!winbox,!password,!web,!sniff,!sensitive,!romon,!rest-api"
/ip address
add address=172.31.251.11/24 interface=ether1 network=172.31.251.0
/ip dhcp-client
add interface=ether1 name=client1
/ip route
add gateway=172.31.251.1
/ip service
set api-ssl certificate=api2
/system identity
set name=r-a
"""


def _facts(**overrides):
    values = dict(
        mgmt_ip="172.31.251.11",
        source_ip="172.31.251.129",
        current_export=EXPORT,
        certificates={"api", "api2", "local-ca"},
        routeros_major=7,
    )
    values.update(overrides)
    return RestoreFacts(**values)


def _with(old: str, new: str) -> str:
    assert old in EXPORT
    return EXPORT.replace(old, new)


def test_the_running_export_is_restorable():
    assert management_problems(EXPORT, _facts()) == []


def test_continuation_lines_join_inside_a_word():
    line = next(line for line in logical_lines(EXPORT) if line.startswith("add name=tod"))
    assert "!policy,!test" in line
    assert sections(EXPORT)["/system identity"] == ["set name=r-a"]


def test_refuses_an_export_without_tod_s_address():
    export = _with("address=172.31.251.11/24", "address=10.9.9.1/24")
    problems = management_problems(export, _facts())
    assert any("does not configure 172.31.251.11" in p for p in problems)


def test_a_disabled_address_does_not_count():
    export = _with("add address=172.31.251.11/24", "add disabled=yes address=172.31.251.11/24")
    assert any("does not configure" in p for p in management_problems(export, _facts()))


def test_refuses_when_tod_is_off_link_and_the_route_is_gone():
    export = _with("/ip route\nadd gateway=172.31.251.1\n", "")
    export = export.replace("/ip dhcp-client\nadd interface=ether1 name=client1\n", "")
    problems = management_problems(export, _facts(source_ip="10.0.0.5"))
    assert problems == ["the backup has no route back to TOD (10.0.0.5)"]


def test_on_link_needs_no_route():
    export = _with("/ip route\nadd gateway=172.31.251.1\n", "")
    assert management_problems(export, _facts()) == []


def test_a_specific_route_or_a_dhcp_default_route_is_enough():
    specific = _with("add gateway=172.31.251.1", "add dst-address=10.0.0.0/8 gateway=172.31.251.1")
    specific = specific.replace("/ip dhcp-client\nadd interface=ether1 name=client1\n", "")
    assert management_problems(specific, _facts(source_ip="10.0.0.5")) == []
    dhcp_only = _with("/ip route\nadd gateway=172.31.251.1\n", "")
    assert management_problems(dhcp_only, _facts(source_ip="10.0.0.5")) == []


def test_changed_routes_with_an_unknown_source_are_refused():
    export = _with("add gateway=172.31.251.1", "add gateway=172.31.251.254")
    problems = management_problems(export, _facts(source_ip=None))
    assert any("cannot confirm a route back" in p for p in problems)


def test_a_dynamic_management_address_only_passes_unchanged():
    # TOD reaches the router on a leased or translated address.
    facts = _facts(mgmt_ip="198.51.100.7")
    assert management_problems(EXPORT, facts) == []
    moved = _with("add gateway=172.31.251.1", "add gateway=172.31.251.254")
    assert any("does not configure statically" in p for p in management_problems(moved, facts))


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("set ssh disabled=yes", "disables the SSH service"),
        ("set ssh port=2222", "SSH service on port 2222; TOD uses 22"),
        ("set ssh address=10.0.0.0/8", "limits the SSH service to 10.0.0.0/8"),
        ("set api-ssl disabled=yes certificate=api2", "disables the API-SSL service"),
        ("set api-ssl certificate=api2 port=9999", "API-SSL service on port 9999"),
        ("set api-ssl certificate=api2 address=10.0.0.0/8", "limits the API-SSL service"),
    ],
)
def test_refuses_services_tod_could_not_use(line, expected):
    export = _with("set api-ssl certificate=api2", f"set api-ssl certificate=api2\n{line}")
    problems = management_problems(export, _facts())
    assert any(expected in p for p in problems), problems


def test_an_ssh_restriction_that_includes_tod_is_accepted():
    export = _with(
        "set api-ssl certificate=api2",
        "set api-ssl certificate=api2\nset ssh address=172.31.251.0/24,10.0.0.0/8",
    )
    assert management_problems(export, _facts()) == []


def test_a_service_line_equal_to_the_running_one_is_accepted():
    # Port 2222 is what the router runs now, and TOD is connected through it.
    running = _with(
        "set api-ssl certificate=api2",
        "set api-ssl certificate=api2\nset ssh port=2222 address=10.0.0.0/8",
    )
    assert management_problems(running, _facts(current_export=running, ssh_port=2222)) == []


def test_refuses_api_ssl_without_a_certificate():
    export = _with("/ip service\nset api-ssl certificate=api2\n", "")
    problems = management_problems(export, _facts())
    assert any("without a certificate" in p for p in problems)
    # A device on the plain API does not need one.
    assert management_problems(export, _facts(tls_mode="plain")) == []


def test_plain_mode_checks_the_api_service_instead():
    export = _with("set api-ssl certificate=api2", "set api disabled=yes")
    problems = management_problems(export, _facts(tls_mode="plain"))
    assert problems == ["the backup disables the API service"]


def test_refuses_a_certificate_the_router_no_longer_has():
    problems = management_problems(EXPORT, _facts(certificates={"api"}))
    assert len(problems) == 1 and "certificate 'api2'" in problems[0]
    assert certificate_references(EXPORT + "/ip hotspot profile\nadd ssl-certificate=hs\n") == {
        "api2",
        "hs",
    }


def test_refuses_an_export_from_another_major_version():
    export = EXPORT.replace("by RouterOS 7.23.7", "by RouterOS 6.49.10")
    assert any("RouterOS 6" in p for p in management_problems(export, _facts()))


def test_refuses_an_empty_export():
    assert management_problems("# nothing\n", _facts()) == [
        "the backup contains no configuration commands"
    ]


def test_prepare_export_drops_only_what_the_reset_keeps():
    prepared = prepare_export(EXPORT)
    assert "/user group" not in prepared
    assert "add name=tod" not in prepared and "cy,!test" not in prepared
    # Everything else is byte for byte what RouterOS wrote.
    assert "/ip address\nadd address=172.31.251.11/24 interface=ether1" in prepared
    assert prepared.startswith("# 2026-12-19 07:30:07 by RouterOS 7.23.7\n")
    assert prepared.endswith("set name=r-a\n")


def test_comparison_ignores_the_header_and_kept_sections():
    later = EXPORT.replace("07:30:07", "09:00:00").replace("policy=", "policy =")
    assert comparable(later) == comparable(EXPORT)
    assert comparable(later.replace("name=r-a", "name=r-x")) != comparable(EXPORT)


def _script(**overrides):
    values = dict(
        export_file="portal-restore-export.rsc",
        result_file="portal-restore-result.txt",
        backup_file="portal-pre-push-0123abcd.backup",
        host_key_files=["portal-restore-hostkey_rsa.pem"],
        certificates=[
            CarriedCertificate("local-ca", "portal-restore-cert-0.p12", True, "a" * 64),
            CarriedCertificate("api2", "portal-restore-cert-1.p12", False, "b" * 64),
        ],
        passphrase="0123456789abcdef",
    )
    values.update(overrides)
    return build_run_script(**values)


def test_run_script_restores_identity_before_importing():
    script = _script()
    order = [
        script.index("/ip ssh import-host-key"),
        script.index('name="local-ca" trusted=yes'),
        script.index('name="api2" trusted=no'),
        script.index("/ip dhcp-client remove [find]"),
        script.index('/import file-name="portal-restore-export.rsc"'),
        script.index('contents="ok"'),
        script.index("\n} do={\n"),
        script.index('contents=("failed: " . $e)'),
        script.index('/system backup load name="portal-pre-push-0123abcd.backup" password=""'),
    ]
    assert order == sorted(order)
    assert 'password="fedcba9876543210"' in _script(backup_password="fedcba9876543210")
    with pytest.raises(ValueError):
        _script(backup_password='x"; /system reset-configuration')
    # The success mark is inside the guarded block and the fallback is not.
    guarded = script[script.index(":onerror e in={") : script.index("\n} do={\n")]
    assert 'contents="ok"' in guarded and "backup load" not in guarded


def test_run_script_uses_flash_paths_when_given():
    script = _script(
        export_file="flash/portal-restore-export.rsc",
        result_file="flash/portal-restore-result.txt",
        backup_file="flash/portal-pre-push-0123abcd.backup",
    )
    assert '/import file-name="flash/portal-restore-export.rsc"' in script
    assert 'backup load name="flash/portal-pre-push-0123abcd.backup"' in script


@pytest.mark.parametrize("name", ['a"b', "a$b", "a\\b", "a;b", "a\nb", "[x]", ""])
def test_unsafe_names_never_reach_a_script(name):
    assert not safe_name(name)
    with pytest.raises(ValueError):
        _script(certificates=[CarriedCertificate(name, "portal-restore-cert-0.p12", False)])


def test_run_script_rejects_a_passphrase_that_needs_quoting():
    with pytest.raises(ValueError):
        _script(passphrase='abc"; /system reset')


def test_stage_script_exports_the_host_key_and_every_certificate():
    script = build_stage_script(
        host_key_prefix="flash/portal-restore-hostkey",
        certificates=[
            CarriedCertificate("local-ca", "flash/portal-restore-cert-0.p12", True),
            CarriedCertificate("api2", "flash/portal-restore-cert-1.p12", False),
        ],
        passphrase="0123456789abcdef",
    )
    assert script.splitlines() == [
        '/ip ssh export-host-key key-file-prefix="flash/portal-restore-hostkey"',
        '/certificate export-certificate [find name="local-ca"] type=pkcs12 '
        'export-passphrase=0123456789abcdef file-name="flash/portal-restore-cert-0"',
        '/certificate export-certificate [find name="api2"] type=pkcs12 '
        'export-passphrase=0123456789abcdef file-name="flash/portal-restore-cert-1"',
    ]
    with pytest.raises(ValueError):
        build_stage_script(
            host_key_prefix="portal-restore-hostkey",
            certificates=[CarriedCertificate('a"b', "portal-restore-cert-0.p12", False)],
            passphrase="0123456789abcdef",
        )


def test_certificates_are_named_by_fingerprint_not_by_what_the_import_called_them():
    """Seen on r-b: the leaf's PKCS#12 brought its CA in under the leaf's name.

    API-SSL then served the CA certificate. After the imports every certificate
    must exist exactly once by fingerprint, and gets its own name and trust
    back, before the export that refers to those names is imported.
    """
    script = _script()
    leaf, ca = "b" * 64, "a" * 64
    order = [
        script.index('/certificate import file-name="portal-restore-cert-1.p12"'),
        script.index(f':if ([:len [/certificate find fingerprint="{ca}"]] != 1)'),
        script.index(f'/certificate set [find fingerprint="{ca}"] name="portal-restore-tmp-0"'),
        script.index(f'/certificate set [find fingerprint="{leaf}"] name="portal-restore-tmp-1"'),
        script.index(f'/certificate set [find fingerprint="{ca}"] name="local-ca" trusted=yes'),
        script.index(f'/certificate set [find fingerprint="{leaf}"] name="api2" trusted=no'),
        script.index("/import file-name="),
    ]
    assert order == sorted(order)
    assert ':error "certificate api2 did not come back"' in script
    # A missing certificate is an error inside the guarded block: fall back.
    assert script.index(":error") < script.index("\n} do={\n")

    with pytest.raises(ValueError):
        _script(certificates=[CarriedCertificate("x", "portal-restore-cert-0.p12", False, "zz")])


def test_issuers_are_imported_before_what_they_issued():
    listed = [
        ("leaf", "SK-LEAF", "SK-SUB"),
        ("sub-ca", "SK-SUB", "SK-ROOT"),
        ("orphan", "SK-ORPHAN", "SK-NOT-HERE"),
        ("root", "SK-ROOT", ""),
        ("self-signed", "SK-SELF", "SK-SELF"),
    ]
    ordered = issuers_first(listed)
    assert sorted(ordered) == sorted(name for name, _, _ in listed)
    assert ordered.index("root") < ordered.index("sub-ca") < ordered.index("leaf")
    assert issuers_first([("a", "1", "2"), ("b", "2", "1")]) == ["a", "b"]  # terminates


def test_run_script_removes_the_staged_keys_itself_on_both_paths():
    """If TOD never reaches the router again, the exported host key and the
    script holding two passwords must not be left on its flash."""
    script = _script()
    tidy = '/file remove [find where name~"portal-restore-" and !(name~"result")]'
    assert script.count(tidy) == 2
    guarded, handler = script.split("} do={\n", 1)
    # Success: after the import, before reporting ok.
    assert (
        guarded.index("/import file-name=") < guarded.index(tidy) < guarded.index('contents="ok"')
    )
    # Failure: after recording why, before loading the backup.
    assert handler.index("failed: ") < handler.index(tidy) < handler.index("/system backup load")
    # A file that cannot be removed must not turn a good restore into a fallback.
    assert f":onerror e3 in={{ {tidy} }} do={{}}" in script


@pytest.mark.parametrize(
    "path",
    [
        "/ip firewall filter",
        "/ipv6 firewall raw",
        "/interface bridge filter",
        "/interface list member",
    ],
)
def test_restore_requires_identical_firewall_policy(path):
    live = EXPORT + path + "\nadd chain=input action=accept\nadd chain=input action=drop\n"
    facts = _facts(current_export=live)
    assert not management_problems(live, facts)
    for proposed in (
        EXPORT,
        live.replace("accept", "drop"),
        live + "add chain=input action=drop\n",
    ):
        assert any("firewall" in p for p in management_problems(proposed, facts))
