"""Unit tests for the in-memory C4 device registry (Part 2).

Covers device registration, certificate binding, duplicate/conflict
rejection, fingerprint/serial lookup, revocation, renewal/supersession,
device disable/enable, and the device-identity vs certificate-identity
distinction. No private keys are stored or committed.
"""


import pytest
from cryptography import x509

from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.registry import (
    CertificateNotFoundError,
    CertificateStatus,
    DeviceRegistry,
    DeviceStatus,
    DuplicateCertificateError,
    DuplicateDeviceError,
    InvalidCertificateBindingError,
    RegistryError,
    UnknownDeviceError,
    certificate_device_id,
    certificate_fingerprint,
)


def make_ca_and_cert(device_id: str = "Z01-PIPE-A-01", zone: str = "Z01"):
    """Generate a dev CA, authorize the device, issue a cert."""
    ca = CertificateAuthority.generate()
    ca.authorize_device(device_id)
    key = CertificateAuthority.generate_device_key()
    csr = CertificateAuthority.create_csr(key, device_id)
    issued = ca.issue_device_certificate(csr, device_id)
    return ca, key, issued.certificate


def populated_registry() -> tuple[DeviceRegistry, x509.Certificate, x509.Certificate]:
    """Registry with two devices, each holding one active certificate."""
    registry = DeviceRegistry()
    _, _, cert1 = make_ca_and_cert("DEV-A", "Z01")
    _, _, cert2 = make_ca_and_cert("DEV-B", "Z02")
    registry.register_device("DEV-A", "Z01")
    registry.register_device("DEV-B", "Z02")
    registry.register_certificate("DEV-A", cert1)
    registry.register_certificate("DEV-B", cert2)
    return registry, cert1, cert2


# ------------------------------------------------------------- registration


def test_register_device_and_lookup() -> None:
    registry = DeviceRegistry()
    record = registry.register_device("DEV-1", "Z01")
    assert record.device_id == "DEV-1"
    assert record.zone_id == "Z01"
    assert record.status is DeviceStatus.ACTIVE
    assert registry.get_device("DEV-1") is record
    assert registry.get_device("NOPE") is None
    assert registry.require_device("DEV-1") is record
    with pytest.raises(UnknownDeviceError):
        registry.require_device("NOPE")


def test_register_device_rejects_duplicates_and_empty() -> None:
    registry = DeviceRegistry()
    registry.register_device("DEV-1", "Z01")
    with pytest.raises(DuplicateDeviceError):
        registry.register_device("DEV-1", "Z01")
    with pytest.raises(RegistryError):
        registry.register_device("", "Z01")
    with pytest.raises(RegistryError):
        registry.register_device("DEV-2", "")


def test_register_device_rejects_zone_reassignment_attempt() -> None:
    """A device_id cannot be silently rebound to a different zone."""
    registry = DeviceRegistry()
    registry.register_device("DEV-1", "Z01")
    with pytest.raises(DuplicateDeviceError):
        registry.register_device("DEV-1", "Z02")
    # And there is no API to mutate zone_id on an existing record.
    assert registry.get_device("DEV-1").zone_id == "Z01"


# ------------------------------------------------------- certificate binding


def test_register_certificate_binds_device_and_zone() -> None:
    registry, cert1, _ = populated_registry()
    device = registry.require_device("DEV-A")
    assert len(device.certificates) == 1
    record = next(iter(device.certificates.values()))
    assert record.serial_number == cert1.serial_number
    assert record.fingerprint_sha256 == certificate_fingerprint(cert1)
    assert record.status is CertificateStatus.ACTIVE
    assert record.not_after == cert1.not_valid_after_utc


def test_certificate_fingerprint_is_sha256_of_der() -> None:
    _, _, cert = make_ca_and_cert("DEV-X")
    fp = certificate_fingerprint(cert)
    assert len(fp) == 64
    int(fp, 16)  # valid hex
    # Deterministic for the same cert.
    assert certificate_fingerprint(cert) == fp


def test_certificate_device_id_extracts_san_binding() -> None:
    _, _, cert = make_ca_and_cert("DEV-SAN")
    assert certificate_device_id(cert) == "DEV-SAN"


def test_register_certificate_rejects_unknown_device() -> None:
    registry = DeviceRegistry()
    _, _, cert = make_ca_and_cert("DEV-GHOST")
    with pytest.raises(UnknownDeviceError):
        registry.register_certificate("DEV-GHOST", cert)


def test_register_certificate_rejects_binding_mismatch() -> None:
    registry = DeviceRegistry()
    _, _, cert_a = make_ca_and_cert("DEV-A")
    _, _, cert_b = make_ca_and_cert("DEV-B")
    registry.register_device("DEV-A", "Z01")
    registry.register_device("DEV-B", "Z02")
    # DEV-B's certificate cannot be registered under DEV-A.
    with pytest.raises(InvalidCertificateBindingError):
        registry.register_certificate("DEV-A", cert_b)


def test_register_certificate_rejects_duplicate() -> None:
    registry, cert1, _ = populated_registry()
    with pytest.raises(DuplicateCertificateError):
        registry.register_certificate("DEV-A", cert1)


# ------------------------------------------------------------------ lookup


def test_find_certificate_by_fingerprint_and_serial() -> None:
    registry, cert1, _ = populated_registry()
    fp = certificate_fingerprint(cert1)
    by_fp = registry.find_certificate("DEV-A", fingerprint_sha256=fp)
    assert by_fp is not None and by_fp.serial_number == cert1.serial_number
    by_serial = registry.find_certificate("DEV-A", serial_number=cert1.serial_number)
    assert by_serial is by_fp
    assert registry.find_certificate("DEV-A", fingerprint_sha256="0" * 64) is None
    assert registry.find_certificate("DEV-B", serial_number=cert1.serial_number) is None


def test_find_device_by_certificate() -> None:
    registry, cert1, cert2 = populated_registry()
    found1 = registry.find_device_by_certificate(cert1)
    found2 = registry.find_device_by_certificate(cert2)
    assert found1 is not None and found1[0].device_id == "DEV-A"
    assert found2 is not None and found2[0].device_id == "DEV-B"
    _, _, stranger = make_ca_and_cert("DEV-C")
    assert registry.find_device_by_certificate(stranger) is None


def test_device_and_certificate_identity_are_distinct() -> None:
    """One device identity may hold multiple certificate identities."""
    registry = DeviceRegistry()
    registry.register_device("DEV-A", "Z01")
    ca = CertificateAuthority.generate()
    ca.authorize_device("DEV-A")
    certs = []
    for _ in range(2):
        key = CertificateAuthority.generate_device_key()
        csr = CertificateAuthority.create_csr(key, "DEV-A")
        certs.append(ca.issue_device_certificate(csr, "DEV-A").certificate)
    r1 = registry.register_certificate("DEV-A", certs[0])
    registry.renew_certificate("DEV-A", certs[1])
    device = registry.require_device("DEV-A")
    assert len(device.certificates) == 2
    assert r1.fingerprint_sha256 != certificate_fingerprint(certs[1])
    assert r1.serial_number != certs[1].serial_number


# ------------------------------------------------------- status / disable


def test_disable_and_enable_device() -> None:
    registry, _, _ = populated_registry()
    registry.disable_device("DEV-A")
    assert registry.require_device("DEV-A").status is DeviceStatus.DISABLED
    registry.enable_device("DEV-A")
    assert registry.require_device("DEV-A").status is DeviceStatus.ACTIVE
    with pytest.raises(UnknownDeviceError):
        registry.disable_device("GHOST")


# ------------------------------------------------------------- revocation


def test_revoke_certificate_marks_status_and_reason() -> None:
    registry, cert1, _ = populated_registry()
    fp = certificate_fingerprint(cert1)
    record = registry.revoke_certificate(
        "DEV-A", fingerprint_sha256=fp, reason="key compromise"
    )
    assert record.status is CertificateStatus.REVOKED
    assert record.revocation_reason == "key compromise"
    # Idempotent.
    again = registry.revoke_certificate("DEV-A", fingerprint_sha256=fp)
    assert again.status is CertificateStatus.REVOKED


def test_revoke_by_serial_number() -> None:
    registry, cert1, _ = populated_registry()
    record = registry.revoke_certificate("DEV-A", serial_number=cert1.serial_number)
    assert record.status is CertificateStatus.REVOKED


def test_revoke_unknown_certificate_fails() -> None:
    registry, _, _ = populated_registry()
    with pytest.raises(CertificateNotFoundError):
        registry.revoke_certificate("DEV-A", serial_number=999999)
    with pytest.raises(UnknownDeviceError):
        registry.revoke_certificate("GHOST", serial_number=1)


# ----------------------------------------------------------------- renewal


def test_renewal_supersedes_previous_active_certificate() -> None:
    registry = DeviceRegistry()
    registry.register_device("DEV-A", "Z01")
    ca = CertificateAuthority.generate()
    ca.authorize_device("DEV-A")

    def issue() -> x509.Certificate:
        key = CertificateAuthority.generate_device_key()
        csr = CertificateAuthority.create_csr(key, "DEV-A")
        return ca.issue_device_certificate(csr, "DEV-A").certificate

    cert1, cert2 = issue(), issue()
    old = registry.register_certificate("DEV-A", cert1)
    superseded, new = registry.renew_certificate("DEV-A", cert2)

    assert new.fingerprint_sha256 == certificate_fingerprint(cert2)
    assert len(superseded) == 1
    assert superseded[0].fingerprint_sha256 == old.fingerprint_sha256
    assert old.status is CertificateStatus.SUPERSEDED
    assert old.superseded_by_fingerprint == new.fingerprint_sha256


def test_renewal_does_not_resurrect_revoked_certificate() -> None:
    registry = DeviceRegistry()
    registry.register_device("DEV-A", "Z01")
    ca = CertificateAuthority.generate()
    ca.authorize_device("DEV-A")

    def issue() -> x509.Certificate:
        key = CertificateAuthority.generate_device_key()
        csr = CertificateAuthority.create_csr(key, "DEV-A")
        return ca.issue_device_certificate(csr, "DEV-A").certificate

    cert1, cert2 = issue(), issue()
    registry.register_certificate("DEV-A", cert1)
    registry.revoke_certificate("DEV-A", serial_number=cert1.serial_number)
    registry.renew_certificate("DEV-A", cert2)
    assert registry.find_certificate(
        "DEV-A", fingerprint_sha256=certificate_fingerprint(cert1)
    ).status is CertificateStatus.REVOKED


def test_renewal_rejects_foreign_device_certificate() -> None:
    registry = DeviceRegistry()
    registry.register_device("DEV-A", "Z01")
    _, _, foreign_cert = make_ca_and_cert("DEV-B")
    with pytest.raises(InvalidCertificateBindingError):
        registry.renew_certificate("DEV-A", foreign_cert)


def test_certificate_status_lookup() -> None:
    registry, cert1, _ = populated_registry()
    assert registry.certificate_status("DEV-A", cert1) is CertificateStatus.ACTIVE
    registry.revoke_certificate("DEV-A", serial_number=cert1.serial_number)
    assert registry.certificate_status("DEV-A", cert1) is CertificateStatus.REVOKED
    assert registry.certificate_status("DEV-B", cert1) is None


# ------------------------------------------------------- no secret material


def test_registry_records_contain_no_private_key_material() -> None:
    registry, cert1, _ = populated_registry()
    for device in registry.list_devices():
        for record in device.certificates.values():
            fields = set(record.__dataclass_fields__)
            assert not any("key" in f and "fingerprint" not in f for f in fields)
            assert not hasattr(record, "private_key")
            assert not hasattr(device, "private_key")
