"""In-memory device registry for GeoNex C4 trust validation.

Part 2 scope: device registration, certificate lookup, device identity vs
certificate identity separation, authorized zone binding, certificate
serial number and SHA-256 fingerprint tracking, device status, certificate
revocation and renewal support.

IMPORTANT (development milestone limitation): this registry is in-memory
only. A persistent registry plus durable revocation storage (e.g. backed by
the Core database with an approved migration) is REQUIRED before any
production or multi-process deployment. State here does not survive process
restart.

This module never stores private keys — only public certificates and
non-secret metadata.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import serialization

DEVICE_SAN_PREFIX = "geonex:device:"


class RegistryError(Exception):
    """Base class for registry failures."""


class DuplicateDeviceError(RegistryError):
    """Raised when registering a device_id that already exists."""


class ConflictingRegistrationError(RegistryError):
    """Raised when a registration conflicts with existing records."""


class UnknownDeviceError(RegistryError):
    """Raised when operating on a device_id that is not registered."""


class DuplicateCertificateError(RegistryError):
    """Raised when registering a certificate already on record."""


class CertificateNotFoundError(RegistryError):
    """Raised when a certificate lookup target does not exist."""


class InvalidCertificateBindingError(RegistryError):
    """Raised when a certificate's device binding does not match the device."""


class DeviceStatus(StrEnum):
    ACTIVE = "ACTIVE"
    DISABLED = "DISABLED"


class CertificateStatus(StrEnum):
    ACTIVE = "ACTIVE"
    REVOKED = "REVOKED"
    SUPERSEDED = "SUPERSEDED"


@dataclass
class DeviceCertificateRecord:
    """Certificate-identity record bound to a device identity.

    Certificate identity is the (serial_number, SHA-256 fingerprint) pair;
    it is deliberately separate from the stable device identity.
    """

    serial_number: int
    fingerprint_sha256: str
    certificate: x509.Certificate
    status: CertificateStatus = CertificateStatus.ACTIVE
    issued_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    not_after: datetime | None = None
    revocation_reason: str | None = None
    superseded_by_fingerprint: str | None = None


@dataclass
class DeviceRecord:
    """Stable device identity with its authorized zone and certificates."""

    device_id: str
    zone_id: str
    status: DeviceStatus = DeviceStatus.ACTIVE
    certificates: dict[str, DeviceCertificateRecord] = field(default_factory=dict)

    @property
    def active_certificates(self) -> list[DeviceCertificateRecord]:
        return [
            record
            for record in self.certificates.values()
            if record.status is CertificateStatus.ACTIVE
        ]


def certificate_fingerprint(certificate: x509.Certificate) -> str:
    """SHA-256 fingerprint of the certificate DER encoding (hex)."""
    return hashlib.sha256(
        certificate.public_bytes(serialization.Encoding.DER)
    ).hexdigest()


def certificate_device_id(certificate: x509.Certificate) -> str | None:
    """Extract the ``geonex:device:`` SAN URI device binding, if present."""
    try:
        san = certificate.extensions.get_extension_for_class(
            x509.SubjectAlternativeName
        ).value
    except x509.ExtensionNotFound:
        return None
    for name in san:
        if isinstance(name, x509.UniformResourceIdentifier) and name.value.startswith(
            DEVICE_SAN_PREFIX
        ):
            return name.value.removeprefix(DEVICE_SAN_PREFIX)
    return None


class DeviceRegistry:
    """In-memory registry mapping device identities to certificate records."""

    def __init__(self) -> None:
        self._devices: dict[str, DeviceRecord] = {}

    # -- device identity ---------------------------------------------------

    def register_device(
        self,
        device_id: str,
        zone_id: str,
        *,
        status: DeviceStatus = DeviceStatus.ACTIVE,
    ) -> DeviceRecord:
        """Register a device identity authorized for ``zone_id``.

        Duplicate device_ids are rejected. A device_id may only ever be
        bound to one authorized zone for its lifetime in this registry.
        """
        if not device_id:
            raise RegistryError("device_id must not be empty")
        if not zone_id:
            raise RegistryError("zone_id must not be empty")
        if device_id in self._devices:
            raise DuplicateDeviceError(f"Device already registered: {device_id}")
        record = DeviceRecord(device_id=device_id, zone_id=zone_id, status=status)
        self._devices[device_id] = record
        return record

    def get_device(self, device_id: str) -> DeviceRecord | None:
        return self._devices.get(device_id)

    def require_device(self, device_id: str) -> DeviceRecord:
        record = self._devices.get(device_id)
        if record is None:
            raise UnknownDeviceError(f"Unknown device: {device_id}")
        return record

    def list_devices(self) -> list[DeviceRecord]:
        return list(self._devices.values())

    def disable_device(self, device_id: str) -> DeviceRecord:
        record = self.require_device(device_id)
        record.status = DeviceStatus.DISABLED
        return record

    def enable_device(self, device_id: str) -> DeviceRecord:
        record = self.require_device(device_id)
        record.status = DeviceStatus.ACTIVE
        return record

    # -- certificate identity ----------------------------------------------

    def register_certificate(
        self,
        device_id: str,
        certificate: x509.Certificate,
        *,
        issued_at: datetime | None = None,
    ) -> DeviceCertificateRecord:
        """Bind a certificate to a registered device.

        The certificate SAN device binding must match ``device_id``.
        Re-registering the identical certificate is rejected as a
        duplicate; a different certificate for the same device is a renewal
        candidate and must go through ``renew_certificate``.
        """
        device = self.require_device(device_id)

        bound_id = certificate_device_id(certificate)
        if bound_id is None:
            raise InvalidCertificateBindingError(
                f"Certificate for {device_id} has no geonex:device SAN binding"
            )
        if bound_id != device_id:
            raise InvalidCertificateBindingError(
                f"Certificate binds device {bound_id!r}, not {device_id!r}"
            )

        fingerprint = certificate_fingerprint(certificate)
        if fingerprint in device.certificates:
            raise DuplicateCertificateError(
                f"Certificate {fingerprint[:16]}… already registered "
                f"for device {device_id}"
            )

        record = DeviceCertificateRecord(
            serial_number=certificate.serial_number,
            fingerprint_sha256=fingerprint,
            certificate=certificate,
            issued_at=issued_at or datetime.now(UTC),
            not_after=certificate.not_valid_after_utc,
        )
        device.certificates[fingerprint] = record
        return record

    def find_certificate(
        self,
        device_id: str,
        *,
        fingerprint_sha256: str | None = None,
        serial_number: int | None = None,
    ) -> DeviceCertificateRecord | None:
        """Look up a certificate record by fingerprint and/or serial number."""
        device = self._devices.get(device_id)
        if device is None:
            return None
        if fingerprint_sha256 is not None:
            record = device.certificates.get(fingerprint_sha256)
            if record is not None:
                if serial_number is not None and record.serial_number != serial_number:
                    return None
                return record
            return None
        if serial_number is not None:
            for record in device.certificates.values():
                if record.serial_number == serial_number:
                    return record
        return None

    def find_device_by_certificate(
        self, certificate: x509.Certificate
    ) -> tuple[DeviceRecord, DeviceCertificateRecord] | None:
        """Locate the device and certificate record for a presented cert.

        Matches on the SHA-256 fingerprint first, then falls back to serial
        number so that a certificate with a forged/ mismatched fingerprint
        claim cannot silently bind to a different record.
        """
        fingerprint = certificate_fingerprint(certificate)
        serial = certificate.serial_number
        # Strict match: fingerprint AND serial must both match a record.
        # The SHA-256 fingerprint is the primary certificate identity; the
        # serial number is a CA-assigned secondary identifier.
        for device in self._devices.values():
            record = device.certificates.get(fingerprint)
            if record is not None and record.serial_number == serial:
                return device, record
        return None

    # -- revocation and renewal ---------------------------------------------

    def revoke_certificate(
        self,
        device_id: str,
        *,
        fingerprint_sha256: str | None = None,
        serial_number: int | None = None,
        reason: str = "",
    ) -> DeviceCertificateRecord:
        """Revoke a certificate. Revocation is per-certificate, not per-device."""
        self.require_device(device_id)
        record = self.find_certificate(
            device_id,
            fingerprint_sha256=fingerprint_sha256,
            serial_number=serial_number,
        )
        if record is None:
            raise CertificateNotFoundError(
                f"No certificate record found for device {device_id}"
            )
        if record.status is CertificateStatus.REVOKED:
            return record
        record.status = CertificateStatus.REVOKED
        record.revocation_reason = reason or None
        return record

    def renew_certificate(
        self,
        device_id: str,
        new_certificate: x509.Certificate,
        *,
        issued_at: datetime | None = None,
    ) -> tuple[DeviceCertificateRecord, DeviceCertificateRecord]:
        """Register a renewal certificate and supersede prior active certs.

        The new certificate must bind the same device_id. Previously ACTIVE
        certificates for the device become SUPERSEDED and are rejected by
        the validator. Revoked certificates remain REVOKED.

        Returns ``(superseded_records, new_record)``.
        """
        device = self.require_device(device_id)
        new_record = self.register_certificate(
            device_id, new_certificate, issued_at=issued_at
        )

        superseded: list[DeviceCertificateRecord] = []
        for record in device.certificates.values():
            if (
                record.status is CertificateStatus.ACTIVE
                and record.fingerprint_sha256 != new_record.fingerprint_sha256
            ):
                record.status = CertificateStatus.SUPERSEDED
                record.superseded_by_fingerprint = new_record.fingerprint_sha256
                superseded.append(record)

        return superseded, new_record

    def certificate_status(
        self, device_id: str, certificate: x509.Certificate
    ) -> CertificateStatus | None:
        """Return the registry status for a presented certificate, if known."""
        found = self.find_device_by_certificate(certificate)
        if found is None:
            return None
        device, record = found
        if device.device_id != device_id:
            return None
        return record.status

    # -- state export / import (development persistence) ---------------------

    REGISTRY_STATE_VERSION = 1

    def export_state(self) -> dict[str, Any]:
        """JSON-serializable snapshot of registry state (dev/test use).

        Certificates are exported as PEM — public material only. Private
        keys are never part of the registry and cannot appear here.
        """
        devices = []
        for device in self._devices.values():
            certificates = []
            for record in device.certificates.values():
                certificates.append(
                    {
                        "serial_number": record.serial_number,
                        "fingerprint_sha256": record.fingerprint_sha256,
                        "certificate_pem": record.certificate.public_bytes(
                            serialization.Encoding.PEM
                        ).decode("ascii"),
                        "status": record.status.value,
                        "issued_at": record.issued_at.isoformat(),
                        "not_after": (
                            record.not_after.isoformat()
                            if record.not_after is not None
                            else None
                        ),
                        "revocation_reason": record.revocation_reason,
                        "superseded_by_fingerprint": (
                            record.superseded_by_fingerprint
                        ),
                    }
                )
            devices.append(
                {
                    "device_id": device.device_id,
                    "zone_id": device.zone_id,
                    "status": device.status.value,
                    "certificates": certificates,
                }
            )
        return {
            "version": self.REGISTRY_STATE_VERSION,
            "devices": devices,
        }

    @staticmethod
    def _parse_dt(value: Any, field_name: str) -> datetime | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise RegistryError(f"invalid {field_name} in registry state")
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as exc:
            raise RegistryError(
                f"invalid {field_name} in registry state"
            ) from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise RegistryError(f"{field_name} must be timezone-aware")
        return parsed

    def import_state(self, state: dict[str, Any]) -> None:
        """Restore registry state from ``export_state`` output.

        Requires an EMPTY registry — import is a restore operation, not a
        merge. Raises RegistryError on version mismatch, malformed state,
        or a certificate whose recomputed fingerprint differs from the
        recorded one (tamper detection).
        """
        if self._devices:
            raise RegistryError(
                "import_state requires an empty registry"
            )
        if not isinstance(state, dict) or state.get("version") != (
            self.REGISTRY_STATE_VERSION
        ):
            raise RegistryError("unsupported registry state version")
        devices = state.get("devices")
        if not isinstance(devices, list):
            raise RegistryError("registry state missing devices list")

        for raw_device in devices:
            if not isinstance(raw_device, dict):
                raise RegistryError("malformed device entry in registry state")
            device_id = raw_device.get("device_id")
            zone_id = raw_device.get("zone_id")
            if not device_id or not zone_id:
                raise RegistryError("device entry missing id or zone")
            try:
                device_status = DeviceStatus(raw_device.get("status"))
            except ValueError as exc:
                raise RegistryError("unknown device status") from exc
            device = DeviceRecord(
                device_id=device_id, zone_id=zone_id, status=device_status
            )

            raw_certs = raw_device.get("certificates") or []
            if not isinstance(raw_certs, list):
                raise RegistryError("malformed certificates list")
            for raw_cert in raw_certs:
                pem = raw_cert.get("certificate_pem")
                if not isinstance(pem, str):
                    raise RegistryError("certificate entry missing PEM")
                try:
                    certificate = x509.load_pem_x509_certificate(
                        pem.encode("ascii")
                    )
                except (ValueError, TypeError) as exc:
                    raise RegistryError(
                        "invalid certificate PEM in registry state"
                    ) from exc
                fingerprint = certificate_fingerprint(certificate)
                if fingerprint != raw_cert.get("fingerprint_sha256"):
                    raise RegistryError(
                        "certificate fingerprint mismatch in registry state"
                    )
                try:
                    cert_status = CertificateStatus(
                        raw_cert.get("status")
                    )
                except ValueError as exc:
                    raise RegistryError(
                        "unknown certificate status"
                    ) from exc
                device.certificates[fingerprint] = DeviceCertificateRecord(
                    serial_number=int(raw_cert["serial_number"]),
                    fingerprint_sha256=fingerprint,
                    certificate=certificate,
                    status=cert_status,
                    issued_at=(
                        self._parse_dt(raw_cert.get("issued_at"), "issued_at")
                        or datetime.now(UTC)
                    ),
                    not_after=self._parse_dt(
                        raw_cert.get("not_after"), "not_after"
                    ),
                    revocation_reason=raw_cert.get("revocation_reason"),
                    superseded_by_fingerprint=raw_cert.get(
                        "superseded_by_fingerprint"
                    ),
                )
            self._devices[device_id] = device
