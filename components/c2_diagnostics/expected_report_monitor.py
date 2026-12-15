"""Deterministic, mode-aware expected-report scheduling and silence detection."""

from datetime import datetime, timedelta
from uuid import uuid4

from shared.contracts import (
    CommandAcknowledgement,
    ExpectedObservation,
    SamplingPolicy,
    SilenceEvent,
)
from shared.enums import CommandStatus, SilenceState


class ExpectedReportMonitor:
    """Build expected-report records only from an applied ACK and its policy."""

    def schedule(
        self,
        *,
        device_id: str,
        zone_id: str,
        last_accepted_report_at: datetime,
        policy: SamplingPolicy,
        acknowledgement: CommandAcknowledgement,
        grace_seconds: float = 0.0,
    ) -> ExpectedObservation:
        if acknowledgement.status is not CommandStatus.APPLIED:
            raise ValueError("Expected reports require an APPLIED mode acknowledgement")
        if acknowledgement.device_id != device_id:
            raise ValueError("Acknowledgement device does not match scheduled device")
        if acknowledgement.active_mode is not policy.mode:
            raise ValueError("Acknowledged active mode does not match sampling policy")
        if acknowledgement.active_policy_version != policy.policy_version:
            raise ValueError("Acknowledged policy version does not match sampling policy")
        if policy.report_interval_seconds is None:
            raise ValueError("Sampling policy has no report interval")
        if grace_seconds < 0:
            raise ValueError("grace_seconds cannot be negative")

        expected_at = last_accepted_report_at + timedelta(
            seconds=policy.report_interval_seconds
        )
        return ExpectedObservation(
            schema_version="1.0",
            device_id=device_id,
            zone_id=zone_id,
            policy_version=policy.policy_version,
            operating_mode=policy.mode,
            last_accepted_report_at=last_accepted_report_at,
            expected_next_report_at=expected_at,
            deadline_at=expected_at + timedelta(seconds=grace_seconds),
        )

    def check(
        self,
        expected: ExpectedObservation,
        *,
        checked_at: datetime,
        latest_accepted_report_at: datetime | None,
    ) -> SilenceEvent | None:
        """Return no event before deadline or after a report; emit once caller tracks dedupe."""
        if latest_accepted_report_at is not None and (
            latest_accepted_report_at >= expected.expected_next_report_at
        ):
            return None
        if checked_at < expected.deadline_at:
            return None

        return SilenceEvent(
            schema_version="1.0",
            silence_event_id=f"SIL_{uuid4().hex}",
            zone_id=expected.zone_id,
            device_id=expected.device_id,
            detected_at=checked_at,
            expected_at=expected.expected_next_report_at,
            deadline_at=expected.deadline_at,
            operating_mode=expected.operating_mode,
            policy_version=expected.policy_version,
            state=SilenceState.CONFIRMED_SILENCE,
        )
