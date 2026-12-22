"""Conservative rule baseline for C2 silence diagnosis.

This is an explainable comparison baseline, not a trained ML model. It will
remain UNKNOWN when the only available evidence is a missed report.
"""

from datetime import datetime
from uuid import uuid4

from shared.contracts import C2Diagnosis, SilenceEvent
from shared.enums import C2Action, C2FailureType


def diagnose_silence(
    silence_event: SilenceEvent,
    *,
    generated_at: datetime,
    evidence_codes: list[str] | None = None,
    communication_path_fault_observed: bool = False,
    device_hardware_fault_observed: bool = False,
    correlated_zone_silence_observed: bool = False,
    backup_verification_used: bool = False,
) -> C2Diagnosis:
    """Create a baseline diagnosis from explicit, already-observed evidence.

    The booleans must be supplied only when supported by independent runtime
    evidence; this function does not infer them from silence or synthesize data.
    Inconsistent simultaneous fault signals abstain to UNKNOWN.
    """
    observed = [
        communication_path_fault_observed,
        device_hardware_fault_observed,
        correlated_zone_silence_observed,
    ]
    if sum(observed) > 1:
        failure_type = C2FailureType.UNKNOWN
        action = C2Action.ESCALATE
    elif device_hardware_fault_observed:
        failure_type = C2FailureType.HARDWARE_FAILURE
        action = C2Action.ACTIVATE_BACKUP_SENSOR
    elif communication_path_fault_observed:
        failure_type = C2FailureType.COMMUNICATION_FAILURE
        action = C2Action.REQUEST_SD_REPLAY
    elif correlated_zone_silence_observed:
        # A zone-level signal is only a hypothesis, never a landslide label.
        failure_type = C2FailureType.POSSIBLE_ZONE_DAMAGE
        action = C2Action.ESCALATE
    else:
        failure_type = C2FailureType.UNKNOWN
        action = C2Action.ESCALATE

    return C2Diagnosis(
        schema_version="1.0",
        diagnosis_id=f"C2D_{uuid4().hex}",
        silence_event_id=silence_event.silence_event_id,
        device_id=silence_event.device_id,
        failure_type=failure_type,
        confidence=None,
        backup_verification_used=backup_verification_used,
        evidence_codes=list(evidence_codes or []),
        recommended_action=action,
        model_version="C2_RULE_BASELINE_1",
        generated_at=generated_at,
        correlation_id=silence_event.correlation_id,
        test_run_id=silence_event.test_run_id,
    )
