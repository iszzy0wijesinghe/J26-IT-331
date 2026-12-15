"""Tests for the GeoNex C3 historical timeline builder."""

from datetime import UTC, datetime, timedelta

import pytest

from components.c3_forecasting.golden_reader import (
    GoldenRowParser,
)
from components.c3_forecasting.timeline_builder import (
    HistoricalTimelineBuilder,
)
from shared.enums import SourceOrigin

ORIGIN = datetime(
    2026,
    12,
    15,
    10,
    0,
    tzinfo=UTC,
)

PHYSICAL = SourceOrigin.PHYSICAL_DEMO


def make_record(
    *,
    number=1,
    minute_offset=-30,
    value=0.65,
    zone_id="Z01",
    sensor_id="SM-001",
    source_origin=PHYSICAL,
    credibility="CLEAN",
    trust="TRUSTED",
    available_delay=1,
    persistence_delay=1,
    estimated=False,
):

    observed_at = ORIGIN + timedelta(minutes=minute_offset)

    available_at = observed_at + timedelta(minutes=available_delay)

    stored_at = available_at + timedelta(minutes=persistence_delay)

    row = {
        "event_id": f"G:golden-{number}",
        "schema_version": "1.0",
        "component": "GOLDEN",
        "event_type": "OBSERVATION",
        "zone_id": zone_id,
        "device_id": "DEVICE-001",
        "observation_id": f"OBS-{number}",
        "source_origin": source_origin.value,
        "correlation_id": f"CORR-{number}",
        "occurred_at": available_at,
        "stored_at": stored_at,
        "payload": {
            "golden_observation_id": f"golden-{number}",
            "sensor_instance_id": sensor_id,
            "observed_at": observed_at.isoformat(),
            "available_at": available_at.isoformat(),
            "value": value,
            "unit": "fraction",
            "recovery_provenance": ("FUSED" if estimated else "DIRECT"),
            "trust_label": trust,
            "credibility_label": credibility,
            "quality_score": 0.95,
            "is_estimated": estimated,
            "c4_assessment_id": f"C4-{number}",
            "c1_assessment_id": f"C1-{number}",
            "c2_recovery_event_id": (f"C2-{number}" if estimated else None),
        },
    }

    return GoldenRowParser().parse(row)


def build_timeline(records, origins=None):

    return HistoricalTimelineBuilder().build(
        records,
        forecast_origin=ORIGIN,
        source_origins=([PHYSICAL] if origins is None else origins),
    )


def test_single_sensor_history():

    timeline = build_timeline([make_record()])

    assert timeline.total_points == 1
    assert timeline.eligible_points == 1

    assert len(timeline.histories) == 1

    point = timeline.histories[0].points[0]

    assert point.value == 0.65
    assert point.is_missing is False


def test_chronological_order():

    records = [
        make_record(
            number=3,
            minute_offset=-10,
        ),
        make_record(
            number=1,
            minute_offset=-30,
        ),
        make_record(
            number=2,
            minute_offset=-20,
        ),
    ]

    timeline = build_timeline(records)

    points = timeline.histories[0].points

    assert [point.observed_at for point in points] == sorted(point.observed_at for point in points)


def test_irregular_time_intervals():

    records = [
        make_record(
            number=1,
            minute_offset=-30,
        ),
        make_record(
            number=2,
            minute_offset=-25,
        ),
        make_record(
            number=3,
            minute_offset=-18,
        ),
    ]

    timeline = build_timeline(records)

    points = timeline.histories[0].points

    assert [point.delta_t_seconds for point in points] == [
        0.0,
        300.0,
        420.0,
    ]


def test_measurement_age():

    timeline = build_timeline([make_record(minute_offset=-30)])

    point = timeline.histories[0].points[0]

    assert point.age_seconds == 1800.0


def test_future_observation_excluded():

    timeline = build_timeline([make_record(minute_offset=10)])

    assert timeline.total_points == 0

    assert timeline.excluded_future_count == 1


def test_late_availability_excluded():

    record = make_record(
        minute_offset=-10,
        available_delay=20,
    )

    timeline = build_timeline([record])

    assert timeline.total_points == 0

    assert timeline.excluded_future_count == 1


def test_late_persistence_excluded():

    record = make_record(
        minute_offset=-10,
        available_delay=1,
        persistence_delay=20,
    )

    timeline = build_timeline([record])

    assert timeline.total_points == 0

    assert timeline.excluded_future_count == 1


def test_anomaly_preserved_as_missing():

    record = make_record(credibility="ANOMALY")

    timeline = build_timeline([record])

    point = timeline.histories[0].points[0]

    assert point.value is None

    assert point.is_missing is True

    assert point.credibility_label == "ANOMALY"

    assert timeline.missing_points == 1


def test_untrusted_value_excluded():

    record = make_record(trust="UNTRUSTED")

    timeline = build_timeline([record])

    point = timeline.histories[0].points[0]

    assert point.value is None

    assert point.is_missing is True


def test_valid_event_is_eligible():

    record = make_record(credibility="VALID_EVENT")

    timeline = build_timeline([record])

    point = timeline.histories[0].points[0]

    assert point.value == 0.65

    assert point.is_missing is False


def test_estimated_record_preserved():

    record = make_record(estimated=True)

    timeline = build_timeline([record])

    point = timeline.histories[0].points[0]

    assert point.is_estimated is True

    assert point.value is None

    assert point.recovery_provenance == "FUSED"

    assert point.c2_recovery_event_id == "C2-1"


def test_multiple_zones():

    records = [
        make_record(
            number=1,
            zone_id="Z01",
        ),
        make_record(
            number=2,
            zone_id="Z02",
        ),
    ]

    timeline = build_timeline(records)

    assert timeline.zones == ("Z01", "Z02")

    assert len(timeline.histories) == 2


def test_multiple_sensors():

    records = [
        make_record(
            number=1,
            sensor_id="SM-001",
        ),
        make_record(
            number=2,
            sensor_id="SM-002",
        ),
    ]

    timeline = build_timeline(records)

    assert len(timeline.histories) == 2


def test_source_origin_filter():

    record = make_record(source_origin=SourceOrigin.SYNTHETIC)

    timeline = build_timeline([record])

    assert timeline.total_points == 0

    assert timeline.excluded_source_count == 1


def test_source_origin_separation():

    records = [
        make_record(number=1),
        make_record(
            number=2,
            source_origin=SourceOrigin.SYNTHETIC,
        ),
    ]

    timeline = build_timeline(
        records,
        origins=[
            PHYSICAL,
            SourceOrigin.SYNTHETIC,
        ],
    )

    assert len(timeline.histories) == 2

    assert {history.source_origin for history in timeline.histories} == {
        PHYSICAL,
        SourceOrigin.SYNTHETIC,
    }


def test_exact_duplicate_removed():

    record = make_record()

    timeline = build_timeline([record, record])

    assert timeline.total_points == 1

    assert timeline.duplicate_count == 1


def test_conflicting_event_ids_rejected():

    records = [
        make_record(
            number=1,
            value=0.65,
        ),
        make_record(
            number=1,
            value=0.95,
        ),
    ]

    timeline = build_timeline(records)

    assert timeline.total_points == 0

    assert timeline.conflict_count == 2


def test_conflicting_sensor_timestamp():

    records = [
        make_record(
            number=1,
            value=0.65,
        ),
        make_record(
            number=2,
            value=0.95,
        ),
    ]

    timeline = build_timeline(records)

    assert timeline.total_points == 1

    assert timeline.conflict_count == 2

    point = timeline.histories[0].points[0]

    assert point.value is None

    assert point.is_missing is True


def test_equivalent_measurement_deduplication():

    records = [
        make_record(
            number=1,
            value=0.65,
        ),
        make_record(
            number=2,
            value=0.65,
        ),
    ]

    timeline = build_timeline(records)

    assert timeline.total_points == 1

    assert timeline.duplicate_count == 1


def test_latest_eligible_measurement():

    records = [
        make_record(
            number=1,
            minute_offset=-30,
            value=0.55,
        ),
        make_record(
            number=2,
            minute_offset=-20,
            credibility="ANOMALY",
        ),
    ]

    timeline = build_timeline(records)

    history = timeline.histories[0]

    assert history.latest_eligible_point.value == 0.55


def test_eligible_fraction():

    records = [
        make_record(
            number=1,
            minute_offset=-30,
        ),
        make_record(
            number=2,
            minute_offset=-20,
            credibility="ANOMALY",
        ),
    ]

    timeline = build_timeline(records)

    history = timeline.histories[0]

    assert history.eligible_fraction == 0.5


def test_history_duration():

    records = [
        make_record(
            number=1,
            minute_offset=-30,
        ),
        make_record(
            number=2,
            minute_offset=-10,
        ),
    ]

    timeline = build_timeline(records)

    assert timeline.histories[0].duration_seconds == 1200.0


def test_lookup_sensor_history():

    timeline = build_timeline([make_record()])

    history = timeline.get_sensor_history(
        "Z01",
        "SM-001",
        PHYSICAL,
    )

    assert history is not None

    assert history.total_points == 1


def test_unknown_sensor_history():

    timeline = build_timeline([make_record()])

    history = timeline.get_sensor_history(
        "Z99",
        "SM-999",
        PHYSICAL,
    )

    assert history is None


def test_empty_history():

    timeline = build_timeline([])

    assert timeline.total_points == 0

    assert timeline.eligible_points == 0

    assert timeline.histories == ()


def test_empty_source_selection():

    with pytest.raises(ValueError):
        build_timeline(
            [make_record()],
            origins=[],
        )


def test_timezone_required():

    with pytest.raises(ValueError):
        HistoricalTimelineBuilder().build(
            [make_record()],
            forecast_origin=datetime(2026, 12, 15, 10, 0),
            source_origins=[PHYSICAL],
        )


def test_assessment_provenance_preserved():

    timeline = build_timeline([make_record(number=1)])

    point = timeline.histories[0].points[0]

    assert point.c4_assessment_id == "C4-1"

    assert point.c1_assessment_id == "C1-1"

    assert point.golden_observation_id == "golden-1"
