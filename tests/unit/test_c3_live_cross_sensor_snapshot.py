"""Tests for C3 live cross-sensor snapshot generation."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from components.c3_forecasting.cross_sensor_config import (
    load_cross_sensor_config,
)
from components.c3_forecasting.live_cross_sensor_snapshot import (
    build_live_cross_sensor_snapshot,
    main,
    reconstruct_feature_rows,
)
from components.c3_forecasting.live_feature_snapshot import (
    build_live_feature_snapshot,
    canonical_sha256,
)
from components.c3_forecasting.live_snapshot_service import (
    load_verified_snapshot,
    verify_snapshot_integrity,
    write_snapshot,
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
    include_sensors=True,
):
    data = load_sensor_registry().model_dump()

    sensors = []

    if include_sensors:
        for sensor_id, family, unit in (
            ("SM-01", "soil_moisture", "fraction"),
            ("RAIN-01", "rainfall_amount", "mm"),
        ):
            sensors.append(
                {
                    "zone_id": "ZONE-A",
                    "sensor_instance_id": sensor_id,
                    "device_id": f"DEVICE-{sensor_id}",
                    "family": family,
                    "input_unit": unit,
                    "calibration_version": "test-1",
                    "interval_seconds": 600,
                    "enabled": True,
                }
            )

    data["sensors"] = sensors

    return SensorRegistry(SensorRegistryConfig.model_validate(data))


def make_history(
    sensor_id,
    unit,
    values,
):
    points = []

    for age, value in zip(
        (45, 25, 5),
        values,
        strict=True,
    ):
        observed_at = ORIGIN - timedelta(
            minutes=age,
        )

        points.append(
            HistoricalPoint(
                event_id=f"EVENT-{sensor_id}-{age}",
                golden_observation_id=(f"GOLD-{sensor_id}-{age}"),
                zone_id="ZONE-A",
                sensor_instance_id=sensor_id,
                device_id=f"DEVICE-{sensor_id}",
                observed_at=observed_at,
                available_at=observed_at,
                stored_at=observed_at,
                value=value,
                unit=unit,
                delta_t_seconds=600,
                age_seconds=age * 60,
                is_missing=False,
                is_estimated=False,
                quality_score=1.0,
                trust_label="TRUSTED",
                credibility_label="CLEAN",
                recovery_provenance="PRIMARY",
                source_origin=SOURCE,
                c4_assessment_id="C4-TEST",
                c1_assessment_id="C1-TEST",
                c2_recovery_event_id=None,
            )
        )

    return SensorHistory(
        zone_id="ZONE-A",
        sensor_instance_id=sensor_id,
        source_origin=SOURCE,
        points=tuple(points),
    )


def make_parent_snapshot(
    registry,
    include_history=True,
):
    histories = ()

    if include_history:
        histories = (
            make_history(
                "SM-01",
                "fraction",
                [0.30, 0.33, 0.35],
            ),
            make_history(
                "RAIN-01",
                "mm",
                [0.0, 1.0, 2.0],
            ),
        )

    timeline = HistoricalTimeline(
        forecast_origin=ORIGIN,
        builder_version="test-1",
        histories=histories,
        excluded_future_count=0,
        excluded_source_count=0,
        duplicate_count=0,
        conflict_count=0,
    )

    return build_live_feature_snapshot(
        timeline=timeline,
        registry=registry,
        source_origin=SOURCE,
    )


def rehash(snapshot):
    snapshot.pop("snapshot_sha256", None)

    snapshot["snapshot_sha256"] = canonical_sha256(
        snapshot,
    )

    return snapshot


def test_empty_snapshot():
    registry = make_registry(
        include_sensors=False,
    )

    parent = make_parent_snapshot(
        registry,
        include_history=False,
    )

    result = build_live_cross_sensor_snapshot(
        snapshot=parent,
        registry=registry,
    )

    assert result["cross_sensor_status"] == ("NO_SENSOR_FEATURE_ROWS")

    assert result["generated_zone_feature_row_count"] == 0
    assert not result["cross_sensor_features_generated"]


def test_feature_rows_reconstructed():
    registry = make_registry()

    parent = make_parent_snapshot(registry)

    rows = reconstruct_feature_rows(
        snapshot=parent,
        registry=registry,
    )

    assert len(rows) == 2

    assert {row.family for row in rows} == {
        "soil_moisture",
        "rainfall_amount",
    }


def test_cross_sensor_features_generated():
    registry = make_registry()

    result = build_live_cross_sensor_snapshot(
        snapshot=make_parent_snapshot(registry),
        registry=registry,
    )

    assert result["cross_sensor_input_row_count"] == 2

    assert result["generated_zone_feature_row_count"] == 1

    assert result["cross_sensor_features_generated"]


def test_zone_identity_preserved():
    registry = make_registry()

    result = build_live_cross_sensor_snapshot(
        snapshot=make_parent_snapshot(registry),
        registry=registry,
    )

    row = result["zone_feature_rows"][0]

    assert row["zone_id"] == "ZONE-A"
    assert row["source_origin"] == SOURCE.value
    assert row["forecast_origin"] == ORIGIN.isoformat()


def test_parent_checksum_preserved():
    registry = make_registry()

    parent = make_parent_snapshot(registry)

    result = build_live_cross_sensor_snapshot(
        snapshot=parent,
        registry=registry,
    )

    assert result["parent_snapshot_sha256"] == (parent["snapshot_sha256"])


def test_sensor_features_preserved():
    registry = make_registry()

    parent = make_parent_snapshot(registry)

    result = build_live_cross_sensor_snapshot(
        snapshot=parent,
        registry=registry,
    )

    assert result["feature_rows"] == parent["feature_rows"]


def test_parent_not_modified():
    registry = make_registry()

    parent = make_parent_snapshot(registry)

    original = deepcopy(parent)

    build_live_cross_sensor_snapshot(
        snapshot=parent,
        registry=registry,
    )

    assert parent == original


def test_invalid_parent_checksum():
    registry = make_registry()

    parent = make_parent_snapshot(registry)

    parent["status"] = "MODIFIED"

    with pytest.raises(ValueError):
        build_live_cross_sensor_snapshot(
            snapshot=parent,
            registry=registry,
        )


def test_registry_checksum_mismatch():
    registry = make_registry()

    parent = make_parent_snapshot(registry)

    other_registry = make_registry(
        include_sensors=False,
    )

    with pytest.raises(
        ValueError,
        match="registry checksum",
    ):
        build_live_cross_sensor_snapshot(
            snapshot=parent,
            registry=other_registry,
        )


def test_modified_feature_schema_rejected():
    registry = make_registry()

    parent = make_parent_snapshot(registry)

    parent["feature_rows"][0]["feature_schema_sha256"] = "modified"

    rehash(parent)

    with pytest.raises(ValueError):
        reconstruct_feature_rows(
            snapshot=parent,
            registry=registry,
        )


def test_mixed_source_rejected():
    registry = make_registry()

    parent = make_parent_snapshot(registry)

    parent["feature_rows"][0]["source_origin"] = SourceOrigin.SIMULATED.value

    rehash(parent)

    with pytest.raises(ValueError):
        reconstruct_feature_rows(
            snapshot=parent,
            registry=registry,
        )


def test_duplicate_sensor_row_rejected():
    registry = make_registry()

    parent = make_parent_snapshot(registry)

    parent["feature_rows"].append(deepcopy(parent["feature_rows"][0]))

    parent["generated_feature_row_count"] += 1

    rehash(parent)

    with pytest.raises(
        ValueError,
        match="Duplicate",
    ):
        reconstruct_feature_rows(
            snapshot=parent,
            registry=registry,
        )


def test_unready_sensor_rejected():
    registry = make_registry()

    parent = make_parent_snapshot(registry)

    parent["readiness"]["sensors"][0]["basic_data_ready"] = False

    rehash(parent)

    with pytest.raises(ValueError):
        reconstruct_feature_rows(
            snapshot=parent,
            registry=registry,
        )


def test_backup_configuration_rejected():
    registry = make_registry()

    parent = make_parent_snapshot(registry)

    config = load_cross_sensor_config().model_copy(
        update={
            "include_backup_sensors": True,
        }
    )

    with pytest.raises(ValueError):
        build_live_cross_sensor_snapshot(
            snapshot=parent,
            registry=registry,
            config=config,
        )


def test_zone_schema_checksum():
    registry = make_registry()

    result = build_live_cross_sensor_snapshot(
        snapshot=make_parent_snapshot(registry),
        registry=registry,
    )

    row = result["zone_feature_rows"][0]

    assert row["feature_schema_sha256"] == (canonical_sha256(row["feature_names"]))


def test_zone_input_provenance():
    registry = make_registry()

    parent = make_parent_snapshot(registry)

    result = build_live_cross_sensor_snapshot(
        snapshot=parent,
        registry=registry,
    )

    parent_event_ids = {
        event_id for row in parent["feature_rows"] for event_id in row["input_event_ids"]
    }

    zone_row = result["zone_feature_rows"][0]

    assert set(zone_row["input_event_ids"]).issubset(parent_event_ids)


def test_output_snapshot_integrity():
    registry = make_registry()

    result = build_live_cross_sensor_snapshot(
        snapshot=make_parent_snapshot(registry),
        registry=registry,
    )

    verify_snapshot_integrity(result)


def test_deterministic_output():
    registry = make_registry()

    parent = make_parent_snapshot(registry)

    first = build_live_cross_sensor_snapshot(
        snapshot=parent,
        registry=registry,
    )

    second = build_live_cross_sensor_snapshot(
        snapshot=parent,
        registry=registry,
    )

    assert first == second


def test_no_prediction_authorization():
    registry = make_registry()

    result = build_live_cross_sensor_snapshot(
        snapshot=make_parent_snapshot(registry),
        registry=registry,
    )

    assert not result["predictions_generated"]
    assert not result["forecasting_authorized"]
    assert not result["model_compatibility_validated"]


def test_no_production_approval():
    registry = make_registry()

    result = build_live_cross_sensor_snapshot(
        snapshot=make_parent_snapshot(registry),
        registry=registry,
    )

    assert not result["production_approval"]
    assert not result["automatic_warning_authorized"]


def test_cli_execution(
    tmp_path,
    monkeypatch,
):
    registry = make_registry(
        include_sensors=False,
    )

    parent = make_parent_snapshot(
        registry,
        include_history=False,
    )

    input_path = tmp_path / "parent.json"

    output_path = tmp_path / "cross_sensor.json"

    write_snapshot(
        parent,
        input_path,
    )

    monkeypatch.setattr(
        "components.c3_forecasting.live_cross_sensor_snapshot.SensorRegistry",
        lambda: registry,
    )

    exit_code = main(
        [
            "--snapshot",
            str(input_path),
            "--output",
            str(output_path),
        ]
    )

    assert exit_code == 0

    result = load_verified_snapshot(
        output_path,
    )

    assert result["cross_sensor_status"] == ("NO_SENSOR_FEATURE_ROWS")
