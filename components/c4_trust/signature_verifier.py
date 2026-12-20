"""Gateway-side ECDSA signature verification for GeoNex C4 (Part 3).

Verification pipeline for one received packet::

    strict JSON parse (packet_envelope.parse_envelope)
        -> certificate_id -> registry lookup -> CertificateValidator
        -> ECDSA-P256-SHA256 verify over canonical GNXPKT1 bytes
        -> structured result with explainable reason codes

The certificate presented is located by its SHA-256 fingerprint through
the device registry; the certificate itself is then validated against the
explicitly configured trusted GeoNex root by ``CertificateValidator``.
No CA private key, and no certificate supplied by the sender as a trust
anchor, is ever used.

A valid ECDSA signature alone does NOT authorize ACCEPT — freshness,
replay and behavioral checks are separate mandatory gate steps.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from components.c4_trust.certificate_validator import (
    CertificateValidator,
    ValidationResult,
)
from components.c4_trust.packet_envelope import (
    PacketFormatError,
    SignedPacket,
    parse_envelope,
)
from components.c4_trust.registry import (
    DeviceRegistry,
    certificate_fingerprint,
)


class VerificationStatus(StrEnum):
    VERIFIED = "VERIFIED"
    FAILED = "FAILED"


@dataclass(frozen=True)
class SignatureVerificationResult:
    """Structured outcome of packet signature verification.

    Contains only non-secret identifiers. ``payload_sha256`` is the
    SHA-256 of the canonical signed bytes and is used by the replay
guard as the authenticated packet fingerprint (never the signature
itself).
    """

    status: VerificationStatus
    packet: SignedPacket | None
    device_id: str | None
    zone_id: str | None
    packet_id: str | None
    sequence_no: int | None
    boot_id: str | None
    observed_at: datetime | None
    certificate_serial: int | None
    certificate_fingerprint: str | None
    payload_sha256: str | None
    reason_codes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def verified(self) -> bool:
        return self.status is VerificationStatus.VERIFIED

    @classmethod
    def _fail(
        cls,
        reasons: list[str],
        *,
        packet: SignedPacket | None = None,
        payload_sha256: str | None = None,
    ) -> SignatureVerificationResult:
        f = packet.fields if packet else {}
        return cls(
            status=VerificationStatus.FAILED,
            packet=packet,
            device_id=f.get("device_id"),
            zone_id=f.get("zone_id"),
            packet_id=f.get("packet_id"),
            sequence_no=f.get("sequence_no"),
            boot_id=f.get("boot_id"),
            observed_at=None,
            certificate_serial=None,
            certificate_fingerprint=None,
            payload_sha256=payload_sha256,
            reason_codes=tuple(reasons),
        )


class SignatureVerifier:
    """Verifies signed telemetry packets end-to-end (certificate + ECDSA)."""

    def __init__(
        self,
        certificate_validator: CertificateValidator,
        registry: DeviceRegistry,
    ) -> None:
        self._validator = certificate_validator
        self._registry = registry

    def verify(
        self,
        raw: bytes | str | dict,
        *,
        expected_device_id: str | None = None,
        expected_zone: str | None = None,
        at_time: datetime | None = None,
    ) -> SignatureVerificationResult:
        """Verify one packet. Fail closed on any error; never raises."""
        try:
            return self._verify(raw, expected_device_id, expected_zone, at_time)
        except Exception:
            return SignatureVerificationResult._fail(["INTERNAL_VALIDATION_ERROR"])

    def _verify(
        self,
        raw: bytes | str | dict,
        expected_device_id: str | None,
        expected_zone: str | None,
        at_time: datetime | None,
    ) -> SignatureVerificationResult:
        # 1. Strict envelope parse.
        try:
            packet = parse_envelope(raw)
        except PacketFormatError as exc:
            return SignatureVerificationResult._fail([f"MALFORMED_PACKET:{exc}"])

        fields = packet.fields
        payload_sha256 = hashlib.sha256(packet.canonical_bytes).hexdigest()

        def fail(reasons: list[str]) -> SignatureVerificationResult:
            return SignatureVerificationResult._fail(
                reasons, packet=packet, payload_sha256=payload_sha256
            )

        # Enforce the server-authorized monitoring zone.
        if (
            expected_zone is not None
            and fields["zone_id"] != expected_zone
        ):
            return fail(["ZONE_NOT_AUTHORIZED", "ZONE_BINDING_MISMATCH"])

        # 2. Resolve certificate by fingerprint through the registry.
        fingerprint_hex = packet.certificate_id.removeprefix("sha256:")
        device_id = fields["device_id"]
        record = self._registry.find_certificate(
            device_id, fingerprint_sha256=fingerprint_hex
        )
        if record is None:
            # Distinguish: serial known but fingerprint unknown vs nothing.
            return fail(["CERTIFICATE_NOT_REGISTERED"])

        certificate = record.certificate

        # 3. Full certificate validation (path, policy, registry status,
        #    zone, device status) against the trusted root.
        cert_result: ValidationResult = self._validator.validate(
            certificate,
            expected_device_id=expected_device_id or device_id,
            expected_zone=fields["zone_id"],
            at_time=at_time,
        )
        if not cert_result.valid:
            return fail(list(cert_result.reason_codes))

        # The certificate's SAN-bound device must equal the packet's
        # device_id claim (validator checked expected_device_id which we
        # set to the packet claim — but also ensure cert SAN matches).
        from components.c4_trust.registry import certificate_device_id

        if certificate_device_id(certificate) != device_id:
            return fail(["DEVICE_IDENTITY_MISMATCH"])

        # 4. ECDSA verify over the exact canonical bytes.
        try:
            signature = base64.b64decode(packet.signature_b64, validate=True)
        except (binascii.Error, ValueError):
            return fail(["SIGNATURE_INVALID:base64"])

        public_key = certificate.public_key()
        if not isinstance(public_key, ec.EllipticCurvePublicKey):
            return fail(["UNSUPPORTED_PUBLIC_KEY"])

        try:
            public_key.verify(
                signature,
                packet.canonical_bytes,
                ec.ECDSA(hashes.SHA256()),
            )
        except InvalidSignature:
            return fail(["SIGNATURE_INVALID"])
        except Exception:
            return fail(["SIGNATURE_INVALID:malformed"])

        # Success.
        try:
            observed_at = packet.observed_at
        except Exception:
            observed_at = None

        return SignatureVerificationResult(
            status=VerificationStatus.VERIFIED,
            packet=packet,
            device_id=device_id,
            zone_id=fields["zone_id"],
            packet_id=fields["packet_id"],
            sequence_no=fields["sequence_no"],
            boot_id=fields["boot_id"],
            observed_at=observed_at,
            certificate_serial=certificate.serial_number,
            certificate_fingerprint=certificate_fingerprint(certificate),
            payload_sha256=payload_sha256,
            reason_codes=("SIGNATURE_VERIFIED",),
        )
