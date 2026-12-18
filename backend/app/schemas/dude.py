"""Allowlisted, inert migration records. No scripts or connection parameters."""

from typing import Annotated, Literal
from uuid import UUID
from ipaddress import IPv4Address
from pydantic import BaseModel, ConfigDict, Field, model_validator

Number = Annotated[int, Field(strict=True, ge=0, le=4294967295)]
Port = Annotated[int, Field(strict=True, ge=0, le=65535)]
References = Annotated[list[Number], Field(max_length=500)]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Number


class Named(Record):
    name: str = Field(min_length=1, max_length=128, pattern=r"^[^\p{Cc}\p{Cf}]+$")


class Target(Named):
    ip: IPv4Address


class Probe(Named):
    kind: Literal["ping", "tcp", "snmp", "expression", "manual"]
    port: Port
    oid: str = Field(max_length=512, pattern=r"^([0-9]+(\.[0-9]+)*)?$")
    metric: Literal["cpu", "memory", "disk", "manual"] | None
    dialogue: bool


class Notification(Named):
    enabled: bool
    kind: Literal["log", "email", "beep", "popup", "flash", "manual"]
    transitions: References
    port: Port


class Service(Record):
    device: Number
    probe: Number
    enabled: bool
    notifications: References


class Node(Record):
    ref: Number
    submap: bool
    x: int = Field(ge=-2147483648, le=2147483647)
    y: int = Field(ge=-2147483648, le=2147483647)


class Link(Record):
    source: Number
    target: Number
    interface: Number | None


class Map(Named):
    interval: Number
    timeout: Number
    attempts: Number
    notifications: References
    nodes: list[Node] = Field(max_length=2000)
    links: list[Link] = Field(max_length=5000)


def ids(items):
    result = {o.id for o in items}
    if len(result) != len(items):
        raise ValueError("Duplicate record")
    return result


class ImportDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: Literal["tod-dude-v2"]
    tenant: UUID
    devices: list[Target] = Field(min_length=1, max_length=500)
    probes: list[Probe] = Field(max_length=2000)
    notifications: list[Notification] = Field(max_length=500)
    services: list[Service] = Field(max_length=10000)
    maps: list[Map] = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def references(self):
        devices, probes, channels, maps = map(
            ids, (self.devices, self.probes, self.notifications, self.maps)
        )
        ids(self.services)
        if len({d.ip for d in self.devices}) != len(devices) or len(
            {d.name.casefold() for d in self.devices}
        ) != len(devices):
            raise ValueError("Repeated device")
        for s in self.services:
            if s.device not in devices or s.probe not in probes or set(s.notifications) - channels:
                raise ValueError("Unknown service reference")
        for m in self.maps:
            nodes = ids(m.nodes)
            ids(m.links)
            if set(m.notifications) - channels or any(
                n.ref not in (maps if n.submap else devices) for n in m.nodes
            ):
                raise ValueError("Unknown map reference")
            if any(link.source not in nodes or link.target not in nodes for link in m.links):
                raise ValueError("Unknown link endpoint")
        return self
