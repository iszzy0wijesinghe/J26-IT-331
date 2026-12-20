"""Transaction-bound PostgreSQL device and certificate administration."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from sqlalchemy import text

from components.c4_trust.postgres_registry import PostgresDeviceRegistry
from components.c4_trust.registry import (
    CertificateNotFoundError,
    CertificateStatus,
    ConflictingRegistrationError,
    DeviceCertificateRecord,
    DeviceRecord,
    DeviceStatus,
    DuplicateCertificateError,
    DuplicateDeviceError,
    InvalidCertificateBindingError,
    RegistryError,
    certificate_device_id,
    certificate_fingerprint,
)


class PostgresDeviceRegistryAdmin(PostgresDeviceRegistry):
    """Administrative registry operations.

    All operations require a trusted, authorized caller.
    The caller owns commit and rollback.
    """

    def register_device(
        self,
        device_id: str,
        zone_id: str,
        *,
        status: DeviceStatus = DeviceStatus.ACTIVE,
    ) -> DeviceRecord:
        if not device_id or not zone_id:
            raise RegistryError("Device and zone IDs are required")

        if len(device_id) > 128 or len(zone_id) > 128:
            raise RegistryError("Device or zone ID exceeds maximum length")

        enabled = DeviceStatus(status) is DeviceStatus.ACTIVE

        inserted = self._session.execute(
            text("""
                INSERT INTO c4_devices (
                    device_id, zone_id, enabled, disabled_at
                )
                VALUES (
                    :device_id, :zone_id, :enabled,
                    CASE WHEN :enabled THEN NULL ELSE now() END
                )
                ON CONFLICT (device_id) DO NOTHING
                RETURNING device_id
            """),
            {
                "device_id": device_id,
                "zone_id": zone_id,
                "enabled": enabled,
            },
        ).scalar_one_or_none()

        if inserted is None:
            raise DuplicateDeviceError(
                f"Device already registered: {device_id}"
            )

        return self.require_device(device_id)

    def disable_device(self, device_id: str) -> DeviceRecord:
        self.require_device(device_id)

        self._session.execute(
            text("""
                UPDATE c4_devices
                SET enabled = FALSE,
                    disabled_at = COALESCE(disabled_at, now())
                WHERE device_id = :device_id
            """),
            {"device_id": device_id},
        )

        return self.require_device(device_id)

    def enable_device(self, device_id: str) -> DeviceRecord:
        self.require_device(device_id)

        self._session.execute(
            text("""
                UPDATE c4_devices
                SET enabled = TRUE, disabled_at = NULL
                WHERE device_id = :device_id
            """),
            {"device_id": device_id},
        )

        return self.require_device(device_id)

    @staticmethod
    def _validate_binding(
        device_id: str,
        certificate: x509.Certificate,
    ) -> None:
        if certificate_device_id(certificate) != device_id:
            raise InvalidCertificateBindingError(
                "Certificate does not bind the registered device"
            )

    def _insert_certificate(
        self,
        device_id: str,
        certificate: x509.Certificate,
        issued_at: datetime | None,
    ) -> DeviceCertificateRecord:
        self._validate_binding(device_id, certificate)

        issued_at = issued_at or datetime.now(UTC)

        if issued_at.tzinfo is None or issued_at.utcoffset() is None:
            raise RegistryError("issued_at must be timezone-aware")

        fingerprint = certificate_fingerprint(certificate)

        public_key = certificate.public_key().public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )

        inserted = self._session.execute(
            text("""
                INSERT INTO c4_device_certificates (
                    certificate_id,
                    device_id,
                    serial_number,
                    fingerprint_sha256,
                    subject_device_id,
                    status,
                    not_before,
                    not_after,
                    public_key_sha256,
                    certificate_pem,
                    issued_at
                )
                VALUES (
                    :certificate_id,
                    :device_id,
                    :serial_number,
                    :fingerprint,
                    :device_id,
                    'ACTIVE',
                    :not_before,
                    :not_after,
                    :public_key_hash,
                    :certificate_pem,
                    :issued_at
                )
                ON CONFLICT DO NOTHING
                RETURNING certificate_id
            """),
            {
                "certificate_id": f"sha256:{fingerprint}",
                "device_id": device_id,
                "serial_number": certificate.serial_number,
                "fingerprint": fingerprint,
                "not_before": certificate.not_valid_before_utc,
                "not_after": certificate.not_valid_after_utc,
                "public_key_hash": hashlib.sha256(public_key).hexdigest(),
                "certificate_pem": certificate.public_bytes(
                    serialization.Encoding.PEM
                ).decode("ascii"),
                "issued_at": issued_at,
            },
        ).scalar_one_or_none()

        if inserted is None:
            raise DuplicateCertificateError("Certificate registration conflict")

        record = self.find_certificate(
            device_id,
            fingerprint_sha256=fingerprint,
        )

        if record is None:
            raise RegistryError("Inserted certificate not found")

        return record

    def register_certificate(
        self,
        device_id: str,
        certificate: x509.Certificate,
        *,
        issued_at: datetime | None = None,
    ) -> DeviceCertificateRecord:
        device = self.require_device(device_id)
        self._validate_binding(device_id, certificate)

        fingerprint = certificate_fingerprint(certificate)

        if fingerprint in device.certificates:
            raise DuplicateCertificateError("Certificate already registered")

        if device.active_certificates:
            raise ConflictingRegistrationError(
                "An active certificate exists; use renew_certificate"
            )

        return self._insert_certificate(
            device_id, certificate, issued_at
        )

    def revoke_certificate(
        self,
        device_id: str,
        *,
        fingerprint_sha256: str | None = None,
        serial_number: int | None = None,
        reason: str = "",
    ) -> DeviceCertificateRecord:
        self.require_device(device_id)

        if len(reason) > 256:
            raise RegistryError("Revocation reason exceeds maximum length")

        record = self.find_certificate(
            device_id,
            fingerprint_sha256=fingerprint_sha256,
            serial_number=serial_number,
        )

        if record is None:
            raise CertificateNotFoundError("Certificate not registered")

        if record.status is CertificateStatus.REVOKED:
            return record

        self._session.execute(
            text("""
                UPDATE c4_device_certificates
                SET status = 'REVOKED',
                    revoked_at = now(),
                    revocation_reason = :reason
                WHERE device_id = :device_id
                  AND fingerprint_sha256 = :fingerprint
            """),
            {
                "device_id": device_id,
                "fingerprint": record.fingerprint_sha256,
                "reason": reason or None,
            },
        )

        updated = self.find_certificate(
            device_id,
            fingerprint_sha256=record.fingerprint_sha256,
        )

        if updated is None:
            raise RegistryError("Revoked certificate not found")

        return updated

    def renew_certificate(
        self,
        device_id: str,
        new_certificate: x509.Certificate,
        *,
        issued_at: datetime | None = None,
    ) -> tuple[list[DeviceCertificateRecord], DeviceCertificateRecord]:
        # Savepoint protects the previous active certificate if renewal fails.
        with self._session.begin_nested():
            device = self.require_device(device_id)
            self._validate_binding(device_id, new_certificate)

            fingerprint = certificate_fingerprint(new_certificate)

            if fingerprint in device.certificates:
                raise DuplicateCertificateError(
                    "Renewal certificate already registered"
                )

            old_fingerprints = [
                record.fingerprint_sha256
                for record in device.active_certificates
            ]

            self._session.execute(
                text("""
                    UPDATE c4_device_certificates
                    SET status = 'SUPERSEDED',
                        superseded_at = now()
                    WHERE device_id = :device_id
                      AND status = 'ACTIVE'
                """),
                {"device_id": device_id},
            )

            new_record = self._insert_certificate(
                device_id,
                new_certificate,
                issued_at,
            )

            refreshed = self.require_device(device_id)

            superseded = [
                refreshed.certificates[item]
                for item in old_fingerprints
            ]

            return superseded, new_record
