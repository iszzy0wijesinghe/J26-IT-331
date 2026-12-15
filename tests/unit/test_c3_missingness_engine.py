
"""Tests for GeoNex C3 schedule-aware missingness."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from components.c3_forecasting.missingness_engine import (
    MissingnessEngine,
)
from components.c3_forecasting.reporting_schedule import (
    ReportingSchedule,
    ReportingStatus,
    generate_expected_reports,
)
from components.c3_forecasting.timeline_builder import (
    HistoricalPoint,
    SensorHistory,
)
from shared.enums import SourceOrigin


START = datetime(
    2026, 12, 15, 8, 0,
    tzinfo=UTC,
)

END = START + timedelta(minutes=30)

SOURCE = SourceOrigin.PHYSICAL_DEMO


def make_schedule(
    *,
    schedule_id="SCHEDULE-001",
    start_minute=0,
    end_minute=30,
    interval=600,
    grace=60,
    mode="TEST_NORMAL",
    available_minute=-1,
    zone="Z01",
    sensor="SM-001",
    source=SOURCE,
):

    return ReportingSchedule(
        schedule_id=schedule_id,
        zone_id=zone,
        sensor_instance_id=sensor,
        source_origin=source,
        effective_from=(
            START
            + timedelta(minutes=start_minute)
        ),
        effective_until=(
            START
            + timedelta(minutes=end_minute)
        ),
        available_at=(
            START
            + timedelta(minutes=available_minute)
        ),
        operating_mode=mode,
        interval_seconds=interval,
        grace_seconds=grace,
    )


def make_point(
    number,
    minute,
    *,
    second=0,
    value=0.65,
    missing=False,
    estimated=False,
    recovery="DIRECT",
    credibility="CLEAN",
    trust="TRUSTED",
    availability_delay=5,
    persistence_delay=5,
):

    observed_at = (
        START
        + timedelta(
            minutes=minute,
            seconds=second,
        )
    )

    available_at = (
        observed_at
        + timedelta(
            seconds=availability_delay
        )
    )

    stored_at = (
        available_at
        + timedelta(
            seconds=persistence_delay
        )
    )

    return HistoricalPoint(
        event_id=f"G:{number}",
        golden_observation_id=f"GOLDEN:{number}",
        zone_id="Z01",
        sensor_instance_id="SM-001",
        device_id="DEVICE-001",
        observed_at=observed_at,
        available_at=available_at,
        stored_at=stored_at,
        value=None if missing else value,
        unit="fraction",
        delta_t_seconds=0.0,
        age_seconds=0.0,
        is_missing=missing,
        is_estimated=estimated,
        quality_score=0.95,
        trust_label=trust,
        credibility_label=credibility,
        recovery_provenance=recovery,
        source_origin=SOURCE,
        c4_assessment_id=f"C4:{number}",
        c1_assessment_id=f"C1:{number}",
        c2_recovery_event_id=(
            f"C2:{number}"
            if recovery == "BACKUP"
            else None
        ),
    )


def make_history(*points):

    return SensorHistory(
        zone_id="Z01",
        sensor_instance_id="SM-001",
        source_origin=SOURCE,
        points=tuple(points),
    )


def evaluate(
    points=(),
    schedules=None,
    *,
    end_time=END,
    as_of=END,
    evidence_complete=True,
):

    return MissingnessEngine().evaluate(
        make_history(*points),
        (
            [make_schedule()]
            if schedules is None
            else schedules
        ),
        start_time=START,
        end_time=end_time,
        as_of=as_of,
        evidence_complete=evidence_complete,
    )


def test_generate_expected_reports():

    reports = generate_expected_reports(
        make_schedule(),
        start_time=START,
        end_time=END,
        as_of=END,
    )

    assert len(reports) == 3

    assert reports[0].expected_at == START

    assert reports[1].expected_at == (
        START + timedelta(minutes=10)
    )


def test_dynamic_reporting_intervals():

    schedules = [
        make_schedule(
            end_minute=10,
            interval=600,
        ),
        make_schedule(
            schedule_id="SCHEDULE-002",
            start_minute=10,
            interval=300,
            mode="TEST_RISK",
        ),
    ]

    result = evaluate(
        schedules=schedules
    )

    assert len(result.slots) == 5

    assert result.slots[0].report.operating_mode == (
        "TEST_NORMAL"
    )

    assert result.slots[-1].report.operating_mode == (
        "TEST_RISK"
    )


def test_all_observed():

    result = evaluate(
        points=[
            make_point(1, 0),
            make_point(2, 10),
            make_point(3, 20),
        ]
    )

    assert result.observed_count == 3
    assert result.missing_count == 0
    assert result.usable_fraction == 1.0


def test_all_missing():

    result = evaluate()

    assert result.missing_count == 3
    assert result.missing_fraction == 1.0
    assert result.usable_fraction == 0.0


def test_partial_missingness():

    result = evaluate(
        points=[
            make_point(1, 0),
            make_point(2, 20),
        ]
    )

    assert result.observed_count == 2
    assert result.missing_count == 1

    assert result.missing_fraction == (
        pytest.approx(1 / 3)
    )


def test_backup_recovery():

    result = evaluate(
        points=[
            make_point(
                1,
                0,
                recovery="BACKUP",
            )
        ]
    )

    assert result.recovered_count == 1
    assert result.observed_count == 0

    assert (
        result.slots[0].status
        == ReportingStatus.RECOVERED
    )


def test_backup_without_recovery_reference():

    point = make_point(
        1,
        0,
        recovery="BACKUP",
    )

    point = replace(
        point,
        c2_recovery_event_id=None,
    )

    result = evaluate(points=[point])

    assert result.degraded_count == 1


def test_anomalous_evidence():

    result = evaluate(
        points=[
            make_point(
                1,
                0,
                credibility="ANOMALY",
            )
        ]
    )

    assert result.degraded_count == 1

    assert result.slots[0].value is None


def test_untrusted_evidence():

    result = evaluate(
        points=[
            make_point(
                1,
                0,
                trust="UNTRUSTED",
            )
        ]
    )

    assert result.degraded_count == 1


def test_estimated_evidence():

    result = evaluate(
        points=[
            make_point(
                1,
                0,
                estimated=True,
            )
        ]
    )

    assert result.degraded_count == 1


def test_zero_is_valid():

    result = evaluate(
        points=[
            make_point(
                1,
                0,
                value=0.0,
            )
        ]
    )

    assert result.observed_count == 1

    assert result.slots[0].value == 0.0


def test_grace_period():

    result = evaluate(
        points=[
            make_point(
                1,
                0,
                second=30,
            )
        ]
    )

    assert result.observed_count == 1


def test_outside_reporting_window():

    result = evaluate(
        points=[
            make_point(1, 2)
        ]
    )

    assert result.observed_count == 0

    assert result.unmatched_event_ids == (
        "G:1",
    )


def test_pending_report():

    current = (
        START + timedelta(seconds=30)
    )

    result = evaluate(
        end_time=current,
        as_of=current,
    )

    assert result.pending_count == 1
    assert result.missing_count == 0


def test_future_persistence_excluded():

    point = make_point(
        1,
        0,
        persistence_delay=3600,
    )

    result = evaluate(points=[point])

    assert result.observed_count == 0


def test_future_schedule_excluded():

    schedule = make_schedule(
        available_minute=60,
    )

    result = evaluate(
        schedules=[schedule]
    )

    assert result.slots == ()

    assert (
        result.unknown_schedule_seconds
        == 1800.0
    )


def test_expected_silence():

    schedule = make_schedule(
        interval=None,
        grace=0,
    )

    result = evaluate(
        schedules=[schedule]
    )

    assert result.slots == ()
    assert result.missing_count == 0

    assert (
        result.expected_silence_seconds
        == 1800.0
    )


def test_unknown_schedule():

    result = evaluate(schedules=[])

    assert result.slots == ()

    assert result.missing_count == 0

    assert (
        result.unknown_schedule_seconds
        == 1800.0
    )


def test_schedule_gap():

    schedule = make_schedule(
        start_minute=10,
    )

    result = evaluate(
        schedules=[schedule]
    )

    assert (
        result.unknown_schedule_seconds
        == 600.0
    )

    assert len(result.slots) == 2


def test_overlapping_schedules():

    schedules = [
        make_schedule(),
        make_schedule(
            schedule_id="SCHEDULE-002",
            start_minute=10,
        ),
    ]

    with pytest.raises(ValueError):

        evaluate(schedules=schedules)


def test_wrong_zone_schedule():

    result = evaluate(
        schedules=[
            make_schedule(zone="Z02")
        ]
    )

    assert result.slots == ()


def test_wrong_sensor_schedule():

    result = evaluate(
        schedules=[
            make_schedule(sensor="OTHER")
        ]
    )

    assert result.slots == ()


def test_wrong_source_schedule():

    result = evaluate(
        schedules=[
            make_schedule(
                source=SourceOrigin.SYNTHETIC
            )
        ]
    )

    assert result.slots == ()


def test_incomplete_query_not_marked_missing():

    result = evaluate(
        evidence_complete=False
    )

    assert result.missing_count == 0

    assert result.unknown_count == 3


def test_multiple_eligible_candidates():

    result = evaluate(
        points=[
            make_point(1, 0),
            make_point(
                2,
                0,
                second=30,
            ),
        ]
    )

    assert result.degraded_count == 1

    assert result.slots[0].value is None


def test_feature_generation():

    result = evaluate(
        points=[
            make_point(1, 0),
            make_point(
                2,
                10,
                recovery="BACKUP",
            ),
        ]
    )

    features = result.to_features()

    assert features[
        "reporting__expected_count"
    ] == 3

    assert features[
        "reporting__observed_count"
    ] == 1

    assert features[
        "reporting__recovered_count"
    ] == 1

    assert features[
        "reporting__missing_count"
    ] == 1


def test_invalid_interval():

    with pytest.raises(ValueError):

        make_schedule(interval=0)


def test_invalid_grace_period():

    with pytest.raises(ValueError):

        make_schedule(
            interval=60,
            grace=60,
        )


def test_reporting_slot_limit():

    with pytest.raises(ValueError):

        MissingnessEngine(
            maximum_slots=2
        ).evaluate(
            make_history(),
            [make_schedule()],
            start_time=START,
            end_time=END,
            as_of=END,
            evidence_complete=True,
        )


def test_schedule_change_boundary():

    schedules = [
        make_schedule(
            end_minute=10,
            interval=540,
            grace=120,
        ),
        make_schedule(
            schedule_id="SCHEDULE-002",
            start_minute=10,
            interval=300,
        ),
    ]

    result = evaluate(
        points=[
            make_point(1, 10)
        ],
        schedules=schedules,
    )

    assert result.observed_count == 1

    matched = [
        slot
        for slot in result.slots
        if slot.selected_event_id == "G:1"
    ]

    assert len(matched) == 1

    assert (
        matched[0].report.schedule_id
        == "SCHEDULE-002"
    )
