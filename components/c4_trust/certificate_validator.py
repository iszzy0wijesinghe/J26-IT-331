"""X.509 device certificate validation for GeoNex C4 trust decisions.

Part 2 scope: validate a presented device certificate against an
explicitly configured trusted GeoNex root certificate, then check device
registration, authorized zone, certificate fingerprint, device status,
certificate status (revocation/supersession) and certificate policy.

Trust model:
- The trusted root is supplied at validator construction time by the
  gateway/operator. A root certificate arriving with a device packet is
  NEVER trusted.
- Path validation uses ``cryptography.x509.verification`` (webpki/rust
  path validation) with a client-certificate policy, at a trusted UTC
  validation time.
- GeoNex-specific policy (P-256 key, ECDSA-SHA256 signature, BasicConstraints
  CA:FALSE, digitalSignature key usage, clientAuth EKU, geonex:device SAN)
  is enforced explicitly so failures produce explainable reason codes.
- Registry checks (device status, zone authorization, revocation,
  supersession, fingerprint binding) run after path validation.

Fail-closed: any missing trust information, malformed input or internal
error yields ``valid=False`` with reason codes. No secrets or private key
material are accepted or exposed by this module.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509 import oid
from cryptography.x509.verification import (
    Criticality,
    ExtensionPolicy,
    PolicyBuilder,
    Store,
    VerificationError,
)

from components.c4_trust.certificate_authority import CURVE
from components.c4_trust.registry import (
    CertificateStatus,
    DeviceRegistry,
    DeviceStatus,
    certificate_device_id,
    certificate_fingerprint,
)

_DEVICE_SIGNATURE_ALGORITHMS = {
    oid.SignatureAlgorithmOID.ECDSA_WITH_SHA256,
}


class ValidationStatus(StrEnum):
    VALID = "VALID"
    INVALID = "INVALID"


@dataclass(frozen=True)
class ValidationResult:
    """Structured, explainable certificate validation outcome.

    Contains only non-secret identifiers and reason codes; never keys,
    signatures or private material.
    """

    status: ValidationStatus
    device_id: str | None
    zone_id: str | None
    certificate_serial: int | None
    certificate_fingerprint: str | None
    reason_codes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def valid(self) -> bool:
        return self.status is ValidationStatus.VALID

    @classmethod
    def invalid(
        cls,
        reason_codes: list[str] | tuple[str, ...],
        *,
        device_id: str | None = None,
        zone_id: str | None = None,
        certificate_serial: int | None = None,
        certificate_fingerprint: str | None = None,
    ) -> ValidationResult:
        return cls(
            status=ValidationStatus.INVALID,
            device_id=device_id,
            zone_id=zone_id,
            certificate_serial=certificate_serial,
            certificate_fingerprint=certificate_fingerprint,
            reason_codes=tuple(reason_codes),
        )

    @classmethod
    def ok(
        cls,
        *,
        device_id: str,
        zone_id: str,
        certificate_serial: int,
        certificate_fingerprint: str,
    ) -> ValidationResult:
        return cls(
            status=ValidationStatus.VALID,
            device_id=device_id,
            zone_id=zone_id,
            certificate_serial=certificate_serial,
            certificate_fingerprint=certificate_fingerprint,
            reason_codes=(),
        )


def _device_ee_extension_policy() -> ExtensionPolicy:
    """End-entity extension policy for GeoNex device certificates.

    Requires the extensions our CA issues and permits the standard optional
    ones; anything unexpected is left to the explicit policy checks in
    ``CertificateValidator`` so each failure has a dedicated reason code.
    """
    return (
        ExtensionPolicy.permit_all()
        .require_present(x509.BasicConstraints, Criticality.CRITICAL, None)
        .require_present(x509.KeyUsage, Criticality.CRITICAL, None)
        .require_present(x509.SubjectAlternativeName, Criticality.NON_CRITICAL, None)
        .require_present(
            x509.SubjectKeyIdentifier, Criticality.AGNOSTIC, None
        )
        .may_be_present(x509.ExtendedKeyUsage, Criticality.AGNOSTIC, None)
        .may_be_present(x509.AuthorityKeyIdentifier, Criticality.AGNOSTIC, None)
    )


class CertificateValidator:
    """Validates device certificates against a trusted GeoNex root.

    The validator holds only the trusted root certificate (public material)
    and a device registry. It never needs CA private key access.
    """

    def __init__(
        self,
        trusted_root: x509.Certificate,
        registry: DeviceRegistry,
        *,
        max_chain_depth: int = 1,
    ) -> None:
        if not isinstance(trusted_root, x509.Certificate):
            raise TypeError("trusted_root must be an x509.Certificate")
        self._root = trusted_root
        self._registry = registry
        self._max_chain_depth = max_chain_depth

    @property
    def trusted_root(self) -> x509.Certificate:
        return self._root

    # -- public API ---------------------------------------------------------

    def validate(
        self,
        certificate: x509.Certificate,
        *,
        expected_device_id: str | None = None,
        expected_zone: str | None = None,
        at_time: datetime | None = None,
    ) -> ValidationResult:
        """Validate a presented device certificate. Fail closed on any error.

        ``expected_device_id`` binds the certificate to the device identity
        claimed by the caller (e.g. the packet's device_id field);
        ``expected_zone`` binds it to the zone the caller believes the
        device belongs to. Both are optional but recommended at call sites.
        """
        try:
            return self._validate(
                certificate, expected_device_id, expected_zone, at_time
            )
        except Exception:
            # Fail closed: never leak internals, never trust on error.
            return ValidationResult.invalid(["INTERNAL_VALIDATION_ERROR"])

    # -- internals ----------------------------------------------------------

    def _validate(
        self,
        certificate: x509.Certificate,
        expected_device_id: str | None,
        expected_zone: str | None,
        at_time: datetime | None,
    ) -> ValidationResult:
        if not isinstance(certificate, x509.Certificate):
            return ValidationResult.invalid(["MALFORMED_CERTIFICATE"])

        now = at_time or datetime.now(UTC)
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)

        try:
            fingerprint = certificate_fingerprint(certificate)
            serial = certificate.serial_number
        except Exception:
            return ValidationResult.invalid(["MALFORMED_CERTIFICATE"])

        # 1. Device identity binding from SAN.
        device_id = certificate_device_id(certificate)
        if device_id is None:
            return ValidationResult.invalid(
                ["MISSING_DEVICE_IDENTITY"],
                certificate_serial=serial,
                certificate_fingerprint=fingerprint,
            )

        def fail(reasons: list[str]) -> ValidationResult:
            return ValidationResult.invalid(
                reasons,
                device_id=device_id,
                certificate_serial=serial,
                certificate_fingerprint=fingerprint,
            )

        if (
            expected_device_id is not None
            and expected_device_id != device_id
        ):
            return fail(["DEVICE_IDENTITY_MISMATCH"])

        # 2. Certificate policy checks (cheap, explicit reason codes).
        policy_reasons = self._check_certificate_policy(certificate, now)
        if policy_reasons:
            return fail(policy_reasons)

        # 3. Path validation against the configured trusted root only.
        path_reasons = self._check_trust_path(certificate, now)
        if path_reasons:
            return fail(path_reasons)

        # 4. Registry checks: registration, zone, device/cert status,
        #    fingerprint binding.
        return self._check_registry(
            certificate,
            device_id=device_id,
            expected_zone=expected_zone,
            fingerprint=fingerprint,
            serial=serial,
        )

    def _check_certificate_policy(
        self, certificate: x509.Certificate, now: datetime
    ) -> list[str]:
        reasons: list[str] = []

        # Validity window at trusted time (finer-grained than path errors).
        if now < certificate.not_valid_before_utc:
            reasons.append("CERTIFICATE_NOT_YET_VALID")
        if now > certificate.not_valid_after_utc:
            reasons.append("CERTIFICATE_EXPIRED")

        # Signature algorithm must be ECDSA-SHA256.
        try:
            if certificate.signature_hash_algorithm is None or (
                certificate.signature_hash_algorithm.name != "sha256"
            ):
                reasons.append("UNSUPPORTED_SIGNATURE_ALGORITHM")
            if certificate.signature_algorithm_oid not in _DEVICE_SIGNATURE_ALGORITHMS:
                reasons.append("UNSUPPORTED_SIGNATURE_ALGORITHM")
        except UnsupportedAlgorithm:
            reasons.append("UNSUPPORTED_SIGNATURE_ALGORITHM")

        # Public key must be ECDSA P-256.
        public_key = certificate.public_key()
        if not isinstance(public_key, ec.EllipticCurvePublicKey) or (
            public_key.curve.name != CURVE.name
        ):
            reasons.append("UNSUPPORTED_PUBLIC_KEY")

        try:
            bc = certificate.extensions.get_extension_for_class(
                x509.BasicConstraints
            ).value
            if bc.ca is not False:
                reasons.append("BASIC_CONSTRAINTS_VIOLATION")
        except x509.ExtensionNotFound:
            reasons.append("MISSING_BASIC_CONSTRAINTS")

        try:
            ku = certificate.extensions.get_extension_for_class(x509.KeyUsage).value
            if ku.digital_signature is not True:
                reasons.append("KEY_USAGE_VIOLATION")
        except x509.ExtensionNotFound:
            reasons.append("MISSING_KEY_USAGE")

        try:
            eku = certificate.extensions.get_extension_for_class(
                x509.ExtendedKeyUsage
            ).value
            if oid.ExtendedKeyUsageOID.CLIENT_AUTH not in eku:
                reasons.append("EXTENDED_KEY_USAGE_VIOLATION")
        except x509.ExtensionNotFound:
            reasons.append("MISSING_EXTENDED_KEY_USAGE")

        return reasons

    def _check_trust_path(
        self, certificate: x509.Certificate, now: datetime
    ) -> list[str]:
        """webpki path validation against the configured trusted root."""
        try:
            verifier = (
                PolicyBuilder()
                .store(Store([self._root]))
                .time(now)
                .max_chain_depth(self._max_chain_depth)
                .extension_policies(
                    ee_policy=_device_ee_extension_policy(),
                    ca_policy=ExtensionPolicy.webpki_defaults_ca(),
                )
                .build_client_verifier()
            )
            verifier.verify(certificate, [])
        except VerificationError as exc:
            return ["CERTIFICATE_PATH_VALIDATION_FAILED", f"path:{exc}"]
        except Exception as exc:  # malformed DER-level issues
            return ["CERTIFICATE_PATH_VALIDATION_FAILED", f"path:{type(exc).__name__}"]
        return []

    def _check_registry(
        self,
        certificate: x509.Certificate,
        *,
        device_id: str,
        expected_zone: str | None,
        fingerprint: str,
        serial: int,
    ) -> ValidationResult:
        device = self._registry.get_device(device_id)
        if device is None:
            return ValidationResult.invalid(
                ["DEVICE_NOT_REGISTERED"],
                device_id=device_id,
                certificate_serial=serial,
                certificate_fingerprint=fingerprint,
            )

        zone_id = device.zone_id

        def fail(reasons: list[str]) -> ValidationResult:
            return ValidationResult.invalid(
                reasons,
                device_id=device_id,
                zone_id=zone_id,
                certificate_serial=serial,
                certificate_fingerprint=fingerprint,
            )

        if expected_zone is not None and expected_zone != zone_id:
            return fail(["ZONE_NOT_AUTHORIZED"])

        if device.status is DeviceStatus.DISABLED:
            return fail(["DEVICE_DISABLED"])

        # Locate the certificate record. Look up by fingerprint first; if
        # absent, check whether the serial belongs to a different
        # certificate (fingerprint mismatch / unregistered replacement).
        record = device.certificates.get(fingerprint)
        if record is None:
            by_serial = self._registry.find_certificate(
                device_id, serial_number=serial
            )
            if by_serial is not None:
                return fail(["CERTIFICATE_FINGERPRINT_MISMATCH"])
            return fail(["CERTIFICATE_NOT_REGISTERED"])

        if record.serial_number != serial:
            return fail(["CERTIFICATE_FINGERPRINT_MISMATCH"])

        if record.status is CertificateStatus.REVOKED:
            return fail(["CERTIFICATE_REVOKED"])
        if record.status is CertificateStatus.SUPERSEDED:
            return fail(["CERTIFICATE_SUPERSEDED"])

        return ValidationResult.ok(
            device_id=device_id,
            zone_id=zone_id,
            certificate_serial=serial,
            certificate_fingerprint=fingerprint,
        )
