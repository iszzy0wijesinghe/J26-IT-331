"""Unit tests for the C4 X.509 certificate validator (Part 2).

Covers valid registered certificates, unknown devices, expired and
not-yet-valid certificates, wrong CA, revoked/disabled/superseded
identities, SAN/zone/fingerprint mismatches, invalid key usage and
malformed inputs. All certificates are generated dynamically; no private
keys or certificates are committed.
"""

from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from components.c4_trust.certificate_authority import (
    SIGNATURE_HASH,
    CertificateAuthority,
)
from components.c4_trust.certificate_validator import (
    CertificateValidator,
    ValidationStatus,
)
from components.c4_trust.registry import (
    DeviceRegistry,
    certificate_fingerprint,
)

DEVICE_ID = "Z01-PIPE-A-01"
ZONE_ID = "Z01"


def issue_cert(
    ca: CertificateAuthority,
    device_id: str = DEVICE_ID,
    *,
    device_key: ec.EllipticCurvePrivateKey | None = None,
    serial: int | None = None,
    not_before: datetime | None = None,
    not_after: datetime | None = None,
    digital_signature: bool = True,
    include_san: bool = True,
    include_basic_constraints: bool = True,
    include_key_usage: bool = True,
    include_eku: bool = True,
    sign_with: ec.EllipticCurvePrivateKey | None = None,
) -> tuple[ec.EllipticCurvePrivateKey, x509.Certificate]:
    """Issue a device-style certificate with overridable fields.

    Mirrors the extension profile produced by
    ``CertificateAuthority.issue_device_certificate`` so tests can vary
    one attribute at a time.
    """
    key = device_key or CertificateAuthority.generate_device_key()
    now = datetime.now(UTC)
    nb = not_before or (now - timedelta(minutes=5))
    na = not_after or (now + timedelta(days=365))

    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, device_id)])
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca.certificate.subject)
        .public_key(key.public_key())
        .serial_number(serial if serial is not None else x509.random_serial_number())
        .not_valid_before(nb)
        .not_valid_after(na)
    )
    if include_basic_constraints:
        builder = builder.add_extension(
            x509.BasicConstraints(ca=False, path_length=None), critical=True
        )
    if include_key_usage:
        builder = builder.add_extension(
            x509.KeyUsage(
                digital_signature=digital_signature,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
    if include_eku:
        builder = builder.add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False
        )
    if include_san:
        builder = builder.add_extension(
            x509.SubjectAlternativeName(
                [x509.UniformResourceIdentifier(f"geonex:device:{device_id}")]
            ),
            critical=False,
        )
    builder = builder.add_extension(
        x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
    ).add_extension(
        x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(
            ca.certificate.extensions.get_extension_for_class(
                x509.SubjectKeyIdentifier
            ).value
        ),
        critical=False,
    )
    signer = sign_with or ca.private_key
    cert = builder.sign(signer, SIGNATURE_HASH)
    return key, cert


class Fixture:
    """CA + registry + validator with one registered, valid device."""

    def __init__(self) -> None:
        self.ca = CertificateAuthority.generate(common_name="GeoNex Test Root")
        self.ca.authorize_device(DEVICE_ID)
        self.other_ca = CertificateAuthority.generate(common_name="Rogue Root")
        self.other_ca.authorize_device(DEVICE_ID)

        self.registry = DeviceRegistry()
        self.registry.register_device(DEVICE_ID, ZONE_ID)
        self.registry.register_device("DEV-OTHER", "Z02")

        _, self.cert = issue_cert(self.ca, DEVICE_ID)
        self.registry.register_certificate(DEVICE_ID, self.cert)

        _, other_cert = issue_cert(self.other_ca, "DEV-OTHER")
        self.registry.register_certificate("DEV-OTHER", other_cert)
        self.other_cert = other_cert

        self.validator = CertificateValidator(self.ca.certificate, self.registry)

    def register(self, cert: x509.Certificate, device_id: str = DEVICE_ID):
        return self.registry.register_certificate(device_id, cert)


@pytest.fixture()
def fx() -> Fixture:
    return Fixture()


# --------------------------------------------------------------- happy path


def test_valid_registered_certificate(fx: Fixture) -> None:
    result = fx.validator.validate(fx.cert)
    assert result.valid
    assert result.status is ValidationStatus.VALID
    assert result.device_id == DEVICE_ID
    assert result.zone_id == ZONE_ID
    assert result.certificate_serial == fx.cert.serial_number
    assert result.certificate_fingerprint == certificate_fingerprint(fx.cert)
    assert result.reason_codes == ()


def test_valid_with_expected_device_and_zone(fx: Fixture) -> None:
    result = fx.validator.validate(
        fx.cert, expected_device_id=DEVICE_ID, expected_zone=ZONE_ID
    )
    assert result.valid


def test_validator_needs_no_ca_private_key(fx: Fixture) -> None:
    """Validation must work with only the public root certificate."""
    root_only = CertificateValidator(fx.ca.certificate, fx.registry)
    assert root_only.validate(fx.cert).valid
    # The validator object holds no reference to CA private key material.
    assert not hasattr(fx.validator, "private_key")


# ------------------------------------------------------------- identity/SAN


def test_missing_device_san_rejected(fx: Fixture) -> None:
    # Registry refuses SAN-less certs, but the validator must reject them
    # on its own before any registry lookup.
    _, cert = issue_cert(fx.ca, DEVICE_ID, include_san=False)
    result = fx.validator.validate(cert)
    assert not result.valid
    assert "MISSING_DEVICE_IDENTITY" in result.reason_codes


def test_san_device_mismatch_rejected(fx: Fixture) -> None:
    """Certificate for DEV-OTHER must not validate as DEVICE_ID."""
    result = fx.validator.validate(
        fx.other_cert, expected_device_id=DEVICE_ID
    )
    assert not result.valid
    assert "DEVICE_IDENTITY_MISMATCH" in result.reason_codes


def test_unregistered_device_identity_rejected(fx: Fixture) -> None:
    _, cert = issue_cert(fx.ca, "DEV-GHOST")
    # Cannot register under an unknown device; validate anyway.
    result = fx.validator.validate(cert)
    assert not result.valid
    assert "DEVICE_NOT_REGISTERED" in result.reason_codes


def test_zone_mismatch_rejected(fx: Fixture) -> None:
    result = fx.validator.validate(fx.cert, expected_zone="Z99")
    assert not result.valid
    assert "ZONE_NOT_AUTHORIZED" in result.reason_codes


def test_certificate_not_registered_rejected(fx: Fixture) -> None:
    """A CA-signed cert that was never registered must fail closed."""
    _, rogue = issue_cert(fx.ca, DEVICE_ID)
    result = fx.validator.validate(rogue)
    assert not result.valid
    assert "CERTIFICATE_NOT_REGISTERED" in result.reason_codes


# ------------------------------------------------------- path / time checks


def test_expired_certificate_rejected(fx: Fixture) -> None:
    past = datetime.now(UTC) - timedelta(days=10)
    _, cert = issue_cert(
        fx.ca,
        DEVICE_ID,
        not_before=past - timedelta(days=30),
        not_after=past,
    )
    fx.register(cert)
    result = fx.validator.validate(cert)
    assert not result.valid
    assert "CERTIFICATE_EXPIRED" in result.reason_codes


def test_not_yet_valid_certificate_rejected(fx: Fixture) -> None:
    future = datetime.now(UTC) + timedelta(days=10)
    _, cert = issue_cert(
        fx.ca,
        DEVICE_ID,
        not_before=future,
        not_after=future + timedelta(days=30),
    )
    fx.register(cert)
    result = fx.validator.validate(cert)
    assert not result.valid
    assert "CERTIFICATE_NOT_YET_VALID" in result.reason_codes


def test_wrong_ca_rejected(fx: Fixture) -> None:
    """A certificate chaining to an untrusted root must fail path validation."""
    _, cert = issue_cert(fx.other_ca, DEVICE_ID)
    # Registering requires CA-issued cert; registry accepts any cert object
    # with the right SAN binding, so register it to isolate path failure.
    fx.register(cert)
    result = fx.validator.validate(cert)
    assert not result.valid
    assert any(r.startswith("CERTIFICATE_PATH_VALIDATION_FAILED") for r in result.reason_codes)


def test_incoming_root_is_not_trusted(fx: Fixture) -> None:
    """Building a validator around the attacker's root still rejects our CA."""
    evil_validator = CertificateValidator(fx.other_ca.certificate, fx.registry)
    result = evil_validator.validate(fx.cert)
    assert not result.valid


# ------------------------------------------------- registry status checks


def test_revoked_certificate_rejected(fx: Fixture) -> None:
    fx.registry.revoke_certificate(DEVICE_ID, serial_number=fx.cert.serial_number)
    result = fx.validator.validate(fx.cert)
    assert not result.valid
    assert "CERTIFICATE_REVOKED" in result.reason_codes


def test_disabled_device_rejected(fx: Fixture) -> None:
    fx.registry.disable_device(DEVICE_ID)
    result = fx.validator.validate(fx.cert)
    assert not result.valid
    assert "DEVICE_DISABLED" in result.reason_codes
    fx.registry.enable_device(DEVICE_ID)
    assert fx.validator.validate(fx.cert).valid


def test_superseded_certificate_rejected_after_renewal(fx: Fixture) -> None:
    _, new_cert = issue_cert(fx.ca, DEVICE_ID)
    fx.registry.renew_certificate(DEVICE_ID, new_cert)

    old_result = fx.validator.validate(fx.cert)
    assert not old_result.valid
    assert "CERTIFICATE_SUPERSEDED" in old_result.reason_codes

    new_result = fx.validator.validate(new_cert)
    assert new_result.valid


def test_unauthorized_certificate_replacement_rejected(fx: Fixture) -> None:
    """An unregistered replacement cert fails even if CA-signed."""
    _, replacement = issue_cert(fx.ca, DEVICE_ID)
    result = fx.validator.validate(replacement)
    assert not result.valid
    assert "CERTIFICATE_NOT_REGISTERED" in result.reason_codes


# ------------------------------------------------------ fingerprint binding


def test_fingerprint_mismatch_via_serial_lookup(fx: Fixture) -> None:
    """Present a cert whose serial matches a record but fingerprint does not."""
    # Create cert B with same serial as registered cert A but different key.
    _, cert_b = issue_cert(
        fx.ca, DEVICE_ID, serial=fx.cert.serial_number,
        device_key=CertificateAuthority.generate_device_key(),
    )
    # Do NOT register cert_b. Its serial collides with cert A's record, but
    # its fingerprint is unknown -> fingerprint lookup misses, serial lookup
    # hits -> CERTIFICATE_FINGERPRINT_MISMATCH.
    result = fx.validator.validate(cert_b)
    assert not result.valid
    assert "CERTIFICATE_FINGERPRINT_MISMATCH" in result.reason_codes


# ---------------------------------------------------------- key usage/policy


def test_missing_key_usage_rejected(fx: Fixture) -> None:
    _, cert = issue_cert(fx.ca, DEVICE_ID, include_key_usage=False)
    fx.register(cert)
    result = fx.validator.validate(cert)
    assert not result.valid
    assert "MISSING_KEY_USAGE" in result.reason_codes


def test_key_usage_without_digital_signature_rejected(fx: Fixture) -> None:
    _, cert = issue_cert(fx.ca, DEVICE_ID, digital_signature=False)
    fx.register(cert)
    result = fx.validator.validate(cert)
    assert not result.valid
    assert "KEY_USAGE_VIOLATION" in result.reason_codes


def test_missing_basic_constraints_rejected(fx: Fixture) -> None:
    _, cert = issue_cert(fx.ca, DEVICE_ID, include_basic_constraints=False)
    fx.register(cert)
    result = fx.validator.validate(cert)
    assert not result.valid
    assert "MISSING_BASIC_CONSTRAINTS" in result.reason_codes


def test_missing_eku_rejected(fx: Fixture) -> None:
    _, cert = issue_cert(fx.ca, DEVICE_ID, include_eku=False)
    fx.register(cert)
    result = fx.validator.validate(cert)
    assert not result.valid
    assert "MISSING_EXTENDED_KEY_USAGE" in result.reason_codes


# ------------------------------------------------------------- malformed input


def test_non_certificate_input_fails_closed(fx: Fixture) -> None:
    result = fx.validator.validate(b"not a certificate")  # type: ignore[arg-type]
    assert not result.valid
    assert "MALFORMED_CERTIFICATE" in result.reason_codes


def test_validate_never_raises_on_garbage(fx: Fixture) -> None:
    for garbage in (None, 42, object(), "", []):
        result = fx.validator.validate(garbage)  # type: ignore[arg-type]
        assert not result.valid


def test_result_contains_no_secret_material(fx: Fixture) -> None:
    result = fx.validator.validate(fx.cert)
    assert result.valid
    # Reason codes and identifiers only; no key/signature bytes.
    for value in (result.device_id, result.zone_id,
                  result.certificate_fingerprint or ""):
        assert isinstance(value, str)
    assert "PRIVATE KEY" not in repr(result)
