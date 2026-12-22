"""Deterministic, resource-aware C2 recovery action selection."""

from dataclasses import dataclass

from shared.contracts import C2Diagnosis
from shared.enums import C2Action, C2FailureType


@dataclass(frozen=True)
class RecoveryResources:
    """Runtime availability/eligibility facts supplied by trusted services."""

    sd_replay_available: bool = False
    backup_pipe_available: bool = False
    neighbor_fusion_eligible: bool = False
    backup_hub_implemented: bool = False


def select_recovery_action(
    diagnosis: C2Diagnosis,
    *,
    resources: RecoveryResources,
) -> C2Action:
    """Choose an executable safe action without changing the diagnosis.

    This function only consumes current resource/eligibility facts. It does
    not execute commands or make data trustworthy; C4/C1 gates remain required.
    """
    if diagnosis.failure_type is C2FailureType.COMMUNICATION_FAILURE:
        if resources.sd_replay_available:
            return C2Action.REQUEST_SD_REPLAY
        if resources.backup_pipe_available:
            return C2Action.ACTIVATE_BACKUP_SENSOR
        if resources.neighbor_fusion_eligible:
            return C2Action.USE_NEIGHBOR_FUSION
        return C2Action.ESCALATE

    if diagnosis.failure_type is C2FailureType.HARDWARE_FAILURE:
        if resources.backup_pipe_available:
            return C2Action.ACTIVATE_BACKUP_SENSOR
        if resources.sd_replay_available:
            return C2Action.REQUEST_SD_REPLAY
        return C2Action.ESCALATE

    if diagnosis.failure_type is C2FailureType.POSSIBLE_ZONE_DAMAGE:
        return C2Action.ESCALATE

    if diagnosis.failure_type is C2FailureType.NORMAL:
        return C2Action.NO_ACTION

    if diagnosis.recommended_action is C2Action.SWITCH_BACKUP_HUB:
        return (
            C2Action.SWITCH_BACKUP_HUB
            if resources.backup_hub_implemented
            else C2Action.ESCALATE
        )

    return C2Action.ESCALATE
