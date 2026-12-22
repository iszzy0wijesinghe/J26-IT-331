from datetime import UTC, datetime

import pytest

from components.c2_diagnostics.diagnosis import diagnose_silence
from shared.contracts import SilenceEvent
from shared.enums import C2Action, C2FailureType, OperatingMode, SilenceState


@pytest.fixture
def silence_event():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return SilenceEvent(
        schema_version="1.0",
        silence_event_id="SIL_1",
        zone_id="ZONE_1",
        device_id="DEV_1",
        detected_at=now,
        expected_at=now,
        deadline_at=now,
        operating_mode=OperatingMode.RISK,
        policy_version="RISK_V1",
        state=SilenceState.CONFIRMED_SILENCE,
        test_run_id="C2_TEST_1",
    )


def test_silence_alone_abstains_to_unknown_and_escalates(silence_event):
    diagnosis = diagnose_silence(
        silence_event,
        generated_at=silence_event.detected_at,
    )
    assert diagnosis.failure_type is C2FailureType.UNKNOWN
    assert diagnosis.recommended_action is C2Action.ESCALATE
    assert diagnosis.confidence is None


def test_explicit_hardware_fault_selects_backup_action(silence_event):
    diagnosis = diagnose_silence(
        silence_event,
        generated_at=silence_event.detected_at,
        device_hardware_fault_observed=True,
        evidence_codes=["DEVICE_SELF_TEST_FAILED"],
    )
    assert diagnosis.failure_type is C2FailureType.HARDWARE_FAILURE
    assert diagnosis.recommended_action is C2Action.ACTIVATE_BACKUP_SENSOR
    assert diagnosis.evidence_codes == ["DEVICE_SELF_TEST_FAILED"]


def test_zone_signal_is_only_possible_damage_and_escalates(silence_event):
    diagnosis = diagnose_silence(
        silence_event,
        generated_at=silence_event.detected_at,
        correlated_zone_silence_observed=True,
    )
    assert diagnosis.failure_type is C2FailureType.POSSIBLE_ZONE_DAMAGE
    assert diagnosis.recommended_action is C2Action.ESCALATE


def test_conflicting_fault_evidence_abstains(silence_event):
    diagnosis = diagnose_silence(
        silence_event,
        generated_at=silence_event.detected_at,
        communication_path_fault_observed=True,
        device_hardware_fault_observed=True,
    )
    assert diagnosis.failure_type is C2FailureType.UNKNOWN
    assert diagnosis.recommended_action is C2Action.ESCALATE
