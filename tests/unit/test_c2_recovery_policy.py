from datetime import UTC, datetime

import pytest

from components.c2_diagnostics.recovery_policy import (
    RecoveryResources,
    select_recovery_action,
)
from shared.contracts import C2Diagnosis
from shared.enums import C2Action, C2FailureType


@pytest.fixture
def diagnosis_factory():
    def make(failure_type: C2FailureType) -> C2Diagnosis:
        return C2Diagnosis(
            schema_version="1.0",
            diagnosis_id="D_1",
            silence_event_id="S_1",
            device_id="DEV_1",
            failure_type=failure_type,
            backup_verification_used=False,
            recommended_action=C2Action.ESCALATE,
            generated_at=datetime(2026, 1, 1, tzinfo=UTC),
        )

    return make


def test_communication_failure_uses_available_sd_replay(diagnosis_factory):
    action = select_recovery_action(
        diagnosis_factory(C2FailureType.COMMUNICATION_FAILURE),
        resources=RecoveryResources(sd_replay_available=True),
    )
    assert action is C2Action.REQUEST_SD_REPLAY


def test_unavailable_primary_recovery_falls_back_to_backup(diagnosis_factory):
    action = select_recovery_action(
        diagnosis_factory(C2FailureType.COMMUNICATION_FAILURE),
        resources=RecoveryResources(backup_pipe_available=True),
    )
    assert action is C2Action.ACTIVATE_BACKUP_SENSOR


def test_neighbor_fusion_requires_eligibility(diagnosis_factory):
    diagnosis = diagnosis_factory(C2FailureType.COMMUNICATION_FAILURE)
    assert select_recovery_action(
        diagnosis,
        resources=RecoveryResources(neighbor_fusion_eligible=False),
    ) is C2Action.ESCALATE
    assert select_recovery_action(
        diagnosis,
        resources=RecoveryResources(neighbor_fusion_eligible=True),
    ) is C2Action.USE_NEIGHBOR_FUSION


def test_possible_zone_damage_always_escalates(diagnosis_factory):
    assert select_recovery_action(
        diagnosis_factory(C2FailureType.POSSIBLE_ZONE_DAMAGE),
        resources=RecoveryResources(backup_pipe_available=True),
    ) is C2Action.ESCALATE


def test_backup_hub_action_requires_implemented_hardware(diagnosis_factory):
    diagnosis = diagnosis_factory(C2FailureType.UNKNOWN).model_copy(
        update={"recommended_action": C2Action.SWITCH_BACKUP_HUB}
    )
    assert select_recovery_action(
        diagnosis,
        resources=RecoveryResources(backup_hub_implemented=False),
    ) is C2Action.ESCALATE
    assert select_recovery_action(
        diagnosis,
        resources=RecoveryResources(backup_hub_implemented=True),
    ) is C2Action.SWITCH_BACKUP_HUB
