"""Pydantic schemas for Device, DeviceGroup, and DeviceTag endpoints."""

import uuid
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field, field_validator, model_validator


# How the poller is allowed to reach a RouterOS device. This is not cosmetic:
# "auto" tries CA-verified then insecure TLS on api_ssl_port and deliberately
# does NOT fall back to plain text, so "plain" is the only mode that ever uses
# api_port. Adopting a plain-API device without saying so leaves it unpollable.
ALLOWED_TLS_MODES = {"auto", "insecure", "plain", "portal_ca"}


def _validate_tls_mode(v: Optional[str]) -> Optional[str]:
    """Shared validator body -- keeps the allowed set in one place."""
    if v is None:
        return v
    if v not in ALLOWED_TLS_MODES:
        raise ValueError(f"tls_mode must be one of: {', '.join(sorted(ALLOWED_TLS_MODES))}")
    return v


# ---------------------------------------------------------------------------
# Device schemas
# ---------------------------------------------------------------------------


class DeviceCreate(BaseModel):
    """Schema for creating a new device (RouterOS or SNMP)."""

    hostname: Optional[str] = None
    ip_address: str
    api_port: int = 8728
    api_ssl_port: int = 8729
    ssh_port: int = Field(default=22, ge=1, le=65535)
    # RouterOS credentials — optional for SNMP devices
    username: Optional[str] = None
    password: Optional[str] = None
    # SNMP / device-type fields
    device_type: str = "routeros"
    snmp_port: int = 161
    snmp_version: Optional[str] = None  # "v1", "v2c", "v3"
    snmp_profile_id: Optional[uuid.UUID] = None
    credential_profile_id: Optional[uuid.UUID] = None
    community: Optional[str] = None  # inline v2c community string
    # How the poller may reach this device. create_device reads this
    # unconditionally, so it has to exist here, not only on DeviceUpdate.
    tls_mode: Optional[str] = None

    @field_validator("tls_mode")
    @classmethod
    def validate_tls_mode(cls, v: Optional[str]) -> Optional[str]:
        return _validate_tls_mode(v)

    @field_validator("device_type")
    @classmethod
    def validate_device_type(cls, v: str) -> str:
        if v not in ("routeros", "snmp"):
            raise ValueError("device_type must be 'routeros' or 'snmp'")
        return v

    @field_validator("snmp_version")
    @classmethod
    def validate_snmp_version(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in ("v1", "v2c", "v3"):
            raise ValueError("snmp_version must be 'v1', 'v2c', or 'v3'")
        return v

    @model_validator(mode="after")
    def validate_credentials(self) -> "DeviceCreate":
        """Ensure some form of authentication is provided."""
        has_user_pass = self.username is not None and self.password is not None
        has_profile = self.credential_profile_id is not None
        has_community = self.community is not None
        if not has_user_pass and not has_profile and not has_community:
            raise ValueError(
                "Credentials required: provide (username + password), "
                "credential_profile_id, or community string"
            )
        return self


class DeviceUpdate(BaseModel):
    """Schema for updating an existing device. All fields optional."""

    hostname: Optional[str] = None
    ip_address: Optional[str] = None
    api_port: Optional[int] = None
    api_ssl_port: Optional[int] = None
    ssh_port: Optional[int] = Field(default=None, ge=1, le=65535)
    username: Optional[str] = None
    password: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    tls_mode: Optional[str] = None
    credential_profile_id: Optional[uuid.UUID] = None
    # SNMP fields
    snmp_port: Optional[int] = None
    snmp_version: Optional[str] = None
    snmp_profile_id: Optional[uuid.UUID] = None

    @field_validator("tls_mode")
    @classmethod
    def validate_tls_mode(cls, v: Optional[str]) -> Optional[str]:
        """Validate tls_mode is one of the allowed values."""
        return _validate_tls_mode(v)

    @field_validator("snmp_version")
    @classmethod
    def validate_snmp_version(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in ("v1", "v2c", "v3"):
            raise ValueError("snmp_version must be 'v1', 'v2c', or 'v3'")
        return v


class DeviceTagRef(BaseModel):
    """Minimal tag info embedded in device responses."""

    id: uuid.UUID
    name: str
    color: Optional[str] = None

    model_config = {"from_attributes": True}


class DeviceGroupRef(BaseModel):
    """Minimal group info embedded in device responses."""

    id: uuid.UUID
    name: str

    model_config = {"from_attributes": True}


class DeviceResponse(BaseModel):
    """Device response schema. NEVER includes credential fields."""

    id: uuid.UUID
    hostname: str
    ip_address: str
    api_port: int
    api_ssl_port: int
    ssh_port: int = 22
    model: Optional[str] = None
    serial_number: Optional[str] = None
    firmware_version: Optional[str] = None
    routeros_version: Optional[str] = None
    routeros_major_version: Optional[int] = None
    uptime_seconds: Optional[int] = None
    last_seen: Optional[datetime] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    status: str
    tls_mode: str = "auto"
    # "certificate_changed" while the device presents a RouterOS API
    # certificate other than the pinned one. The device then reports as
    # offline and receives no login until the new identity is accepted.
    poll_error_kind: Optional[str] = None
    # Pinned identity. Fingerprints, not secrets. The TLS values are SHA-256
    # of the certificate's public key (hex); tls_observed_cert_fingerprint is
    # SHA-256 of the whole certificate, as RouterOS prints it.
    tls_pin_fingerprint: Optional[str] = None
    tls_pin_first_seen: Optional[datetime] = None
    tls_observed_fingerprint: Optional[str] = None
    tls_observed_cert_fingerprint: Optional[str] = None
    tls_cert_changed_at: Optional[datetime] = None
    ssh_host_key_fingerprint: Optional[str] = None
    ssh_host_key_first_seen: Optional[datetime] = None
    # Set while the device presents an SSH host key other than the pinned
    # one: the fingerprint it presented ("SHA256:<base64>") and since when.
    # SSH to the device is refused until that key is accepted.
    ssh_host_key_observed_fingerprint: Optional[str] = None
    ssh_host_key_changed_at: Optional[datetime] = None
    # SNMP / device-type fields
    device_type: str = "routeros"
    snmp_port: Optional[int] = None
    snmp_version: Optional[str] = None
    snmp_profile_id: Optional[uuid.UUID] = None
    credential_profile_id: Optional[uuid.UUID] = None
    tags: list[DeviceTagRef] = []
    groups: list[DeviceGroupRef] = []
    site_id: Optional[uuid.UUID] = None
    site_name: Optional[str] = None
    sector_id: Optional[uuid.UUID] = None
    sector_name: Optional[str] = None
    created_at: datetime

    model_config = {"from_attributes": True}


class DeviceIdentityAccept(BaseModel):
    """Which pinned identity of a device to replace.

    At least one of the two must be true.
    """

    tls_certificate: bool = True
    ssh_host_key: bool = False
    # The observed fingerprint the operator was shown (tls_observed_fingerprint).
    # When given, the request is refused if the device has presented yet
    # another certificate since, so nobody accepts a key they did not see.
    expected_tls_fingerprint: Optional[str] = None
    # The refused host key the operator was shown
    # (ssh_host_key_observed_fingerprint). Required with ssh_host_key: that
    # key, and no other, becomes the pin.
    expected_ssh_fingerprint: Optional[str] = None

    @model_validator(mode="after")
    def _something_to_accept(self) -> "DeviceIdentityAccept":
        if not (self.tls_certificate or self.ssh_host_key):
            raise ValueError("Select the TLS certificate, the SSH host key, or both.")
        if self.ssh_host_key and not (self.expected_ssh_fingerprint or "").strip():
            raise ValueError(
                "expected_ssh_fingerprint is required to accept an SSH host key: "
                "send the fingerprint the device page shows."
            )
        return self


class DeviceIdentityFingerprints(BaseModel):
    """Old and new pin of one identity. For the TLS certificate `new` is null
    when no changed certificate was on record: the pin was cleared and will be
    recorded again on the next connection. For the SSH host key `new` is
    always the key that was accepted."""

    old: Optional[str] = None
    new: Optional[str] = None


class DeviceIdentityAcceptResponse(BaseModel):
    """What accepting a new device identity changed."""

    device_id: uuid.UUID
    tls_certificate: Optional[DeviceIdentityFingerprints] = None
    ssh_host_key: Optional[DeviceIdentityFingerprints] = None


class DeviceListResponse(BaseModel):
    """Paginated device list response."""

    items: list[DeviceResponse]
    total: int
    page: int
    page_size: int


# ---------------------------------------------------------------------------
# Subnet scan schemas
# ---------------------------------------------------------------------------


class SubnetScanRequest(BaseModel):
    """Request body for a subnet scan."""

    cidr: str

    @field_validator("cidr")
    @classmethod
    def validate_cidr(cls, v: str) -> str:
        """Validate that the value is a valid CIDR notation and RFC 1918 private range."""
        import ipaddress

        try:
            network = ipaddress.ip_network(v, strict=False)
        except ValueError as e:
            raise ValueError(f"Invalid CIDR notation: {e}") from e
        # Only allow private IP ranges (RFC 1918: 10/8, 172.16/12, 192.168/16)
        if not network.is_private:
            raise ValueError(
                "Only private IP ranges can be scanned (RFC 1918: "
                "10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16)"
            )
        # Reject ranges larger than /20 (4096 IPs) to prevent abuse
        if network.num_addresses > 4096:
            raise ValueError(
                f"CIDR range too large ({network.num_addresses} addresses). "
                "Maximum allowed: /20 (4096 addresses)."
            )
        return v


class SubnetScanResult(BaseModel):
    """A single discovered host from a subnet scan."""

    ip_address: str
    hostname: Optional[str] = None
    api_port_open: bool = False
    api_ssl_port_open: bool = False


class SubnetScanResponse(BaseModel):
    """Response for a subnet scan operation."""

    cidr: str
    discovered: list[SubnetScanResult]
    total_scanned: int
    total_discovered: int


# ---------------------------------------------------------------------------
# Bulk add from scan
# ---------------------------------------------------------------------------


class BulkDeviceAdd(BaseModel):
    """One device entry within a bulk-add request."""

    ip_address: str
    hostname: Optional[str] = None
    api_port: int = 8728
    api_ssl_port: int = 8729
    username: Optional[str] = None
    password: Optional[str] = None
    tls_mode: Optional[str] = None

    @field_validator("tls_mode")
    @classmethod
    def validate_tls_mode(cls, v: Optional[str]) -> Optional[str]:
        return _validate_tls_mode(v)


class BulkAddRequest(BaseModel):
    """
    Bulk-add devices selected from a scan result.

    shared_username / shared_password are used for all devices that do not
    provide their own credentials. tls_mode works the same way: a per-device
    value wins, then the shared value, then "auto".
    """

    devices: list[BulkDeviceAdd]
    shared_username: Optional[str] = None
    shared_password: Optional[str] = None
    tls_mode: Optional[str] = None

    @field_validator("tls_mode")
    @classmethod
    def validate_tls_mode(cls, v: Optional[str]) -> Optional[str]:
        return _validate_tls_mode(v)

    def tls_mode_for(self, entry: BulkDeviceAdd) -> str:
        """Resolve the connection mode for one entry.

        Defaults to "auto" rather than "plain": adoption must never silently
        produce a plain-text device without an explicit opt-in.
        """
        return entry.tls_mode or self.tls_mode or "auto"


class BulkAddResult(BaseModel):
    """Summary result of a bulk-add operation."""

    added: list[DeviceResponse]
    failed: list[dict]  # {ip_address, error}


# ---------------------------------------------------------------------------
# Credential-profile bulk add
# ---------------------------------------------------------------------------


class BulkAddDeviceEntry(BaseModel):
    """One device entry in the credential-profile bulk add."""

    ip_address: str
    hostname: Optional[str] = None  # use RouterOS identity, then IP if unavailable

    @field_validator("ip_address")
    @classmethod
    def validate_ip(cls, v: str) -> str:
        import ipaddress

        try:
            ipaddress.ip_address(v.strip())
        except ValueError as e:
            raise ValueError(f"Invalid IP address: {e}") from e
        return v.strip()


class BulkAddDefaults(BaseModel):
    """Default values applied to all devices in bulk add unless overridden."""

    # RouterOS defaults
    api_port: int = 8728
    api_ssl_port: int = 8729
    tls_mode: str = "auto"
    # SNMP defaults
    snmp_port: int = 161
    snmp_version: Optional[str] = None  # "v1", "v2c", "v3"
    snmp_profile_id: Optional[uuid.UUID] = None


class BulkAddWithProfileRequest(BaseModel):
    """Bulk-add devices using a credential profile."""

    credential_profile_id: uuid.UUID
    device_type: str = "routeros"  # "routeros" or "snmp"
    defaults: Optional[BulkAddDefaults] = None
    devices: list[BulkAddDeviceEntry]

    @field_validator("device_type")
    @classmethod
    def validate_device_type(cls, v: str) -> str:
        if v not in ("routeros", "snmp"):
            raise ValueError("device_type must be 'routeros' or 'snmp'")
        return v

    @field_validator("devices")
    @classmethod
    def validate_devices_not_empty(cls, v: list) -> list:
        if not v:
            raise ValueError("devices list must not be empty")
        if len(v) > 500:
            raise ValueError("Maximum 500 devices per bulk add request")
        return v


class BulkAddDeviceResult(BaseModel):
    """Result for a single device in bulk add."""

    ip_address: str
    hostname: Optional[str] = None
    success: bool
    device_id: Optional[uuid.UUID] = None
    error: Optional[str] = None


class BulkAddWithProfileResult(BaseModel):
    """Result of a credential-profile bulk add operation."""

    total: int
    succeeded: int
    failed: int
    results: list[BulkAddDeviceResult]


# ---------------------------------------------------------------------------
# DeviceGroup schemas
# ---------------------------------------------------------------------------


class DeviceGroupCreate(BaseModel):
    """Schema for creating a device group."""

    name: str
    description: Optional[str] = None


class DeviceGroupUpdate(BaseModel):
    """Schema for updating a device group."""

    name: Optional[str] = None
    description: Optional[str] = None


class DeviceGroupResponse(BaseModel):
    """Device group response schema."""

    id: uuid.UUID
    name: str
    description: Optional[str] = None
    device_count: int = 0
    created_at: datetime

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# DeviceTag schemas
# ---------------------------------------------------------------------------


class DeviceTagCreate(BaseModel):
    """Schema for creating a device tag."""

    name: str
    color: Optional[str] = None

    @field_validator("color")
    @classmethod
    def validate_color(cls, v: Optional[str]) -> Optional[str]:
        """Validate hex color format if provided."""
        if v is None:
            return v
        import re

        if not re.match(r"^#[0-9A-Fa-f]{6}$", v):
            raise ValueError("Color must be a valid 6-digit hex color (e.g. #FF5733)")
        return v


class DeviceTagUpdate(BaseModel):
    """Schema for updating a device tag."""

    name: Optional[str] = None
    color: Optional[str] = None

    @field_validator("color")
    @classmethod
    def validate_color(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        import re

        if not re.match(r"^#[0-9A-Fa-f]{6}$", v):
            raise ValueError("Color must be a valid 6-digit hex color (e.g. #FF5733)")
        return v


class DeviceTagResponse(BaseModel):
    """Device tag response schema."""

    id: uuid.UUID
    name: str
    color: Optional[str] = None

    model_config = {"from_attributes": True}


class DeviceConnectionTestResponse(BaseModel):
    """Result of a live connectivity probe against a device.

    Always returned with HTTP 200 when the probe ran: a device that cannot be
    reached is a successful test with a negative result, not a failed request.
    Callers branch on ``ok`` and ``reason``, and show ``message`` to the user.
    """

    ok: bool
    # How far the handshake got: "tcp", "tls", "login", "query", "done".
    stage: str
    # Stable classification: "ok", "unreachable", "timeout",
    # "tls_cipher_mismatch", "tls_cert_untrusted", "tls_cert_changed", "tls_error",
    # "auth_failed", "protocol_error", "unknown", "probe_unavailable".
    reason: str
    # Human-readable explanation, safe to display verbatim.
    message: str
    # Raw underlying error, for operators and support. May be null.
    detail: Optional[str] = None
    # The TLS mode the probe used.
    tls_mode: str
    # A mode that was *verified* to work when the configured one did not.
    # Populated only when the probe actually confirmed it, so it is a tested
    # recommendation rather than a guess.
    suggested_tls_mode: Optional[str] = None
    # Device identity, populated only on success.
    identity: Optional[str] = None
    version: Optional[str] = None
    board_name: Optional[str] = None
    elapsed_ms: int = 0
    # False when the poller could not be reached, so no verdict was possible.
    # Distinguishes "the device is broken" from "we could not ask".
    probe_available: bool = True
    checked_at: datetime
