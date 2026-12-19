"""Tests for C3 operational model metadata compatibility."""

from datetime import UTC, datetime, timedelta

import pytest

from components.c3_forecasting.live_cross_sensor_snapshot import (
    CROSS_SENSOR_SNAPSHOT_VERSION,
)
from components.c3_forecasting.live_feature_snapshot import (
    canonical_sha256,
)
from components.c3_forecasting.operational_model_compatibility import (
    ModelFeatureReference,
    OperationalModelManifest,
    evaluate_model_compatibility,
    load_operational_manifest,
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


def rehash(snapshot):
    snapshot.pop("snapshot_sha256", None)

    snapshot["snapshot_sha256"] = canonical_sha256(
        snapshot,
    )

    return snapshot


def make_snapshot():
    sensor_features = {
        "latest_value": 0.35,
        "previous_value": 0.33,
        "missing_example": None,
    }

    zone_features = {
        "test_combined_feature": 0.42,
    }

    return rehash(
        {
            "snapshot_version": CROSS_SENSOR_SNAPSHOT_VERSION,
            "source_origin": SOURCE.value,
            "forecast_origin": ORIGIN.isoformat(),
            "registry_sha256": "a" * 64,
            "readiness_policy_sha256": "b" * 64,
            "feature_config_sha256": "c" * 64,
            "cross_sensor_config_sha256": "d" * 64,
            "generated_feature_row_count": 1,
            "generated_zone_feature_row_count": 1,
            "readiness": {
                "sensors": [
                    {
                        "zone_id": "ZONE-A",
                        "sensor_instance_id": "SM-01",
                        "enabled": True,
                        "is_backup_sensor": False,
                        "basic_data_ready": True,
                    }
                ]
            },
            "feature_rows": [
                {
                    "zone_id": "ZONE-A",
                    "sensor_instance_id": "SM-01",
                    "family": "soil_moisture",
                    "canonical_unit": "fraction",
                    "calibration_version": "test-calibration",
                    "source_origin": SOURCE.value,
                    "forecast_origin": ORIGIN.isoformat(),
                    "features": sensor_features,
                    "feature_schema_sha256": canonical_sha256(sorted(sensor_features)),
                },
            ],
            "zone_feature_rows": [
                {
                    "zone_id": "ZONE-A",
                    "source_origin": SOURCE.value,
                    "forecast_origin": ORIGIN.isoformat(),
                    "features": zone_features,
                    "feature_schema_sha256": canonical_sha256(sorted(zone_features)),
                },
            ],
            "predictions_generated": False,
            "forecasting_authorized": False,
            "automatic_warning_authorized": False,
            "production_approval": False,
        }
    )


def make_manifest(snapshot=None, **overrides):
    if snapshot is None:
        snapshot = make_snapshot()

    sensor_schema = snapshot["feature_rows"][0]["feature_schema_sha256"]

    zone_schema = snapshot["zone_feature_rows"][0]["feature_schema_sha256"]

    data = {
        "model_id": "TEST-LOCAL-MODEL",
        "source_origin": SOURCE,
        "zone_id": "ZONE-A",
        "target_sensor_instance_id": "SM-01",
        "target_family": "soil_moisture",
        "target_canonical_unit": "fraction",
        "target_calibration_version": "test-calibration",
        "horizon_seconds": 1800,
        "registry_sha256": snapshot["registry_sha256"],
        "readiness_policy_sha256": snapshot["readiness_policy_sha256"],
        "feature_config_sha256": snapshot["feature_config_sha256"],
        "cross_sensor_config_sha256": snapshot["cross_sensor_config_sha256"],
        "training_dataset_sha256": "e" * 64,
        "evaluation_report_sha256": "f" * 64,
        "model_artifact_sha256": "1" * 64,
        "training_data_cutoff": ORIGIN - timedelta(days=10),
        "evaluation_completed_at": ORIGIN - timedelta(days=1),
        "feature_references": [
            ModelFeatureReference(
                scope="SENSOR",
                sensor_instance_id="SM-01",
                feature_name="latest_value",
                feature_schema_sha256=sensor_schema,
            ),
            ModelFeatureReference(
                scope="ZONE",
                feature_name="test_combined_feature",
                feature_schema_sha256=zone_schema,
            ),
        ],
    }

    data.update(overrides)

    return OperationalModelManifest.model_validate(
        data,
    )


def evaluate(snapshot=None, manifest=None, **kwargs):
    if snapshot is None:
        snapshot = make_snapshot()

    if manifest is None:
        manifest = make_manifest(snapshot)

    return evaluate_model_compatibility(
        snapshot=snapshot,
        manifest=manifest,
        **kwargs,
    )


def test_no_manifest():
    result = evaluate_model_compatibility(
        snapshot=make_snapshot(),
    )

    assert result["status"] == "NO_MODEL_MANIFEST"
    assert not result["metadata_compatible"]


def test_compatible_model():
    result = evaluate()

    assert result["status"] == "METADATA_COMPATIBLE"
    assert result["metadata_compatible"]


def test_ordered_model_inputs():
    result = evaluate()

    assert result["ordered_input_count"] == 2

    assert [row["value"] for row in result["ordered_inputs"]] == [0.35, 0.42]


def test_source_mismatch():
    manifest = make_manifest(
        source_origin=SourceOrigin.SIMULATED,
    )

    result = evaluate(manifest=manifest)

    assert "SOURCE_ORIGIN_MISMATCH" in result["issues"]


def test_external_manifest_rejected():
    with pytest.raises(ValueError):
        make_manifest(
            source_origin=SourceOrigin.EXTERNAL,
        )


def test_target_zone_mismatch():
    manifest = make_manifest(
        zone_id="ZONE-B",
    )

    result = evaluate(manifest=manifest)

    assert "TARGET_SENSOR_NOT_READY" in result["issues"]


def test_target_sensor_mismatch():
    manifest = make_manifest(
        target_sensor_instance_id="UNKNOWN",
    )

    result = evaluate(manifest=manifest)

    assert "TARGET_FEATURE_ROW_UNAVAILABLE" in (result["issues"])


def test_family_mismatch():
    manifest = make_manifest(
        target_family="tilt",
    )

    result = evaluate(manifest=manifest)

    assert "TARGET_FAMILY_MISMATCH" in result["issues"]


def test_unit_mismatch():
    manifest = make_manifest(
        target_canonical_unit="mm",
    )

    result = evaluate(manifest=manifest)

    assert "TARGET_UNIT_MISMATCH" in result["issues"]


def test_calibration_mismatch():
    manifest = make_manifest(
        target_calibration_version="different-calibration",
    )

    result = evaluate(manifest=manifest)

    assert "TARGET_CALIBRATION_MISMATCH" in (result["issues"])


@pytest.mark.parametrize(
    "field_name",
    [
        "registry_sha256",
        "readiness_policy_sha256",
        "feature_config_sha256",
        "cross_sensor_config_sha256",
    ],
)
def test_configuration_mismatch(field_name):
    manifest = make_manifest(**{field_name: "9" * 64})

    result = evaluate(manifest=manifest)

    assert f"{field_name.upper()}_MISMATCH" in (result["issues"])


def test_supported_horizon():
    result = evaluate(
        requested_horizon_seconds=1800,
    )

    assert result["metadata_compatible"]


def test_unsupported_horizon():
    result = evaluate(
        requested_horizon_seconds=86400,
    )

    assert "HORIZON_NOT_SUPPORTED" in result["issues"]

    assert result["ordered_input_count"] == 0


def test_dynamic_longer_horizon():
    manifest = make_manifest(
        horizon_seconds=2592000,
    )

    result = evaluate(
        manifest=manifest,
        requested_horizon_seconds=2592000,
    )

    assert result["metadata_compatible"]
    assert not result["evaluation_evidence_verified"]


def test_invalid_requested_horizon():
    with pytest.raises(ValueError):
        evaluate(
            requested_horizon_seconds=-1,
        )


def test_future_training_cutoff():
    manifest = make_manifest(
        training_data_cutoff=ORIGIN + timedelta(days=1),
        evaluation_completed_at=ORIGIN + timedelta(days=2),
    )

    result = evaluate(manifest=manifest)

    assert "TRAINING_DATA_AFTER_FORECAST_ORIGIN" in (result["issues"])


def test_future_evaluation():
    manifest = make_manifest(
        evaluation_completed_at=ORIGIN + timedelta(days=1),
    )

    result = evaluate(manifest=manifest)

    assert "EVALUATION_AFTER_FORECAST_ORIGIN" in (result["issues"])


def test_missing_required_feature():
    snapshot = make_snapshot()

    reference = ModelFeatureReference(
        scope="SENSOR",
        sensor_instance_id="SM-01",
        feature_name="missing_example",
        feature_schema_sha256=snapshot["feature_rows"][0]["feature_schema_sha256"],
    )

    manifest = make_manifest(
        snapshot,
        feature_references=[reference],
    )

    result = evaluate(
        snapshot=snapshot,
        manifest=manifest,
    )

    assert any(issue.startswith("MISSING_REQUIRED_INPUT") for issue in result["issues"])


def test_optional_missing_feature():
    snapshot = make_snapshot()

    reference = ModelFeatureReference(
        scope="SENSOR",
        sensor_instance_id="SM-01",
        feature_name="missing_example",
        feature_schema_sha256=snapshot["feature_rows"][0]["feature_schema_sha256"],
        allow_missing=True,
    )

    result = evaluate(
        snapshot=snapshot,
        manifest=make_manifest(
            snapshot,
            feature_references=[reference],
        ),
    )

    assert result["metadata_compatible"]
    assert result["ordered_inputs"][0]["value"] is None


def test_feature_schema_reference_mismatch():
    reference = ModelFeatureReference(
        scope="SENSOR",
        sensor_instance_id="SM-01",
        feature_name="latest_value",
        feature_schema_sha256="9" * 64,
    )

    result = evaluate(
        manifest=make_manifest(
            feature_references=[reference],
        ),
    )

    assert any(issue.startswith("INPUT_SCHEMA_MISMATCH") for issue in result["issues"])


def test_unready_target():
    snapshot = make_snapshot()

    snapshot["readiness"]["sensors"][0]["basic_data_ready"] = False

    rehash(snapshot)

    result = evaluate(
        snapshot=snapshot,
    )

    assert "TARGET_SENSOR_NOT_READY" in result["issues"]


def test_snapshot_checksum_verified():
    snapshot = make_snapshot()

    snapshot["forecast_origin"] = (ORIGIN + timedelta(days=1)).isoformat()

    with pytest.raises(ValueError):
        evaluate(snapshot=snapshot)


def test_mixed_feature_source_rejected():
    snapshot = make_snapshot()

    snapshot["feature_rows"][0]["source_origin"] = SourceOrigin.SYNTHETIC.value

    rehash(snapshot)

    with pytest.raises(ValueError):
        evaluate(snapshot=snapshot)


def test_duplicate_feature_reference_rejected():
    reference = make_manifest().feature_references[0]

    with pytest.raises(ValueError):
        make_manifest(
            feature_references=[
                reference,
                reference,
            ]
        )


def test_invalid_manifest_checksum():
    with pytest.raises(ValueError):
        make_manifest(
            model_artifact_sha256="invalid",
        )


def test_load_manifest(tmp_path):
    manifest = make_manifest()

    path = tmp_path / "model_manifest.json"

    path.write_text(
        manifest.model_dump_json(indent=4),
        encoding="utf-8",
    )

    loaded = load_operational_manifest(path)

    assert loaded == manifest


def test_no_model_execution_authorization():
    result = evaluate()

    assert result["metadata_compatible"]
    assert not result["model_artifact_loaded"]
    assert not result["model_artifact_verified"]
    assert not result["evaluation_evidence_verified"]
    assert not result["predictions_generated"]
    assert not result["forecasting_authorized"]


def test_no_production_approval():
    result = evaluate()

    assert not result["automatic_warning_authorized"]
    assert not result["production_approval"]


def test_deterministic_compatibility_report():
    first = evaluate()
    second = evaluate()

    assert first == second
