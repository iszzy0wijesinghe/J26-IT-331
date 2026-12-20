"""Transaction-bound PostgreSQL device and certificate registry."""

from __future__ import annotations

import hashlib

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from sqlalchemy import text
from sqlalchemy.orm import Session

from components.c4_trust.registry import (
    CertificateStatus,
    DeviceCertificateRecord,
    DeviceRecord,
    DeviceStatus,
    RegistryError,
    UnknownDeviceError,
    certificate_device_id,
    certificate_fingerprint,
)


class PostgresDeviceRegistry:
    """Read-side PostgreSQL registry compatible with C4 verification.

    The caller owns the transaction. Device-row locks are retained until
    transaction completion.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_device(self, device_id: str) -> DeviceRecord | None:
        row = self._session.execute(
            text(
                """
                SELECT device_id, zone_id, enabled
                FROM c4_devices
                WHERE device_id = :device_id
                FOR UPDATE
                """
            ),
            {"device_id": device_id},
        ).mappings().one_or_none()

        if row is None:
            return None

        device = DeviceRecord(
            device_id=row["device_id"],
            zone_id=row["zone_id"],
            status=(
                DeviceStatus.ACTIVE
                if row["enabled"]
                else DeviceStatus.DISABLED
            ),
        )

        rows = self._session.execute(
            text(
                """
                SELECT certificate_id, device_id, serial_number,
                       fingerprint_sha256, subject_device_id, status,
                       certificate_pem, public_key_sha256,
                       not_before, not_after, issued_at, revocation_reason
                FROM c4_device_certificates
                WHERE device_id = :device_id
                ORDER BY issued_at, certificate_id
                """
            ),
            {"device_id": device_id},
        ).mappings().all()

        for cert_row in rows:
            record = self._certificate_record(cert_row)
            device.certificates[record.fingerprint_sha256] = record

        if len(device.active_certificates) > 1:
            raise RegistryError("Multiple active certificates for device")

        return device

    @staticmethod
    def _certificate_record(row) -> DeviceCertificateRecord:
        pem = row["certificate_pem"]

        if not isinstance(pem, str) or not pem.strip():
            raise RegistryError("Registered public certificate unavailable")

        try:
            certificate = x509.load_pem_x509_certificate(
                pem.encode("ascii")
            )

            fingerprint = certificate_fingerprint(certificate)

            public_key_bytes = certificate.public_key().public_bytes(
                serialization.Encoding.DER,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            )

            public_key_hash = hashlib.sha256(public_key_bytes).hexdigest()

            if fingerprint != row["fingerprint_sha256"]:
                raise RegistryError("Stored certificate fingerprint mismatch")

            if row["certificate_id"] != f"sha256:{fingerprint}":
                raise RegistryError("Stored certificate identity mismatch")

            if certificate.serial_number != int(row["serial_number"]):
                raise RegistryError("Stored certificate serial mismatch")

            if certificate_device_id(certificate) != row["device_id"]:
                raise RegistryError("Stored certificate device binding mismatch")

            if row["subject_device_id"] != row["device_id"]:
                raise RegistryError("Stored certificate subject mismatch")

            if public_key_hash != row["public_key_sha256"]:
                raise RegistryError("Stored certificate public-key mismatch")

            if certificate.not_valid_before_utc != row["not_before"]:
                raise RegistryError("Stored certificate start date mismatch")

            if certificate.not_valid_after_utc != row["not_after"]:
                raise RegistryError("Stored certificate expiry mismatch")

            status = CertificateStatus(row["status"])

        except (ValueError, TypeError) as exc:
            raise RegistryError("Invalid stored certificate record") from exc

        return DeviceCertificateRecord(
            serial_number=certificate.serial_number,
            fingerprint_sha256=fingerprint,
            certificate=certificate,
            status=status,
            issued_at=row["issued_at"],
            not_after=row["not_after"],
            revocation_reason=row["revocation_reason"],
        )

    def require_device(self, device_id: str) -> DeviceRecord:
        device = self.get_device(device_id)

        if device is None:
            raise UnknownDeviceError(f"Unknown device: {device_id}")

        return device

    def find_certificate(
        self,
        device_id: str,
        *,
        fingerprint_sha256: str | None = None,
        serial_number: int | None = None,
    ) -> DeviceCertificateRecord | None:
        device = self.get_device(device_id)

        if device is None:
            return None

        if fingerprint_sha256 is not None:
            record = device.certificates.get(fingerprint_sha256)

            if record is None:
                return None

            if (
                serial_number is not None
                and record.serial_number != serial_number
            ):
                return None

            return record

        if serial_number is not None:
            matches = [
                record
                for record in device.certificates.values()
                if record.serial_number == serial_number
            ]

            if len(matches) == 1:
                return matches[0]

        return None

    def certificate_status(
        self,
        device_id: str,
        certificate: x509.Certificate,
    ) -> CertificateStatus | None:
        record = self.find_certificate(
            device_id,
            fingerprint_sha256=certificate_fingerprint(certificate),
            serial_number=certificate.serial_number,
        )

        return record.status if record is not None else None
