
"""Tests for GeoNex C3 cross-sensor features."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from components.c3_forecasting.cross_sensor_config import (
    CrossSensorConfig,
    load_cross_sensor_config,
)
from components.c3_forecasting.cross_sensor_features import (
    CrossSensorFeatureEngineer,
    finite_number,
)
from components.c3_forecasting.feature_engineering import (
    FeatureRow,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
    SensorRegistryConfig,
    load_sensor_registry,
)
from shared.enums import SourceOrigin


ORIGIN = datetime(
    2026, 12, 15, 10, 0,
    tzinfo=UTC,
)

SOURCE = SourceOrigin.PHYSICAL_DEMO


def make_sensor(
    sensor_id,
    family,
    unit,
    *,
    zone_id="Z01",
    backup_for=None,
):

    return {
        "zone_id": zone_id,
        "sensor_instance_id": sensor_id,
        "device_id": "DEVICE-001",
        "family": family,
        "input_unit": unit,
        "calibration_version": "test-v1",
        "backup_for_sensor_id": backup_for,
    }


def make_registry():

    data = load_sensor_registry().model_dump()

    data["sensors"] = [
        make_sensor(
            "SM-001",
            "soil_moisture",
            "fraction",
        ),

        make_sensor(
            "SM-002",
            "soil_moisture",
            "fraction",
        ),

        make_sensor(
            "RAIN-001",
            "rainfall_intensity",
            "mm/h",
        ),

        make_sensor(
            "TILT-001",
            "tilt",
            "deg",
        ),

        make_sensor(
            "SM-BACKUP",
            "soil_moisture",
            "fraction",
            backup_for="SM-001",
        ),

        make_sensor(
            "SM-001",
            "soil_moisture",
            "fraction",
            zone_id="Z02",
        ),
    ]

    return SensorRegistry(
        SensorRegistryConfig.model_validate(
            data
        )
    )


def make_row(
    sensor_id="SM-001",
    family="soil_moisture",
    value=0.65,
    unit="fraction",
    *,
    age=60.0,
    zone="Z01",
    origin=SOURCE,
    missing=0,
    forecast_origin=ORIGIN,
):

    return FeatureRow(
        zone_id=zone,

        sensor_instance_id=sensor_id,

        family=family,

        canonical_unit=unit,

        source_origin=origin,

        forecast_origin=forecast_origin,

        feature_version="1.0.0",

        registry_version="1.0.0",

        calibration_version="test-v1",

        features={
            "latest_value": value,

            "latest_value_age_seconds": age,

            "latest_evidence_missing": missing,
        },

        input_event_ids=(
            f"G:{zone}:{sensor_id}",
        ),
    )


def transform(rows, config=None):

    engineer = CrossSensorFeatureEngineer(
        registry=make_registry(),
        config=config,
    )

    return engineer.transform(rows)


def sample_rows():

    return [
        make_row(),

        make_row(
            sensor_id="SM-002",
            value=0.75,
        ),

        make_row(
            sensor_id="RAIN-001",
            family="rainfall_intensity",
            unit="mm/h",
            value=25.0,
        ),
    ]


def test_default_configuration():

    config = load_cross_sensor_config()

    assert config.cross_sensor_version == "1.0.0"

    assert len(config.family_pairs) == 8


def test_duplicate_family_pair():

    data = (
        load_cross_sensor_config()
        .model_dump()
    )

    data["family_pairs"] = [
        ["tilt", "soil_moisture"],
        ["soil_moisture", "tilt"],
    ]

    with pytest.raises(ValidationError):

        CrossSensorConfig.model_validate(data)


def test_self_pair_rejected():

    data = (
        load_cross_sensor_config()
        .model_dump()
    )

    data["family_pairs"] = [
        ["tilt", "tilt"],
    ]

    with pytest.raises(ValidationError):

        CrossSensorConfig.model_validate(data)


def test_zone_row_generated():

    result = transform(sample_rows())

    assert result.total_rows == 1

    assert result.total_issues == 0


def test_family_mean():

    result = transform(sample_rows())

    assert result.rows[0].features[
        "soil_moisture__mean"
    ] == pytest.approx(0.70)


def test_family_minimum():

    result = transform(sample_rows())

    assert result.rows[0].features[
        "soil_moisture__min"
    ] == pytest.approx(0.65)


def test_family_maximum():

    result = transform(sample_rows())

    assert result.rows[0].features[
        "soil_moisture__max"
    ] == pytest.approx(0.75)


def test_family_standard_deviation():

    result = transform(sample_rows())

    assert result.rows[0].features[
        "soil_moisture__std"
    ] == pytest.approx(0.05)


def test_sensor_coverage():

    result = transform(sample_rows())

    features = result.rows[0].features

    assert features[
        "zone__registered_sensor_count"
    ] == 4

    assert features[
        "zone__eligible_sensor_count"
    ] == 3

    assert features[
        "zone__eligible_sensor_fraction"
    ] == pytest.approx(0.75)


def test_missing_family_is_not_zero():

    result = transform(sample_rows())

    features = result.rows[0].features

    assert features["tilt__mean"] is None

    assert features["tilt__available"] == 0


def test_valid_pair():

    result = transform(sample_rows())

    features = result.rows[0].features

    prefix = (
        "rainfall_intensity__x__soil_moisture"
    )

    assert features[
        f"{prefix}__available"
    ] == 1

    assert features[
        f"{prefix}__interaction"
    ] == pytest.approx(17.5)


def test_stale_measurement_excluded():

    result = transform(
        [
            make_row(
                age=7200,
            )
        ]
    )

    features = result.rows[0].features

    assert features[
        "soil_moisture__mean"
    ] is None

    assert features[
        "soil_moisture__eligible_count"
    ] == 0


def test_zero_measurement_is_valid():

    result = transform(
        [
            make_row(
                value=0.0,
            )
        ]
    )

    assert result.rows[0].features[
        "soil_moisture__mean"
    ] == 0.0


def test_latest_degraded_evidence_excluded():

    result = transform(
        [
            make_row(
                value=0.65,
                missing=1,
            )
        ]
    )

    assert result.rows[0].features[
        "soil_moisture__mean"
    ] is None


def test_pair_time_alignment():

    rows = [
        make_row(age=1200),

        make_row(
            sensor_id="RAIN-001",
            family="rainfall_intensity",
            unit="mm/h",
            value=25.0,
            age=60,
        ),
    ]

    result = transform(rows)

    prefix = (
        "rainfall_intensity__x__soil_moisture"
    )

    features = result.rows[0].features

    assert features[
        f"{prefix}__available"
    ] == 0

    assert features[
        f"{prefix}__interaction"
    ] is None


def test_source_origin_separation():

    rows = [
        make_row(),

        make_row(
            origin=SourceOrigin.SYNTHETIC,
            value=0.95,
        ),
    ]

    result = transform(rows)

    assert result.total_rows == 2


def test_zone_separation():

    rows = [
        make_row(),

        make_row(
            zone="Z02",
            value=0.85,
        ),
    ]

    result = transform(rows)

    assert result.total_rows == 2

    values = {
        row.zone_id:
            row.features["soil_moisture__mean"]
        for row in result.rows
    }

    assert values["Z01"] == pytest.approx(0.65)

    assert values["Z02"] == pytest.approx(0.85)


def test_forecast_origin_separation():

    rows = [
        make_row(),

        make_row(
            forecast_origin=(
                ORIGIN
                + timedelta(hours=1)
            )
        ),
    ]

    result = transform(rows)

    assert result.total_rows == 2


def test_backup_excluded_by_default():

    rows = [
        make_row(),

        make_row(
            sensor_id="SM-BACKUP",
            value=0.99,
        ),
    ]

    result = transform(rows)

    assert result.rows[0].features[
        "soil_moisture__mean"
    ] == pytest.approx(0.65)


def test_backup_can_be_enabled():

    data = (
        load_cross_sensor_config()
        .model_dump()
    )

    data["include_backup_sensors"] = True

    config = CrossSensorConfig.model_validate(
        data
    )

    rows = [
        make_row(),

        make_row(
            sensor_id="SM-BACKUP",
            value=0.85,
        ),
    ]

    result = transform(
        rows,
        config=config,
    )

    assert result.rows[0].features[
        "soil_moisture__mean"
    ] == pytest.approx(0.75)


def test_unknown_sensor_reported():

    result = transform(
        [
            make_row(
                sensor_id="UNKNOWN",
            )
        ]
    )

    assert result.total_issues == 1

    assert result.rows[0].features[
        "zone__eligible_sensor_count"
    ] == 0


def test_wrong_unit_rejected():

    result = transform(
        [
            make_row(
                unit="%",
            )
        ]
    )

    assert result.total_issues == 1


def test_family_mismatch_rejected():

    result = transform(
        [
            make_row(
                family="tilt",
            )
        ]
    )

    assert result.total_issues == 1


def test_duplicate_sensor_rows_rejected():

    row = make_row()

    result = transform(
        [row, row]
    )

    assert result.total_issues == 1

    assert result.rows[0].features[
        "soil_moisture__mean"
    ] is None


def test_mixed_feature_versions_rejected():

    rows = [
        make_row(),

        replace(
            make_row(
                sensor_id="SM-002",
            ),
            feature_version="2.0.0",
        ),
    ]

    with pytest.raises(ValueError):

        transform(rows)


def test_registry_version_mismatch():

    row = replace(
        make_row(),
        registry_version="2.0.0",
    )

    with pytest.raises(ValueError):

        transform([row])


def test_calibration_mismatch():

    row = replace(
        make_row(),
        calibration_version="other-version",
    )

    result = transform([row])

    assert result.total_issues == 1


def test_minimum_sensor_requirement():

    data = (
        load_cross_sensor_config()
        .model_dump()
    )

    data[
        "minimum_eligible_sensors_per_family"
    ] = 2

    config = CrossSensorConfig.model_validate(
        data
    )

    result = transform(
        [make_row()],
        config=config,
    )

    assert result.rows[0].features[
        "soil_moisture__mean"
    ] is None


def test_disable_pair_features():

    data = (
        load_cross_sensor_config()
        .model_dump()
    )

    data["include_pair_features"] = False

    config = CrossSensorConfig.model_validate(
        data
    )

    result = transform(
        sample_rows(),
        config=config,
    )

    assert not any(
        "__x__" in key
        for key in result.rows[0].features
    )


def test_provenance_preserved():

    result = transform(sample_rows())

    row = result.rows[0]

    assert len(row.input_event_ids) == 3

    assert row.sensor_instance_ids == (
        "RAIN-001",
        "SM-001",
        "SM-002",
    )


def test_empty_input():

    result = transform([])

    assert result.total_rows == 0

    assert result.total_issues == 0


def test_negative_age_rejected():

    result = transform(
        [
            make_row(age=-1),
        ]
    )

    assert result.total_issues == 1


def test_out_of_range_value():

    result = transform(
        [
            make_row(value=1.5),
        ]
    )

    assert result.total_issues == 1


@pytest.mark.parametrize(
    "value",
    [
        None,
        float("nan"),
        float("inf"),
        float("-inf"),
        True,
    ],
)
def test_invalid_numeric_feature(value):

    assert finite_number(value) is None
