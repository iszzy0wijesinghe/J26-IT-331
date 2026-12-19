"""Tests for the C3 operational model registry."""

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
)
from components.c3_forecasting.operational_model_registry import (
    build_operational_registry_report,
    discover_manifests,
    file_sha256,
    inspect_candidate_file,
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


def make_snapshot():
    features = {
        "latest_value": 0.35,
    }

    snapshot = {
        "snapshot_version": CROSS_SENSOR_SNAPSHOT_VERSION,
        "source_origin": SOURCE.value,
        "forecast_origin": ORIGIN.isoformat(),
        "registry_sha256": "a" * 64,
        "readiness_policy_sha256": "b" * 64,
        "feature_config_sha256": "c" * 64,
        "cross_sensor_config_sha256": "d" * 64,
        "generated_feature_row_count": 1,
        "generated_zone_feature_row_count": 0,
        "feature_rows": [
            {
                "zone_id": "ZONE-A",
                "sensor_instance_id": "SM-01",
                "family": "soil_moisture",
                "canonical_unit": "fraction",
                "calibration_version": "test-calibration",
                "source_origin": SOURCE.value,
                "forecast_origin": ORIGIN.isoformat(),
                "features": features,
                "feature_schema_sha256": canonical_sha256(
                    sorted(features),
                ),
            },
        ],
        "zone_feature_rows": [],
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
        "predictions_generated": False,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    snapshot["snapshot_sha256"] = canonical_sha256(
        snapshot,
    )

    return snapshot


def create_candidate(
    root,
    *,
    model_id="MODEL-001",
    horizon_seconds=1800,
    source_origin=SOURCE,
    directory_name=None,
):
    directory = root / (directory_name or model_id)

    directory.mkdir(
        parents=True,
        exist_ok=True,
    )

    artifact = directory / "model.joblib"

    evaluation = directory / "evaluation_report.json"

    # These are checksum test fixtures only.
    # They are not executable model artifacts.
    artifact.write_bytes(b"TEST-ARTIFACT-CHECKSUM-FIXTURE")

    evaluation.write_text(
        '{"fixture": true}',
        encoding="utf-8",
    )

    snapshot = make_snapshot()

    manifest = OperationalModelManifest(
        model_id=model_id,
        source_origin=source_origin,
        zone_id="ZONE-A",
        target_sensor_instance_id="SM-01",
        target_family="soil_moisture",
        target_canonical_unit="fraction",
        target_calibration_version="test-calibration",
        horizon_seconds=horizon_seconds,
        registry_sha256=snapshot["registry_sha256"],
        readiness_policy_sha256=snapshot["readiness_policy_sha256"],
        feature_config_sha256=snapshot["feature_config_sha256"],
        cross_sensor_config_sha256=snapshot["cross_sensor_config_sha256"],
        training_dataset_sha256="e" * 64,
        evaluation_report_sha256=file_sha256(evaluation),
        model_artifact_sha256=file_sha256(artifact),
        training_data_cutoff=ORIGIN - timedelta(days=10),
        evaluation_completed_at=ORIGIN - timedelta(days=1),
        feature_references=[
            ModelFeatureReference(
                scope="SENSOR",
                sensor_instance_id="SM-01",
                feature_name="latest_value",
                feature_schema_sha256=snapshot["feature_rows"][0]["feature_schema_sha256"],
            ),
        ],
    )

    manifest_path = directory / "manifest.json"

    manifest_path.write_text(
        manifest.model_dump_json(indent=4),
        encoding="utf-8",
    )

    return directory


def report(root, **kwargs):
    return build_operational_registry_report(
        snapshot=make_snapshot(),
        registry_directory=root,
        **kwargs,
    )


def test_missing_registry(tmp_path):
    result = report(
        tmp_path / "missing",
    )

    assert result["status"] == "REGISTRY_NOT_FOUND"


def test_empty_registry(tmp_path):
    result = report(tmp_path)

    assert result["status"] == "NO_MODEL_CANDIDATES"
    assert result["candidate_count"] == 0


def test_manifest_discovery(tmp_path):
    create_candidate(tmp_path)

    discovered, rejected = discover_manifests(
        tmp_path,
    )

    assert len(discovered) == 1
    assert rejected == []


def test_missing_manifest(tmp_path):
    (tmp_path / "MODEL-001").mkdir()

    result = report(tmp_path)

    assert result["rejected_manifest_count"] == 1

    assert result["rejected_manifests"][0]["reason"] == ("MANIFEST_MISSING")


def test_invalid_manifest(tmp_path):
    directory = tmp_path / "MODEL-001"

    directory.mkdir()

    (directory / "manifest.json").write_text(
        "{invalid-json",
        encoding="utf-8",
    )

    result = report(tmp_path)

    assert result["status"] == "NO_VALID_MODEL_MANIFESTS"

    assert result["rejected_manifests"][0]["reason"] == ("INVALID_MANIFEST")


def test_directory_id_mismatch(tmp_path):
    create_candidate(
        tmp_path,
        model_id="MODEL-001",
        directory_name="OTHER-DIRECTORY",
    )

    result = report(tmp_path)

    assert result["candidate_count"] == 0

    assert result["rejected_manifests"][0]["reason"] == ("MODEL_DIRECTORY_ID_MISMATCH")


def test_compatible_candidate(tmp_path):
    create_candidate(tmp_path)

    result = report(tmp_path)

    assert result["metadata_compatible_candidate_count"] == 1

    assert result["status"] == ("CANDIDATES_AWAITING_EVALUATION_VERIFICATION")


def test_artifact_checksum_verified(tmp_path):
    create_candidate(tmp_path)

    result = report(tmp_path)

    candidate = result["candidates"][0]

    assert candidate["model_artifact"]["checksum_verified"]

    assert not candidate["model_artifact_loaded"]


def test_evaluation_file_checksum_verified(tmp_path):
    create_candidate(tmp_path)

    result = report(tmp_path)

    candidate = result["candidates"][0]

    assert candidate["evaluation_file"]["checksum_verified"]

    assert not candidate["evaluation_evidence_verified"]


def test_missing_model_file(tmp_path):
    directory = create_candidate(tmp_path)

    (directory / "model.joblib").unlink()

    result = report(tmp_path)

    assert result["candidates"][0]["model_artifact"]["status"] == "FILE_MISSING"

    assert result["awaiting_evaluation_verification_count"] == 0


def test_modified_model_file(tmp_path):
    directory = create_candidate(tmp_path)

    (directory / "model.joblib").write_bytes(b"MODIFIED-ARTIFACT")

    result = report(tmp_path)

    assert result["candidates"][0]["model_artifact"]["status"] == "CHECKSUM_MISMATCH"


def test_modified_evaluation_file(tmp_path):
    directory = create_candidate(tmp_path)

    (directory / "evaluation_report.json").write_text(
        '{"modified": true}',
        encoding="utf-8",
    )

    result = report(tmp_path)

    assert result["candidates"][0]["evaluation_file"]["status"] == "CHECKSUM_MISMATCH"


def test_source_separation(tmp_path):
    create_candidate(
        tmp_path,
        source_origin=SourceOrigin.SIMULATED,
    )

    result = report(tmp_path)

    assert result["metadata_compatible_candidate_count"] == 0

    assert result["target_horizons"] == []


def test_dynamic_horizon_discovery(tmp_path):
    for index, horizon in enumerate(
        (1800, 3600, 21600, 86400),
    ):
        create_candidate(
            tmp_path,
            model_id=f"MODEL-{index}",
            horizon_seconds=horizon,
        )

    result = report(tmp_path)

    assert result["candidate_count"] == 4

    group = result["target_horizons"][0]

    assert group["declared_horizons_seconds"] == [
        1800,
        3600,
        21600,
        86400,
    ]


def test_requested_horizon_filter(tmp_path):
    create_candidate(
        tmp_path,
        model_id="MODEL-30MIN",
        horizon_seconds=1800,
    )

    create_candidate(
        tmp_path,
        model_id="MODEL-1H",
        horizon_seconds=3600,
    )

    result = report(
        tmp_path,
        requested_horizon_seconds=3600,
    )

    assert result["metadata_compatible_candidate_count"] == 1

    group = result["target_horizons"][0]

    assert group["metadata_compatible_horizons_seconds"] == [3600]


def test_unsupported_requested_horizon(tmp_path):
    create_candidate(
        tmp_path,
        horizon_seconds=1800,
    )

    result = report(
        tmp_path,
        requested_horizon_seconds=86400,
    )

    assert result["metadata_compatible_candidate_count"] == 0


def test_outside_registry_file_rejected(tmp_path):
    root = tmp_path / "registry"

    root.mkdir()

    outside_file = tmp_path / "outside.joblib"

    outside_file.write_bytes(b"OUTSIDE")

    result = inspect_candidate_file(
        path=outside_file,
        root=root,
        expected_sha256=file_sha256(outside_file),
    )

    assert result["status"] == "PATH_OUTSIDE_REGISTRY"


def test_registry_file_is_invalid_directory(tmp_path):
    path = tmp_path / "file.txt"

    path.write_text(
        "not a directory",
        encoding="utf-8",
    )

    with pytest.raises(ValueError):
        discover_manifests(path)


def test_no_verified_supported_horizons(tmp_path):
    create_candidate(tmp_path)

    result = report(tmp_path)

    group = result["target_horizons"][0]

    assert group["verified_supported_horizons_seconds"] == []

    assert group["maximum_verified_horizon_seconds"] is None


def test_no_automatic_model_selection(tmp_path):
    create_candidate(tmp_path)

    result = report(tmp_path)

    assert result["selected_model_count"] == 0

    assert result["loaded_model_count"] == 0

    assert not result["forecasting_authorized"]


def test_no_production_approval(tmp_path):
    create_candidate(tmp_path)

    result = report(tmp_path)

    assert not result["production_approval"]
    assert not result["automatic_warning_authorized"]


def test_report_integrity(tmp_path):
    create_candidate(tmp_path)

    result = report(tmp_path)

    expected = result.pop("registry_report_sha256")

    assert canonical_sha256(result) == expected


def test_deterministic_registry_report(tmp_path):
    create_candidate(tmp_path)

    first = report(tmp_path)

    second = report(tmp_path)

    assert first == second
