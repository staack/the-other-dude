"""What a stored export needs before a router can be reset onto it.

Restoring a backup from history resets the router and runs the stored export
on the empty configuration (see app/services/restore_service.py). Three things
about that were measured on RouterOS 7.23.7 and shape this module:

* ``/system reset-configuration`` removes every certificate and generates a new
  SSH host key, and an export carries neither. ``keep-users=yes`` keeps users
  *and* user groups, so the export's ``/user group add`` lines collide.
* The script named in ``run-after-reset`` stops at its first error and leaves
  whatever it had applied so far. A CHR adds a DHCP client even with
  ``no-defaults=yes``, which was enough to stop a plain export at its
  ``/ip dhcp-client add`` line, before the route and the services.
* Nothing in an export says whether the router will be manageable afterwards.

So this module does three pure things, all testable without a router: it
decides whether an export would bring management back
(:func:`management_problems`), it prepares the export for import
(:func:`prepare_export`), and it writes the script the router runs after the
reset (:func:`build_run_script`), which puts the certificates and the host key
back first and loads the pre-restore binary backup if anything fails.
"""

import ipaddress
import re
from dataclasses import dataclass, field

# Sections the reset does not empty, so their export lines must not be replayed.
_KEPT_SECTIONS = frozenset({"/user group"})

# Names we are willing to place inside a quoted RouterOS string.
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._:@/+-]*$")

_PROPERTY = re.compile(r'([A-Za-z0-9.-]+)=("(?:[^"\\]|\\.)*"|\S*)')
_CERT_REFERENCE = re.compile(r'(?:^|[\s-])certificate=("(?:[^"\\]|\\.)*"|\S+)')
_VERSION_HEADER = re.compile(r"^#.*\bby RouterOS (\d+)\.", re.MULTILINE)

_DEFAULT_PORTS = {"ssh": 22, "api": 8728, "api-ssl": 8729}


@dataclass
class RestoreFacts:
    """What TOD knows about how it reaches the router right now."""

    mgmt_ip: str
    """The address TOD connects to (devices.ip_address)."""
    source_ip: str | None
    """The address TOD's SSH connection comes from, when known."""
    current_export: str
    """The running configuration, exported just now."""
    certificates: set[str] = field(default_factory=set)
    """Names of the certificates on the router that will be carried across."""
    ssh_port: int = 22
    api_port: int = 8728
    api_ssl_port: int = 8729
    tls_mode: str = "auto"
    routeros_major: int | None = None


@dataclass
class CarriedCertificate:
    """A certificate exported to router flash before the reset."""

    name: str
    file_name: str
    trusted: bool
    fingerprint: str = ""
    """SHA-256 of the certificate, as RouterOS prints it. Identifies it after import."""


def safe_name(name: str) -> bool:
    """Whether a RouterOS object name can be quoted into a generated script."""
    return bool(_SAFE_NAME.match(name))


def logical_lines(text: str) -> list[str]:
    """Join RouterOS line continuations and drop blank and comment lines.

    An export wraps long lines with a trailing backslash and indents the rest.
    The break can fall inside a word, so the pieces are joined with nothing in
    between.
    """
    joined = re.sub(r"\\\r?\n[ \t]*", "", text)
    lines = []
    for raw in joined.splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            lines.append(line)
    return lines


def sections(text: str) -> dict[str, list[str]]:
    """Group an export's commands by menu path."""
    result: dict[str, list[str]] = {}
    path: str | None = None
    for line in logical_lines(text):
        if line.startswith("/"):
            path = line
            result.setdefault(path, [])
        elif path is not None:
            result[path].append(line)
    return result


def _properties(command: str) -> dict[str, str]:
    props = {}
    for key, value in _PROPERTY.findall(command):
        if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
            value = value[1:-1]
        props[key] = value
    return props


def _enabled(props: dict[str, str]) -> bool:
    return props.get("disabled", "no") != "yes"


def _adds(section: list[str]) -> list[dict[str, str]]:
    return [_properties(line) for line in section if line.split(None, 1)[0] == "add"]


def _services(export_sections: dict[str, list[str]]) -> dict[str, dict[str, str]]:
    """Return the non-default properties an export sets on each IP service."""
    services: dict[str, dict[str, str]] = {}
    for line in export_sections.get("/ip service", []):
        words = line.split()
        if len(words) >= 2 and words[0] == "set":
            services.setdefault(words[1], {}).update(_properties(line))
    return services


def _ip(value: str):
    try:
        return ipaddress.ip_address(value)
    except ValueError:
        return None


def _interface(value: str):
    try:
        return ipaddress.ip_interface(value)
    except ValueError:
        return None


def _network(value: str):
    try:
        return ipaddress.ip_network(value, strict=False)
    except ValueError:
        return None


def _addresses(export_sections: dict[str, list[str]]) -> list:
    found = []
    for path in ("/ip address", "/ipv6 address"):
        for props in _adds(export_sections.get(path, [])):
            interface = _interface(props.get("address", ""))
            if interface is not None and _enabled(props):
                found.append(interface)
    return found


def _same(target: dict[str, list[str]], current: dict[str, list[str]], *paths: str) -> bool:
    return all(sorted(target.get(p, [])) == sorted(current.get(p, [])) for p in paths)


def _allows(restriction: str, source) -> bool:
    for part in restriction.split(","):
        network = _network(part.strip())
        if network is not None and source.version == network.version and source in network:
            return True
    return False


def _has_route_to(target: dict[str, list[str]], source) -> bool:
    paths = ("/ip route",) if source.version == 4 else ("/ipv6 route",)
    for path in paths:
        for props in _adds(target.get(path, [])):
            if not _enabled(props) or "gateway" not in props:
                continue
            default = "0.0.0.0/0" if source.version == 4 else "::/0"
            network = _network(props.get("dst-address", default))
            if network is not None and network.version == source.version and source in network:
                return True
    if source.version == 4:
        for props in _adds(target.get("/ip dhcp-client", [])):
            if _enabled(props) and props.get("add-default-route", "yes") != "no":
                return True
    return False


def export_routeros_major(text: str) -> int | None:
    """RouterOS major version named in an export's header, if it has one."""
    match = _VERSION_HEADER.search(text)
    return int(match.group(1)) if match else None


def certificate_references(text: str) -> set[str]:
    """Names of the certificates an export refers to."""
    names = set()
    for line in logical_lines(text):
        for value in _CERT_REFERENCE.findall(line):
            value = value.strip('"')
            if value and value != "none":
                names.add(value)
    return names


def management_problems(export_text: str, facts: RestoreFacts) -> list[str]:
    """Explain why resetting the router onto this export would cut TOD off.

    Returns an empty list when the export configures everything TOD needs to
    reconnect: the address it connects to, a route back, the SSH and API
    services on the ports it uses, and certificates the router still has. The
    login itself is not in any export; the reset keeps users.

    A setting that equals the running configuration is accepted without being
    understood, because TOD is connected through it at this moment. Firewall changes are refused rather than simulated.
    """
    problems: list[str] = []
    target = sections(export_text)
    current = sections(facts.current_export)

    if not target:
        return ["the backup contains no configuration commands"]

    # Order matters. Include raw, NAT, mangle, address lists and bridge
    # filtering, plus interface lists commonly referenced by input rules.
    prefixes = (
        "/ip firewall",
        "/ipv6 firewall",
        "/interface bridge filter",
        "/interface bridge nat",
        "/interface list",
    )

    def policy(config: dict[str, list[str]]) -> list[tuple[str, list[str]]]:
        return [(path, commands) for path, commands in config.items() if path.startswith(prefixes)]

    if policy(target) != policy(current):
        problems.append(
            "firewall or interface-list settings differ from the running configuration. "
            "TOD cannot verify management access after this change. "
            "Use a matching backup or restore locally with console access"
        )

    major = export_routeros_major(export_text)
    if major is not None and facts.routeros_major is not None and major != facts.routeros_major:
        problems.append(
            f"the backup was exported by RouterOS {major} and the router now runs "
            f"RouterOS {facts.routeros_major}; its commands may not import"
        )

    # --- Address and route -------------------------------------------------
    mgmt = _ip(facts.mgmt_ip)
    source = _ip(facts.source_ip) if facts.source_ip else None
    addressing = ("/ip address", "/ipv6 address", "/ip dhcp-client", "/ipv6 dhcp-client")
    routing = ("/ip route", "/ipv6 route")
    matching = [a for a in _addresses(target) if mgmt is not None and a.ip == mgmt]
    live = [a for a in _addresses(current) if mgmt is not None and a.ip == mgmt]

    if matching:
        on_link = source is not None and any(
            source.version == a.network.version and source in a.network for a in matching
        )
        if not on_link and not _same(target, current, *routing):
            if source is None:
                problems.append(
                    "the backup changes the routes and TOD could not tell which address "
                    "it reaches the router from, so it cannot confirm a route back"
                )
            elif not _has_route_to(target, source):
                problems.append(f"the backup has no route back to TOD ({facts.source_ip})")
    elif live or mgmt is None:
        if mgmt is None and _same(target, current, *addressing, *routing):
            pass  # reached by name; addressing is what it is now
        else:
            problems.append(
                f"the backup does not configure {facts.mgmt_ip}, the address TOD uses "
                "to reach this router"
            )
    elif not _same(target, current, *addressing, *routing):
        # TOD reaches the router on an address the router does not hold itself
        # (DHCP lease, NAT). That only keeps working if nothing about it moves.
        problems.append(
            f"TOD reaches this router on {facts.mgmt_ip}, which the router does not "
            "configure statically, and the backup changes its addresses or routes"
        )

    # --- Services ----------------------------------------------------------
    target_services = _services(target)
    current_services = _services(current)

    def check_service(name: str, wanted_port: int, label: str) -> dict[str, str]:
        props = target_services.get(name, {})
        if props == current_services.get(name, {}):
            return props
        if not _enabled(props):
            problems.append(f"the backup disables the {label} service")
        port = props.get("port", str(_DEFAULT_PORTS[name]))
        if port != str(wanted_port):
            problems.append(
                f"the backup puts the {label} service on port {port}; TOD uses {wanted_port}"
            )
        restriction = props.get("address", "")
        if restriction and restriction != current_services.get(name, {}).get("address", ""):
            if name != "ssh" or source is None or not _allows(restriction, source):
                problems.append(
                    f"the backup limits the {label} service to {restriction}, which TOD "
                    "cannot confirm includes its own address"
                )
        return props

    check_service("ssh", facts.ssh_port, "SSH")
    if facts.tls_mode == "plain":
        check_service("api", facts.api_port, "API")
    else:
        api_ssl = check_service("api-ssl", facts.api_ssl_port, "API-SSL")
        if api_ssl.get("certificate", "none") in ("", "none"):
            problems.append(
                "the backup leaves the API-SSL service without a certificate, so TOD "
                "could not open its TLS connection"
            )

    # --- Certificates ------------------------------------------------------
    for name in sorted(certificate_references(export_text) - facts.certificates):
        problems.append(
            f"the backup refers to certificate {name!r}, which is not on the router; "
            "a reset removes certificates and only the ones present now can be put back"
        )

    return problems


def prepare_export(export_text: str) -> str:
    """Return the export as it will be imported after the reset.

    Sections the reset keeps are removed; everything else is left byte for
    byte as RouterOS wrote it.
    """
    kept: list[str] = []
    skipping = False
    for line in export_text.splitlines():
        if line.startswith("/"):
            skipping = line.strip() in _KEPT_SECTIONS
        if not skipping:
            kept.append(line)
    return "\n".join(kept).rstrip("\n") + "\n"


def comparable(export_text: str) -> list[str]:
    """An export reduced to what a restore is expected to reproduce."""
    return logical_lines(prepare_export(export_text))


def _quote(value: str) -> str:
    if not safe_name(value):
        raise ValueError(f"unsafe name for a RouterOS script: {value!r}")
    return f'"{value}"'


def _check_passphrase(passphrase: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9]{8,}", passphrase):
        raise ValueError("passphrase must be alphanumeric and at least 8 characters")


def build_stage_script(
    *,
    host_key_prefix: str,
    certificates: list[CarriedCertificate],
    passphrase: str,
) -> str:
    """Write the script that exports the host key and certificates to flash.

    It runs before the reset and changes no configuration. The certificates
    are written as PKCS#12 with their private keys, protected by a passphrase
    that exists only in this script and in the one that imports them.
    """
    _check_passphrase(passphrase)
    lines = [f"/ip ssh export-host-key key-file-prefix={_quote(host_key_prefix)}"]
    for cert in certificates:
        if not cert.file_name.endswith(".p12"):
            raise ValueError("certificate file must be a .p12")
        lines.append(
            f"/certificate export-certificate [find name={_quote(cert.name)}] type=pkcs12 "
            f"export-passphrase={passphrase} file-name={_quote(cert.file_name[:-4])}"
        )
    return "\n".join(lines) + "\n"


def build_run_script(
    *,
    export_file: str,
    result_file: str,
    backup_file: str,
    host_key_files: list[str],
    certificates: list[CarriedCertificate],
    passphrase: str,
    backup_password: str = "",
    staged_prefix: str = "portal-restore-",
) -> str:
    """Write the script RouterOS runs once, on the empty configuration.

    Order matters. The host key and the certificates go back first, because the
    export refers to certificates by name; each certificate is then checked and
    named by fingerprint. The DHCP client a CHR creates on its
    own is removed so the export's own line can add it. Then the export is
    imported and the result file says ``ok``.

    Any error lands in the handler: the reason is written to the result file
    and the binary backup taken before the reset is loaded, which restores the
    previous configuration, certificates and host key in one step and reboots.

    Either way the script removes what was staged for it, itself included,
    before it reports: the exported host key and the two passwords in this
    file must not stay on flash if TOD never gets back to the router.
    """
    _check_passphrase(passphrase)
    if backup_password and not re.fullmatch(r"[A-Za-z0-9]{8,}", backup_password):
        raise ValueError("backup password must be alphanumeric and at least 8 characters")
    if not re.fullmatch(r"[A-Za-z0-9-]+", staged_prefix):
        raise ValueError("staged file prefix must be plain")
    tidy = (
        ":onerror e3 in={ /file remove [find where "
        f'name~"{staged_prefix}" and !(name~"result")] }} do={{}}'
    )

    steps = [f"/ip ssh import-host-key private-key-file={_quote(f)}" for f in host_key_files]
    for cert in certificates:
        steps.append(
            f"/certificate import file-name={_quote(cert.file_name)} "
            f'passphrase="{passphrase}" name={_quote(cert.name)} '
            f"trusted={'yes' if cert.trusted else 'no'}"
        )
    # A PKCS#12 file carries its issuers, and RouterOS names what it imports
    # after the file, not after what the certificate was called. On a router
    # that lists a leaf before its CA, the CA came back under the leaf's name
    # and the API-SSL service picked it. So names are not trusted: every
    # certificate is found by fingerprint, must be there exactly once, and is
    # given its name and trust setting back. Two passes, so that a name in use
    # by the wrong certificate does not block the right one.
    identified = [cert for cert in certificates if cert.fingerprint]
    for cert in identified:
        if not re.fullmatch(r"[0-9a-f]{64}", cert.fingerprint):
            raise ValueError("certificate fingerprint must be 64 hex digits")
    for index, cert in enumerate(identified):
        steps.append(
            f':if ([:len [/certificate find fingerprint="{cert.fingerprint}"]] != 1) '
            f'do={{ :error "certificate {cert.name} did not come back" }}'
        )
        steps.append(
            f'/certificate set [find fingerprint="{cert.fingerprint}"] '
            f'name="portal-restore-tmp-{index}"'
        )
    for cert in identified:
        steps.append(
            f'/certificate set [find fingerprint="{cert.fingerprint}"] '
            f"name={_quote(cert.name)} trusted={'yes' if cert.trusted else 'no'}"
        )
    steps.append("/ip dhcp-client remove [find]")
    steps.append(f"/import file-name={_quote(export_file)}")
    steps.append(tidy)
    steps.append(f'/file add name={_quote(result_file)} contents="ok"')
    body = "\n".join(f"  {step}" for step in steps)

    return (
        "# Written by The Other Dude. Runs once after /system reset-configuration.\n"
        ":local n 0\n"
        ":while ([:len [/interface find]] < 2 && $n < 30) do={ :delay 1s; :set n ($n + 1) }\n"
        ":delay 3s\n"
        ":onerror e in={\n"
        f"{body}\n"
        "} do={\n"
        "  :onerror e2 in={\n"
        f'    /file add name={_quote(result_file)} contents=("failed: " . $e)\n'
        "  } do={}\n"
        f"  {tidy}\n"
        f'  /system backup load name={_quote(backup_file)} password="{backup_password}"\n'
        "}\n"
    )


def issuers_first(certificates: list[tuple[str, str, str]]) -> list[str]:
    """Order certificate names so that each issuer precedes what it issued.

    Takes (name, subject key id, authority key id) and returns the names. A
    certificate whose issuer is not in the list, or that is self-signed, has
    nothing to wait for.
    """
    by_skid = {skid: name for name, skid, _ in certificates if skid}
    ordered: list[str] = []
    pending = list(certificates)
    while pending:
        ready = [
            cert
            for cert in pending
            if not cert[2]
            or cert[2] == cert[1]
            or cert[2] not in by_skid
            or by_skid[cert[2]] in ordered
        ]
        if not ready:  # a cycle; cannot happen with real chains
            ready = pending[:1]
        for cert in ready:
            ordered.append(cert[0])
            pending.remove(cert)
    return ordered
