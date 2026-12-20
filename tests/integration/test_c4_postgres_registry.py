"""PostgreSQL registry integration tests with temporary tables."""

import hashlib
from datetime import UTC, datetime

import pytest
from cryptography.hazmat.primitives import serialization
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.packet_signer import DeviceSimulator
from components.c4_trust.postgres_registry import PostgresDeviceRegistry
from components.c4_trust.postgres_registry_admin import PostgresDeviceRegistryAdmin
from components.c4_trust.registry import (
    CertificateStatus,
    ConflictingRegistrationError,
    DeviceStatus,
    DuplicateCertificateError,
    DuplicateDeviceError,
    InvalidCertificateBindingError,
    RegistryError,
    certificate_fingerprint,
)
from components.c4_trust.signature_verifier import SignatureVerifier
from shared.config.settings import get_settings


@pytest.fixture
def registry_world():
    engine = create_engine(get_settings().database_url)

    ca = CertificateAuthority.generate()
    ca.authorize_device("DEV-1")

    key = CertificateAuthority.generate_device_key()
    csr = CertificateAuthority.create_csr(key, "DEV-1")
    cert = ca.issue_device_certificate(csr, "DEV-1").certificate

    fingerprint = certificate_fingerprint(cert)

    public_key = cert.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )

    try:
        with engine.connect() as connection:
            with connection.begin():
                connection.execute(text("""
                    CREATE TEMP TABLE c4_devices (
                        device_id VARCHAR(128) PRIMARY KEY,
                        zone_id VARCHAR(128) NOT NULL,
                        enabled BOOLEAN NOT NULL,
                        registered_at TIMESTAMPTZ DEFAULT now(),
                        disabled_at TIMESTAMPTZ
                    ) ON COMMIT PRESERVE ROWS
                """))

                connection.execute(text("""
                    CREATE TEMP TABLE c4_device_certificates (
                        certificate_id VARCHAR(80) PRIMARY KEY,
                        device_id VARCHAR(128) NOT NULL,
                        serial_number NUMERIC(48, 0) NOT NULL,
                        fingerprint_sha256 CHAR(64) NOT NULL UNIQUE,
                        subject_device_id VARCHAR(128) NOT NULL,
                        status VARCHAR(16) NOT NULL,
                        not_before TIMESTAMPTZ NOT NULL,
                        not_after TIMESTAMPTZ NOT NULL,
                        public_key_sha256 CHAR(64) NOT NULL,
                        certificate_pem TEXT,
                        issued_at TIMESTAMPTZ DEFAULT now(),
                        revocation_reason VARCHAR(256),
                        revoked_at TIMESTAMPTZ,
                        superseded_at TIMESTAMPTZ
                    ) ON COMMIT PRESERVE ROWS
                """))

                connection.execute(text("""
                    CREATE UNIQUE INDEX ux_c4_certs_one_active
                    ON c4_device_certificates (device_id)
                    WHERE status = 'ACTIVE'
                """))

                connection.execute(text("""
                    INSERT INTO c4_devices (device_id, zone_id, enabled)
                    VALUES ('DEV-1', 'Z01', TRUE)
                """))

                connection.execute(
                    text("""
                        INSERT INTO c4_device_certificates (
                            certificate_id, device_id, serial_number,
                            fingerprint_sha256, subject_device_id,
                            status, not_before, not_after,
                            public_key_sha256, certificate_pem
                        ) VALUES (
                            :cert_id, 'DEV-1', :serial,
                            :fingerprint, 'DEV-1',
                            'ACTIVE', :not_before, :not_after,
                            :public_key_hash, :pem
                        )
                    """),
                    {
                        "cert_id": f"sha256:{fingerprint}",
                        "serial": cert.serial_number,
                        "fingerprint": fingerprint,
                        "not_before": cert.not_valid_before_utc,
                        "not_after": cert.not_valid_after_utc,
                        "public_key_hash": hashlib.sha256(public_key).hexdigest(),
                        "pem": cert.public_bytes(
                            serialization.Encoding.PEM
                        ).decode("ascii"),
                    },
                )

            yield connection, ca, key, cert

    finally:
        engine.dispose()


def verify_packet(session, ca, key, cert, zone="Z01"):
    registry = PostgresDeviceRegistry(session)

    validator = CertificateValidator(ca.certificate, registry)
    verifier = SignatureVerifier(validator, registry)

    simulator = DeviceSimulator("DEV-1", zone, key, cert)
    now = datetime.now(UTC)
    envelope = simulator.sign_telemetry(observed_at=now).envelope

    return verifier.verify(
        envelope,
        expected_device_id="DEV-1",
        expected_zone="Z01",
        at_time=now,
    )


def test_postgres_registry_loads_certificate(registry_world):
    connection, _, _, cert = registry_world

    with Session(bind=connection) as session:
        registry = PostgresDeviceRegistry(session)
        device = registry.require_device("DEV-1")

        assert device.zone_id == "Z01"
        assert device.status is DeviceStatus.ACTIVE

        record = registry.find_certificate(
            "DEV-1",
            fingerprint_sha256=certificate_fingerprint(cert),
        )

        assert record is not None
        assert record.serial_number == cert.serial_number
        assert record.status is CertificateStatus.ACTIVE


def test_postgres_registry_verifies_signed_packet(registry_world):
    connection, ca, key, cert = registry_world

    with Session(bind=connection) as session:
        assert verify_packet(session, ca, key, cert).verified


def test_postgres_registry_rejects_revoked_certificate(registry_world):
    connection, ca, key, cert = registry_world

    with Session(bind=connection) as session:
        session.execute(text("""
            UPDATE c4_device_certificates SET status = 'REVOKED'
        """))

        result = verify_packet(session, ca, key, cert)

        assert not result.verified
        assert "CERTIFICATE_REVOKED" in result.reason_codes


def test_postgres_registry_rejects_disabled_device(registry_world):
    connection, ca, key, cert = registry_world

    with Session(bind=connection) as session:
        session.execute(text("""
            UPDATE c4_devices SET enabled = FALSE
        """))

        result = verify_packet(session, ca, key, cert)

        assert not result.verified
        assert "DEVICE_DISABLED" in result.reason_codes


def test_postgres_registry_detects_serial_mismatch(registry_world):
    connection, _, _, _ = registry_world

    with Session(bind=connection) as session:
        session.execute(text("""
            UPDATE c4_device_certificates
            SET serial_number = serial_number + 1
        """))

        with pytest.raises(RegistryError, match="serial mismatch"):
            PostgresDeviceRegistry(session).get_device("DEV-1")


def test_postgres_registry_rejects_missing_pem(registry_world):
    connection, _, _, _ = registry_world

    with Session(bind=connection) as session:
        session.execute(text("""
            UPDATE c4_device_certificates SET certificate_pem = NULL
        """))

        with pytest.raises(RegistryError, match="certificate unavailable"):
            PostgresDeviceRegistry(session).get_device("DEV-1")


def test_postgres_registry_rejects_wrong_zone(registry_world):
    connection, ca, key, cert = registry_world

    with Session(bind=connection) as session:
        result = verify_packet(session, ca, key, cert, zone="Z99")

        assert not result.verified
        assert "ZONE_NOT_AUTHORIZED" in result.reason_codes


def issue_test_certificate(ca, device_id):
    ca.authorize_device(device_id)
    key = CertificateAuthority.generate_device_key()
    csr = CertificateAuthority.create_csr(key, device_id)
    certificate = ca.issue_device_certificate(csr, device_id).certificate
    return key, certificate


def test_admin_registration_persists(registry_world):
    connection, ca, _, _ = registry_world
    _, certificate = issue_test_certificate(ca, "DEV-2")

    with Session(bind=connection) as session:
        registry = PostgresDeviceRegistryAdmin(session)
        registry.register_device("DEV-2", "Z02")
        registry.register_certificate("DEV-2", certificate)
        session.commit()

    with Session(bind=connection) as session:
        registry = PostgresDeviceRegistry(session)
        device = registry.require_device("DEV-2")

        assert device.zone_id == "Z02"
        assert len(device.active_certificates) == 1


def test_admin_duplicate_registration_rejected(registry_world):
    connection, ca, _, certificate = registry_world

    with Session(bind=connection) as session:
        registry = PostgresDeviceRegistryAdmin(session)

        with pytest.raises(DuplicateDeviceError):
            registry.register_device("DEV-1", "Z99")

        with pytest.raises(DuplicateCertificateError):
            registry.register_certificate("DEV-1", certificate)

        _, another_certificate = issue_test_certificate(ca, "DEV-1")

        with pytest.raises(ConflictingRegistrationError):
            registry.register_certificate("DEV-1", another_certificate)


def test_admin_device_disable_enable(registry_world):
    connection, ca, key, certificate = registry_world

    with Session(bind=connection) as session:
        registry = PostgresDeviceRegistryAdmin(session)

        disabled = registry.disable_device("DEV-1")
        assert disabled.status is DeviceStatus.DISABLED

        assert not verify_packet(session, ca, key, certificate).verified

        enabled = registry.enable_device("DEV-1")
        assert enabled.status is DeviceStatus.ACTIVE

        assert verify_packet(session, ca, key, certificate).verified


def test_admin_revocation_persists(registry_world):
    connection, ca, key, certificate = registry_world

    with Session(bind=connection) as session:
        registry = PostgresDeviceRegistryAdmin(session)

        record = registry.revoke_certificate(
            "DEV-1",
            fingerprint_sha256=certificate_fingerprint(certificate),
            reason="TEST_REVOCATION",
        )

        assert record.status is CertificateStatus.REVOKED
        session.commit()

    with Session(bind=connection) as session:
        result = verify_packet(session, ca, key, certificate)

        assert not result.verified
        assert "CERTIFICATE_REVOKED" in result.reason_codes


def test_admin_certificate_renewal(registry_world):
    connection, ca, old_key, old_certificate = registry_world

    new_key, new_certificate = issue_test_certificate(ca, "DEV-1")

    with Session(bind=connection) as session:
        registry = PostgresDeviceRegistryAdmin(session)

        superseded, active = registry.renew_certificate(
            "DEV-1", new_certificate
        )

        assert len(superseded) == 1
        assert superseded[0].status is CertificateStatus.SUPERSEDED
        assert active.status is CertificateStatus.ACTIVE

        assert not verify_packet(
            session, ca, old_key, old_certificate
        ).verified

        assert verify_packet(
            session, ca, new_key, new_certificate
        ).verified


def test_admin_invalid_renewal_preserves_active_certificate(registry_world):
    connection, ca, key, certificate = registry_world
    _, wrong_certificate = issue_test_certificate(ca, "DEV-2")

    with Session(bind=connection) as session:
        registry = PostgresDeviceRegistryAdmin(session)

        with pytest.raises(InvalidCertificateBindingError):
            registry.renew_certificate("DEV-1", wrong_certificate)

        assert verify_packet(session, ca, key, certificate).verified


def test_admin_renewal_rollback_preserves_previous_certificate(registry_world):
    connection, ca, old_key, old_certificate = registry_world

    _, new_certificate = issue_test_certificate(ca, "DEV-1")

    with Session(bind=connection) as session:
        registry = PostgresDeviceRegistryAdmin(session)

        registry.renew_certificate("DEV-1", new_certificate)
        session.rollback()

    with Session(bind=connection) as session:
        registry = PostgresDeviceRegistry(session)
        device = registry.require_device("DEV-1")

        assert len(device.active_certificates) == 1
        assert verify_packet(
            session, ca, old_key, old_certificate
        ).verified
