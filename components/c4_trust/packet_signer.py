"""Device-side ECDSA packet signing for GeoNex C4 (Part 3).

Signs the canonical GNXPKT1 bytes of a packet's signed_fields with the
device's P-256 private key (ECDSA/SHA-256, DER signature, base64 for the
development JSON transport).

The private key is used only in memory for signing and is never logged,
serialized into packets, or transmitted. ``PacketSigner`` verifies that
the private key actually matches the device certificate's public key
before signing — signing with a mismatched key would produce unverifiable
packets.

``DeviceSimulator`` is a Python stand-in for ESP32 firmware used for
development and interop testing only; it is NOT physical hardware
validation.
"""

from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from components.c4_trust.packet_envelope import (
    SUPPORTED_SIGNATURE_ALGORITHM,
    GatewayMetadata,
    build_envelope,
    encode_signed_fields,
)
from components.c4_trust.registry import certificate_fingerprint


class SigningError(Exception):
    """Raised when packet signing cannot proceed safely."""


@dataclass(frozen=True)
class SignedEnvelope:
    """A fully built wire envelope ready for transport (JSON-serializable)."""

    envelope: dict[str, Any]
    canonical_bytes: bytes
    payload_sha256: str


class PacketSigner:
    """Signs telemetry packets with a device key bound to its certificate."""

    def __init__(
        self,
        device_key: ec.EllipticCurvePrivateKey,
        certificate,
    ) -> None:
        public_key = certificate.public_key()
        if not isinstance(public_key, ec.EllipticCurvePublicKey):
            raise SigningError("certificate must contain an EC public key")
        if not isinstance(device_key, ec.EllipticCurvePrivateKey):
            raise SigningError("device_key must be an EC private key")
        if device_key.public_key().public_numbers() != public_key.public_numbers():
            raise SigningError(
                "device private key does not match the certificate public key"
            )
        self._key = device_key
        self._certificate = certificate
        self._certificate_id = certificate_fingerprint(certificate)

    @property
    def certificate_id(self) -> str:
        return f"sha256:{self._certificate_id}"

    @property
    def certificate(self):
        return self._certificate

    def sign_fields(self, fields: dict[str, Any]) -> SignedEnvelope:
        """Validate fields, canonicalize, sign and wrap in an envelope."""
        canonical = encode_signed_fields(fields)
        # Authenticate exactly the canonical bytes — never hash twice.
        signature = self._key.sign(
            canonical, ec.ECDSA(hashes.SHA256())
        )
        signature_b64 = base64.b64encode(signature).decode("ascii")
        envelope = build_envelope(
            fields, signature_b64, gateway=GatewayMetadata()
        )
        return SignedEnvelope(
            envelope=envelope,
            canonical_bytes=canonical,
            payload_sha256=hashlib.sha256(canonical).hexdigest(),
        )

    def sign_packet(
        self,
        *,
        packet_id: str,
        device_id: str,
        zone_id: str,
        observed_at: datetime,
        boot_id: str,
        sequence_no: int,
        measurements: list[dict[str, Any]] | None = None,
        device_health: dict[str, Any] | None = None,
        message_type: str = "TELEMETRY",
    ) -> SignedEnvelope:
        """Convenience builder for a TELEMETRY packet."""
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            raise SigningError("observed_at must be timezone-aware")
        fields = {
            "protocol_version": "c4pkt/1",
            "packet_id": packet_id,
            "device_id": device_id,
            "zone_id": zone_id,
            "observed_at_ms": int(observed_at.timestamp() * 1000),
            "boot_id": boot_id,
            "sequence_no": sequence_no,
            "certificate_id": self.certificate_id,
            "signature_algorithm": SUPPORTED_SIGNATURE_ALGORITHM,
            "message_type": message_type,
            "measurements": measurements or [],
            "device_health": device_health or {},
        }
        return self.sign_fields(fields)


class DeviceSimulator:
    """Python IoT device simulator for development and interop testing.

    Holds the device private key in memory only. NOT a hardware device.
    """

    def __init__(
        self,
        device_id: str,
        zone_id: str,
        device_key: ec.EllipticCurvePrivateKey,
        certificate,
        *,
        boot_id: str | None = None,
    ) -> None:
        self.device_id = device_id
        self.zone_id = zone_id
        self.boot_id = boot_id or f"boot-{device_id}-dev"
        self._signer = PacketSigner(device_key, certificate)
        self._sequence = 0

    @property
    def signer(self) -> PacketSigner:
        return self._signer

    @property
    def certificate_id(self) -> str:
        return self._signer.certificate_id

    def next_sequence(self) -> int:
        self._sequence += 1
        return self._sequence

    def sign_telemetry(
        self,
        *,
        packet_id: str | None = None,
        observed_at: datetime | None = None,
        measurements: list[dict[str, Any]] | None = None,
        device_health: dict[str, Any] | None = None,
        sequence_no: int | None = None,
    ) -> SignedEnvelope:
        """Produce a signed telemetry envelope (simulated device output)."""
        now = observed_at or datetime.now(UTC)
        seq = sequence_no if sequence_no is not None else self.next_sequence()
        pid = packet_id or f"{self.device_id}-{self.boot_id}-{seq:08d}"
        return self._signer.sign_packet(
            packet_id=pid,
            device_id=self.device_id,
            zone_id=self.zone_id,
            observed_at=now,
            boot_id=self.boot_id,
            sequence_no=seq,
            measurements=measurements,
            device_health=device_health,
        )

    def reboot(self, boot_id: str | None = None) -> None:
        """Simulate a device reboot: new boot identity, sequence restarts."""
        self.boot_id = boot_id or f"boot-{self.device_id}-{datetime.now(UTC).timestamp()}"
        self._sequence = 0
