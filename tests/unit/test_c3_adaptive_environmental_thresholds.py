"""Unit tests for the C3 adaptive reference threshold engine."""

from datetime import UTC, datetime, timedelta

import pytest

from components.c3_forecasting.adaptive_environmental_thresholds import (
    AdaptiveThresholdConfig,
    build_threshold_report,
    calculate_quantile,
    classify_reference_value,
)

AS_OF = datetime(
    2022,
    1,
    20,
    12,
    0,
    tzinfo=UTC,
)


def make_config(**kwargs):
    """Create a small reference policy for unit testing."""

    defaults = {
        "lookback_days": 10,
        "minimum_observations": 4,
        "minimum_observed_days": 2,
        "minimum_distinct_values": 3,
        "maximum_latest_age_days": 3,
    }

    defaults.update(kwargs)

    return AdaptiveThresholdConfig(**defaults)


def make_record(
    index,
    value,
    *,
    observed_at=None,
    source="HH-RESEARCH",
    zone="ZONE-A",
    sensor="SM-01",
    family="soil_moisture",
    unit="fraction",
):
    """Create an independently identified reference observation."""

    if observed_at is None:
        observed_at = AS_OF - timedelta(days=5 - index)

    return {
        "source_id": source,
        "zone_id": zone,
        "sensor_instance_id": sensor,
        "family": family,
        "canonical_unit": unit,
        "observation_id": f"observation-{index}",
        "partition": "TRAIN",
        "data_purpose": "RESEARCH",
        "observed_at": observed_at.isoformat(),
        "available_at": observed_at.isoformat(),
        "value": value,
        "eligible_reference": True,
        "is_estimated": False,
    }


def make_records():
    """Create a valid reference history."""

    return [
        make_record(1, 0.10),
        make_record(2, 0.20),
        make_record(3, 0.30),
        make_record(4, 0.40),
    ]


def build(records, **kwargs):
    """Create a reference report."""

    return build_threshold_report(
        records,
        as_of=kwargs.get(
            "as_of",
            AS_OF,
        ),
        config=kwargs.get(
            "config",
            make_config(),
        ),
        reference_start_exclusive=kwargs.get("reference_start_exclusive"),
    )


def classify(
    value,
    profile,
    **kwargs,
):
    """Classify a test value using an existing profile."""

    return classify_reference_value(
        value,
        profile=profile,
        canonical_unit=kwargs.get(
            "canonical_unit",
            "fraction",
        ),
        forecast_origin=kwargs.get(
            "forecast_origin",
            AS_OF,
        ),
    )


def test_default_threshold_configuration():
    config = AdaptiveThresholdConfig()

    assert config.lookback_days == 90

    assert config.minimum_observations == 100

    assert config.upper_tail_quantile == 0.95


def test_invalid_lookback():
    with pytest.raises(
        ValueError,
        match="positive integer",
    ):
        make_config(lookback_days=0)


def test_invalid_quantile_order():
    with pytest.raises(
        ValueError,
        match="strictly ordered",
    ):
        make_config(lower_tail_quantile=0.80)


def test_invalid_reference_age():
    with pytest.raises(
        ValueError,
        match="exceeds reference window",
    ):
        make_config(maximum_latest_age_days=20)


def test_quantile_calculation():
    result = calculate_quantile(
        [1.0, 2.0, 3.0, 4.0, 5.0],
        0.50,
    )

    assert result == 3.0


def test_interpolated_quantile():
    result = calculate_quantile(
        [10.0, 20.0],
        0.25,
    )

    assert result == pytest.approx(12.5)


def test_unsorted_quantile_values():
    result = calculate_quantile(
        [5.0, 1.0, 3.0],
        0.50,
    )

    assert result == 3.0


def test_empty_quantile_rejected():
    with pytest.raises(
        ValueError,
        match="empty quantile",
    ):
        calculate_quantile(
            [],
            0.50,
        )


def test_successful_reference_profile():
    report = build(make_records())

    assert report["available_profiles"] == 1

    profile = report["sensors"][0]

    assert profile["reference_observations"] == 4

    assert profile["threshold_status"] == ("RESEARCH_REFERENCE_AVAILABLE")

    assert profile["reference_median"] == pytest.approx(0.25)

    assert profile["thresholds"]["lower_tail"] == pytest.approx(0.115)

    assert profile["thresholds"]["upper_tail"] == pytest.approx(0.385)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0.05, "LOWER_TAIL"),
        (0.15, "BELOW_TYPICAL"),
        (0.25, "TYPICAL"),
        (0.35, "ABOVE_TYPICAL"),
        (0.45, "UPPER_TAIL"),
    ],
)
def test_environmental_classification(
    value,
    expected,
):
    profile = build(make_records())["sensors"][0]

    result = classify(
        value,
        profile,
    )

    assert result["classification"] == expected

    assert result["landslide_risk_inferred"] is False


def test_zero_measurement_preserved():
    records = make_records()

    records[0]["value"] = 0.0

    profile = build(records)["sensors"][0]

    assert profile["reference_minimum"] == 0.0

    assert profile["reference_observations"] == 4


def test_future_observation_excluded():
    records = make_records()

    records.append(
        make_record(
            10,
            0.90,
            observed_at=(AS_OF + timedelta(hours=1)),
        )
    )

    profile = build(records)["sensors"][0]

    assert profile["future_excluded"] == 1

    assert profile["reference_observations"] == 4


def test_late_availability_excluded():
    records = make_records()

    record = make_record(
        5,
        0.80,
    )

    record["available_at"] = (AS_OF + timedelta(hours=1)).isoformat()

    records.append(record)

    profile = build(records)["sensors"][0]

    assert profile["future_excluded"] == 1

    assert profile["reference_maximum"] == 0.40


def test_old_observation_excluded():
    records = make_records()

    records.append(
        make_record(
            10,
            0.95,
            observed_at=(AS_OF - timedelta(days=20)),
        )
    )

    profile = build(records)["sensors"][0]

    assert profile["outside_window"] == 1

    assert profile["reference_maximum"] == 0.40


def test_missing_measurement_excluded():
    records = make_records()

    record = make_record(
        5,
        None,
    )

    records.append(record)

    profile = build(records)["sensors"][0]

    assert profile["missing_excluded"] == 1


def test_estimated_measurement_excluded():
    records = make_records()

    record = make_record(
        5,
        0.90,
    )

    record["is_estimated"] = True

    records.append(record)

    profile = build(records)["sensors"][0]

    assert profile["estimated_excluded"] == 1

    assert profile["reference_maximum"] == 0.40


def test_ineligible_measurement_excluded():
    records = make_records()

    record = make_record(
        5,
        0.90,
    )

    record["eligible_reference"] = False

    records.append(record)

    profile = build(records)["sensors"][0]

    assert profile["ineligible_excluded"] == 1


def test_exact_duplicate_removed():
    records = make_records()

    records.append(dict(records[0]))

    profile = build(records)["sensors"][0]

    assert profile["duplicates_excluded"] == 1

    assert profile["reference_observations"] == 4


def test_same_timestamp_not_double_weighted():
    records = make_records()

    duplicate = dict(records[0])

    duplicate["observation_id"] = "different-identifier"

    records.append(duplicate)

    profile = build(records)["sensors"][0]

    assert profile["reference_observations"] == 4

    assert profile["duplicates_excluded"] == 1


def test_conflicting_observation_identifier():
    records = make_records()

    conflicting = dict(records[0])

    conflicting["value"] = 0.90

    records.append(conflicting)

    with pytest.raises(
        ValueError,
        match="Conflicting observation identifier",
    ):
        build(records)


def test_conflicting_timestamp_rejected():
    records = make_records()

    conflicting = dict(records[0])

    conflicting["observation_id"] = "another-observation"

    conflicting["value"] = 0.90

    records.append(conflicting)

    with pytest.raises(
        ValueError,
        match="Conflicting observations",
    ):
        build(records)


def test_insufficient_observations():
    profile = build(
        [
            make_record(1, 0.20),
            make_record(2, 0.30),
        ]
    )["sensors"][0]

    assert profile["threshold_status"] == ("INSUFFICIENT_OBSERVATIONS")

    assert profile["thresholds"] is None


def test_insufficient_observed_days():
    records = [
        make_record(
            index,
            index / 10,
            observed_at=(AS_OF - timedelta(minutes=index)),
        )
        for index in range(1, 5)
    ]

    profile = build(records)["sensors"][0]

    assert profile["threshold_status"] == ("INSUFFICIENT_OBSERVED_DAYS")


def test_constant_sensor_history():
    records = [make_record(index, 0.30) for index in range(1, 5)]

    profile = build(records)["sensors"][0]

    assert profile["threshold_status"] == ("INSUFFICIENT_VALUE_VARIATION")

    assert profile["thresholds"] is None


def test_tied_thresholds_reported():
    records = [
        make_record(index, value)
        for index, value in enumerate(
            [0.0, 0.0, 0.0, 0.0, 0.1, 0.2],
            start=1,
        )
    ]

    profile = build(
        records,
        as_of=(AS_OF + timedelta(days=2)),
    )["sensors"][0]

    assert profile["tied_thresholds"] is True


def test_stale_reference():
    records = [
        make_record(
            index,
            index / 10,
            observed_at=(AS_OF - timedelta(days=4 + index)),
        )
        for index in range(1, 5)
    ]

    profile = build(records)["sensors"][0]

    assert profile["threshold_status"] == ("STALE_REFERENCE")

    assert profile["thresholds"] is None


def test_empty_reference_history():
    report = build([])

    assert report["total_sensor_profiles"] == 0


def test_no_eligible_reference_observations():
    records = make_records()

    for record in records:
        record["eligible_reference"] = False

    profile = build(records)["sensors"][0]

    assert profile["threshold_status"] == ("NO_REFERENCE_DATA")

    assert profile["thresholds"] is None


def test_sources_separated():
    records = make_records()

    other = [
        {
            **record,
            "source_id": "OTHER-RESEARCH",
        }
        for record in make_records()
    ]

    report = build(records + other)

    assert report["total_sensor_profiles"] == 2


def test_zones_separated():
    records = make_records()

    other = [
        {
            **record,
            "zone_id": "ZONE-B",
        }
        for record in make_records()
    ]

    report = build(records + other)

    assert report["total_sensor_profiles"] == 2


def test_conflicting_units_rejected():
    records = make_records()

    records[1]["canonical_unit"] = "percent"

    with pytest.raises(
        ValueError,
        match="Conflicting sensor identity",
    ):
        build(records)


@pytest.mark.parametrize(
    "partition",
    [
        "VALIDATION",
        "TEST",
    ],
)
def test_non_reference_partition_rejected(
    partition,
):
    record = make_record(
        1,
        0.30,
    )

    record["partition"] = partition

    with pytest.raises(
        ValueError,
        match="Only TRAIN or separate REFERENCE",
    ):
        build([record])


def test_new_reference_requires_boundary():
    record = make_record(
        1,
        0.30,
    )

    record["partition"] = "REFERENCE"

    with pytest.raises(
        ValueError,
        match="boundary is required",
    ):
        build([record])


def test_reference_overlap_rejected():
    record = make_record(
        1,
        0.30,
    )

    record["partition"] = "REFERENCE"

    with pytest.raises(
        ValueError,
        match="overlaps excluded history",
    ):
        build(
            [record],
            reference_start_exclusive=(AS_OF - timedelta(days=2)),
        )


def test_separate_reference_accepted():
    records = make_records()

    for record in records:
        record["partition"] = "REFERENCE"

    report = build(
        records,
        reference_start_exclusive=(AS_OF - timedelta(days=8)),
    )

    assert report["available_profiles"] == 1


def test_dynamic_reference_adaptation():
    old_records = make_records()

    first_report = build(
        old_records,
        config=make_config(lookback_days=4),
    )

    future_as_of = AS_OF + timedelta(days=10)

    new_records = [
        make_record(
            index + 10,
            value,
            observed_at=(future_as_of - timedelta(days=5 - index)),
        )
        for index, value in enumerate(
            [0.50, 0.60, 0.70, 0.80],
            start=1,
        )
    ]

    second_report = build(
        old_records + new_records,
        config=make_config(lookback_days=4),
        as_of=future_as_of,
    )

    first = first_report["sensors"][0]

    second = second_report["sensors"][0]

    assert second["reference_median"] > (first["reference_median"])

    assert second["thresholds"]["upper_tail"] > (first["thresholds"]["upper_tail"])

    assert second["outside_window"] == 4


def test_future_reference_not_used():
    profile = build(make_records())["sensors"][0]

    with pytest.raises(
        ValueError,
        match="unavailable at forecast origin",
    ):
        classify(
            0.30,
            profile,
            forecast_origin=(AS_OF - timedelta(hours=1)),
        )


def test_classification_unit_mismatch():
    profile = build(make_records())["sensors"][0]

    with pytest.raises(
        ValueError,
        match="unit mismatch",
    ):
        classify(
            30.0,
            profile,
            canonical_unit="percent",
        )


def test_unavailable_reference_classification():
    profile = build([make_record(1, 0.20)])["sensors"][0]

    result = classify(
        0.30,
        profile,
    )

    assert result["classification"] == ("REFERENCE_UNAVAILABLE")

    assert result["reference_available"] is False


def test_invalid_soil_moisture_rejected():
    with pytest.raises(
        ValueError,
        match="outside physical range",
    ):
        build([make_record(1, 1.20)])


def test_negative_rainfall_rejected():
    record = make_record(
        1,
        -1.0,
        family="rainfall_amount",
        unit="mm",
    )

    with pytest.raises(
        ValueError,
        match="Rainfall amount cannot be negative",
    ):
        build([record])


def test_negative_tilt_is_preserved():
    records = [
        make_record(
            index,
            -index / 10,
            family="tilt",
            unit="deg",
            sensor="TILT-01",
        )
        for index in range(1, 5)
    ]

    profile = build(records)["sensors"][0]

    assert profile["reference_minimum"] == pytest.approx(-0.40)


def test_no_automatic_hazard_claim():
    report = build(make_records())

    assert report["hazard_threshold_validated"] is False

    assert report["automatic_warning_authorized"] is False

    assert report["production_approval"] is False

    profile = report["sensors"][0]

    classification = classify(
        0.95,
        profile,
    )

    assert classification["classification"] == "UPPER_TAIL"

    assert classification["landslide_risk_inferred"] is False

    assert classification["automatic_warning_authorized"] is False
