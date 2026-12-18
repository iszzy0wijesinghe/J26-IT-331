"""Tests for multivariate environmental research features."""

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from components.c3_forecasting.environmental_feature_builder import (
    EnvironmentalFeatureBuilder,
    sensor_feature_prefix,
    validate_maximum_age_intervals,
    validate_numeric_feature,
)
from components.c3_forecasting.environmental_spatial_config import (
    HH_SITE_GROUP_ID,
    build_hollin_hill_spatial_config,
)
from components.c3_forecasting.external_evidence import (
    ExternalMeasurementStatus,
)
from components.c3_forecasting.hollin_hill_config import (
    MOISTURE_COLUMNS,
)
from components.c3_forecasting.hollin_hill_environment import (
    RAINFALL_SENSOR_ID,
    RAINFALL_ZONE_ID,
    EnvironmentalSourceAssumptions,
    ingest_hollin_hill_environment,
)

START = datetime(
    2021,
    1,
    16,
    tzinfo=UTC,
)

ORIGIN = START + timedelta(days=1)


def sha256(path):

    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def environment(tmp_path):

    moisture_path = tmp_path / "moisture.csv"

    rainfall_path = tmp_path / "rainfall.csv"

    tilt_path = tmp_path / "tilt.csv"

    moisture_lines = ["datetime," + ",".join(MOISTURE_COLUMNS.values())]

    rainfall_lines = ["parameter-id,PRECIPITATION"]

    tilt_lines = ["TIMESTAMP,Baxis-25251"]

    for index in range(50):
        timestamp = START + timedelta(minutes=index * 30)

        moisture_lines.append(timestamp.isoformat(sep=" ") + ",0.25,0.26,0.27,0.28,0.29")

        rainfall_lines.append(timestamp.strftime("%Y-%m-%d %H:%M:%S") + ",0.0")

    for index in range(290):
        timestamp = START + timedelta(minutes=index * 5)

        value = 0.001 + index * 0.000001

        tilt_lines.append(timestamp.strftime("%Y-%m-%d %H:%M:%S") + f",{value}")

    moisture_path.write_text(
        "\n".join(moisture_lines) + "\n",
        encoding="utf-8",
    )

    rainfall_path.write_text(
        "\n".join(rainfall_lines) + "\n",
        encoding="utf-8",
    )

    tilt_path.write_text(
        "\n".join(tilt_lines) + "\n",
        encoding="utf-8",
    )

    assumptions = EnvironmentalSourceAssumptions(
        rainfall_kind="interval_amount",
        rainfall_unit="mm",
        tilt_unit="deg",
        rainfall_timezone="UTC",
        tilt_timezone="UTC",
        rainfall_timestamp_is_interval_end=True,
        acknowledge_provisional_metadata=True,
    )

    return ingest_hollin_hill_environment(
        moisture_path=moisture_path,
        rainfall_path=rainfall_path,
        tilt_path=tilt_path,
        assumptions=assumptions,
        expected_moisture_sha256=sha256(moisture_path),
        expected_rainfall_sha256=sha256(rainfall_path),
        expected_tilt_sha256=sha256(tilt_path),
        imported_at=START + timedelta(days=3),
    )


@pytest.fixture
def builder(environment):

    return EnvironmentalFeatureBuilder(
        registry=environment.registry,
        spatial_config=build_hollin_hill_spatial_config(),
    )


@pytest.fixture
def snapshot(environment):

    return environment.replay.snapshot(ORIGIN)


@pytest.fixture
def feature_row(builder, snapshot):

    return builder.transform(
        snapshot,
        group_id=HH_SITE_GROUP_ID,
    )


def replace_rainfall_history(
    snapshot,
    transform,
):

    histories = tuple(
        transform(history) if history.sensor_instance_id == RAINFALL_SENSOR_ID else history
        for history in snapshot.histories
    )

    return replace(
        snapshot,
        histories=histories,
    )


def test_feature_namespace_separation():

    first = sensor_feature_prefix(
        "ZONE-A",
        "SM-01",
    )

    second = sensor_feature_prefix(
        "ZONE-B",
        "SM-01",
    )

    assert first != second


def test_feature_namespace_delimiter_safety():

    first = sensor_feature_prefix(
        "A::B",
        "C",
    )

    second = sensor_feature_prefix(
        "A",
        "B::C",
    )

    assert first != second


def test_successful_multivariate_row(feature_row):

    assert feature_row["sensor_count"] == 7

    assert feature_row["family_count"] == 3

    assert feature_row["feature_count"] > 0

    assert feature_row["scope"] == "RESEARCH_SITE"


def test_group_feature_values(feature_row):

    features = feature_row["features"]

    assert features["group::sensor_count"] == 7

    assert features["family::soil_moisture::registered_count"] == 5

    assert features["family::rainfall_amount::registered_count"] == 1

    assert features["family::tilt::registered_count"] == 1


def test_all_sensors_currently_usable(feature_row):

    assert feature_row["usable_sensor_count"] == 7

    assert feature_row["usable_family_count"] == 3

    assert feature_row["features"]["group::all_sensors_usable"] == 1


def test_zero_rainfall_remains_valid(feature_row):

    prefix = sensor_feature_prefix(
        RAINFALL_ZONE_ID,
        RAINFALL_SENSOR_ID,
    )

    assert feature_row["features"][prefix + "latest_value"] == 0.0

    assert feature_row["features"][prefix + "current_usable"] == 1


def test_unverified_rainfall_accumulation_excluded(feature_row):

    assert not any(key.endswith("_reported_amount_sum") for key in feature_row["features"])

    assert feature_row["rainfall_aggregation_authorized"] is False


def test_future_observations_excluded(
    environment,
    feature_row,
):

    future_ids = {
        observation.observation_id
        for ingestion in environment.ingestions
        for observation in ingestion.observations
        if observation.observed_at > ORIGIN
    }

    result_ids = set(feature_row["input_event_ids"])

    assert future_ids

    assert not future_ids & result_ids


def test_missing_sensor_preserved(
    builder,
    snapshot,
):

    reduced = replace(
        snapshot,
        histories=tuple(
            history
            for history in snapshot.histories
            if history.sensor_instance_id != RAINFALL_SENSOR_ID
        ),
    )

    result = builder.transform(
        reduced,
        group_id=HH_SITE_GROUP_ID,
    )

    prefix = sensor_feature_prefix(
        RAINFALL_ZONE_ID,
        RAINFALL_SENSOR_ID,
    )

    assert result["sensor_count"] == 7

    assert result["missing_sensor_count"] == 1

    assert result["features"][prefix + "latest_value"] is None

    assert result["features"][prefix + "current_usable"] == 0


def test_stale_sensor_masked(
    builder,
    snapshot,
):

    reduced = replace_rainfall_history(
        snapshot,
        lambda history: replace(
            history,
            points=history.points[:3],
        ),
    )

    result = builder.transform(
        reduced,
        group_id=HH_SITE_GROUP_ID,
    )

    prefix = sensor_feature_prefix(
        RAINFALL_ZONE_ID,
        RAINFALL_SENSOR_ID,
    )

    assert result["stale_sensor_count"] == 1

    assert result["features"][prefix + "latest_value"] is None

    assert result["features"][prefix + "current_stale"] == 1


def test_latest_degraded_evidence(
    builder,
    snapshot,
):

    def degrade_latest(history):

        latest_point = history.points[-1]

        missing_observation = replace(
            latest_point.observation,
            normalized_value=None,
            status=ExternalMeasurementStatus.MISSING,
        )

        modified_point = replace(
            latest_point,
            observation=missing_observation,
        )

        return replace(
            history,
            points=(
                *history.points[:-1],
                modified_point,
            ),
        )

    reduced = replace_rainfall_history(
        snapshot,
        degrade_latest,
    )

    result = builder.transform(
        reduced,
        group_id=HH_SITE_GROUP_ID,
    )

    prefix = sensor_feature_prefix(
        RAINFALL_ZONE_ID,
        RAINFALL_SENSOR_ID,
    )

    assert result["degraded_sensor_count"] == 1

    assert result["features"][prefix + "latest_value"] is None


def test_local_group_does_not_include_unassigned_context(
    builder,
    snapshot,
):

    result = builder.transform(
        snapshot,
        group_id="HH-ZONE-01",
    )

    assert result["sensor_count"] == 1

    assert result["family_count"] == 1

    assert result["target_zone_id"] == "HH-LOCATION-01"

    assert not any(RAINFALL_SENSOR_ID in key for key in result["features"])


def test_schema_remains_stable(
    builder,
    snapshot,
    feature_row,
):

    empty_snapshot = replace(
        snapshot,
        histories=(),
    )

    result = builder.transform(
        empty_snapshot,
        group_id=HH_SITE_GROUP_ID,
    )

    assert result["feature_schema"] == (feature_row["feature_schema"])

    assert result["feature_count"] == (feature_row["feature_count"])

    assert result["usable_sensor_count"] == 0

    assert result["missing_sensor_count"] == 7


def test_unknown_group(builder, snapshot):

    with pytest.raises(
        ValueError,
        match="Unknown environmental group",
    ):
        builder.transform(
            snapshot,
            group_id="UNKNOWN",
        )


def test_duplicate_history_rejected(
    builder,
    snapshot,
):

    duplicated = replace(
        snapshot,
        histories=(
            *snapshot.histories,
            snapshot.histories[0],
        ),
    )

    with pytest.raises(
        ValueError,
        match="Duplicate histories",
    ):
        builder.transform(
            duplicated,
            group_id=HH_SITE_GROUP_ID,
        )


def test_future_availability_rejected(
    builder,
    snapshot,
):

    def modify_latest(history):

        latest = replace(
            history.points[-1],
            assumed_available_at=(ORIGIN + timedelta(hours=1)),
        )

        return replace(
            history,
            points=(
                *history.points[:-1],
                latest,
            ),
        )

    modified = replace_rainfall_history(
        snapshot,
        modify_latest,
    )

    with pytest.raises(
        ValueError,
        match="Future evidence",
    ):
        builder.transform(
            modified,
            group_id=HH_SITE_GROUP_ID,
        )


@pytest.mark.parametrize(
    "value",
    [
        True,
        float("inf"),
        float("nan"),
        "1",
    ],
)
def test_invalid_numeric_feature(value):

    with pytest.raises(ValueError):
        validate_numeric_feature(value)


@pytest.mark.parametrize(
    "value",
    [
        0,
        -1,
        True,
        float("inf"),
        float("nan"),
    ],
)
def test_invalid_maximum_age_intervals(value):

    with pytest.raises(ValueError):
        validate_maximum_age_intervals(value)


def test_input_evidence_identity_preserved(feature_row):

    all_ids = set()

    for sensor in feature_row["sensor_details"]:
        all_ids.update(sensor["input_event_ids"])

    assert all_ids == set(feature_row["input_event_ids"])

    assert len(all_ids) == feature_row["input_event_count"]


def test_feature_row_json_serializable(feature_row):

    encoded = json.dumps(
        feature_row,
        allow_nan=False,
    )

    decoded = json.loads(encoded)

    assert decoded["sensor_count"] == 7


def test_no_training_or_production_approval(feature_row):

    assert feature_row["future_target_used"] is False

    assert feature_row["model_training_authorized"] is False

    assert feature_row["zone_risk_prediction_authorized"] is False

    assert feature_row["production_approval"] is False
