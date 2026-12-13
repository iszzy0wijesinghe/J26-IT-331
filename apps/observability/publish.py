"""Typed adapter from FROZEN GeoNex component contracts to audit evidence.

C1/C2/C3/C4 developers should call these after their own model/policy checks.
They return EvidenceEvent; callers append using write.append_evidence in a
transaction. Neither this adapter nor the dashboard changes a decision.
"""
from datetime import datetime

from shared.contracts.c1_credibility import C1CredibilityAssessment
from shared.contracts.c2_diagnostics import C2Diagnosis, SilenceEvent
from shared.contracts.c4_trust import C4TrustAssessment
from shared.contracts.golden_timeline import GoldenObservation
from shared.contracts.telemetry import SensorObservation, TelemetryPacket
from shared.contracts.evidence import EvidenceEvent
from shared.enums import SourceOrigin


def from_c1(assessment: C1CredibilityAssessment, observation: SensorObservation) -> EvidenceEvent:
    if assessment.observation_id != observation.observation_id:
        raise ValueError("C1 assessment does not belong to the supplied observation")
    return EvidenceEvent(
        schema_version="1.0", event_id=f"C1:{assessment.assessment_id}",
        component="C1", event_type="ASSESSMENT", occurred_at=assessment.generated_at,
        zone_id=observation.zone_id, device_id=observation.device_id,
        observation_id=observation.observation_id, packet_id=observation.packet_id,
        source_origin=observation.source_origin, correlation_id=assessment.correlation_id,
        payload={
            "credibility_label": assessment.credibility_label.value,
            "confidence": assessment.confidence, "reason_codes": assessment.reason_codes,
            "context_status": assessment.context_status.value,
            "model_version": assessment.model_version,
            "assessment_context": assessment.assessment_context.value,
            "processing_status": assessment.processing_status.value,
            "observation_observed_at": observation.observed_at.isoformat(),
        },
    )


def from_c2_silence(event: SilenceEvent, source_origin: SourceOrigin) -> EvidenceEvent:
    return EvidenceEvent(
        schema_version="1.0", event_id=f"C2-S:{event.silence_event_id}",
        component="C2", event_type="SILENCE_DETECTED", occurred_at=event.detected_at,
        zone_id=event.zone_id, device_id=event.device_id,
        correlation_id=event.correlation_id, source_origin=source_origin,
        payload={"silence_event_id": event.silence_event_id,
                 "expected_at": event.expected_at.isoformat(),
                 "deadline_at": event.deadline_at.isoformat(),
                 "operating_mode": event.operating_mode.value,
                 "policy_version": event.policy_version, "state": event.state.value},
    )


def from_c2_diagnosis(diagnosis: C2Diagnosis, *, zone_id: str,
                      source_origin: SourceOrigin) -> EvidenceEvent:
    return EvidenceEvent(
        schema_version="1.0", event_id=f"C2-D:{diagnosis.diagnosis_id}",
        component="C2", event_type="DIAGNOSIS", occurred_at=diagnosis.generated_at,
        zone_id=zone_id, device_id=diagnosis.device_id,
        correlation_id=diagnosis.correlation_id, source_origin=source_origin,
        payload={"silence_event_id": diagnosis.silence_event_id,
                 "failure_type": diagnosis.failure_type.value,
                 "confidence": diagnosis.confidence,
                 "backup_verification_used": diagnosis.backup_verification_used,
                 "evidence_codes": diagnosis.evidence_codes,
                 "recommended_action": diagnosis.recommended_action.value,
                 "model_version": diagnosis.model_version},
    )


def from_c4(assessment: C4TrustAssessment, packet: TelemetryPacket) -> EvidenceEvent:
    if assessment.packet_id != packet.packet_id or assessment.device_id != packet.device_id:
        raise ValueError("C4 assessment and packet mismatch")
    if assessment.routing_outcome is None:
        raise ValueError("C4 routing outcome is mandatory for persistent C4 audit")
    return EvidenceEvent(
        schema_version="1.0", event_id=f"C4:{assessment.assessment_id}",
        component="C4", event_type="ASSESSMENT", occurred_at=assessment.generated_at,
        zone_id=packet.zone_id, device_id=packet.device_id, packet_id=packet.packet_id,
        correlation_id=assessment.correlation_id, source_origin=packet.source_origin,
        payload={"mandatory_security_pass": assessment.mandatory_security_pass,
                 "trust_label": assessment.trust_label.value,
                 "trust_score": assessment.trust_score,
                 "behavioural_score": assessment.behavioural_score,
                 "routing_outcome": assessment.routing_outcome.value,
                 "reason_codes": assessment.reason_codes,
                 "model_version": assessment.model_version,
                 "security_policy_version": assessment.security_policy_version,
                 "assessment_context": assessment.assessment_context.value},
    )


def from_golden(observation: GoldenObservation, source_origin: SourceOrigin) -> EvidenceEvent:
    return EvidenceEvent(
        schema_version="1.0", event_id=f"G:{observation.golden_observation_id}",
        component="GOLDEN", event_type="OBSERVATION", occurred_at=observation.available_at,
        zone_id=observation.zone_id, device_id=observation.device_id,
        observation_id=observation.source_observation_id,
        correlation_id=observation.correlation_id, source_origin=source_origin,
        payload={"golden_observation_id": observation.golden_observation_id,
                 "sensor_instance_id": observation.sensor_instance_id,
                 "observed_at": observation.observed_at.isoformat(),
                 "available_at": observation.available_at.isoformat(),
                 "value": observation.value, "unit": observation.unit,
                 "recovery_provenance": observation.recovery_provenance.value,
                 "credibility_label": observation.credibility_label.value,
                 "trust_label": observation.trust_label.value,
                 "quality_score": observation.quality_score,
                 "is_estimated": observation.is_estimated,
                 "c4_assessment_id": observation.c4_assessment_id,
                 "c1_assessment_id": observation.c1_assessment_id,
                 "c2_recovery_event_id": observation.c2_recovery_event_id},
    )


def backup_event(*, event_id: str, event_type: str, occurred_at: datetime,
                 zone_id: str, backup_device_id: str, source_origin: SourceOrigin,
                 status: str, correlation_id: str | None = None,
                 packet_id: str | None = None, observation_id: str | None = None,
                 recovery_provenance: str | None = None) -> EvidenceEvent:
    if event_type not in ("BACKUP_REQUEST", "BACKUP_RESPONSE", "BACKUP_TIMEOUT"):
        raise ValueError("Unsupported backup lifecycle event")
    return EvidenceEvent(
        schema_version="1.0", event_id=f"C2-B:{event_id}",
        component="C2", event_type=event_type, occurred_at=occurred_at,
        zone_id=zone_id, device_id=backup_device_id, source_origin=source_origin,
        packet_id=packet_id, observation_id=observation_id, correlation_id=correlation_id,
        payload={"status": status, "recovery_provenance": recovery_provenance},
    )
