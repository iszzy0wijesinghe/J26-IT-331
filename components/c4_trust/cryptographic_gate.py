"""Deterministic mandatory security gate for GeoNex C4 (Part 4).

Runs the five mandatory security checks in order::

    1. IDENTITY       — registered, active device; authorized zone;
                        valid certificate chain/policy/status/fingerprint.
    2. AUTHENTICATION — ECDSA-P256-SHA256 signature verifies under the
                        certified public key.
    3. INTEGRITY      — all device-controlled fields are covered by the
                        signature (established by the same ECDSA
                        verification over the canonical GNXPKT1 bytes).
    4. FRESHNESS      — authenticated device timestamp within policy, or
                        bound authorized C2 recovery context.
    5. REPLAY         — sequence/session/packet-id replay protection.

Steps 1-3 are evaluated together by ``SignatureVerifier`` (certificate
validation + ECDSA). The gate maps its failure reasons onto the honest
check that failed; checks after a failure are marked SKIPPED — the gate
never claims a check ran when it did not.

Decision policy (fail closed):

- Any mandatory check FAIL -> mandatory_security_pass=False,
  trust_label=UNTRUSTED, routing_outcome=REJECT.
- All pass -> mandatory_security_pass=True; the packet becomes eligible
  for behavioral evaluation (Layer 2 decides TRUSTED/SUSPICIOUS).
- Idempotent duplicate retransmissions keep mandatory pass but carry the
  ``DUPLICATE_RETRANSMISSION`` reason; they are not attacks.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from components.c4_trust.freshness import (
    FreshnessChecker,
    FreshnessPolicy,
    RecoveryContext,
)
from components.c4_trust.packet_envelope import SignedPacket
from components.c4_trust.replay_guard import ReplayGuard
from components.c4_trust.signature_verifier import (
    SignatureVerificationResult,
    SignatureVerifier,
)
from shared.enums import C4RoutingOutcome, C4TrustLabel

SECURITY_POLICY_VERSION = "c4-gate/1.0"


class CheckName(StrEnum):
    IDENTITY = "IDENTITY"
    AUTHENTICATION = "AUTHENTICATION"
    INTEGRITY = "INTEGRITY"
    FRESHNESS = "FRESHNESS"
    REPLAY = "REPLAY"


class CheckStatus(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    SKIPPED = "SKIPPED"


@dataclass(frozen=True)
class SecurityCheckResult:
    name: CheckName
    status: CheckStatus
    reason_codes: tuple[str, ...] = ()


@dataclass(frozen=True)
class GateResult:
    """Mandatory security gate outcome for one packet."""

    mandatory_security_pass: bool
    trust_label: C4TrustLabel
    routing_outcome: C4RoutingOutcome
    checks: tuple[SecurityCheckResult, ...]
    reason_codes: tuple[str, ...]
    packet_id: str | None = None
    device_id: str | None = None
    zone_id: str | None = None
    payload_sha256: str | None = None
    observed_at: datetime | None = None
    sequence_no: int | None = None
    boot_id: str | None = None
    is_idempotent_duplicate: bool = False
    is_recovery: bool = False
    signed_packet: SignedPacket | None = None
    certificate_serial: int | None = None
    certificate_fingerprint: str | None = None

    @property
    def passed_checks(self) -> tuple[CheckName, ...]:
        return tuple(
            c.name for c in self.checks if c.status is CheckStatus.PASS
        )


# Reason-code prefixes produced by CertificateValidator / registry that
# belong to the IDENTITY check (device/cert/zone problems).
_IDENTITY_PREFIXES = (
    "CERTIFICATE_",
    "DEVICE_",
    "ZONE_",
    "MISSING_DEVICE_IDENTITY",
    "BASIC_CONSTRAINTS_",
    "KEY_USAGE_",
    "EXTENDED_KEY_USAGE_",
    "MISSING_",
    "UNSUPPORTED_",
    "MALFORMED_",
)
# Signature-layer failures belong to AUTHENTICATION (and INTEGRITY shares
# the same ECDSA verification).
_SIGNATURE_PREFIXES = ("SIGNATURE_",)


class CryptographicGate:
    """Composes signature verification, freshness and replay protection."""

    def __init__(
        self,
        signature_verifier: SignatureVerifier,
        *,
        freshness_checker: FreshnessChecker | None = None,
        replay_guard: ReplayGuard | None = None,
        freshness_policy: FreshnessPolicy | None = None,
    ) -> None:
        self._verifier = signature_verifier
        self._freshness = freshness_checker or FreshnessChecker(
            freshness_policy
        )
        self._replay = replay_guard or ReplayGuard()

    @property
    def freshness_checker(self) -> FreshnessChecker:
        return self._freshness

    @property
    def replay_guard(self) -> ReplayGuard:
        return self._replay

    def evaluate(
        self,
        raw: bytes | str | dict,
        *,
        expected_device_id: str | None = None,
        expected_zone: str | None = None,
        at_time: datetime | None = None,
        recovery_context: RecoveryContext | None = None,
    ) -> GateResult:
        """Evaluate all five mandatory checks. Fail closed, never raises."""
        try:
            return self._evaluate(
                raw,
                expected_device_id=expected_device_id,
                expected_zone=expected_zone,
                at_time=at_time,
                recovery_context=recovery_context,
            )
        except Exception:
            return self._reject(
                ["INTERNAL_VALIDATION_ERROR"],
                checks=[
                    SecurityCheckResult(CheckName.IDENTITY, CheckStatus.FAIL,
                                        ("INTERNAL_VALIDATION_ERROR",)),
                    SecurityCheckResult(CheckName.AUTHENTICATION, CheckStatus.SKIPPED),
                    SecurityCheckResult(CheckName.INTEGRITY, CheckStatus.SKIPPED),
                    SecurityCheckResult(CheckName.FRESHNESS, CheckStatus.SKIPPED),
                    SecurityCheckResult(CheckName.REPLAY, CheckStatus.SKIPPED),
                ],
            )

    # -- internals ----------------------------------------------------------

    def _evaluate(
        self,
        raw: bytes | str | dict,
        *,
        expected_device_id: str | None,
        expected_zone: str | None,
        at_time: datetime | None,
        recovery_context: RecoveryContext | None,
    ) -> GateResult:
        # Steps 1-3: certificate validation + ECDSA verification.
        sig: SignatureVerificationResult = self._verifier.verify(
            raw,
            expected_device_id=expected_device_id,
            expected_zone=expected_zone,
            at_time=at_time,
        )

        packet: SignedPacket | None = sig.packet
        observed_at = sig.observed_at
        if observed_at is None and packet is not None:
            try:
                observed_at = packet.observed_at
            except Exception:
                observed_at = None

        base = dict(
            packet_id=sig.packet_id,
            device_id=sig.device_id,
            zone_id=sig.zone_id,
            payload_sha256=sig.payload_sha256,
            observed_at=observed_at,
            sequence_no=sig.sequence_no,
            boot_id=sig.boot_id,
            certificate_serial=sig.certificate_serial,
            certificate_fingerprint=sig.certificate_fingerprint,
        )

        if not sig.verified or packet is None:
            identity_fail, auth_fail = self._classify_signature_failure(
                sig.reason_codes
            )
            checks = [
                SecurityCheckResult(
                    CheckName.IDENTITY,
                    CheckStatus.FAIL if identity_fail else CheckStatus.PASS,
                    sig.reason_codes if identity_fail else (),
                ),
                SecurityCheckResult(
                    CheckName.AUTHENTICATION,
                    CheckStatus.FAIL if auth_fail else CheckStatus.SKIPPED,
                    sig.reason_codes if auth_fail else (),
                ),
                SecurityCheckResult(
                    CheckName.INTEGRITY,
                    CheckStatus.FAIL if auth_fail else CheckStatus.SKIPPED,
                    sig.reason_codes if auth_fail else (),
                ),
                SecurityCheckResult(CheckName.FRESHNESS, CheckStatus.SKIPPED),
                SecurityCheckResult(CheckName.REPLAY, CheckStatus.SKIPPED),
            ]
            # When identity passed but signature failed, identity is PASS.
            if identity_fail and not auth_fail:
                checks[1] = SecurityCheckResult(
                    CheckName.AUTHENTICATION, CheckStatus.SKIPPED
                )
                checks[2] = SecurityCheckResult(
                    CheckName.INTEGRITY, CheckStatus.SKIPPED
                )
            return self._reject(list(sig.reason_codes), checks=checks, signed_packet=packet, **base)

        # Step 4: freshness (trusted gateway time).
        device_id = sig.device_id or expected_device_id
        fresh = self._freshness.check(
            observed_at,
            at_time=at_time,
            device_id=device_id,
            recovery_context=recovery_context,
        )
        if not fresh.fresh:
            checks = [
                SecurityCheckResult(CheckName.IDENTITY, CheckStatus.PASS),
                SecurityCheckResult(CheckName.AUTHENTICATION, CheckStatus.PASS),
                SecurityCheckResult(CheckName.INTEGRITY, CheckStatus.PASS),
                SecurityCheckResult(
                    CheckName.FRESHNESS, CheckStatus.FAIL, fresh.reason_codes
                ),
                SecurityCheckResult(CheckName.REPLAY, CheckStatus.SKIPPED),
            ]
            return self._reject(
                list(fresh.reason_codes), checks=checks, is_recovery=False,
                signed_packet=packet, **base
            )

        # Step 5: replay protection (authenticated packet only).
        replay = self._replay.evaluate(
            device_id=sig.device_id or "",
            boot_id=sig.boot_id or "",
            sequence_no=sig.sequence_no if sig.sequence_no is not None else -1,
            packet_id=sig.packet_id or "",
            payload_sha256=sig.payload_sha256 or "",
        )
        if not replay.accepted:
            checks = [
                SecurityCheckResult(CheckName.IDENTITY, CheckStatus.PASS),
                SecurityCheckResult(CheckName.AUTHENTICATION, CheckStatus.PASS),
                SecurityCheckResult(CheckName.INTEGRITY, CheckStatus.PASS),
                SecurityCheckResult(CheckName.FRESHNESS, CheckStatus.PASS),
                SecurityCheckResult(
                    CheckName.REPLAY, CheckStatus.FAIL, replay.reason_codes
                ),
            ]
            return self._reject(
                list(replay.reason_codes), checks=checks,
                signed_packet=packet, **base
            )

        reasons: list[str] = ["SECURITY_CHECKS_PASSED"]
        if replay.is_idempotent_duplicate:
            reasons.append("DUPLICATE_RETRANSMISSION")
        if fresh.is_recovery:
            reasons.append("AUTHORIZED_RECOVERY_REPLAY")
        reasons.extend(r for r in replay.reason_codes if r != "DUPLICATE_RETRANSMISSION")

        checks = [
            SecurityCheckResult(CheckName.IDENTITY, CheckStatus.PASS),
            SecurityCheckResult(CheckName.AUTHENTICATION, CheckStatus.PASS),
            SecurityCheckResult(CheckName.INTEGRITY, CheckStatus.PASS),
            SecurityCheckResult(CheckName.FRESHNESS, CheckStatus.PASS),
            SecurityCheckResult(CheckName.REPLAY, CheckStatus.PASS, replay.reason_codes),
        ]

        return GateResult(
            mandatory_security_pass=True,
            trust_label=C4TrustLabel.TRUSTED,
            routing_outcome=C4RoutingOutcome.ACCEPT,
            checks=tuple(checks),
            reason_codes=tuple(reasons),
            is_idempotent_duplicate=replay.is_idempotent_duplicate,
            is_recovery=fresh.is_recovery,
            signed_packet=packet,
            **base,
        )

    @staticmethod
    def _classify_signature_failure(
        reason_codes: tuple[str, ...],
    ) -> tuple[bool, bool]:
        """Map verifier reason codes to (identity_failed, auth_failed)."""
        identity = False
        auth = False
        for reason in reason_codes:
            code = reason.split(":", 1)[0]
            if any(code.startswith(p) for p in _SIGNATURE_PREFIXES):
                auth = True
            elif any(code.startswith(p) for p in _IDENTITY_PREFIXES):
                identity = True
            else:
                # Unknown/internal failures fail closed on identity.
                identity = True
        if not identity and not auth:
            identity = True
        return identity, auth

    @staticmethod
    def _reject(
        reasons: list[str],
        *,
        checks: list[SecurityCheckResult],
        packet_id: str | None = None,
        device_id: str | None = None,
        zone_id: str | None = None,
        payload_sha256: str | None = None,
        observed_at: datetime | None = None,
        sequence_no: int | None = None,
        boot_id: str | None = None,
        is_recovery: bool = False,
        signed_packet: SignedPacket | None = None,
        certificate_serial: int | None = None,
        certificate_fingerprint: str | None = None,
    ) -> GateResult:
        return GateResult(
            mandatory_security_pass=False,
            trust_label=C4TrustLabel.UNTRUSTED,
            routing_outcome=C4RoutingOutcome.REJECT,
            checks=tuple(checks),
            reason_codes=tuple(reasons),
            packet_id=packet_id,
            device_id=device_id,
            zone_id=zone_id,
            payload_sha256=payload_sha256,
            observed_at=observed_at,
            sequence_no=sequence_no,
            boot_id=boot_id,
            is_recovery=is_recovery,
            signed_packet=signed_packet,
            certificate_serial=certificate_serial,
            certificate_fingerprint=certificate_fingerprint,
        )
