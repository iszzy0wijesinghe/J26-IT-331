"""Component-owned C4 security evidence builder (Part 8).

Wraps Core's typed ``apps.observability.publish.from_c4`` adapter and
extends its payload with the deterministic-gate detail the shared
``C4TrustAssessment`` contract has no room for: per-check outcomes,
certificate identity, authenticated payload hash, and replay/recovery
context.

No secret material is ever included: no private keys, no signatures,
no certificate PEM — only fingerprints, serials and reason codes.

Publication itself stays with the caller's transaction via
``apps.observability.write.append_evidence``; this module only builds
the validated ``EvidenceEvent``.
"""

from __future__ import annotations

from apps.observability.publish import from_c4
from components.c4_trust.cryptographic_gate import GateResult
from shared.contracts.c4_trust import C4TrustAssessment
from shared.contracts.evidence import EvidenceEvent
from shared.contracts.telemetry import TelemetryPacket


def _event_category(assessment: C4TrustAssessment) -> str:
    if not assessment.mandatory_security_pass:
        return "MANDATORY_SECURITY_FAILURE"
    if assessment.processing_status.value == "MODEL_UNAVAILABLE":
        return "MODEL_UNAVAILABLE_QUARANTINE"
    if assessment.trust_label.value == "SUSPICIOUS":
        return "BEHAVIORAL_QUARANTINE"
    return "ACCEPTED"


def c4_security_event(
    assessment: C4TrustAssessment,
    gate: GateResult,
    packet: TelemetryPacket,
) -> EvidenceEvent:
    """Build the append-only C4 evidence event for one assessment.

    Starts from Core's ``from_c4`` rendering (which enforces the shared
    assessment/packet consistency rules) and adds gate-level audit
    detail to ``payload``. Raises ``ValueError`` on contract mismatch —
    callers must let that propagate (fail closed).
    """
    base = from_c4(assessment, packet)
    payload = dict(base.payload)
    payload.update(
        {
            "security_event_category": _event_category(assessment),
            "security_checks": [
                {
                    "name": check.name.value,
                    "status": check.status.value,
                    "reason_codes": list(check.reason_codes),
                }
                for check in gate.checks
            ],
            "payload_sha256": gate.payload_sha256,
            "is_idempotent_duplicate": gate.is_idempotent_duplicate,
            "is_recovery": gate.is_recovery,
            "certificate_serial": gate.certificate_serial,
            "certificate_fingerprint": gate.certificate_fingerprint,
            "data_provenance": packet.source_origin.value,
        }
    )
    return base.model_copy(update={"payload": payload})
