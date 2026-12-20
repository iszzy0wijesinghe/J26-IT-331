"""Unit tests for the C4 development Certificate Authority (Part 1).

Covers CA generation, self-signed root properties, device CSR creation,
CSR verification, authorized device certificate issuance and rejection of
invalid/unauthorized CSRs. No HMAC is used anywhere in this path.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from components.c4_trust import certificate_authority as ca_mod
from components.c4_trust.certificate_authority import (
    CertificateAuthority,
    CsrVerificationError,
    PrivateKeyPathError,
    UnauthorizedDeviceError,
    certificate_to_pem,
    load_certificate_pem,
    load_private_key_pem,
    private_key_to_pem,
    write_private_key_pem,
)


def make_ca(**kwargs) -> CertificateAuthority:
    return CertificateAuthority.generate(**kwargs)


def make_csr(device_id: str = "Z01-PIPE-A-01", **kwargs):
    key = CertificateAuthority.generate_device_key()
    csr = CertificateAuthority.create_csr(key, device_id, **kwargs)
    return key, csr


def verify_cert_signature(cert: x509.Certificate, issuer_public_key) -> None:
    issuer_public_key.verify(
        cert.signature,
        cert.tbs_certificate_bytes,
        ec.ECDSA(cert.signature_hash_algorithm),
    )


# ---------------------------------------------------------------- CA gen


def test_ca_generation_produces_self_signed_p256_root() -> None:
    ca = make_ca(common_name="GeoNex Test Root CA", validity_days=30)
    cert = ca.certificate

    assert isinstance(ca.private_key, ec.EllipticCurvePrivateKey)
    assert ca.private_key.curve.name == "secp256r1"

    bc = cert.extensions.get_extension_for_class(x509.BasicConstraints).value
    assert bc.ca is True
    assert bc.path_length == 0

    assert cert.subject == cert.issuer
    assert cert.signature_hash_algorithm.name == "sha256"

    now = datetime.now(UTC)
    assert cert.not_valid_before_utc <= now <= cert.not_valid_after_utc
    lifetime = cert.not_valid_after_utc - cert.not_valid_before_utc
    assert timedelta(days=30) < lifetime <= timedelta(days=30, minutes=10, seconds=5)


def test_ca_root_signature_verifies_with_own_key() -> None:
    ca = make_ca()
    verify_cert_signature(ca.certificate, ca.certificate.public_key())


def test_ca_serial_is_random_and_unique() -> None:
    ca1, ca2 = make_ca(), make_ca()
    assert ca1.certificate.serial_number != ca2.certificate.serial_number
    assert ca1.certificate.serial_number > 0


# ------------------------------------------------------- CSR creation/verify


def test_device_key_is_p256() -> None:
    key = CertificateAuthority.generate_device_key()
    assert isinstance(key, ec.EllipticCurvePrivateKey)
    assert key.curve.name == "secp256r1"


def test_create_csr_and_verify_extracts_device_binding() -> None:
    key, csr = make_csr("Z02-HUB-01")
    info = CertificateAuthority.verify_csr(csr)

    assert info.device_id == "Z02-HUB-01"
    assert info.common_name == "Z02-HUB-01"
    assert "P-256" in info.public_key_algorithm or "SECP256R1" in info.public_key_algorithm


def test_verify_csr_rejects_wrong_curve() -> None:
    p384_key = ec.generate_private_key(ec.SECP384R1())
    subject = x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME, "bad")])
    csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(subject)
        .sign(p384_key, hashes.SHA256())
    )
    with pytest.raises(CsrVerificationError):
        CertificateAuthority.verify_csr(csr)


def test_verify_csr_rejects_non_sha256_signature() -> None:
    key = CertificateAuthority.generate_device_key()
    subject = x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME, "Z01-PIPE-A-01")])
    csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(subject)
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.UniformResourceIdentifier("geonex:device:Z01-PIPE-A-01")]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA384())
    )
    with pytest.raises(CsrVerificationError):
        CertificateAuthority.verify_csr(csr)


def test_verify_csr_rejects_missing_device_san() -> None:
    key = CertificateAuthority.generate_device_key()
    subject = x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME, "no-san")])
    csr = x509.CertificateSigningRequestBuilder().subject_name(subject).sign(
        key, hashes.SHA256()
    )
    with pytest.raises(CsrVerificationError):
        CertificateAuthority.verify_csr(csr)


def test_verify_csr_rejects_tampered_signature() -> None:
    """Flip a byte inside the CSR signature region; verification must fail."""
    _, csr = make_csr("Z01-PIPE-A-01")
    der = bytearray(csr.public_bytes(serialization.Encoding.DER))
    der[-1] ^= 0xFF  # corrupt final signature byte
    tampered = x509.load_der_x509_csr(bytes(der))
    with pytest.raises(CsrVerificationError):
        CertificateAuthority.verify_csr(tampered)


# ------------------------------------------------------- issuance / rejection


def test_issue_device_certificate_happy_path() -> None:
    ca = make_ca()
    ca.authorize_device("Z01-PIPE-A-01")
    key, csr = make_csr("Z01-PIPE-A-01")

    issued = ca.issue_device_certificate(csr, "Z01-PIPE-A-01", validity_days=90)
    cert = issued.certificate

    assert issued.device_id == "Z01-PIPE-A-01"
    assert cert.serial_number == issued.serial_number
    verify_cert_signature(cert, ca.certificate.public_key())
    assert cert.issuer == ca.certificate.subject

    bc = cert.extensions.get_extension_for_class(x509.BasicConstraints).value
    assert bc.ca is False

    ku = cert.extensions.get_extension_for_class(x509.KeyUsage).value
    assert ku.digital_signature is True
    assert ku.key_cert_sign is False

    eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert x509.oid.ExtendedKeyUsageOID.CLIENT_AUTH in eku

    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert x509.UniformResourceIdentifier("geonex:device:Z01-PIPE-A-01") in san

    # Device public key in cert matches the CSR key
    assert cert.public_key().public_numbers() == key.public_key().public_numbers()


def test_issued_certificates_have_unique_serials() -> None:
    ca = make_ca()
    ca.authorize_device("DEV-1")
    ca.authorize_device("DEV-2")
    _, csr1 = make_csr("DEV-1")
    _, csr2 = make_csr("DEV-2")

    i1 = ca.issue_device_certificate(csr1, "DEV-1")
    i2 = ca.issue_device_certificate(csr2, "DEV-2")
    assert i1.serial_number != i2.serial_number
    assert i1.serial_number != ca.certificate.serial_number


def test_issue_rejects_unauthorized_device() -> None:
    ca = make_ca()
    _, csr = make_csr("Z09-UNKNOWN-99")
    with pytest.raises(UnauthorizedDeviceError):
        ca.issue_device_certificate(csr, "Z09-UNKNOWN-99")


def test_issue_rejects_device_id_mismatch() -> None:
    ca = make_ca()
    ca.authorize_device("Z01-PIPE-A-01")
    ca.authorize_device("Z01-PIPE-B-01")
    _, csr = make_csr("Z01-PIPE-A-01")
    with pytest.raises(CsrVerificationError):
        ca.issue_device_certificate(csr, "Z01-PIPE-B-01")


def test_issue_rejects_invalid_csr() -> None:
    ca = make_ca()
    ca.authorize_device("Z01-PIPE-A-01")
    _, csr = make_csr("Z01-PIPE-A-01")
    der = bytearray(csr.public_bytes(serialization.Encoding.DER))
    der[-1] ^= 0xFF
    tampered = x509.load_der_x509_csr(bytes(der))
    with pytest.raises(CsrVerificationError):
        ca.issue_device_certificate(tampered, "Z01-PIPE-A-01")


def test_issued_cert_does_not_verify_against_wrong_ca() -> None:
    ca1, ca2 = make_ca(), make_ca()
    ca1.authorize_device("DEV-X")
    _, csr = make_csr("DEV-X")
    cert = ca1.issue_device_certificate(csr, "DEV-X").certificate
    with pytest.raises(InvalidSignature):
        verify_cert_signature(cert, ca2.certificate.public_key())


# ------------------------------------------------------------- key handling


def test_private_key_pem_roundtrip() -> None:
    key = CertificateAuthority.generate_device_key()
    pem = private_key_to_pem(key)
    assert pem.startswith(b"-----BEGIN PRIVATE KEY-----")
    loaded = load_private_key_pem(pem)
    assert loaded.private_numbers() == key.private_numbers()


def test_certificate_pem_roundtrip() -> None:
    ca = make_ca()
    pem = certificate_to_pem(ca.certificate)
    cert = load_certificate_pem(pem)
    assert cert.serial_number == ca.certificate.serial_number
    assert cert.subject == ca.certificate.subject


def test_write_private_key_refuses_repo_path(tmp_path: Path) -> None:
    key = CertificateAuthority.generate_device_key()
    repo_path = Path(ca_mod.__file__).resolve().parents[2] / "leaked_key.pem"
    with pytest.raises(PrivateKeyPathError):
        write_private_key_pem(repo_path, key)
    assert not repo_path.exists()


def test_write_private_key_allows_external_path(tmp_path: Path) -> None:
    key = CertificateAuthority.generate_device_key()
    target = tmp_path / "nested" / "device_key.pem"
    written = write_private_key_pem(target, key)
    assert written.exists()
    assert load_private_key_pem(written.read_bytes()).private_numbers() == (
        key.private_numbers()
    )
