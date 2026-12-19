"""Unit tests for live C3 feature snapshots."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from components.c3_forecasting.feature_config import (
    load_feature_config,
)
from components.c3_forecasting.feature_engineering import (
    FeatureRow,
)
from components.c3_forecasting.golden_reader import (
    GoldenDBReader,
    GoldenReadResult,
)
from components.c3_forecasting.live_data_readiness import (
    LiveReadinessConfig,
)
from components.c3_forecasting.live_feature_snapshot import (
    build_live_feature_snapshot,
    canonical_sha256,
    read_live_feature_snapshot,
    serialize_feature_row,
    validate_feature_values,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
    SensorRegistryConfig,
    load_sensor_registry,
)
from components.c3_forecasting.timeline_builder import (
    HistoricalPoint,
    HistoricalTimeline,
    SensorHistory,
)
from shared.enums.domain import SourceOrigin

ORIGIN = datetime(
    2026,
    12,
    19,
    10,
    0,
    tzinfo=UTC,
)

SOURCE = SourceOrigin.PHYSICAL_DEMO


def make_registry(
    *,
    include_primary=True,
    include_backup=False,
):
    data = load_sensor_registry().model_dump()

    sensors = []

    if include_primary:
        sensors.append(
            {
                "zone_id": "ZONE-A",
                "sensor_instance_id": "SM-01",
                "device_id": "DEVICE-SM-01",
                "family": "soil_moisture",
                "input_unit": "fraction",
                "calibration_version": "test-1",
                "interval_seconds": 600,
                "enabled": True,
            }
        )

    if include_backup:
        sensors.append(
            {
                "zone_id": "ZONE-A",
                "sensor_instance_id": "SM-BACKUP",
                "device_id": "DEVICE-SM-BACKUP",
                "family": "soil_moisture",
                "input_unit": "fraction",
                "calibration_version": "test-1",
                "interval_seconds": 600,
                "backup_for_sensor_id": "SM-01",
                "enabled": True,
            }
        )

    data["sensors"] = sensors

    return SensorRegistry(SensorRegistryConfig.model_validate(data))


def make_point(
    *,
    minutes_ago,
    value=0.35,
    sensor_id="SM-01",
    source_origin=SOURCE,
):
    observed_at = ORIGIN - timedelta(
        minutes=minutes_ago,
    )

    return HistoricalPoint(
        event_id=f"EVENT-{sensor_id}-{minutes_ago}",
        golden_observation_id=(f"GOLD-{sensor_id}-{minutes_ago}"),
        zone_id="ZONE-A",
        sensor_instance_id=sensor_id,
        device_id=f"DEVICE-{sensor_id}",
        observed_at=observed_at,
        available_at=observed_at,
        stored_at=observed_at,
        value=value,
        unit="fraction",
        delta_t_seconds=600,
        age_seconds=minutes_ago * 60,
        is_missing=False,
        is_estimated=False,
        quality_score=1.0,
        trust_label="TRUSTED",
        credibility_label="CLEAN",
        recovery_provenance="PRIMARY",
        source_origin=source_origin,
        c4_assessment_id="C4-TEST",
        c1_assessment_id="C1-TEST",
        c2_recovery_event_id=None,
    )


def make_history(
    *points,
    sensor_id="SM-01",
    source_origin=SOURCE,
):
    return SensorHistory(
        zone_id="ZONE-A",
        sensor_instance_id=sensor_id,
        source_origin=source_origin,
        points=tuple(points),
    )


def ready_history(
    *,
    sensor_id="SM-01",
    source_origin=SOURCE,
):
    return make_history(
        *[
            make_point(
                minutes_ago=age,
                value=value,
                sensor_id=sensor_id,
                source_origin=source_origin,
            )
            for age, value in (
                (45, 0.30),
                (25, 0.33),
                (5, 0.35),
            )
        ],
        sensor_id=sensor_id,
        source_origin=source_origin,
    )


def make_timeline(*histories):
    return HistoricalTimeline(
        forecast_origin=ORIGIN,
        builder_version="test-1",
        histories=tuple(histories),
        excluded_future_count=0,
        excluded_source_count=0,
        duplicate_count=0,
        conflict_count=0,
    )


def snapshot(timeline, registry=None, **kwargs):
    if registry is None:
        registry = make_registry()

    return build_live_feature_snapshot(
        timeline=timeline,
        registry=registry,
        source_origin=SOURCE,
        **kwargs,
    )


def make_feature_row(registry):
    return FeatureRow(
        zone_id="ZONE-A",
        sensor_instance_id="SM-01",
        family="soil_moisture",
        canonical_unit="fraction",
        source_origin=SOURCE,
        forecast_origin=ORIGIN,
        feature_version="test-feature-1",
        registry_version=registry.version,
        calibration_version="test-1",
        features={
            "latest_value": 0.35,
            "missing_example": None,
        },
        input_event_ids=("EVENT-01",),
    )


def serialize(row, registry):
    return serialize_feature_row(
        row=row,
        registry=registry,
        forecast_origin=ORIGIN,
        source_origin=SOURCE,
        allowed_event_ids={"EVENT-01"},
    )


def test_deterministic_checksum():
    first = canonical_sha256(
        {
            "b": 2,
            "a": 1,
        }
    )

    second = canonical_sha256(
        {
            "a": 1,
            "b": 2,
        }
    )

    assert first == second


def test_checksum_changes():
    assert canonical_sha256({"value": 1}) != (canonical_sha256({"value": 2}))


def test_empty_registry():
    result = snapshot(
        make_timeline(),
        make_registry(include_primary=False),
    )

    assert result["status"] == "NO_READY_PRIMARY_SENSORS"
    assert result["generated_feature_row_count"] == 0


def test_empty_sensor_history():
    result = snapshot(
        make_timeline(),
    )

    assert result["generated_feature_row_count"] == 0
    assert result["readiness"]["status"] == ("WAITING_FOR_EVIDENCE")


def test_feature_generation():
    result = snapshot(
        make_timeline(ready_history()),
    )

    assert result["generated_feature_row_count"] == 1
    assert result["selected_sensor_count"] == 1

    row = result["feature_rows"][0]

    assert row["sensor_instance_id"] == "SM-01"
    assert row["features"]["latest_value"] == pytest.approx(
        0.35,
    )


def test_feature_metadata():
    result = snapshot(
        make_timeline(ready_history()),
    )

    row = result["feature_rows"][0]

    assert row["zone_id"] == "ZONE-A"
    assert row["family"] == "soil_moisture"
    assert row["canonical_unit"] == "fraction"
    assert row["calibration_version"] == "test-1"


def test_feature_provenance():
    result = snapshot(
        make_timeline(ready_history()),
    )

    row = result["feature_rows"][0]

    assert row["input_event_count"] > 0

    assert set(row["input_event_ids"]).issubset(
        {
            "EVENT-SM-01-45",
            "EVENT-SM-01-25",
            "EVENT-SM-01-5",
        }
    )


def test_missing_features_preserved():
    registry = make_registry()

    result = serialize(
        make_feature_row(registry),
        registry,
    )

    assert result["feature_count"] == 2
    assert result["missing_feature_count"] == 1
    assert result["available_feature_count"] == 1
    assert result["features"]["missing_example"] is None


def test_feature_schema_checksum():
    registry = make_registry()

    result = serialize(
        make_feature_row(registry),
        registry,
    )

    assert result["feature_schema_sha256"] == (canonical_sha256(result["feature_names"]))


def test_invalid_feature_values():
    with pytest.raises(ValueError):
        validate_feature_values(
            {
                "latest_value": "invalid",
            }
        )


@pytest.mark.parametrize(
    "value",
    [
        float("nan"),
        float("inf"),
        float("-inf"),
    ],
)
def test_nonfinite_feature_values(value):
    with pytest.raises(ValueError):
        validate_feature_values(
            {
                "latest_value": value,
            }
        )


def test_boolean_feature_rejected():
    with pytest.raises(ValueError):
        validate_feature_values(
            {
                "latest_value": True,
            }
        )


def test_invalid_provenance_rejected():
    registry = make_registry()

    row = replace(
        make_feature_row(registry),
        input_event_ids=("UNKNOWN-EVENT",),
    )

    with pytest.raises(ValueError):
        serialize(row, registry)


def test_calibration_mismatch():
    registry = make_registry()

    row = replace(
        make_feature_row(registry),
        calibration_version="wrong-version",
    )

    with pytest.raises(ValueError):
        serialize(row, registry)


def test_registry_version_mismatch():
    registry = make_registry()

    row = replace(
        make_feature_row(registry),
        registry_version="wrong-version",
    )

    with pytest.raises(ValueError):
        serialize(row, registry)


def test_feature_source_mismatch():
    registry = make_registry()

    row = replace(
        make_feature_row(registry),
        source_origin=SourceOrigin.SIMULATED,
    )

    with pytest.raises(ValueError):
        serialize(row, registry)


def test_stale_sensor_not_transformed():
    history = make_history(
        make_point(minutes_ago=100),
        make_point(minutes_ago=80),
        make_point(minutes_ago=60),
    )

    result = snapshot(
        make_timeline(history),
    )

    assert result["generated_feature_row_count"] == 0


def test_backup_sensor_not_transformed():
    registry = make_registry(
        include_backup=True,
    )

    result = snapshot(
        make_timeline(
            ready_history(),
            ready_history(sensor_id="SM-BACKUP"),
        ),
        registry,
    )

    assert result["generated_feature_row_count"] == 1
    assert result["feature_rows"][0]["sensor_instance_id"] == "SM-01"


def test_future_observation_excluded():
    history = ready_history()

    history = replace(
        history,
        points=history.points
        + (
            make_point(
                minutes_ago=-5,
                value=0.99,
            ),
        ),
    )

    result = snapshot(
        make_timeline(history),
    )

    row = result["feature_rows"][0]

    assert row["features"]["latest_value"] == pytest.approx(
        0.35,
    )

    assert "EVENT-SM-01--5" not in row["input_event_ids"]


def test_future_availability_excluded():
    history = ready_history()

    future = replace(
        make_point(
            minutes_ago=1,
            value=0.99,
        ),
        available_at=ORIGIN + timedelta(minutes=1),
    )

    history = replace(
        history,
        points=history.points + (future,),
    )

    result = snapshot(
        make_timeline(history),
    )

    assert result["feature_rows"][0]["features"]["latest_value"] == pytest.approx(0.35)


def test_future_persistence_excluded():
    history = ready_history()

    future = replace(
        make_point(
            minutes_ago=1,
            value=0.99,
        ),
        stored_at=ORIGIN + timedelta(minutes=1),
    )

    history = replace(
        history,
        points=history.points + (future,),
    )

    result = snapshot(
        make_timeline(history),
    )

    assert result["feature_rows"][0]["features"]["latest_value"] == pytest.approx(0.35)


def test_simulated_data_excluded_from_physical_snapshot():
    result = snapshot(
        make_timeline(
            ready_history(),
            ready_history(
                source_origin=SourceOrigin.SIMULATED,
            ),
        ),
    )

    assert result["generated_feature_row_count"] == 1
    assert result["feature_rows"][0]["source_origin"] == ("PHYSICAL_DEMO")


def test_external_source_rejected():
    with pytest.raises(ValueError):
        build_live_feature_snapshot(
            timeline=make_timeline(),
            registry=make_registry(),
            source_origin=SourceOrigin.EXTERNAL,
        )


def test_insufficient_feature_lookback():
    with pytest.raises(ValueError):
        snapshot(
            make_timeline(),
            readiness_config=LiveReadinessConfig(
                lookback_seconds=3600,
            ),
            feature_config=load_feature_config(),
        )


def test_reader_queried_once():
    reader = Mock(spec=GoldenDBReader)

    reader.read.return_value = GoldenReadResult(
        records=[],
        rejected_records=[],
    )

    result = read_live_feature_snapshot(
        reader=reader,
        registry=make_registry(),
        forecast_origin=ORIGIN,
        source_origin=SOURCE,
    )

    assert result["generated_feature_row_count"] == 0

    reader.read.assert_called_once_with(
        as_of=ORIGIN,
        source_origins=[SOURCE],
        start_time=ORIGIN - timedelta(days=7),
        end_time=ORIGIN,
    )


def test_snapshot_integrity():
    result = snapshot(
        make_timeline(ready_history()),
    )

    expected = result["snapshot_sha256"]

    payload = {key: value for key, value in result.items() if key != "snapshot_sha256"}

    assert canonical_sha256(payload) == expected


def test_deterministic_snapshot():
    timeline = make_timeline(ready_history())
    registry = make_registry()

    first = snapshot(timeline, registry)
    second = snapshot(timeline, registry)

    assert first == second


def test_no_prediction_authorization():
    result = snapshot(
        make_timeline(ready_history()),
    )

    assert not result["predictions_generated"]
    assert not result["forecasting_authorized"]
    assert not result["model_compatibility_validated"]


def test_no_production_approval():
    result = snapshot(
        make_timeline(ready_history()),
    )

    assert not result["production_approval"]
    assert not result["automatic_warning_authorized"]
