"""Tests for GeoNex environmental timeline coverage."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from components.c3_forecasting.environmental_coverage import (
    CoveragePoint,
    CoverageSeries,
    audit_environmental_coverage,
    audit_native_sensor,
    build_coverage_index,
    generate_grid,
    longest_eligible_run,
    normalize_sensor_interval,
    select_series,
)

BASE_TIME = datetime(
    2021,
    1,
    16,
    tzinfo=UTC,
)


def at(minutes: int) -> datetime:

    return BASE_TIME + timedelta(minutes=minutes)


def make_series(
    sensor_id,
    records,
    *,
    interval=1800,
    family="soil_moisture",
):

    return CoverageSeries(
        zone_id=f"ZONE-{sensor_id}",
        sensor_instance_id=sensor_id,
        family=family,
        unit="fraction",
        interval_seconds=interval,
        points=tuple(
            CoveragePoint(
                observed_at=at(minutes),
                eligible=eligible,
            )
            for minutes, eligible in records
        ),
    )


@pytest.fixture
def environmental_series():

    moisture = make_series(
        "SM-01",
        [
            (0, True),
            (30, False),
            (60, True),
            (90, True),
        ],
    )

    rainfall = make_series(
        "RAIN-01",
        [
            (0, True),
            (30, True),
            (90, True),
        ],
        family="rainfall_amount",
    )

    tilt = make_series(
        "TILT-01",
        [(minute, True) for minute in range(0, 91, 5)],
        interval=300,
        family="tilt",
    )

    return (
        moisture,
        rainfall,
        tilt,
    )


def test_exact_grid_generation():

    result = generate_grid(
        start=at(0),
        end=at(60),
        interval_seconds=1800,
    )

    assert result == (
        at(0),
        at(30),
        at(60),
    )


def test_grid_alignment():

    result = generate_grid(
        start=at(5),
        end=at(65),
        interval_seconds=1800,
    )

    assert result == (
        at(30),
        at(60),
    )


def test_single_inclusive_boundary():

    result = generate_grid(
        start=at(30),
        end=at(30),
        interval_seconds=1800,
    )

    assert result == (at(30),)


def test_timezone_conversion():

    other_timezone = timezone(timedelta(hours=5, minutes=30))

    result = generate_grid(
        start=at(0).astimezone(other_timezone),
        end=at(30).astimezone(other_timezone),
        interval_seconds=1800,
    )

    assert result == (
        at(0),
        at(30),
    )

    assert result[0].tzinfo == UTC


def test_empty_grid_window():

    result = generate_grid(
        start=at(5),
        end=at(10),
        interval_seconds=1800,
    )

    assert result == ()


@pytest.mark.parametrize(
    "interval",
    [
        0,
        -1,
        True,
        1.5,
    ],
)
def test_invalid_interval(interval):

    with pytest.raises(
        ValueError,
        match="positive integer",
    ):
        generate_grid(
            start=at(0),
            end=at(60),
            interval_seconds=interval,
        )


def test_maximum_slot_budget():

    with pytest.raises(
        ValueError,
        match="maximum slot budget",
    ):
        generate_grid(
            start=at(0),
            end=at(60),
            interval_seconds=1800,
            maximum_slots=2,
        )


def test_naive_timestamp_rejected():

    with pytest.raises(
        ValueError,
        match="timezone-aware",
    ):
        CoveragePoint(
            observed_at=datetime(2021, 1, 16),
            eligible=True,
        )


def test_invalid_window():

    with pytest.raises(
        ValueError,
        match="Invalid coverage window",
    ):
        generate_grid(
            start=at(60),
            end=at(0),
            interval_seconds=1800,
        )


def test_absent_reporting_slot():

    series = make_series(
        "SM-01",
        [
            (0, True),
            (60, True),
        ],
    )

    report = audit_native_sensor(series)

    assert report["expected_slots"] == 3

    assert report["observed_slots"] == 2

    assert report["eligible_slots"] == 2

    assert report["absent_slots"] == 1

    assert report["unavailable_slots"] == 0


def test_present_but_unavailable_record():

    series = make_series(
        "SM-01",
        [
            (0, True),
            (30, False),
            (60, True),
        ],
    )

    report = audit_native_sensor(series)

    assert report["expected_slots"] == 3

    assert report["observed_slots"] == 3

    assert report["eligible_slots"] == 2

    assert report["absent_slots"] == 0

    assert report["unavailable_slots"] == 1


def test_duplicate_timestamp_quarantined():

    series = make_series(
        "SM-01",
        [
            (0, True),
            (30, True),
            (30, True),
            (60, True),
        ],
    )

    index = build_coverage_index(series)

    assert at(30) in index.observed

    assert at(30) not in index.eligible

    report = audit_native_sensor(series)

    assert report["duplicate_slots"] == 1

    assert report["eligible_slots"] == 2


def test_off_grid_observation():

    series = make_series(
        "SM-01",
        [
            (0, True),
            (5, True),
            (60, True),
        ],
    )

    report = audit_native_sensor(series)

    assert report["off_grid_timestamp_count"] == 1

    assert report["off_grid_record_count"] == 1

    assert report["absent_slots"] == 1


def test_longest_consecutive_run():

    eligible = frozenset(
        [
            at(0),
            at(30),
            at(90),
        ]
    )

    report = longest_eligible_run(
        (
            at(0),
            at(30),
            at(60),
            at(90),
        ),
        eligible,
        1800,
    )

    assert report["slot_count"] == 2

    assert report["elapsed_seconds"] == 1800

    assert report["first_slot"] == at(0).isoformat()

    assert report["last_slot"] == at(30).isoformat()


def test_no_eligible_run():

    report = longest_eligible_run(
        (at(0), at(30)),
        frozenset(),
        1800,
    )

    assert report["slot_count"] == 0

    assert report["first_slot"] is None

    assert report["last_slot"] is None


def test_discontinuous_grid_breaks_run():

    report = longest_eligible_run(
        (
            at(0),
            at(60),
        ),
        frozenset(
            [
                at(0),
                at(60),
            ]
        ),
        1800,
    )

    assert report["slot_count"] == 1


def test_combined_coverage(environmental_series):

    report = audit_environmental_coverage(environmental_series)

    assert report["selected_sensor_count"] == 3

    assert report["selected_family_count"] == 3

    assert report["expected_common_slots"] == 4

    assert report["all_sensors_eligible_slots"] == 2

    assert report["partial_sensors_eligible_slots"] == 2

    assert report["no_sensors_eligible_slots"] == 0

    assert report["joint_eligible_coverage"] == 0.5


def test_different_native_intervals(environmental_series):

    report = audit_environmental_coverage(environmental_series)

    native = {item["sensor_instance_id"]: item for item in report["native_sensor_coverage"]}

    assert native["TILT-01"]["expected_slots"] == 19

    assert native["SM-01"]["expected_slots"] == 4

    assert native["RAIN-01"]["expected_slots"] == 4

    common = {item["sensor_instance_id"]: item for item in report["common_sensor_coverage"]}

    assert common["TILT-01"]["expected_slots"] == 4

    assert common["TILT-01"]["eligible_slots"] == 4


def test_selected_sensor_coverage(environmental_series):

    report = audit_environmental_coverage(
        environmental_series,
        sensor_ids=("RAIN-01", "TILT-01"),
    )

    assert report["selected_sensor_count"] == 2

    assert report["joint_eligible_coverage"] == 0.75


def test_unknown_sensor(environmental_series):

    with pytest.raises(
        ValueError,
        match="Unknown sensor",
    ):
        select_series(
            environmental_series,
            ("UNKNOWN",),
        )


def test_duplicate_requested_sensor(environmental_series):

    with pytest.raises(
        ValueError,
        match="Duplicate requested sensor",
    ):
        select_series(
            environmental_series,
            ("SM-01", "SM-01"),
        )


def test_duplicate_sensor_series(environmental_series):

    with pytest.raises(
        ValueError,
        match="Duplicate environmental sensor series",
    ):
        select_series(
            (
                environmental_series[0],
                environmental_series[0],
            )
        )


def test_no_common_overlap():

    first = make_series(
        "SM-01",
        [
            (0, True),
            (30, True),
        ],
    )

    second = make_series(
        "RAIN-01",
        [
            (60, True),
            (90, True),
        ],
    )

    with pytest.raises(
        ValueError,
        match="No shared timestamp span",
    ):
        audit_environmental_coverage((first, second))


def test_incompatible_common_interval(environmental_series):

    with pytest.raises(
        ValueError,
        match="multiple",
    ):
        audit_environmental_coverage(
            environmental_series,
            common_interval_seconds=300,
        )


def test_custom_analysis_window(environmental_series):

    report = audit_environmental_coverage(
        environmental_series,
        start=at(30),
        end=at(60),
    )

    assert report["expected_common_slots"] == 2

    assert report["all_sensors_eligible_slots"] == 0


def test_window_outside_shared_span(environmental_series):

    with pytest.raises(
        ValueError,
        match="outside shared span",
    ):
        audit_environmental_coverage(
            environmental_series,
            start=at(-30),
        )


def test_no_training_or_production_approval(environmental_series):

    report = audit_environmental_coverage(environmental_series)

    assert report["interpolation_performed"] is False

    assert report["missing_values_replaced"] is False

    assert report["spatial_mapping_verified"] is False

    assert report["model_training_authorized"] is False

    assert report["production_approval"] is False


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (1800, 1800),
        (1800.0, 1800),
        (300.0, 300),
    ],
)
def test_normalize_sensor_interval(value, expected):

    result = normalize_sensor_interval(value)

    assert result == expected

    assert type(result) is int


@pytest.mark.parametrize(
    "value",
    [
        0,
        -1,
        1.5,
        True,
        None,
        "1800",
        float("inf"),
        float("nan"),
    ],
)
def test_invalid_registry_sensor_interval(value):

    with pytest.raises(ValueError):
        normalize_sensor_interval(value)
