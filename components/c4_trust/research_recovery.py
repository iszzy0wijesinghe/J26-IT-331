"""Simulation-only recovery authorization proof verification."""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from components.c4_trust.packet_envelope import SignedPacket
from components.c4_trust.registry import certificate_fingerprint
from components.c4_trust.signature_verifier import SignatureVerifier
from shared.enums import SourceOrigin

PROTOCOL = "c4-research-recovery/1.0"
MAX_SEQUENCE = (1 << 64) - 1


def _aware(value: datetime) -> bool:
    return (
        isinstance(value, datetime)
        and value.tzinfo is not None
        and value.utcoffset() is not None
    )


@dataclass(frozen=True)
class ResearchRecoveryGrant:
    """An exact recovery grant issued by a trusted simulation workflow.

    Never construct a trusted grant from an incoming device response.
    """

    request_id: str
    device_id: str
    zone_id: str
    boot_id: str
    sequence_no: int
    observed_not_before: datetime
    observed_not_after: datetime
    issued_at: datetime
    expires_at: datetime
    challenge: str = field(
        default_factory=lambda: secrets.token_hex(32)
    )

    def __post_init__(self) -> None:
        for value in (
            self.request_id,
            self.device_id,
            self.zone_id,
            self.boot_id,
        ):
            if (
                not isinstance(value, str)
                or not value.strip()
                or len(value.encode("utf-8")) > 256
            ):
                raise ValueError("Invalid recovery identifier")

        if (
            not isinstance(self.sequence_no, int)
            or isinstance(self.sequence_no, bool)
            or not 0 <= self.sequence_no <= MAX_SEQUENCE
        ):
            raise ValueError("Invalid recovery sequence")

        for value in (
            self.observed_not_before,
            self.observed_not_after,
            self.issued_at,
            self.expires_at,
        ):
            if not _aware(value):
                raise ValueError("Timezone-aware timestamp required")

        if not (
            self.observed_not_before
            <= self.observed_not_after
            <= self.issued_at
            < self.expires_at
        ):
            raise ValueError("Invalid recovery time range")

        if (
            not isinstance(self.challenge, str)
            or len(self.challenge) != 64
            or any(
                char not in "0123456789abcdef"
                for char in self.challenge
            )
        ):
            raise ValueError("Invalid recovery challenge")


def recovery_proof_bytes(
    grant: ResearchRecoveryGrant,
    packet: SignedPacket,
) -> bytes:
    """Build domain-separated research proof bytes."""

    payload = {
        "protocol": PROTOCOL,
        "source_origin": "SIMULATED",
        "request_id": grant.request_id,
        "challenge": grant.challenge,
        "device_id": packet.device_id,
        "zone_id": packet.zone_id,
        "boot_id": packet.boot_id,
        "sequence_no": packet.sequence_no,
        "packet_id": packet.packet_id,
        "certificate_id": packet.certificate_id,
        "observed_at_ms": packet.fields["observed_at_ms"],
        "payload_sha256": hashlib.sha256(
            packet.canonical_bytes
        ).hexdigest(),
        "observed_not_before": (
            grant.observed_not_before.astimezone(UTC).isoformat()
        ),
        "observed_not_after": (
            grant.observed_not_after.astimezone(UTC).isoformat()
        ),
        "issued_at": grant.issued_at.astimezone(UTC).isoformat(),
        "expires_at": grant.expires_at.astimezone(UTC).isoformat(),
    }

    return b"GNX-C4-RESEARCH-RECOVERY-1\x00" + json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")


def verify_research_recovery(
    grant: ResearchRecoveryGrant,
    raw_envelope: bytes | str | dict,
    proof_signature: bytes,
    *,
    verifier: SignatureVerifier,
    certificate: x509.Certificate,
    at_time: datetime,
    source_origin: SourceOrigin,
) -> bool:
    """Verify a simulated recovery proof.

    The grant, verifier, certificate and receipt clock must come
    from the trusted server-side research workflow.

    This function does not grant live replay eligibility,
    consume authorization, or deliver telemetry.
    """

    if source_origin is not SourceOrigin.SIMULATED:
        return False

    if not _aware(at_time):
        return False

    if not grant.issued_at <= at_time < grant.expires_at:
        return False

    if (
        not isinstance(proof_signature, bytes)
        or not 0 < len(proof_signature) <= 80
    ):
        return False

    try:
        original = verifier.verify(
            raw_envelope,
            expected_device_id=grant.device_id,
            expected_zone=grant.zone_id,
            at_time=at_time,
        )

        packet = original.packet

        if not original.verified or packet is None:
            return False

        if (
            packet.device_id != grant.device_id
            or packet.zone_id != grant.zone_id
            or packet.boot_id != grant.boot_id
            or packet.sequence_no != grant.sequence_no
            or not (
                grant.observed_not_before
                <= packet.observed_at
                <= grant.observed_not_after
            )
        ):
            return False

        expected_certificate_id = (
            f"sha256:{certificate_fingerprint(certificate)}"
        )

        if packet.certificate_id != expected_certificate_id:
            return False

        public_key = certificate.public_key()

        if (
            not isinstance(public_key, ec.EllipticCurvePublicKey)
            or not isinstance(public_key.curve, ec.SECP256R1)
        ):
            return False

        public_key.verify(
            proof_signature,
            recovery_proof_bytes(grant, packet),
            ec.ECDSA(hashes.SHA256()),
        )

        return True

    except (InvalidSignature, ValueError, TypeError, OverflowError):
        return False
