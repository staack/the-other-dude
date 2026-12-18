"""Map individual private addresses through a tenant WireGuard peer."""

from ipaddress import IPv4Address, IPv4Network
import re

PRIVATE = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def validate_target(address):
    ip = IPv4Address(address)
    if not any(ip in subnet for subnet in PRIVATE) or ip in IPv4Network("10.10.0.0/16"):
        raise ValueError("Choose a private LAN address outside TOD's tunnel range")
    return str(ip)


def allocate(subnet, used):
    network = IPv4Network(subnet)
    if network.prefixlen != 24 or not network.subnet_of(IPv4Network("10.10.0.0/16")):
        raise ValueError("Invalid VPN subnet")
    for ip in reversed(list(network.hosts())[1:]):
        if str(ip) not in used:
            return str(ip)
    raise ValueError("No free monitoring addresses")


def commands(subnet, alias, address, interface="wg-portal"):
    """RouterOS v7. Rules apply only to packets arriving from the tenant gateway."""
    network = IPv4Network(subnet)
    alias = IPv4Address(alias)
    if (
        alias not in network
        or network.prefixlen != 24
        or not re.fullmatch(r"[a-zA-Z0-9_-]+", interface)
    ):
        raise ValueError("Invalid monitoring interface or address")
    ip = validate_target(address)
    tag = f"tod-monitor-{alias}"
    remove = [
        f'/ip firewall {table} remove [find where comment="{tag}"]' for table in ("filter", "nat")
    ]
    rules = []
    for protocol in ("udp dst-port=161", "icmp icmp-options=8:0"):
        match = f"src-address={network[1]} protocol={protocol}"
        for table, body in (
            (
                "nat",
                f"chain=dstnat in-interface={interface} dst-address={alias} action=dst-nat to-addresses={ip}",
            ),
            ("nat", f"chain=srcnat dst-address={ip} action=masquerade"),
            (
                "filter",
                f"chain=forward in-interface={interface} dst-address={ip} connection-nat-state=dstnat action=accept",
            ),
        ):
            rules.append(f'/ip firewall {table} add {body} {match} comment="{tag}"')
    return {"apply": remove + rules, "remove": remove}
