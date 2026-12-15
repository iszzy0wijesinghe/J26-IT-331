from datetime import UTC, datetime, timedelta

import pytest

from components.c2_diagnostics.episode_builder import SilenceEpisodeBuilder
from components.c2_diagnostics.expected_report_monitor import ExpectedReportMonitor
from shared.contracts import CommandAcknowledgement, SamplingPolicy
from shared.enums import CommandStatus, OperatingMode, SourceOrigin


@pytest.fixture
def setup_values():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    policy = SamplingPolicy(
        schema_version="1.0",
        policy_version="RISK_V1",
        mode=OperatingMode.RISK,
        device_profile="PIPE",
        report_interval_seconds=60,
    )
    acknowledgement = CommandAcknowledgement(
        schema_version="1.0",
        command_id="CMD_1",
        device_id="DEV_1",
        received_at=start,
        applied_at=start,
        status=CommandStatus.APPLIED,
        active_mode=OperatingMode.RISK,
        active_policy_version="RISK_V1",
    )
    return start, policy, acknowledgement


def test_mode_aware_and_fixed_timeout_can_differ(setup_values):
    start, policy, ack = setup_values
    expected = ExpectedReportMonitor().schedule(
        device_id="DEV_1",
        zone_id="ZONE_1",
        last_accepted_report_at=start,
        policy=policy,
        acknowledgement=ack,
        grace_seconds=10,
    )
    # The fixed 30-second baseline fires early; the mode-aware policy waits
    # for its 60-second interval and 10-second grace period.
    episode = SilenceEpisodeBuilder(fixed_timeout_seconds=30).build(
        episode_id="EP_1",
        test_run_id="C2_TEST_1",
        expected=expected,
        evaluated_at=start + timedelta(seconds=30),
        latest_accepted_report_at=start,
    )
    assert episode.source_origin is SourceOrigin.SIMULATED
    assert episode.fixed_timeout_detected is True
    assert episode.mode_aware_event is None


def test_both_detectors_flag_after_mode_aware_deadline(setup_values):
    start, policy, ack = setup_values
    expected = ExpectedReportMonitor().schedule(
        device_id="DEV_1",
        zone_id="ZONE_1",
        last_accepted_report_at=start,
        policy=policy,
        acknowledgement=ack,
        grace_seconds=10,
    )
    episode = SilenceEpisodeBuilder(fixed_timeout_seconds=30).build(
        episode_id="EP_2",
        test_run_id="C2_TEST_1",
        expected=expected,
        evaluated_at=expected.deadline_at,
        latest_accepted_report_at=start,
    )
    assert episode.fixed_timeout_detected is True
    assert episode.mode_aware_event is not None


def test_episode_does_not_flag_when_report_arrives(setup_values):
    start, policy, ack = setup_values
    expected = ExpectedReportMonitor().schedule(
        device_id="DEV_1",
        zone_id="ZONE_1",
        last_accepted_report_at=start,
        policy=policy,
        acknowledgement=ack,
    )
    episode = SilenceEpisodeBuilder(fixed_timeout_seconds=30).build(
        episode_id="EP_3",
        test_run_id="C2_TEST_1",
        expected=expected,
        evaluated_at=expected.deadline_at,
        latest_accepted_report_at=expected.expected_next_report_at,
    )
    assert episode.fixed_timeout_detected is False
    assert episode.mode_aware_event is None


def test_builder_rejects_invalid_fixed_timeout():
    with pytest.raises(ValueError, match="greater than zero"):
        SilenceEpisodeBuilder(fixed_timeout_seconds=0)
