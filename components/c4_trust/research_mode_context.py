"""Simulation-only acknowledged operating-mode context."""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from components.c4_trust.behavioral_features import MODE_INTERVALS_SECONDS
from components.c4_trust.postgres_processor import PacketProcessingContext
from shared.contracts.commands import (
    CommandAcknowledgement,
    DeviceCommand,
)
from shared.enums import CommandStatus, CommandType, SourceOrigin


def _aware(value: datetime) -> bool:
    return (
        isinstance(value, datetime)
        and value.tzinfo is not None
        and value.utcoffset() is not None
    )


@dataclass(frozen=True)
class ResearchAppliedMode:
    command_id: str
    device_id: str
    zone_id: str
    operating_mode: str
    policy_version: str
    expected_interval_seconds: float
    effective_at: datetime
    known_at: datetime

    def __post_init__(self) -> None:
        if not all(
            isinstance(value, str) and value.strip()
            for value in (
                self.command_id,
                self.device_id,
                self.zone_id,
                self.policy_version,
            )
        ):
            raise ValueError("Invalid mode context identifier")

        if self.operating_mode not in MODE_INTERVALS_SECONDS:
            raise ValueError("Unsupported operating mode")

        interval = self.expected_interval_seconds

        if (
            isinstance(interval, bool)
            or not isinstance(interval, (int, float))
            or not math.isfinite(interval)
            or interval <= 0
        ):
            raise ValueError("Invalid mode reporting interval")

        if not (
            _aware(self.effective_at)
            and _aware(self.known_at)
            and self.effective_at <= self.known_at
        ):
            raise ValueError("Invalid acknowledged mode timestamps")


def applied_mode_from_ack(
    command: DeviceCommand,
    acknowledgement: CommandAcknowledgement,
    *,
    server_received_at: datetime,
    policy_intervals: Mapping[tuple[str, str], float],
    source_origin: SourceOrigin,
) -> ResearchAppliedMode:
    """Build a mode context from a trusted simulated acknowledgement."""

    if source_origin is not SourceOrigin.SIMULATED:
        raise ValueError("Simulation-only mode context")

    if command.command_type is not CommandType.APPLY_MODE:
        raise ValueError("Not an operating-mode command")

    if acknowledgement.status is not CommandStatus.APPLIED:
        raise ValueError("Operating mode not acknowledged as applied")

    if acknowledgement.command_id != command.command_id:
        raise ValueError("Command identity mismatch")

    if acknowledgement.device_id != command.target_device_id:
        raise ValueError("Acknowledgement device mismatch")

    if (
        command.requested_mode is None
        or acknowledgement.active_mode != command.requested_mode
    ):
        raise ValueError("Applied mode mismatch")

    if (
        not command.policy_version
        or acknowledgement.active_policy_version
        != command.policy_version
    ):
        raise ValueError("Applied policy version mismatch")

    applied_at = acknowledgement.applied_at

    if not all(
        _aware(value)
        for value in (
            command.issued_at,
            command.expires_at,
            acknowledgement.received_at,
            applied_at,
            server_received_at,
        )
    ):
        raise ValueError("Timezone-aware timestamps required")

    if not (
        command.issued_at
        <= acknowledgement.received_at
        <= applied_at
        < command.expires_at
        and applied_at <= server_received_at
    ):
        raise ValueError("Invalid acknowledgement time sequence")

    mode = acknowledgement.active_mode.value

    interval = policy_intervals.get(
        (command.policy_version, mode)
    )

    if interval is None:
        raise ValueError("Unknown reporting policy interval")

    return ResearchAppliedMode(
        command_id=command.command_id,
        device_id=command.target_device_id,
        zone_id=command.zone_id,
        operating_mode=mode,
        policy_version=command.policy_version,
        expected_interval_seconds=interval,
        effective_at=applied_at,
        known_at=server_received_at,
    )


class ResearchModeTimeline:
    """Resolve historically applicable acknowledged mode contexts."""

    def __init__(
        self,
        records: tuple[ResearchAppliedMode, ...],
    ) -> None:
        self._records = tuple(records)

        identifiers = [
            record.command_id
            for record in self._records
        ]

        if len(identifiers) != len(set(identifiers)):
            raise ValueError("Duplicate mode command identity")

    def resolve(
        self,
        *,
        device_id: str,
        zone_id: str,
        observed_at: datetime,
        known_at: datetime,
        source_origin: SourceOrigin,
    ) -> PacketProcessingContext:

        if source_origin is not SourceOrigin.SIMULATED:
            raise ValueError("Simulation-only mode timeline")

        if not (
            _aware(observed_at)
            and _aware(known_at)
        ):
            raise ValueError("Timezone-aware timestamps required")

        eligible = [
            record
            for record in self._records
            if record.device_id == device_id
            and record.zone_id == zone_id
            and record.effective_at <= observed_at
            and record.known_at <= known_at
        ]

        if not eligible:
            raise LookupError("No acknowledged mode context")

        latest_time = max(
            record.effective_at
            for record in eligible
        )

        latest = [
            record
            for record in eligible
            if record.effective_at == latest_time
        ]

        if len(latest) != 1:
            raise ValueError("Ambiguous acknowledged mode context")

        selected = latest[0]

        return PacketProcessingContext(
            operating_mode=selected.operating_mode,
            expected_interval_seconds=(
                selected.expected_interval_seconds
            ),
        )
