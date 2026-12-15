from datetime import UTC, datetime, timedelta

import pytest

from components.c2_diagnostics.expected_report_monitor import ExpectedReportMonitor
from shared.contracts import CommandAcknowledgement, SamplingPolicy
from shared.enums import CommandStatus, OperatingMode


@pytest.fixture
def setup_values():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    policy = SamplingPolicy(
        schema_version="1.0",
        policy_version="RISK_V1",
        mode=OperatingMode.RISK,
        device_profile="PIPE",
        report_interval_seconds=60,
    )
    ack = CommandAcknowledgement(
        schema_version="1.0",
        command_id="CMD_1",
        device_id="DEV_1",
        received_at=now,
        applied_at=now,
        status=CommandStatus.APPLIED,
        active_mode=OperatingMode.RISK,
        active_policy_version="RISK_V1",
    )
    return now, policy, ack


def test_schedule_uses_applied_mode_policy_interval(setup_values):
    now, policy, ack = setup_values
    expected = ExpectedReportMonitor().schedule(
        device_id="DEV_1",
        zone_id="ZONE_1",
        last_accepted_report_at=now,
        policy=policy,
        acknowledgement=ack,
        grace_seconds=10,
    )
    assert expected.expected_next_report_at == now + timedelta(seconds=60)
    assert expected.deadline_at == now + timedelta(seconds=70)


def test_schedule_rejects_non_applied_ack(setup_values):
    now, policy, ack = setup_values
    ack.status = CommandStatus.RECEIVED
    with pytest.raises(ValueError, match="APPLIED"):
        ExpectedReportMonitor().schedule(
            device_id="DEV_1",
            zone_id="ZONE_1",
            last_accepted_report_at=now,
            policy=policy,
            acknowledgement=ack,
        )


def test_check_waits_until_deadline_then_emits_contract_event(setup_values):
    now, policy, ack = setup_values
    monitor = ExpectedReportMonitor()
    expected = monitor.schedule(
        device_id="DEV_1",
        zone_id="ZONE_1",
        last_accepted_report_at=now,
        policy=policy,
        acknowledgement=ack,
        grace_seconds=10,
    )
    assert monitor.check(
        expected,
        checked_at=expected.deadline_at - timedelta(microseconds=1),
        latest_accepted_report_at=now,
    ) is None
    event = monitor.check(
        expected,
        checked_at=expected.deadline_at,
        latest_accepted_report_at=now,
    )
    assert event is not None
    assert event.expected_at == expected.expected_next_report_at
    assert event.policy_version == "RISK_V1"


def test_check_suppresses_silence_if_report_arrived(setup_values):
    now, policy, ack = setup_values
    expected = ExpectedReportMonitor().schedule(
        device_id="DEV_1",
        zone_id="ZONE_1",
        last_accepted_report_at=now,
        policy=policy,
        acknowledgement=ack,
    )
    assert ExpectedReportMonitor().check(
        expected,
        checked_at=expected.deadline_at,
        latest_accepted_report_at=expected.expected_next_report_at,
    ) is None
