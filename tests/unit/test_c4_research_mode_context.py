"""Tests for acknowledged research operating-mode context."""

from datetime import UTC, datetime, timedelta

import pytest

from components.c4_trust.behavioral_features import MODE_INTERVALS_SECONDS
from components.c4_trust.research_mode_context import (
    ResearchModeTimeline,
    applied_mode_from_ack,
)
from shared.contracts.commands import (
    CommandAcknowledgement,
    DeviceCommand,
)
from shared.enums import (
    CommandStatus,
    CommandType,
    OperatingMode,
    SourceOrigin,
)

BASE = datetime(2026, 12, 21, 8, 0, tzinfo=UTC)

POLICY = {
    ("research-v1", mode): interval
    for mode, interval in MODE_INTERVALS_SECONDS.items()
}


def command_pair(
    mode=OperatingMode.IDLE,
    *,
    offset=0,
):
    applied = BASE + timedelta(seconds=offset)

    command = DeviceCommand(
        schema_version="1.0",
        command_id=f"MODE-{mode.value}-{offset}",
        target_device_id="SIM-MODE-01",
        zone_id="Z01",
        command_type=CommandType.APPLY_MODE,
        requested_mode=mode,
        policy_version="research-v1",
        issued_at=applied - timedelta(seconds=10),
        expires_at=applied + timedelta(seconds=10),
    )

    acknowledgement = CommandAcknowledgement(
        schema_version="1.0",
        command_id=command.command_id,
        device_id=command.target_device_id,
        received_at=applied - timedelta(seconds=5),
        applied_at=applied,
        status=CommandStatus.APPLIED,
        active_mode=mode,
        active_policy_version="research-v1",
    )

    return command, acknowledgement


def make_record(
    mode=OperatingMode.IDLE,
    *,
    offset=0,
):
    command, acknowledgement = command_pair(
        mode,
        offset=offset,
    )

    return applied_mode_from_ack(
        command,
        acknowledgement,
        server_received_at=(
            BASE + timedelta(seconds=offset + 2)
        ),
        policy_intervals=POLICY,
        source_origin=SourceOrigin.SIMULATED,
    )


def resolve(timeline, offset, **overrides):
    parameters = {
        "device_id": "SIM-MODE-01",
        "zone_id": "Z01",
        "observed_at": BASE + timedelta(seconds=offset),
        "known_at": BASE + timedelta(seconds=offset + 3),
        "source_origin": SourceOrigin.SIMULATED,
    }

    parameters.update(overrides)

    return timeline.resolve(**parameters)


@pytest.mark.parametrize("mode", list(OperatingMode))
def test_all_supported_modes(mode):
    timeline = ResearchModeTimeline(
        (make_record(mode),)
    )

    context = resolve(timeline, 30)

    assert context.operating_mode == mode.value

    assert context.expected_interval_seconds == (
        MODE_INTERVALS_SECONDS[mode.value]
    )


def test_explicit_versioned_policy_interval():
    command, acknowledgement = command_pair()

    record = applied_mode_from_ack(
        command,
        acknowledgement,
        server_received_at=BASE + timedelta(seconds=2),
        policy_intervals={
            ("research-v1", "IDLE"): 240.0,
        },
        source_origin=SourceOrigin.SIMULATED,
    )

    assert record.expected_interval_seconds == 240.0


def test_dynamic_mode_transitions():
    timeline = ResearchModeTimeline((
        make_record(OperatingMode.IDLE),
        make_record(OperatingMode.RISK, offset=300),
        make_record(OperatingMode.WARNING, offset=600),
        make_record(OperatingMode.EMERGENCY, offset=900),
    ))

    expected = [
        (30, "IDLE", 300.0),
        (330, "RISK", 60.0),
        (630, "WARNING", 15.0),
        (930, "EMERGENCY", 5.0),
    ]

    for offset, mode, interval in expected:
        context = resolve(timeline, offset)

        assert context.operating_mode == mode
        assert context.expected_interval_seconds == interval


def test_future_acknowledgement_not_used():
    timeline = ResearchModeTimeline((
        make_record(OperatingMode.IDLE),
        make_record(OperatingMode.RISK, offset=300),
    ))

    context = resolve(
        timeline,
        301,
        known_at=BASE + timedelta(seconds=301),
    )

    assert context.operating_mode == "IDLE"


@pytest.mark.parametrize(
    "overrides",
    [
        {"device_id": "OTHER-DEVICE"},
        {"zone_id": "Z99"},
    ],
)
def test_wrong_device_or_zone(overrides):
    timeline = ResearchModeTimeline(
        (make_record(),)
    )

    with pytest.raises(LookupError):
        resolve(timeline, 30, **overrides)


@pytest.mark.parametrize(
    "updates",
    [
        {"command_id": "OTHER-COMMAND"},
        {"device_id": "OTHER-DEVICE"},
        {"status": CommandStatus.REJECTED},
        {"active_mode": OperatingMode.RISK},
        {"active_policy_version": "OTHER-POLICY"},
    ],
)
def test_invalid_acknowledgement(updates):
    command, acknowledgement = command_pair()

    modified = acknowledgement.model_copy(
        update=updates
    )

    with pytest.raises(ValueError):
        applied_mode_from_ack(
            command,
            modified,
            server_received_at=(
                BASE + timedelta(seconds=2)
            ),
            policy_intervals=POLICY,
            source_origin=SourceOrigin.SIMULATED,
        )


def test_expired_command_application():
    command, acknowledgement = command_pair()

    modified = acknowledgement.model_copy(
        update={"applied_at": command.expires_at}
    )

    with pytest.raises(ValueError):
        applied_mode_from_ack(
            command,
            modified,
            server_received_at=(
                BASE + timedelta(seconds=20)
            ),
            policy_intervals=POLICY,
            source_origin=SourceOrigin.SIMULATED,
        )


def test_unknown_policy_interval():
    command, acknowledgement = command_pair()

    with pytest.raises(ValueError):
        applied_mode_from_ack(
            command,
            acknowledgement,
            server_received_at=(
                BASE + timedelta(seconds=2)
            ),
            policy_intervals={},
            source_origin=SourceOrigin.SIMULATED,
        )


def test_physical_acknowledgement_rejected():
    command, acknowledgement = command_pair()

    with pytest.raises(ValueError):
        applied_mode_from_ack(
            command,
            acknowledgement,
            server_received_at=(
                BASE + timedelta(seconds=2)
            ),
            policy_intervals=POLICY,
            source_origin=SourceOrigin.PHYSICAL_DEMO,
        )


def test_physical_timeline_rejected():
    timeline = ResearchModeTimeline(
        (make_record(),)
    )

    with pytest.raises(ValueError):
        resolve(
            timeline,
            30,
            source_origin=SourceOrigin.PHYSICAL_DEMO,
        )


def test_ambiguous_applied_mode_rejected():
    timeline = ResearchModeTimeline((
        make_record(OperatingMode.IDLE),
        make_record(OperatingMode.RISK),
    ))

    with pytest.raises(ValueError):
        resolve(timeline, 30)


def test_duplicate_command_rejected():
    record = make_record()

    with pytest.raises(ValueError):
        ResearchModeTimeline(
            (record, record)
        )


@pytest.mark.parametrize(
    "interval",
    [0.0, -5.0, float("nan")],
)
def test_invalid_policy_interval(interval):
    command, acknowledgement = command_pair()

    with pytest.raises(ValueError):
        applied_mode_from_ack(
            command,
            acknowledgement,
            server_received_at=(
                BASE + timedelta(seconds=2)
            ),
            policy_intervals={
                ("research-v1", "IDLE"): interval,
            },
            source_origin=SourceOrigin.SIMULATED,
        )
